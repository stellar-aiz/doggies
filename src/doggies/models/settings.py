"""Settings (settings.json) data model."""

from __future__ import annotations

import copy
import json
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Self

from doggies.models.whisper import WhisperConfig
from doggies.paths import user_config_dir


def _myself_to_dict(names: list[str], slack_user_id: str, email: str) -> dict:
    """checkin の本人情報（``myself``）を settings JSON 形に直す（#801, #1125）。空なら ``{}``。"""
    out: dict = {}
    if names:
        out["names"] = list(names)
    if slack_user_id:
        out["slack_user_id"] = slack_user_id
    if email:
        out["email"] = email
    return out


def _project_to_dict(project: ProjectScope) -> dict:
    d: dict = {}
    if project.type is not None:
        d["type"] = project.type.value
    if project.skills:
        d["skills"] = [s.value for s in project.skills]
    return d


class ProjectType(StrEnum):
    """Project category, used by ``ProjectScope.type`` and ``ProjectScope.skills``.

    Values are persisted as the underlying strings in ``settings.json``.
    Unknown values encountered during parse are tolerated (dropped to ``None`` /
    skipped from the skills list) rather than raising.
    """

    STRATEGY = "strategy"
    SOFTWARE_DEV = "software_dev"
    DUE_DILIGENCE = "due_diligence"
    COST_REDUCTION = "cost_reduction"


def _parse_project_type(value: object) -> ProjectType | None:
    if not isinstance(value, str):
        return None
    try:
        return ProjectType(value)
    except ValueError:
        return None


def _parse_project_skills(value: object) -> list[ProjectType]:
    if not isinstance(value, list):
        return []
    return [parsed for raw in value if (parsed := _parse_project_type(raw)) is not None]


@dataclass
class ProjectScope:
    """Project-identity fields kept in the project-layer ``settings.json``.

    Typically only the project-layer sets these; org / user layers leave
    them empty. Field-level merge still applies (closer non-empty wins) so
    an accidentally-populated outer layer does not silently vanish.
    """

    type: ProjectType | None = None
    skills: list[ProjectType] = field(default_factory=list)


def _parse_project(data: dict) -> ProjectScope:
    p = data.get("project")
    if not isinstance(p, dict):
        return ProjectScope()
    return ProjectScope(
        type=_parse_project_type(p.get("type")),
        skills=_parse_project_skills(p.get("skills")),
    )


def _coerce_whisper_model(value: object) -> dict[str, str]:
    """``whisper.model`` を言語別 map に正規化する（#2086）。

    旧形式の ``str``（``"small"`` 等）は**空 dict に畳む**。``resolve_model_key`` は元から
    str の値を見ておらず（言語別既定に委ねる。#860）、保持しても「書けるが効かない」値に
    しかならない。読めることは保つが、書き戻しはしない。
    """
    if isinstance(value, dict):
        return {str(k): v for k, v in value.items() if isinstance(v, str)}
    return {}


def _parse_whisper(data: dict) -> WhisperConfig:
    """``whisper`` セクションを読む。**現行形式だけを知る**（#2097）。

    旧フラット形式（top-level の ``model`` / ``system_audio``。旧 ``WhisperSettings`` が
    書いていた・``57e747f9``）のフォールバックは :func:`_migrate_1_to_2` へ移した。parser が
    旧形式を知っていると、形式が増えるたびにここが分岐を溜め込み、「いつ捨てられるか」を
    誰も答えられなくなる（#2064 の現象 (1)）。**parser は常に 1 本、migration は版ごとに 1 本**。
    """
    nested = data.get("whisper")
    if not isinstance(nested, dict):
        return WhisperConfig()
    return WhisperConfig(
        model=_coerce_whisper_model(nested.get("model")),
        system_audio=nested.get("system_audio", True),
    )


