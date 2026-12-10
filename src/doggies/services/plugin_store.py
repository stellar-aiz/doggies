"""plugin の置き場と宣言（``.doggies-plugin/manifest.json``）の読み取り（#2311、設計の正本は #2310 §3・§11・§12）。

置き場は ``~/.doggies/plugins/<name>/``（D2。#2502 で ``~/.config/doggies/plugins`` から移した）。
``plugin add`` が git clone した作業ツリー、
または ``--link`` で登録した手元の checkout へのリンク（POSIX は symlink、Windows はジャンクション。#2999）、
または ``doggies deps ensure --pack`` が依存パックの ``plugins/<name>/`` から写したフォルダ（``pack``。#59）が
1 entry になる。リンクかどうかは必ず ``paths.is_link`` で見る（``is_symlink()`` はジャンクションを見落とす）。
種類の判定は :func:`entry_kind` の 1 か所（link → 目印 ``PACK_MARKER`` があり ``.git`` の無い ``pack`` →
それ以外の ``clone``）。

このモジュールは **plugin を import しない**。discover（置き場の entry を見つける）と manifest
（宣言を schema で検査する）の 2 つの phase だけを扱い、dependency は
loader（#2312）の仕事として残す。``plugin list`` と ``doctor env`` と ``probe_build`` が同じ関数を
通るので、「list は OK と言うのに doctor は NG」という食い違いが構造的に起きない。

revision と remote は ``.git`` を**ファイルとして**読む（subprocess を起こさない）。``probe_build``
は全 run の開始時に呼ばれる速度契約を持つため（``services/build_identity.py``）。
"""

from __future__ import annotations

import functools
import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from doggies import paths
from doggies.services.jsonl_envelope import envelope

#: 宣言の置き場（plugin root からの相対パス。#3274）。Claude Code 向けの ``.claude-plugin/`` と同じ repo に並べて
#: 置けるように、doggies の宣言は ``.doggies-plugin/`` の中に置く。repo root の ``plugin.json``（plugin_api 2 まで）
#: はもう読まない（後方互換は持たない）。
MANIFEST_PATH = ".doggies-plugin/manifest.json"

#: plugin_api 2 までの宣言の置き場。読まないが、これしか無い repo には移す先を案内する。
LEGACY_MANIFEST_NAME = "plugin.json"

#: この本体が読む宣言の版（``requires.plugin_api``。#2310 v2-4 の Q7）。v1（plugin = 追加の犬）と v2（root の
#: ``plugin.json``）の宣言は版の不一致（``api_mismatch``）として manifest の phase で拒否する。
MANIFEST_API_VERSION = 3

#: 置き場の中で作業中の一時 clone に付ける prefix。``.`` で始まる entry は discover しない。
STAGING_PREFIX = ".staging-"

#: 依存パックから写した entry の目印（entry の直下。#59）。どのパックから・いつ・どのファイルを写したかを持つ
#: ``{v, pack, source, installed_at, files{相対パス: sha256}}``。これがある entry の種類は ``pack``。
PACK_MARKER = ".doggies-pack.json"

#: この module が判定する phase。dependency は ``services/plugin_loader``（#2312）。
CHECKED_PHASES: tuple[str, ...] = ("discover", "manifest")

#: 1 つの path component として安全な名前（connector の名前の規則。``connector_store`` が共有する）。
NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")

#: plugin の名前（schema の ``name`` と同じ規則）。Claude Code の plugin 名に合わせて ``-`` を許す（#3274）。
PLUGIN_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]*$")

_SHA_RE = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")

#: 信頼のモデル（#2310 v2-2 の 4、#2383、#2441）。``plugin add`` が必ず表示する。本体は plugin の python を
#: import しない。plugin の指示と skill は husky の turn（confinement の中の LLM の子プロセス）で動く。
#: 宣言の ``tools`` に書いた host 道具だけは、利用者が呼び出しごとに承認したときに檻の外で
#: 利用者の権限で動く（#2421 意思決定 15）。
TRUST_MODEL = (
    "doggies 本体は plugin のコードを読み込みません（別プロセスでしか動かしません）。"
    "plugin の指示と skill は husky の turn の中（LLM の隔離の中）で動き、開いている project を読み書きでき、"
    "husky の振る舞いを左右します。"
    "plugin の宣言の tools に書いた道具は、あなたが呼び出しごとに引数を見て承認したときだけ、"
    "檻の外（host）であなたの権限で動きます。信頼できる取得元の plugin だけを追加してください。"
)


def plugins_root() -> Path:
    """``~/.doggies/plugins``（host だけ。どの檻にも開けない）。置き場の原則は ``paths`` の docstring（#2502）。"""
    return paths.plugins_dir()


def schema_path() -> Path:
    # assets は yaml / settings を引き込むので遅らせる（本 module は全 run 開始の probe_build から import される）
    from doggies.assets import SCHEMA_DIR

    return SCHEMA_DIR / "plugin.schema.json"


class PluginError(Exception):
    """plugin の導入・更新の失敗。``detail_code`` は ``plugin_lifecycle`` の台帳の語。"""

    def __init__(
        self,
        detail_code: str,
        message: str,
        *,
        errors: list[dict[str, str]] | None = None,
        stderr: str = "",
        phase: str | None = None,
    ) -> None:
        super().__init__(message)
        self.detail_code = detail_code
        self.message = message
        self.errors = errors or []
        self.stderr = stderr
        #: 判定が止まった phase（``discover`` / ``manifest`` / ``dependency``）。判定の外の失敗（git など）は ``None``。
        self.phase = phase


# ---------------------------------------------------------------------------
# .git をファイルで読む
# ---------------------------------------------------------------------------


def _git_dirs(checkout: Path) -> tuple[Path, Path] | None:
    """``(gitdir, commondir)``。``.git`` がファイル（worktree / submodule の ``gitdir:``）でも辿る。"""
    dot_git = checkout / ".git"
    if dot_git.is_dir():
        gitdir = dot_git
    elif dot_git.is_file():
        text = dot_git.read_text(encoding="utf-8").strip()
        if not text.startswith("gitdir:"):
            return None
        gitdir = Path(text[len("gitdir:") :].strip())
        if not gitdir.is_absolute():
            gitdir = (checkout / gitdir).resolve()
    else:
        return None
    commondir = gitdir
    marker = gitdir / "commondir"
    if marker.is_file():
        common = Path(marker.read_text(encoding="utf-8").strip())
        commondir = common if common.is_absolute() else (gitdir / common).resolve()
    return gitdir, commondir


def _resolve_ref(gitdir: Path, commondir: Path, ref: str) -> str | None:
    for base in (gitdir, commondir):
        loose = base / ref
        if loose.is_file():
            value = loose.read_text(encoding="utf-8").strip()
            return value if _SHA_RE.match(value) else None
    packed = commondir / "packed-refs"
    if packed.is_file():
        for line in packed.read_text(encoding="utf-8").splitlines():
            parts = line.split(" ", 1)
            if len(parts) == 2 and parts[1].strip() == ref and _SHA_RE.match(parts[0]):
                return parts[0]
    return None


def read_revision(checkout: Path) -> str | None:
    """HEAD の commit SHA。``plugin add`` は detached で置くので HEAD が SHA そのもの。引けなければ ``None``。"""
    dirs = _git_dirs(checkout)
    if dirs is None:
        return None
    gitdir, commondir = dirs
    head_file = gitdir / "HEAD"
    if not head_file.is_file():
        return None
    head = head_file.read_text(encoding="utf-8").strip()
    if _SHA_RE.match(head):
        return head
    if head.startswith("ref:"):
        return _resolve_ref(gitdir, commondir, head[len("ref:") :].strip())
    return None


#: URL の userinfo（``https://<token>@host/`` の ``<token>@``）。取得元に資格情報を埋めた URL を記録・表示に出さない。
_USERINFO_RE = re.compile(r"(?P<scheme>[A-Za-z][A-Za-z0-9+.-]*://)[^/@\s]+@")


def redact_credentials(text: str | None) -> str | None:
    """URL の userinfo を ``***`` に置き換える（文中の URL も。scp 形式の ``git@host:`` はそのまま）。

    取得元は ``.git/config`` の値をそのまま持つので、利用者が token を埋めた URL で add すると、list・doctor・
    ``plugin_lifecycle``・``connector_lifecycle``・git の stderr にそれが出る。
    plugin と connector の共通部。比較には生の値を使い、出す所だけここを通す。
    """
    return _USERINFO_RE.sub(r"\g<scheme>***@", text) if text is not None else None


def _git_config_value(raw: str) -> str | None:
    """Decode a single Git config value, without evaluating includes or other scopes.

    Git quotes whitespace and escapes backslashes, quotes and control characters
    when it writes config values. Reject malformed values instead of returning a
    partially decoded URL that might bypass credential redaction.
    """
    escapes = {"n": "\n", "t": "\t", "b": "\b", "\\": "\\", '"': '"'}
    value: list[str] = []
    pending_space = ""
    quoted = False
    escaped = False
    for char in raw.lstrip():
        if escaped:
            if char not in escapes:
                return None
            value.append(pending_space + escapes[char])
            pending_space = ""
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == '"':
            if not quoted:
                value.append(pending_space)
                pending_space = ""
            quoted = not quoted
        elif not quoted and char in "#;":
            break
        elif not quoted and char in " \t":
            pending_space += char
        else:
            value.append(pending_space + char)
            pending_space = ""
    if escaped or quoted:
        return None
    return "".join(value)