@dataclass
class SpecConfig:
    """``spec`` block in settings.json — 運用モードとサービス単位の提供可否（#839）。

    社外トライアルユーザー向けの運用モード宣言。``mode`` が ``"trial"`` のときだけ
    トライアル運用になる。

    かつては ``services``（サービス単位の ``"enabled"`` / ``"disabled"``）も持っていたが、
    ``service_disabled()`` の呼び出しが 1 件も無いまま残っていたので撤去した（#2086）。
    実際に効いているのは ``is_trial`` 1 つで、消費者も 1 箇所だけである
    （``commands/shepherd/broadcast.py`` の議事録 PDF 化）。
    """

    mode: str = ""

    @property
    def is_trial(self) -> bool:
        return self.mode == "trial"


def _parse_spec(data: dict) -> SpecConfig:
    spec = data.get("spec")
    if not isinstance(spec, dict):
        return SpecConfig()
    return SpecConfig(mode=str(spec.get("mode", "")))


def _spec_to_dict(spec: SpecConfig) -> dict:
    return {"mode": spec.mode} if spec.mode else {}


@dataclass
class PluginSection:
    """``plugins.<name>`` block in the project-layer ``settings.json``（#2421 意思決定 14、#2442）。

    core が所有するのは ``bind``（plugin の host 道具が置いた作業ツリーの path。利用者の承認のうえで
    檻に rw で開ける候補。``services/bind_consent``）だけ。``bind`` 以外の子キーは plugin のもので、
    ``extra`` が保全して書き戻す（``Settings._extra`` と同じ理由。#2062）。

    値は ``~`` 展開前の文字列のまま持つ（project 層は OneDrive 等で他の端末と共有されるため）。
    解決（展開・resolve・正準化）は host の ``bind_consent`` が行う。
    """

    bind: list[str] = field(default_factory=list)
    extra: dict = field(default_factory=dict, repr=False)


def _parse_plugins(data: dict) -> dict[str, PluginSection]:
    plugins = data.get("plugins")
    if not isinstance(plugins, dict):
        return {}
    out: dict[str, PluginSection] = {}
    for name, section in plugins.items():
        if not isinstance(section, dict):
            continue
        raw = section.get("bind")
        bind = [str(p) for p in raw if isinstance(p, str)] if isinstance(raw, list) else []
        extra = {k: copy.deepcopy(v) for k, v in section.items() if k != "bind"}
        out[str(name)] = PluginSection(bind=bind, extra=extra)
    return out


def _plugins_to_dict(plugins: dict[str, PluginSection]) -> dict:
    out: dict = {}
    for name, section in sorted(plugins.items()):
        d: dict = dict(copy.deepcopy(section.extra))
        if section.bind:
            d["bind"] = list(section.bind)
        if d:
            out[name] = d
    return out


#: doggies が所有する（``from_dict`` が読み ``to_dict`` が書く）settings.json 上のパス。
#:
#: ``Settings`` は dataclass のフィールドから JSON を**組み立て直す**ため、ここに載っていない
#: キーは保存のたびに消えていた（#2062）。所有パスを明示し、生 dict からこれを除いた残り全部を
#: :attr:`Settings._extra` に退避することで、doggies が知らないキーも round-trip で保全する。
#:
#: **所有パスは「深さで線を引かない」ことが要点**。「top-level と ``env`` の 2 段だけ保全する」
#: 実装にすると、線の向こう側（``whisper`` 配下に置かれた未知キー等）で同じ消失が再発する。
#:
#: ``("schema_version",)`` は版の stamp（#2097）。``to_dict`` が必ず書くので ``_extra`` へ回さない。
#:
#: **旧フラット形式（top-level の ``model`` / ``system_audio``）はここに居ない。** v1 → v2 の
#: migration が ``whisper`` へ畳んで消すので、現行 parser に届く時点で存在しないからである。
#: stamp が v2 以降なのに残っていたら旧版が書き戻した痕跡なので、:data:`_LEGACY_PATHS_BY_VERSION`
#: が anomaly として拾い、``_extra`` が値を保全したまま doctor が報告する（**黙って消さない**）。
#:
#: **撤去済みの「自分の」キーも所有パスに含める**。doggies が一度でも所有した key は、
#: 機能を撤去したあとも「読み捨てて、二度と書かない」扱いにする。こうしないと、撤去した
#: 機能の設定値（多くは資格情報）が利用者の settings.json に残り続け、「設定してあるのに
#: 効かない値」になる（#2086）。
#:
#: #2062 はここを「明示的な never-emit 契約があるパスだけ落とす」に留め、``env.GEMINI_API_KEY``
#: を保全側へ倒していた（決定 G-5）。#2086 でその判断を逆に振っている —— 未知キー
#: （doggies が一度も所有したことがない key）の保全と、撤去済みキーの掃除は別の要求である。
#: **前者は引き続き ``_extra`` が保全する。**
@dataclass
class LlmConfig:
    """``llm`` block in settings.json — LLM backend の既定（#2037）。

    接続先は層別、モデル指定は個人設定からだけ読む。キーは接続先と処理名。
    """

    stage_models: dict[str, str] = field(default_factory=dict)
    backend: str = ""
    #: Claude の base URL とプロキシ（#242）。個人設定からだけ読む。検査は使う側
    #: （``services/llm/claude_endpoint``）が行う。ここで不正値を捨てると、ゲートウェイ用のキーが既定の
    #: Anthropic へ送られる。
    claude_base_url: str = ""
    claude_proxy: str = ""


#: ``llm.backend`` に書ける値。``factory.resolve`` が受け付ける backend 名と一致させる。
LLM_BACKENDS: tuple[str, ...] = ("claude", "codex")


def _parse_llm(data: dict) -> LlmConfig:
    llm = data.get("llm")
    if not isinstance(llm, dict):
        return LlmConfig()
    backend = llm.get("backend")
    raw = llm.get("stage_models")
    models = {k: v for k, v in raw.items() if isinstance(v, str) and valid_model(v)} if isinstance(raw, dict) else {}
    return LlmConfig(
        backend=backend if isinstance(backend, str) else "",
        stage_models=models,
        # 文字列でない値も捨てずに文字列化して検査へ回す（捨てると既定の送り先に戻ってしまう）。
        claude_base_url=_setting_text(llm.get("claude_base_url")),
        claude_proxy=_setting_text(llm.get("claude_proxy")),
    )


def _setting_text(value: object) -> str:
    return "" if value is None else value.strip() if isinstance(value, str) else str(value)


def valid_model(value: str) -> bool:
    import re

    return re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:/+@-]{0,199}", value) is not None


def _llm_to_dict(llm: LlmConfig) -> dict:
    data: dict = {"backend": llm.backend} if llm.backend else {}
    if llm.stage_models:
        data["stage_models"] = llm.stage_models.copy()
    if llm.claude_base_url:
        data["claude_base_url"] = llm.claude_base_url
    if llm.claude_proxy:
        data["claude_proxy"] = llm.claude_proxy
    return data


#: 撤去済みの自前キーのうち、値が残っていたら「無視した」と使う側が記録するもの（#3185）。**この一覧が唯一の定義**で、
#: :data:`_OWNED_PATHS` はこれを含めて組み立てる。
#:
#: 所有パスなので値は読み捨てられ、doggies からは書かない（利用者が別の設定を保存したときに消える）。読むときに
#: ファイルを書き換えることはしない。名前だけを :attr:`Settings.ignored_settings` に積み、値は残さない
#: （憲章 5: 落としたものは名前で残す）。ほかの撤去済みキー（``project.cadence`` など）は記録しない。
_IGNORED_PATHS: tuple[tuple[str, ...], ...] = (
    ("whisper", "realtime_transcription"),  # 会議中の文字起こし（#3185）
    # Google Meet のログイン済みセッションの置き場（#1066）。セッションは connector が持つようになった（#3506）。
    # 案件フォルダを指していることがあるので、Shepherd の参加時に削除を案内する
    # （commands/shepherd/meeting_session.py）。
    ("env", "GOOGLE_MEET_STORAGE_STATE_PATH"),
)

DELAYED_TRANSCRIPTION_DEFAULT_MINUTES = 8
DELAYED_TRANSCRIPTION_MAX_MINUTES = 60