def read_origin_url(checkout: Path) -> str | None:
    """``.git/config`` の ``[remote "origin"]`` の ``url``（取得元の記録。D2）。"""
    dirs = _git_dirs(checkout)
    if dirs is None:
        return None
    config = dirs[1] / "config"
    if not config.is_file():
        return None
    in_origin = False
    for raw in config.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line.startswith("["):
            in_origin = re.fullmatch(r'\[remote\s+"origin"\]', line) is not None
            continue
        if in_origin:
            key, sep, value = line.partition("=")
            if sep and key.strip() == "url":
                return _git_config_value(value)
    return None


# ---------------------------------------------------------------------------
# manifest の検査
# ---------------------------------------------------------------------------


def _dotted(path: Any) -> str:
    return ".".join(str(part) for part in path) or "$"


def _leaf_errors(error: Any) -> list[Any]:
    """``oneOf`` / ``anyOf`` の失敗を、実際に当てはまった側の枝のエラーまで降ろす。

    依存の指定は「文字列 | object」の ``oneOf`` で、object に未知のキーがあると
    「どの枝にも合わない」とだけ言われてキー名が消える。型の不一致（別の枝）を除いた枝の
    エラーが残れば、そちらを返す。
    """
    if error.validator in ("oneOf", "anyOf") and error.context:
        relevant = [e for e in error.context if e.validator != "type"]
        if relevant:
            return [leaf for e in relevant for leaf in _leaf_errors(e)]
    return [error]


def _error_keys(error: Any) -> list[str]:
    """jsonschema の 1 エラーを、不備のあるキーの dotted path に写す（AC-2: キーの名前まで分かる）。

    ``additionalProperties`` / ``required`` / ``propertyNames`` はエラーの位置が**親の object**に
    なるので、そのままでは「どのキーか」が消える。ここでキー名まで降ろす。
    """
    base = list(error.absolute_path)
    if error.validator == "additionalProperties" and isinstance(error.instance, dict):
        allowed = set((error.schema or {}).get("properties", {}))
        extra = sorted(k for k in error.instance if k not in allowed)
        if extra:
            return [_dotted([*base, k]) for k in extra]
    if error.validator == "required" and isinstance(error.instance, dict):
        missing = [k for k in error.validator_value if k not in error.instance]
        if missing:
            return [_dotted([*base, k]) for k in missing]
    if "propertyNames" in error.absolute_schema_path and isinstance(error.instance, str):
        return [_dotted([*base, error.instance])]
    return [_dotted(base)]


@functools.lru_cache(maxsize=1)
def _validator() -> Any:
    """schema の読み込みと validator の構築は 1 プロセス 1 回（list / doctor は entry ごとに検査する）。"""
    import jsonschema  # 全 run の開始で通る probe_build からは呼ばれない（import を遅らせる）

    return jsonschema.Draft202012Validator(json.loads(schema_path().read_text(encoding="utf-8")))


def schema_findings(validator: Any, data: Any) -> list[tuple[str, dict[str, str]]]:
    """``validator`` で ``data`` を検査し、``(不備の種類, {key, message})`` を返す。

    不備の種類は jsonschema の validator 名（``additionalProperties`` = 未知のキー など）。key は不備の
    あるキーの dotted path。plugin の宣言（``validate_manifest``）と plugin の stage frontmatter
    （``plugin_loader``）が共有する。
    """
    found: list[tuple[str, dict[str, str]]] = []
    for error in sorted(validator.iter_errors(data), key=lambda e: [str(p) for p in e.absolute_path]):
        for leaf in _leaf_errors(error):
            for key in _error_keys(leaf):
                found.append((leaf.validator, {"key": key, "message": leaf.message}))
    return found


def schema_errors(validator: Any, data: Any) -> list[dict[str, str]]:
    """``schema_findings`` の ``[{key, message}]`` だけ。"""
    return [error for _, error in schema_findings(validator, data)]


def _api_mismatch(data: Any) -> dict[str, str] | None:
    """``requires.plugin_api`` が整数で、この本体の版でなければその不備。

    schema より先に見る。v1 の plugin.json は ``python`` / ``dogs`` も持つので、schema に任せると
    「未知のキー」が先に並び、本当の理由（版が違う）が埋もれる。
    """
    requires = data.get("requires") if isinstance(data, dict) else None
    api = requires.get("plugin_api") if isinstance(requires, dict) else None
    if not isinstance(api, int) or isinstance(api, bool) or api == MANIFEST_API_VERSION:
        return None
    hints = {
        1: "（v1 は plugin = 追加の犬の形で、v2 では既存の犬のおすすめ操作を足す形に変わりました。#2310）",
        2: "（plugin_api 2 は repo root の plugin.json の形です。3 では skill を families に宣言します。#3274）",
    }
    want = MANIFEST_API_VERSION
    message = (
        f"plugin_api {api} の宣言は読めません。この doggies が読むのは plugin_api {want} だけです{hints.get(api, '')}"
    )
    return {"key": "requires.plugin_api", "message": message}