def delayed_transcription_setting(data: dict) -> tuple[int, str | None]:
    """録音の先行処理の分数。不正な直接編集では起動せず、値をログへ漏らさず理由を渡す。"""
    section = data.get("shepherd", {})
    if not isinstance(section, dict):
        return 0, "invalid_section"
    value = section.get("delayed_transcription_minutes", 0)
    if type(value) is not int or not 0 <= value <= DELAYED_TRANSCRIPTION_MAX_MINUTES:
        return 0, "invalid_minutes"
    return value, None


_OWNED_PATHS: tuple[tuple[str, ...], ...] = (
    ("sharepoint_base_url",),  # 撤去（消費者ゼロ。#1375 は対象ごと消えた・#2086）
    ("org_root",),  # 撤去（#1313 で祖先 walk-up 廃止後、消費者ゼロ・#2086）
    ("myself", "names"),
    ("myself", "slack_user_id"),
    ("myself", "email"),
    ("whisper", "model"),
    ("whisper", "system_audio"),
    ("shepherd", "delayed_transcription_minutes"),
    ("project", "type"),
    ("project", "skills"),
    ("spec", "mode"),
    ("spec", "services"),  # 撤去（service_disabled の呼び出しゼロ・#2086）
    ("llm", "backend"),
    ("llm", "stage_models"),
    ("llm", "claude_base_url"),
    ("llm", "claude_proxy"),
    ("schema_version",),
    # 撤去済みの自前キー（上記参照）。読み捨てるだけでなく、書き戻さないことまでが契約。
    ("models",),
    ("project", "repositories"),
    ("env", "SLACK_APP_TOKEN"),  # serve 廃止（ebc1c53b / 055ad744）
    ("env", "GEMINI_API_KEY"),  # #1557（Gemini 依存を機能ごと撤去）
    ("env", "MS_GRAPH_CLIENT_SECRET"),  # #1870
    ("env", "MS_GRAPH_TENANT_ID"),  # #1870
    ("env", "MS_GRAPH_CLIENT_ID"),  # #1870
    ("project", "cadence"),  # #643 の後に撤去
    # ``plugins.<name>.bind`` は ``<name>`` が可変でタプル列挙では表せないので、``plugins`` ごと
    # ``PluginSection`` が受け持つ（``bind`` 以外の子キーは ``PluginSection.extra`` が保全する。#2442）。
    ("plugins",),
    # 値が残っていたら名前を記録する撤去済みキー（:data:`_IGNORED_PATHS`。定義はそちらだけ）。
    *_IGNORED_PATHS,
)


def _strip_owned(data: dict) -> dict:
    """``data`` のディープコピーから :data:`_OWNED_PATHS` を除いたものを返す（#2062）。

    除去の結果として空になった中間 dict は落とす。残さないと ``{"env": {}}`` のような
    抜け殻を書き戻してしまい、「既知キーしか無いファイルを round-trip すると空 dict が増える」
    という別の差分を生む。
    """
    out = copy.deepcopy(data)
    for path in _OWNED_PATHS:
        _remove_path(out, path)
    return out


def _remove_path(node: dict, path: tuple[str, ...]) -> None:
    """``node`` から ``path`` を破壊的に消し、空になった中間 dict も畳む。"""
    head, rest = path[0], path[1:]
    if not rest:
        node.pop(head, None)
        return
    child = node.get(head)
    if isinstance(child, dict):
        _remove_path(child, rest)
        if not child:
            del node[head]


def _deep_merge(base: dict, overlay: dict) -> dict:
    """``base`` に ``overlay`` を再帰的に重ねた新しい dict を返す（衝突時は ``overlay`` が勝つ）。"""
    out = copy.deepcopy(base)
    for key, value in overlay.items():
        current = out.get(key)
        if isinstance(current, dict) and isinstance(value, dict):
            out[key] = _deep_merge(current, value)
        else:
            out[key] = copy.deepcopy(value)
    return out


#: ``settings.json`` の現行スキーマ版（#2097 / 設計は #2064）。
#:
#: **stamp が無いファイルは v1 とみなす。** doggies は長らく版を書いてこなかったので、
#: 既存のファイルはすべて v1 である。
#:
#: 版を上げるのは**構造を変えたとき**（key の改名・移動・畳み込み）だけで、値の意味を変えない
#: 追加（新しい key を足す）では上げない。追加は古い版がその key を知らないだけで済み、
#: ``_extra`` の passthrough（#2062）が消失を防ぐためである。
SCHEMA_VERSION: int = 2