def manifest_findings(data: Any) -> list[tuple[str, dict[str, str]]]:
    """宣言の中身を検査し、``(detail_code, {key, message})`` を返す（空なら適合）。

    版の不一致は ``api_mismatch``（schema の検査はしない）、それ以外の不備は ``manifest_invalid``。
    family の名前は plugin の中で一意（desktop の開閉の記憶の鍵。#3274）。
    """
    mismatch = _api_mismatch(data)
    if mismatch is not None:
        return [("api_mismatch", mismatch)]
    found = [("manifest_invalid", error) for error in schema_errors(_validator(), data)]
    if not found and isinstance(data, dict):
        seen: set[str] = set()
        for index, family in enumerate(data.get("families") or []):
            if family["name"] in seen:
                key = _dotted(["families", index, "name"])
                found.append(
                    ("manifest_invalid", {"key": key, "message": f"family の名前が重複しています: {family['name']}"})
                )
            seen.add(family["name"])
        found.extend(("manifest_invalid", error) for error in _action_reference_errors(data))
    return found


def _action_reference_errors(data: dict[str, Any]) -> list[dict[str, str]]:
    """``actions`` の参照整合（#2716）: ``run`` と ``grant.tools`` は ``tools`` の名前、``grant.prefix`` は
    ``input.name``。schema は形しか見ないので、名前の突き合わせはここで行い、キーは dotted path で返す。"""
    tools = set((data.get("tools") or {}).keys())
    errors: list[dict[str, str]] = []
    for surface, items in sorted((data.get("actions") or {}).items()):
        for index, item in enumerate(items):
            at = ["actions", surface, index]
            if item["run"] not in tools:
                errors.append({"key": _dotted([*at, "run"]), "message": f"tools に無い道具です: {item['run']}"})
            grant = item.get("grant")
            if grant is None:
                continue
            for position, name in enumerate(grant["tools"]):
                if name not in tools:
                    key = _dotted([*at, "grant", "tools", position])
                    errors.append({"key": key, "message": f"tools に無い道具です: {name}"})
            if grant["prefix"] != item["input"]["name"]:
                message = f"input.name（{item['input']['name']}）を指してください"
                errors.append({"key": _dotted([*at, "grant", "prefix"]), "message": message})
    return errors


def validate_manifest(data: Any) -> list[dict[str, str]]:
    """宣言の中身を検査し、``[{key, message}]`` を返す（空なら適合）。"""
    return [error for _, error in manifest_findings(data)]


def _missing_tool_runs(data: dict[str, Any], checkout: Path) -> list[dict[str, str]]:
    """``tools.<name>.run`` が checkout に実在しない道具（#2440）。schema に通った後に見る。

    ``is_file()`` なので symlink は辿る（道具は host で直接動かし、檻へは写さない）。ディレクトリは不可。
    """
    found: list[dict[str, str]] = []
    for name, tool in sorted((data.get("tools") or {}).items()):
        run = tool["run"]
        if not (checkout / run).is_file():
            found.append(
                {"key": _dotted(["tools", name, "run"]), "message": f"{run} がありません（checkout の中の .py）"}
            )
    return found


def family_leaves(data: dict[str, Any], checkout: Path) -> list[tuple[dict[str, Any], dict[str, Path]]]:
    """宣言の family ごとの ``(family, {葉の名前: dir})``（宣言の順。葉は ``skills`` の直下 1 段。#3274）。"""
    from doggies.services.plugin_skills import flat_skill_leaves

    return [(family, flat_skill_leaves(checkout / family["skills"])) for family in data.get("families") or []]


def _family_errors(data: dict[str, Any], checkout: Path) -> list[dict[str, str]]:
    """family の葉の検査（schema の後、checkout で見る。#3274）。

    family をまたいで同じ名前の葉があれば拒否する（写しの置き場は plugin で 1 つで、黙って片方を落とさない）。
    ``cards`` の ``skill`` はその family の葉でなければならない。
    """
    found: list[dict[str, str]] = []
    owner: dict[str, str] = {}
    for index, (family, leaves) in enumerate(family_leaves(data, checkout)):
        for leaf in sorted(leaves):
            if leaf in owner:
                message = f"skill {leaf} が family {owner[leaf]} と {family['name']} の両方にあります"
                found.append({"key": _dotted(["families", index, "skills"]), "message": message})
            else:
                owner[leaf] = family["name"]
        for position, card in enumerate(family.get("cards") or []):
            if card["skill"] not in leaves:
                message = f"{family['skills']} に skill {card['skill']} がありません"
                found.append({"key": _dotted(["families", index, "cards", position, "skill"]), "message": message})
    return found