def _migrate_1_to_2(data: dict) -> dict:
    """v1 → v2: 旧フラット形式の ``model`` / ``system_audio`` を ``whisper`` へ畳む。

    旧 ``WhisperSettings`` は top-level に両者を置いていた（``57e747f9`` で
    ``Settings.whisper`` へ移設）。以降 ``_parse_whisper`` が「nested が無ければ top-level を
    読む」フォールバックで吸収してきたが、それは**版が無いために parser に埋め込まれた
    migration** であり、本 Issue が最初に外す対象である（#2064 の現象 (1)）。

    nested ``whisper`` が既にあればそちらが正（旧 parser の優先順と同じ）。畳んだあと
    top-level の 2 key は**落とす** —— migration は「旧形式を捨ててよい唯一の場所」である。
    """
    out = copy.deepcopy(data)
    legacy_model = out.pop("model", None)
    legacy_system_audio = out.pop("system_audio", None)
    if isinstance(out.get("whisper"), dict):
        return out
    folded: dict = {}
    if legacy_model is not None:
        folded["model"] = legacy_model
    if legacy_system_audio is not None:
        folded["system_audio"] = legacy_system_audio
    if folded:
        out["whisper"] = folded
    return out


#: 前進 migration チェーン。``MIGRATIONS[v]`` が v → v+1 を担う。
#:
#: **parser を版ごとに持たない。** 版ごとに parser を置くとスキーマ全体のコピーが版の数だけ
#: でき、全部が保守対象になる。migration は 1 本ずつ小さく、一度書いたら二度と触らない。
MIGRATIONS: dict[int, Callable[[dict], dict]] = {1: _migrate_1_to_2}

#: 「その版で消えたはずのパス」の登録簿。key は**消した側の版**。
#:
#: stamp が N のファイルに、版 M ≤ N で消えたはずのパスが残っていたら、それは
#: **古い doggies が書き戻した痕跡**である（migration は stamp が既に N なので走らない）。
#: 検出して :attr:`Settings.schema_anomalies` に積み、``doggies doctor env`` が報告する。
#: 値は ``_extra`` が保全したまま**黙って消さない** —— 消すと「旧版が触った」証跡まで消え、
#: 「設定してあるのに効かない」の原因が誰にも辿れなくなる（#2064 の意思決定 3）。
_LEGACY_PATHS_BY_VERSION: dict[int, tuple[tuple[str, ...], ...]] = {
    2: (("model",), ("system_audio",)),
}


def _read_version(data: dict) -> int:
    """``schema_version`` を読む。stamp が無い・壊れていれば v1 とみなす。

    ``bool`` を除くのは Python では ``True`` が ``int`` の instance だからで、
    ``{"schema_version": true}`` を v1 として扱うための除外である。
    """
    raw = data.get("schema_version")
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        return 1
    return raw


def _migrate(data: dict, version: int) -> dict:
    """``version`` のデータを現行版まで前進させる。

    ``version > SCHEMA_VERSION``（この doggies より新しい設定）でも**例外を投げない**。
    読み取りは best-effort で続行し、未知キーは ``_extra`` が保つ。止めるのは書き込み側
    （``commands/project_settings.set_value``）の責務で、読めなくする理由は無い。
    """
    out = data
    current = version
    while current < SCHEMA_VERSION:
        step = MIGRATIONS.get(current)
        if step is None:  # チェーンに穴がある（想定外）。これ以上は進めないので現状で読む。
            break
        out = step(out)
        current += 1
    return out


def _has_path(node: object, path: tuple[str, ...]) -> bool:
    for key in path:
        if not isinstance(node, dict) or key not in node:
            return False
        node = node[key]
    return True


def _detect_anomalies(data: dict, version: int) -> list[str]:
    """stamp と中身の矛盾を列挙する（`path` の dotted 表記で返す）。

    対象は「``version`` 以下の版で消えたはずなのに残っているパス」だけ。migration を通った
    データ（stamp が古かったファイル）には出ない —— 通った時点で消えているからである。
    """
    found: list[str] = []
    for removed_at, paths in sorted(_LEGACY_PATHS_BY_VERSION.items()):
        if removed_at > version:
            continue
        found.extend(".".join(path) for path in paths if _has_path(data, path))
    return found