def read_manifest(checkout: Path) -> tuple[dict[str, Any] | None, str | None, list[dict[str, str]]]:
    """``(manifest, detail_code, errors)``。適合なら ``detail_code`` は ``None``。

    ``detail_code`` は ``manifest_missing`` / ``manifest_invalid`` / ``api_mismatch``（v1・v2 などの版の不一致）。
    ``tools.<name>.run`` の実在と family の葉（schema では書けない）もここで見て、不備は ``manifest_invalid``。
    """
    path = checkout / MANIFEST_PATH
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        message = f"{MANIFEST_PATH} がありません"
        if (checkout / LEGACY_MANIFEST_NAME).is_file():
            message += f"（root の {LEGACY_MANIFEST_NAME} はもう読みません。{MANIFEST_PATH} に移してください。#3274）"
        return None, "manifest_missing", [{"key": "$", "message": message}]
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        return None, "manifest_invalid", [{"key": "$", "message": f"JSON として読めません: {exc}"}]
    found = manifest_findings(data)
    if found:
        return data if isinstance(data, dict) else None, found[0][0], [error for _, error in found]
    missing = _missing_tool_runs(data, checkout) + _family_errors(data, checkout)
    if missing:
        return data, "manifest_invalid", missing
    return data, None, []


def declared_name(checkout: Path, manifest_name: str, name_re: re.Pattern[str]) -> str:
    """manifest の ``name``（path に連結できる安全な名前のときだけ）。それ以外は dir 名で判定させる。

    ``plugin add``（宣言の置き場と ``PLUGIN_NAME_RE``）と ``connector add``（#2495。``connector.json`` と
    ``NAME_RE``）が、配置前の一時 dir を配置先の名前で判定するのに使う。名前の規則は呼び手ごとに違うので既定を持たない。
    """
    try:
        name = json.loads((checkout / manifest_name).read_text(encoding="utf-8")).get("name")
    except (OSError, ValueError, AttributeError):
        name = None
    return name if isinstance(name, str) and name_re.match(name) else checkout.name


# ---------------------------------------------------------------------------
# discover
# ---------------------------------------------------------------------------


@dataclass
class PluginEntry:
    """置き場の 1 entry と、discover / manifest の判定結果。"""

    name: str
    path: Path
    kind: str  # "clone" | "link" | "pack"
    status: str = "installed"  # "installed" | "invalid"
    phase: str = "manifest"  # 判定が止まった phase（installed なら最後に通った phase）
    detail_code: str | None = None
    errors: list[dict[str, str]] = field(default_factory=list)
    manifest: dict[str, Any] | None = None
    link_target: str | None = None
    link_type: str | None = None  # "symlink" | "junction"（kind が link のときだけ。診断用。#2999）
    revision: str | None = None
    source: str | None = None
    pack: dict[str, Any] | None = None  # kind が pack のときだけ ``{path, installed_at, files}``（#59）
    duration_ms: dict[str, int] = field(default_factory=dict)

    @property
    def version(self) -> str | None:
        value = (self.manifest or {}).get("version")
        return value if isinstance(value, str) else None

    def families(self) -> list[dict[str, Any]]:
        """宣言の family ごとの ``{name, title, cards, delivered, refused}``（宣言の順。#3274）。

        installed 以外は ``[]``。カード・配送する葉・写さない葉を 1 か所で組む（葉を分けるのは配送と同じ
        ``plugin_skills.family_delivery``）。``cards`` を書いた family は書いた skill を書いた順に、書かない
        family は葉をすべて名前順に並べる。どちらも、写せない葉はカードにしない（届かない skill のカードを
        出さない）。各カードは ``{title, hint, prompt}`` と任意の ``launcher``。``title`` の既定は葉の名前、
        ``hint`` の既定は ``SKILL.md`` の ``description``。``prompt`` は本体が組み立てる ``/<plugin>:<leaf>``。
        ``delivered`` は写す葉の名前、``refused`` は ``[{leaf, reason}]``。
        """
        if self.status != "installed" or self.manifest is None:
            return []
        from doggies.services.plugin_skills import family_delivery

        families: list[dict[str, Any]] = []
        for family, leaves, refused in family_delivery(self.manifest, self.path):
            declared = family.get("cards")
            chosen = declared if declared is not None else [{"skill": leaf} for leaf in sorted(leaves)]
            families.append(
                {
                    "name": family["name"],
                    "title": family.get("title") or family["name"],
                    "cards": [self._card(card, leaves[card["skill"]]) for card in chosen if card["skill"] in leaves],
                    "delivered": sorted(leaves),
                    "refused": refused,
                }
            )
        return families

    def suggestions(self) -> dict[str, list[dict[str, Any]]]:
        """犬ごとのおすすめ操作を family ごとにまとめた物。installed でなければ ``{}``。

        ``plugin list --json`` の ``suggestions``（desktop の #2374 との契約）。``{"husky": [{name, title, cards}]}``
        で、中身は ``families()`` のカード。カードの無い family は出さず、カードが 1 枚も無ければ犬の key も出さない。
        """
        families = [
            {"name": family["name"], "title": family["title"], "cards": family["cards"]}
            for family in self.families()
            if family["cards"]
        ]
        return {"husky": families} if families else {}

    def _card(self, card: dict[str, Any], leaf: Path) -> dict[str, Any]:
        item: dict[str, Any] = {
            "title": card.get("title") or card["skill"],
            "hint": card["hint"] if "hint" in card else _skill_description(leaf),
            "prompt": f"/{self.name}:{card['skill']}",
        }
        if "launcher" in card:
            item["launcher"] = card["launcher"]
        return item

    def tools(self) -> dict[str, dict[str, str]]:
        """host で動かす道具（``{"<name>": {"run": "tools/<name>.py"}}``。#2440）。installed でなければ ``{}``。

        ``plugin list --json`` の ``tools``。動かす側（``doggies tool <plugin>:<name>``）は #2441。
        """
        if self.status != "installed":
            return {}
        declared = (self.manifest or {}).get("tools") or {}
        return {name: {"run": tool["run"]} for name, tool in sorted(declared.items())}

    def actions(self) -> dict[str, list[dict[str, Any]]]:
        """人が desktop から host 道具を動かす入口（``plugin list --json`` の ``actions``。#2716）。

        installed 以外は ``{}``。
        """
        if self.status != "installed":
            return {}
        return dict((self.manifest or {}).get("actions") or {})

    def to_dict(self) -> dict[str, Any]:
        """``plugin list --json`` / ``doctor env`` の 1 entry（#2318 が読む形）。"""
        return {
            "name": self.name,
            "status": self.status,
            "phase": self.phase,
            "detail_code": self.detail_code,
            "errors": self.errors,
            "kind": self.kind,
            "path": str(self.path),
            "link_target": self.link_target,
            "link_type": self.link_type,
            "source": redact_credentials(self.source),
            "pack": self.pack,
            "revision": self.revision,
            "version": self.version,
            "requires": (self.manifest or {}).get("requires") if self.status == "installed" else None,
            "suggestions": self.suggestions(),
            "tools": self.tools(),
            "actions": self.actions(),
        }


def _skill_description(leaf: Path) -> str:
    """``SKILL.md`` の frontmatter の ``description``（カードの説明の既定。#3274）。読めなければ空。"""
    from doggies.assets import parse_agent_frontmatter  # yaml を引き込むので遅らせる（probe_build は通らない）

    try:
        meta, _ = parse_agent_frontmatter(leaf / "SKILL.md")
    except (OSError, UnicodeDecodeError):
        return ""
    description = meta.get("description") if isinstance(meta, dict) else None
    return " ".join(description.split()) if isinstance(description, str) else ""


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def link_type(path: Path) -> str:
    """リンク ``path`` の種類（``"junction"`` / ``"symlink"``）。どちらで作ったかを記録に残す（憲章 5。#2999）。"""
    return "junction" if os.path.isjunction(path) else "symlink"