def _detect_ignored(data: dict) -> list[str]:
    """:data:`_IGNORED_PATHS` のうち ``data`` に残っているものの dotted 表記。"""
    return [".".join(path) for path in _IGNORED_PATHS if _has_path(data, path)]


@dataclass
class Settings:
    """Doggies configuration persisted to ``settings.json``.

    The same schema is shared across three layers, resolved via a
    project / org / user merge (closer wins。#1233 で org_root 前提の記述を是正):

    - project: ``<dir>/.doggies/settings.json``
    - org:     ``~/.doggies/config/orgs/<org_id>/settings.json``（レジストリの
      org_id 経由で解決。#1216）
    - user:    ``~/.doggies/config/settings.json``
    """

    myself_names: list[str] = field(default_factory=list)
    myself_slack_user_id: str = ""
    myself_email: str = ""
    whisper: WhisperConfig = field(default_factory=WhisperConfig)
    delayed_transcription_minutes: int = 0
    delayed_transcription_invalid: str | None = field(default=None, compare=False)
    project: ProjectScope = field(default_factory=ProjectScope)
    spec: SpecConfig = field(default_factory=SpecConfig)
    llm: LlmConfig = field(default_factory=LlmConfig)
    #: ``plugins.<name>``（#2442）。``bind`` だけを所有し、他の子キーは ``PluginSection.extra`` が保全する。
    #: **層をまたいで merge しない**（project 層の提案を org / user 層が足せてはいけない。読むのは
    #: ``bind_consent`` が project 層のファイルを直接）。
    plugins: dict[str, PluginSection] = field(default_factory=dict)
    #: doggies が所有しないキー（#2062）。``from_dict`` が生 dict から :data:`_OWNED_PATHS` を
    #: 除いた残りを持ち、``to_dict`` が書き戻す。
    #:
    #: ``compare=False`` が必須。``merge`` / ``to_dict`` は ``self.whisper != WhisperConfig()``
    #: のように**等価比較で「デフォルトか否か」を判定している**ため、これを比較対象に含めると
    #: 「未知キーを持つだけでデフォルト扱いされなくなる」形で判定が壊れる。
    #: ``repr=False`` は、未知キーに紛れうる secret を repr へ出さないため。
    _extra: dict = field(default_factory=dict, repr=False, compare=False)
    #: 読み込み元ファイルの ``schema_version``（#2097）。stamp の無いファイルは 1。
    #:
    #: **ディスク上の版であって、この Settings が書き出す版ではない**。``to_dict`` は常に
    #: :data:`SCHEMA_VERSION` を書く。ファイルを経由しない ``Settings()`` は現行版とみなす
    #: （まだ何も書かれていない = 旧形式ではない）。
    #:
    #: ``compare=False`` は ``_extra`` と同じ理由。``merge`` / ``to_dict`` は
    #: ``self.whisper != WhisperConfig()`` のように**等価比較で「デフォルトか否か」を判定
    #: している**ため、由来メタデータを比較に含めると「v1 のファイルから読んだだけで
    #: デフォルト扱いされなくなる」形で判定が壊れる。
    source_version: int = field(default=SCHEMA_VERSION, compare=False)
    #: stamp と中身の矛盾（:func:`_detect_anomalies`）。``doctor env`` が報告する。
    schema_anomalies: list[str] = field(default_factory=list, compare=False)
    #: 値が残っていた撤去済みの設定の名前（:func:`_detect_ignored`）。使う側が RunLog に残す（#3185）。
    ignored_settings: list[str] = field(default_factory=list, compare=False)

    def to_dict(self) -> dict:
        """Serialize to a plain dict.

        かつて ``exclude_secrets=True``（org/project 層への書き出し時に Slack token を
        落とすフラグ。#832）を持っていたが、**本番の呼び出し元が 1 つも無いまま残っていた**
        ので撤去した（#2086）。``_save_layer`` / ``save_user`` はどちらも素の ``to_json()``
        を呼ぶ。引数だけ残しておくと「org 層へ書くときは secret が落ちる」という**存在しない
        保証**を読み手に信じさせる。secret を同期層へ書かせない実際のガードは
        ``project_settings.set_value`` の ``--layer project --force`` 二重明示である（#1318）。
        """
        # 版の stamp は**常に現行版**。``source_version``（読み込み元の版）ではない ——
        # 書き出すのは今の doggies が知っている形なので、その形の版を名乗るのが正しい。
        d: dict = {"schema_version": SCHEMA_VERSION}
        # checkin の本人情報（#801）: names=照合用の呼称群（--name キャッシュ先）、
        # slack_user_id=--dm の自分宛 DM 宛先（Phase2-lite）。
        myself = _myself_to_dict(self.myself_names, self.myself_slack_user_id, self.myself_email)
        if myself:
            d["myself"] = myself
        if self.whisper != WhisperConfig():
            whisper: dict = {"system_audio": self.whisper.system_audio}
            if self.whisper.model:
                whisper["model"] = self.whisper.model
            d["whisper"] = whisper
        project_dict = _project_to_dict(self.project)
        if self.delayed_transcription_minutes:
            d["shepherd"] = {"delayed_transcription_minutes": self.delayed_transcription_minutes}
        if project_dict:
            d["project"] = project_dict
        spec_dict = _spec_to_dict(self.spec)
        if spec_dict:
            d["spec"] = spec_dict
        llm_dict = _llm_to_dict(self.llm)
        if llm_dict:
            d["llm"] = llm_dict
        plugins_dict = _plugins_to_dict(self.plugins)
        if plugins_dict:
            d["plugins"] = plugins_dict
        # 所有しないキーを書き戻す（#2062）。``_extra`` からは所有パスが除かれているので衝突は
        # 起きないが、手組みの ``Settings(_extra=...)`` に備えて生成側（``d``）を優先する。
        out = _deep_merge(self._extra, d)
        # ``schema_version`` を先頭に置く。人がファイルを開いて最初に見るのが版であってほしい
        # （``_deep_merge`` は base=``_extra`` のキーを先に並べるので、明示的に前へ出す）。
        return {"schema_version": out.pop("schema_version"), **out}

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False)

    def extra_value(self, path: tuple[str, ...], default: object = None) -> object | None:
        """所有しないキー（``_extra``）の ``path`` の値。無ければ ``default``（connector の設定。#2495）。"""
        node: object = self._extra
        for key in path:
            if not isinstance(node, dict) or key not in node:
                return default
            node = node[key]
        return copy.deepcopy(node)

    def set_extra_value(self, path: tuple[str, ...], value: object) -> None:
        """所有しないキーの ``path`` に ``value`` を置く（#2495）。途中が dict 以外なら ``ValueError``（消さない）。"""
        node = self._extra
        for key in path[:-1]:
            child = node.setdefault(key, {})
            if not isinstance(child, dict):
                raise ValueError(f"{'.'.join(path)} の途中の {key} が dict ではないので書けません")
            node = child
        node[path[-1]] = value

    def merge(self, farther: Settings) -> Settings:
        """Merge with a farther (more general) Settings. ``self`` wins on conflicts."""
        return Settings(
            myself_names=self.myself_names or farther.myself_names,
            myself_slack_user_id=self.myself_slack_user_id or farther.myself_slack_user_id,
            myself_email=self.myself_email or farther.myself_email,
            whisper=self.whisper if self.whisper != WhisperConfig() else farther.whisper,
            # 実行側は load_user のみ。層を混ぜた値を録音へ使わない。
            delayed_transcription_minutes=self.delayed_transcription_minutes,
            delayed_transcription_invalid=self.delayed_transcription_invalid,
            project=ProjectScope(
                type=self.project.type if self.project.type is not None else farther.project.type,
                skills=list(self.project.skills) if self.project.skills else list(farther.project.skills),
            ),
            spec=self.spec if self.spec != SpecConfig() else farther.spec,
            llm=LlmConfig(backend=self.llm.backend or farther.llm.backend),
            # ``plugins`` は層をまたいで混ぜない（#2442）。bind の提案は project 層だけのもの。
            plugins={
                name: PluginSection(bind=list(s.bind), extra=copy.deepcopy(s.extra)) for name, s in self.plugins.items()
            },
            # 層をまたいだ未知キーも残す（#2062）。同名キーは closer（``self``）が勝つ。
            _extra=_deep_merge(farther._extra, self._extra),
            # 由来メタデータは層ごとの事実なので、マージ後は**最も進んだ版**と
            # **全層の矛盾の和**を持つ（#2097）。層ごとの内訳が要る ``doctor env`` は
            # マージ前の ``collect_settings_layers`` を見るので、ここは要約でよい。
            source_version=max(self.source_version, farther.source_version),
            schema_anomalies=[*farther.schema_anomalies, *self.schema_anomalies],
            ignored_settings=[*farther.ignored_settings, *self.ignored_settings],
        )

    @classmethod
    def from_dict(cls, data: dict) -> Self:
        """生 dict を読む。**現行版まで migrate してから現行 parser に渡す**（#2097）。

        新しすぎる設定（``schema_version > SCHEMA_VERSION``）でも例外を投げない。読み取りは
        best-effort で続け、知らないキーは ``_extra`` が保つ。拒否するのは書き込み側だけである
        （``commands/project_settings.set_value``）—— 読めなくすると、版が混ざった端末で
        ``doctor`` すら動かなくなり、原因を突き止める手段ごと失う。
        """
        version = _read_version(data)
        migrated = _migrate(data, version)
        delayed_minutes, delayed_invalid = delayed_transcription_setting(migrated)
        return cls(
            myself_names=list((migrated.get("myself") or {}).get("names", []) or []),
            myself_slack_user_id=(migrated.get("myself") or {}).get("slack_user_id", ""),
            myself_email=(migrated.get("myself") or {}).get("email", ""),
            whisper=_parse_whisper(migrated),
            delayed_transcription_minutes=delayed_minutes,
            delayed_transcription_invalid=delayed_invalid,
            project=_parse_project(migrated),
            spec=_parse_spec(migrated),
            llm=_parse_llm(migrated),
            plugins=_parse_plugins(migrated),
            _extra=_strip_owned(migrated),
            source_version=version,
            schema_anomalies=_detect_anomalies(migrated, version),
            ignored_settings=_detect_ignored(migrated),
        )

    @classmethod
    def from_file(cls, path: Path) -> Self:
        """Load ``settings.json``, tolerating pre-#1935 cp932 files (ja-JP Windows).

        Writers (``save_user`` / ``project_settings._save_layer``) now always emit
        UTF-8, so this is strict UTF-8 first. Only on a decode failure do we retry
        with ``cp932`` to read files written before this fix without breaking them
        (#1935). We deliberately don't rewrite the file as UTF-8 here — silently
        migrating on read is out of scope; the file becomes UTF-8 the next time it
        is saved.
        """
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            text = path.read_text(encoding="cp932")
        return cls.from_dict(json.loads(text))

    @staticmethod
    def user_path() -> Path:
        """Return ``~/.doggies/config/settings.json`` (user layer)."""
        return user_config_dir() / "settings.json"

    @classmethod
    def load_user(cls, path: Path | None = None) -> Self:
        """Load the user-layer settings file, returning defaults if absent."""
        p = path or cls.user_path()
        if not p.exists():
            return cls()
        try:
            return cls.from_file(p)
        except (json.JSONDecodeError, KeyError) as e:
            print(f"[!] 設定ファイルのパースに失敗しました ({p}): {e}", file=sys.stderr)
            return cls()

    def save_user(self, path: Path | None = None) -> None:
        """Persist this Settings instance to the user-layer file."""
        p = path or self.user_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        # encoding は locale 依存にしない（#1935）。未指定だと ja-JP Windows（cp932）で
        # 日本語値は cp932 バイトになり UTF-8 前提の読み手が壊れ、CP932 外の文字（絵文字等）は
        # UnicodeEncodeError で保存自体が失敗する。
        p.write_text(self.to_json(), encoding="utf-8")