def read_pack_marker(path: Path) -> dict[str, Any] | None:
    """entry ``path`` の目印（:data:`PACK_MARKER`）。無いか、読めない・形が違うなら ``None``。"""
    try:
        data = json.loads((path / PACK_MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def entry_kind(path: Path) -> str:
    """置き場の entry の種類（``link`` / ``pack`` / ``clone``）。``inspect_entry`` と ``build_plugins`` が共有する。

    ``pack`` は目印があり、かつ ``.git`` が無い entry。目印をコミットしてある repo を ``plugin add <url>`` で
    clone しても ``clone`` のまま扱う（``pack`` と取り違えると ``plugin update`` が断られ、同じ名前のパックが
    clone を入れ替えてしまう）。依存パックから写すときは ``.git`` を写さない（``commands/plugin._pack_files``）。
    目印の中身は読まない（``build_plugins`` は全 run の開始で通るので、在るかを見るだけにする）。
    """
    if paths.is_link(path):
        return "link"
    if (path / ".git").exists() or not (path / PACK_MARKER).is_file():
        return "clone"
    return "pack"


def inspect_entry(path: Path, *, name: str | None = None) -> PluginEntry:
    """1 entry を discover → manifest の順に判定する。

    ``name`` は置き場の名前（既定は ``path.name``）。``plugin add`` は配置前の一時 dir を、配置先の
    名前で判定する（検証を 1 回で済ませ、不備なら配置しない）。
    """
    started = time.monotonic()
    name = name or path.name
    kind = entry_kind(path)
    entry = PluginEntry(name=name, path=path, kind=kind, phase="discover")
    if kind == "link":
        entry.link_target = paths.link_target(path)
        entry.link_type = link_type(path)
    if not path.is_dir():
        entry.status = "invalid"
        entry.detail_code = "link_target_missing" if kind == "link" else "not_a_directory"
        message = f"link 先 {entry.link_target} がありません" if kind == "link" else "ディレクトリではありません"
        entry.errors = [{"key": "$", "message": message}]
        entry.duration_ms["discover"] = _elapsed_ms(started)
        return entry
    entry.revision = read_revision(path)
    if kind == "pack":
        marker = read_pack_marker(path) or {}
        files = marker.get("files")
        entry.source = _str_or_none(marker.get("source"))
        entry.pack = {
            "path": _str_or_none(marker.get("pack")),
            "installed_at": _str_or_none(marker.get("installed_at")),
            "files": len(files) if isinstance(files, dict) else None,
        }
    else:
        entry.source = read_origin_url(path) if kind == "clone" else str(path.resolve())
    entry.duration_ms["discover"] = _elapsed_ms(started)

    started = time.monotonic()
    entry.phase = "manifest"
    entry.manifest, entry.detail_code, entry.errors = read_manifest(path)
    if entry.detail_code is None and entry.manifest is not None and entry.manifest["name"] != name:
        entry.detail_code = "manifest_invalid"
        entry.errors = [{"key": "name", "message": f"置き場の名前 {name!r} と一致しません: {entry.manifest['name']!r}"}]
    if entry.detail_code is not None:
        entry.status = "invalid"
    entry.duration_ms["manifest"] = _elapsed_ms(started)
    return entry


def iter_entry_paths(root: Path | None = None) -> list[Path]:
    """置き場直下の entry（``.`` で始まるものは作業中の一時 dir なので除く）。"""
    base = root or plugins_root()
    if not base.is_dir():
        return []
    return sorted((p for p in base.iterdir() if not p.name.startswith(".")), key=lambda p: p.name)


def discover(root: Path | None = None) -> list[PluginEntry]:
    """置き場の全 entry を name の昇順で判定する（読み込み順の規則 §5.1 と揃える）。"""
    return [inspect_entry(p) for p in iter_entry_paths(root)]


# ---------------------------------------------------------------------------
# 観測（plugin_lifecycle。#2310 §11）
# ---------------------------------------------------------------------------


def lifecycle_record(
    phase: str,
    outcome: str,
    *,
    detail_code: str | None = None,
    entry: PluginEntry | None = None,
    name: str | None = None,
    requested: Any = None,
    selected: Any = None,
    duration_ms: int | None = None,
    exception: BaseException | None = None,
    errors: list[dict[str, str]] | None = None,
    stderr: str | None = None,
) -> dict[str, Any]:
    """``plugin_lifecycle`` の 1 record（``{ts, level, stage, event, payload}`` の envelope）。

    語彙はこれ 1 つ（§11）。command 実行中の event とは混ぜない。
    """
    plugin = {
        "name": entry.name if entry is not None else name,
        "version": entry.version if entry is not None else None,
        "revision": entry.revision if entry is not None else None,
        "kind": entry.kind if entry is not None else None,
        "link_type": entry.link_type if entry is not None else None,
    }
    payload: dict[str, Any] = {
        "phase": phase,
        "outcome": outcome,
        "detail_code": detail_code,
        "plugin": plugin,
        "requested": requested,
        "selected": selected,
        "duration_ms": duration_ms,
        "exception": type(exception).__name__ if exception is not None else None,
        "errors": errors if errors is not None else (entry.errors if entry is not None else []),
        "stderr": stderr or None,
    }
    level = "error" if outcome == "failed" else ("warning" if outcome == "skipped" else "info")
    return envelope("plugin_lifecycle", payload, level=level)


def entry_lifecycle(entry: PluginEntry, *, requested: Any = None, selected: Any = None) -> list[dict[str, Any]]:
    """判定を通った phase ごとに 1 record を出す（止まった phase までを出す）。

    ``requested`` / ``selected`` は add / update が要求した取得元・ref と、選んだ revision。discover の
    record に載せる（操作の完了を別の record にしない = 1 phase 1 行）。manifest の record の
    ``requested`` は宣言の ``requires``。phase は ``entry.duration_ms`` に記録された順
    （discover → manifest → dependency。#2312 の loader が dependency を足す）。
    """
    failed = entry.status != "installed"
    records = []
    for phase, duration in entry.duration_ms.items():
        stopped_here = failed and phase == entry.phase
        extra: dict[str, Any] = {}
        if phase == "discover":
            extra = {"requested": requested, "selected": selected}
        elif phase == "manifest" and entry.status == "installed":
            extra = {"requested": (entry.manifest or {}).get("requires")}
        records.append(
            lifecycle_record(
                phase,
                "failed" if stopped_here else "succeeded",
                detail_code=entry.detail_code if stopped_here else None,
                entry=entry,
                duration_ms=duration,
                errors=entry.errors if stopped_here else [],
                **extra,
            )
        )
        if stopped_here:
            break
    return records


# ---------------------------------------------------------------------------
# build（summary.json）と doctor env
# ---------------------------------------------------------------------------


def _str_or_none(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def build_plugins(root: Path | None = None) -> tuple[list[dict[str, Any]] | None, str | None]:
    """``summary.json`` の ``build.plugins``（#2310 §11）と、取れなかった理由。

    全 run の開始で通るので、schema 検証も jsonschema の import もしない（宣言を JSON として
    読むだけ）。型の合わない値は ``None``。confined 子は ``~/.doggies/config/`` を読めないのが
    設計どおりで（``services/project_registry.py`` の ``load_projects``）、そのときは
    ``(None, "PermissionError: ...")`` を返して「読めなかった」ことだけを残す。
    """
    try:
        entry_paths = iter_entry_paths(root)
        plugins: list[dict[str, Any]] = []
        for path in entry_paths:
            try:
                data = json.loads((path / MANIFEST_PATH).read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                data = {}
            data = data if isinstance(data, dict) else {}
            requires = data.get("requires")
            plugin_api = requires.get("plugin_api") if isinstance(requires, dict) else None
            plugins.append(
                {
                    "name": path.name,
                    "version": _str_or_none(data.get("version")),
                    "revision": read_revision(path) if path.is_dir() else None,
                    "plugin_api": plugin_api if isinstance(plugin_api, int) else None,
                    "kind": entry_kind(path),
                }
            )
        return plugins, None
    except OSError as exc:
        return None, f"{type(exc).__name__}: {exc}"


def listing(
    root: Path, entries: list[PluginEntry], *, checked_phases: tuple[str, ...] = CHECKED_PHASES
) -> dict[str, Any]:
    """``plugin list --json`` の payload と ``doctor env`` の plugins 節に共通の形（#2318 が読む）。"""
    return {
        "root": str(root),
        "root_exists": root.is_dir(),
        "checked_phases": list(checked_phases),
        "plugins": [entry.to_dict() for entry in entries],
    }


def suggestion_summary(suggestions: dict[str, list[dict[str, Any]]]) -> str:
    """おすすめ操作のカードの数の 1 行（``husky×2``）。人間向けの表示（``plugin list``・``doctor env``）用。"""
    return ", ".join(
        f"{dog_id}×{sum(len(family['cards']) for family in families)}"
        for dog_id, families in sorted(suggestions.items())
    )


def plugin_rows(report: dict[str, Any]) -> list[tuple[str, str]]:
    """``doctor env`` の人間向け表示の行。不備はキーの名前まで出す（AC-2）。

    宣言由来の文字列は markup として解釈させない（``[`` を含む値で表示が崩れないように）。
    """
    from rich.markup import escape

    rows = [("置き場", str(report.get("root") or "-"))]
    if report.get("error"):
        rows.append(("error", f"[red]{report['error']}[/]"))
        return rows
    plugins = report.get("plugins") or []
    if not plugins:
        rows.append(("plugin", "[dim]未導入[/]"))
    for item in plugins:
        head = escape(f"{item.get('version') or '-'} {item.get('kind')} {(item.get('revision') or '-')[:12]}")
        if item.get("status") == "installed":
            suggestions = escape(suggestion_summary(item.get("suggestions") or {}) or "-")
            rows.append((str(item.get("name")), f"[green]installed[/] {head} suggestions={suggestions}"))
            continue
        detail = escape("\n".join(f"  {e.get('key')}: {e.get('message')}" for e in item.get("errors") or []))
        rows.append(
            (str(item.get("name")), f"[red]{item.get('detail_code')}[/]（{item.get('phase')}）{head}\n{detail}")
        )
    return rows


def assessed_entries(root: Path | None = None) -> list[PluginEntry]:
    """discover → manifest → dependency の静的判定（plugin のコードを import しない）。"""
    from doggies.services.plugin_loader import assess

    return assess(discover(root))


def probe_plugins(root: Path | None = None) -> dict[str, Any]:
    """doctor env と plugin list が共有する静的診断。"""
    from doggies.services.plugin_loader import STATIC_PHASES

    base = root or plugins_root()
    return listing(base, assessed_entries(base), checked_phases=STATIC_PHASES)
