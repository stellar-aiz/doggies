"""Asset path resolution, plus user-scope install / project-scope sweep of skills.

skills は **user scope**（`~/.claude/skills/` 等）へ常駐 install する（#757）。
project scope（`{project}/.claude/skills/`）への inject は廃止した: project が OneDrive
上の組織フォルダに置かれると skill が同期で組織に漏れ、毎 run の inject/cleanup が
git working tree を汚し、per-process cleanup が並走で相互削除（race）を起こすため。

`install_user_skills` は content-hash manifest（`~/.claude/skills/.doggies/manifest.json`）
で冪等に振る舞う: leaf の hash が manifest と一致すれば no-op（churn ゼロ）、doggies が
update され中身が変われば hash 差で自動 refresh される（= update 経路）。バージョン番号は
持たず、hash が実質バージョン。各 agent 起動時に毎回呼んでよい。

install は追加・更新だけでなく **prune** も行う（#1479）。`core/skills/` から消えた leaf を
user scope に残すと、犬は skill discovery でそれを掴み続ける（廃止した `*-pptx` の旧
フォーマットが成果物に出た）。manifest を所有権の記録として、手つかず（hash 一致）の孤児は
削除し、ユーザーが書き換えた孤児は実体を残して manifest から外す（disown）。分母は起動中の
犬ではなく `core/skills/` 全体から導出する（manifest は犬をまたいで共有されるため）。

flatten / leaf 単位 / cross-subdir 衝突検出の規則は project scope 時代から不変。同名 leaf の
basic ↔ project_type 衝突は project_type 後勝ちで解決し、cross-subdir 衝突は RuntimeError。

`sweep_project_skills` は project scope に残った旧 doggies 注入物だけを leaf 精度で掃除する
常駐 janitor。移行前に inject された leaf や OneDrive 同期由来の `skills 2/`（半角空白 + 数字
サフィックス）兄弟、過去の `schema` 残骸（#327, #370）を対象とし、ユーザー所有 sibling は
保全する。何度実行しても無害なので起動時に毎回呼ぶ。

犬の stage .md (`core/dogs/{dog}/{stage}.md`) は **注入しない**。本プロセス内で
`load_stage_manifest` が 1 回だけ read し、frontmatter は Stage 設定に、body は
`StageSpec.system_prompt` 文字列として運ばれる（#467）。

schema も注入しない（#751）。`core/schema/` は validation の単一正典として維持し、
stage .md body にも埋め込まない。structured output を使う stage だけ、backend が
`StageContext.output_schema()` の schema を provider の structured output に渡す。

project 紐付け config（project_type / slack channel）は引き続き `.doggies/settings.json`
に置き、`find_org_settings` が純粋 3 層（project / org / user）で解決する（祖先 walk-up は
#1313 で廃止）。漏れるのは skill の中身であって、この小さな binding config ではないため、
project scope のままでよい。
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import uuid
from collections.abc import Collection, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import yaml

from doggies import paths
from doggies.models.settings import ProjectScope
from doggies.services.config import find_org_settings
from doggies.services.json_store import read_json_dict, write_json_atomic

log = logging.getLogger(__name__)

# 犬の stage .md (``core/dogs/{dog}/{stage}.md``) は ``--- ... ---`` YAML
# frontmatter + body 構造で書かれる。Stage 設定 (models / tools /
# permission_policy / requires) は frontmatter に宣言され、body は LLM の
# system_prompt として渡される。詳細は decision doc
# ``docs/history/20260518_stage-recipe-and-agent-md.md`` を参照。
_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n(.*)$", re.DOTALL)


def parse_agent_frontmatter(path: Path) -> tuple[dict, str]:
    """``path`` の stage .md を読み、(frontmatter dict, body str) を返す。

    frontmatter が無い (旧形式) ファイルは ``({}, 全文)`` を返す。``path``
    が存在しなければ ``({}, "")``。
    """
    try:
        text = path.read_text(encoding="utf-8")
    except (FileNotFoundError, OSError):
        return {}, ""
    return _split_frontmatter(text)


def _split_frontmatter(text: str) -> tuple[dict, str]:
    """共通 helper: ``text`` から frontmatter dict と body を切り出す。

    frontmatter が無い場合は ``({}, text)``。YAML として parse できない
    frontmatter は ``({}, text)`` (body は frontmatter 部含めて元のまま) と
    フェールセーフに倒す — invalid frontmatter で stage ファイル全体を
    壊さないため。
    """
    match = _FRONTMATTER_RE.match(text)
    if match is None:
        return {}, text
    raw_meta, body = match.group(1), match.group(2)
    try:
        meta = yaml.safe_load(raw_meta) or {}
    except yaml.YAMLError:
        return {}, text
    if not isinstance(meta, dict):
        return {}, text
    return meta, body


# repo root（frozen 時は ``sys._MEIPASS``）の解決は ``paths`` が単一の正本として持つ。
# 同梱資産を参照するのは ``core/`` を読む本モジュールだけではない（``vendor/`` を見る
# backend / systap もいる）ので、レイヤに依存しない leaf に置いてある。
REPO_ROOT = paths.resolve_repo_root()

# doggies の資産は ``core/`` 配下に集約されている。いずれもプロジェクトには
# 注入しない。``skills`` は user scope へ install し、``dogs`` (各犬の stage .md) は
# 本プロセス内で read され system_prompt 文字列として運ばれ、``schema`` は
# validation と structured output のために本プロセス内で読む。詳細は ``core/README.md`` を参照。
CORE_DIR = REPO_ROOT / "core"

DOGS_DIR = CORE_DIR / "dogs"
SKILLS_DIR = CORE_DIR / "skills"
SCHEMA_DIR = CORE_DIR / "schema"
# 診断の手引き（持ち主別の節と共有の索引、#3725）。stage ではないので ``dogs/`` の外に置く。
DOCTOR_DIR = CORE_DIR / "doctor"


def husky_pdf_fonts_dir() -> Path:
    """Packaged static Noto Sans JP fonts; frozen/wheel/editable share the package-relative layout."""
    return Path(__file__).resolve().parent / "fonts" / "husky"


def own_asset_roots(*, runtime_root: Path) -> list[Path]:
    """**confined 子が読む必要のある doggies 自身の資産 root**（``runtime_root`` の外にある分だけ）。#1621。

    confinement の enforcement が共有する唯一の宣言であり、**2026-08-04 の本番障害の経緯を
    記録する正本**でもある。ここに 1 行足せば seatbelt（SBPL の allow）・bwrap（``--ro-bind``）の
    両方へ同時に効く。

    返すのは editable install（``make install`` の ``uv tool install . -e`` / CI の
    ``uv pip install -e ".[dev]"``。doggies の実配布方式はこちら）でのみ ``runtime_root`` の
    外に residing するもの:

    - ``src/``: ``import doggies`` の解決 root。**grant しないと confined 子が
      ``ModuleNotFoundError: No module named 'doggies'`` で即死する**（#970 / 2026-08-04 実測）
      共有メモリの保存service・Claude tool adapter（#2527）もこの既存root配下。
      Husky PDF の ``husky_pdf_fonts_dir()``（``src/doggies/fonts/husky``）もこの既存
      read-only root 配下で宣言する（#2413）。font のために OS や user data の read を増やさない。
    - ``core/``: persona（``core/dogs/{dog}/{stage}.md``）・schema・診断が読む手引き（``core/doctor/``）。
      ``src/`` の**兄弟**なので上の 1 つでは届かない。``commands/{dog}/stages.py`` の module import 時に
      ``load_stage_manifest`` が読むため、**grant しないと confined 子が起動時に必ず落ちる**。
      しかも症状が原因を指さない: ``agent_file_source_path`` は ``core/dogs/`` を rglob するので、
      読めないと rglob が**空**を返し、存在しない平坦パスへフォールバックして
      ``ManifestError: frontmatter not found or invalid`` になる（EPERM とは書かれない）
    - ``vendor/rhodopsin/``: 同梱 ``rhodopsin``（``paths.rhodopsin_vendor_dir()``。#2900）。檻の中の
      ``rhodopsin`` shim（``~/.doggies/office/shims/``）が exec する実体。frozen では runtime root の
      中なので、ここが効くのは editable install だけ。**exec 可能なものを増やす唯一の root**で、
      理由は「実体はランタイム、名前は office の注入」の形を保つため
      （``docs/history/20261101_rhodopsin-office-injection.md``）

    **1 箇所に集約してあるのが本質である。** 2026-08-04、``core/`` の grant 漏れで confined な
    犬が 3 経路（``listen-worker`` / ``post-meeting-minutes`` / ``lead``）とも全滅した。構造的な
    原因は、この導出が enforcement ごとに 4 つへ複製されていたうえ、どれも epic #935 の不変則
    （``project / skills / runtime / session tmp``）を数えて書かれていたことにある
    （``core/`` はそのどれでもない。不変則の ``skills`` は user scope へ install 済みのものを
    指し、その原本である ``core/skills/`` とは別物）。
    **不変則は「何を守るか」の宣言であって「何を grant するか」の一覧ではない。**
    新しい資産（``vendor/`` 等）が要るようになったら、不変則の側ではなく
    「confined 子が実際に読むもの」から出発してここへ足すこと。列挙漏れは canary の検証項目
    #18 が enforcement 横断で検知する。

    ``runtime_root`` は呼び出し側の ``_runtime_root()`` をそのまま渡す（seatbelt は
    ``Path(sys.prefix).resolve()``、bwrap は ``Path(sys.prefix)``。この解決の有無は 2 モジュールが
    別々に育った既存の差であって、設計上の軸ではない）。**「実在するものだけ」の絞り込みは
    ここではしない** — 実在しない bind source で起動ごと失敗するのは bwrap 固有の性質なので、
    ``bwrap._skills_root`` と同じくその enforcement 側で落とす。

    通常インストール（非 editable）では package も ``core/`` も ``runtime_root`` 配下
    （site-packages / package data）へ入るので、空リストを返す。

    """
    # ``src/doggies/assets.py`` → ``src/doggies`` → ``src``（= ``import doggies`` の解決 root）。
    # ``paths.resolve_repo_root()`` が同じ walk の 1 つ上（repo root）を取っている。
    source_root = Path(__file__).resolve().parent.parent
    if source_root.is_relative_to(runtime_root):
        return []
    # ``src/`` の兄弟は 1 つずつ判定する。``core/`` だけが ``runtime_root`` 配下に入る構成
    # （package data として同梱）が実在し、既に覆われている root を重ねて grant しないため。
    # ``vendor/rhodopsin`` は #2900 で足した。``make rhodopsin`` 前は実在しない（bwrap / Windows は
    # 実在するものだけ bind / grant し、seatbelt は宣言のまま allow する。実在検査はここではしない）。
    siblings = (CORE_DIR.resolve(), paths.rhodopsin_vendor_dir().resolve())
    return [source_root, *(root for root in siblings if not root.is_relative_to(runtime_root))]


# project_type が未設定の既存プロジェクトに対する fallback。
# 注入時は basic 層が常に投入されるため、fallback="strategy" は「basic に加えて
# strategy 特化 SKILL を追加 merge する」という意味になる (現状 strategy 特化 SKILL
# は 0 件のため挙動は basic-only と一致する)。既存 prod_doggies の挙動保全のための値。
DEFAULT_PROJECT_TYPE = "strategy"


def effective_project_type(project: ProjectScope | None) -> str:
    """Resolve the effective ``project_type`` for skill injection.

    Priority: ``project.type.value`` > ``DEFAULT_PROJECT_TYPE`` (``"strategy"``).
    ``project.skills`` は data model 上は存在するが、設定経路 (``doggies init``)
    が未整備で常に空のため、この解決ロジックでは参照しない (YAGNI)。必要に
    なった時点でここに追加する。
    """
    if project is not None and project.type is not None:
        return project.type.value
    return DEFAULT_PROJECT_TYPE


def resolve_project_type(start_dir: Path) -> str:
    """``find_org_settings`` + ``effective_project_type`` をまとめた caller-facing helper.

    各コマンドの入り口で ``project_type`` を 1 行で解決し、内部関数には
    パラメーターとして渡すための short-cut。``install_user_skills`` 直前の
    プラミングを各 caller に分散させないためのもの。
    """
    settings = find_org_settings(start_dir)
    return effective_project_type(settings.project if settings else None)


# 案 Y: 1 file = 1 stage 規則のもと、agent_id (= core/dogs/{dog}/{stage}.md に
# 対応する識別子) ごとに、注入する skill 親 dir (core/skills/{subdir}/) を宣言する。
# 詳細は docs/history/20260518_stage-recipe-and-agent-md.md を参照。
AGENT_SKILL_DIRS: dict[str, list[str]] = {
    # 1:N agents (案 Y で物理分割済み)
    "shepherd-pre-meeting": ["shepherd"],
    "shepherd-post-meeting": ["shepherd"],
    "shepherd-lead": ["shepherd"],  # 会議事前準備の one-shot stage（#764）
    "shepherd-meeting-diagram": ["shepherd"],  # 議事録から会議の図解を作る one-shot stage（#2540）
    # husky は継続対話の 1 stage（#1003 で 7 phase pipeline を廃止）。
    # basic 層 + project_type 層が両方 merge される (effective_project_type 経由)。
    "husky-chat": ["husky"],
}


def dog_md_paths() -> dict[str, Path]:
    """各 agent_id (``"husky-issue"``) を ``core/dogs/`` のソース ``.md`` に写す。

    識別子は ``DOGS_DIR`` 相対パスから ``.md`` 拡張子を落とし各成分を ``-`` で
    連結したもの (``husky/issue.md`` → ``"husky-issue"``)。``core/dogs/`` への
    rglob を唯一の正典とすることで、「犬名にハイフンを含めない」という暗黙契約を
    生む ``split("-")`` ヒューリスティックを避ける。
    """
    paths: dict[str, Path] = {}
    for md in DOGS_DIR.rglob("*.md"):
        rel = md.relative_to(DOGS_DIR).with_suffix("")
        paths["-".join(rel.parts)] = md
    return paths


# 各 backend の agent runtime が ``skills/`` を auto-discover するプロジェクト
# 直下の dotfile dir。Claude Code は ``.claude/skills/`` を、Codex は
# ``.agents/skills/`` を読む（SKILL.md フォーマットは両者で同一）。
_SKILLS_SUBDIR_BY_BACKEND = {"claude": ".claude", "codex": ".agents"}


def skills_root_subdir(backend_name: str) -> str:
    """``backend`` が ``skills/`` を auto-discover する dir 名 (``.claude`` / ``.agents``)。

    ``user_skills_root`` (user scope の install 先) と ``sweep_project_skills``
    (project scope の掃除先) の双方が ``$HOME`` / ``project_dir`` 起点でこの subdir を
    解決する。未知の backend は安全側に倒して ``.claude`` を返す（CLI の
    ``click.Choice`` が事前に弾く前提）。
    """
    return _SKILLS_SUBDIR_BY_BACKEND.get(backend_name, ".claude")


# OneDrive / iCloud / macOS Finder が同期競合時に作る兄弟リネーム規則:
# ``{name} 2`` ``{name} 12`` のように **半角空白 + 数字** が末尾に付く。
# `skills_legacy` `skills.bak` のようなユーザー意図の命名と区別するため、
# 末尾アンカー付きの厳密な正規表現で絞る。
_CLOUD_SYNC_DUPLICATE_RE = re.compile(r" \d+$")


def layered_skill_leaves(root: Path, project_type: str) -> dict[str, Path]:
    """``root/{basic,project_type}/`` の SKILL.md を持つ leaf（leaf 名 → dir）。同名は ``project_type`` が勝つ。

    ``{layer}/`` が存在しなければその層は skip される (= 例えば ``software_dev`` 層が無ければ basic だけ)。
    内蔵の犬の ``_iter_skill_leaves`` が basic と project_type の層を解決するために使う。
    """
    leaves: dict[str, Path] = {}
    for layer in ("basic", project_type):
        base = root / layer
        if not base.is_dir():
            continue
        for skill_md in sorted(base.rglob("SKILL.md")):
            leaves[skill_md.parent.name] = skill_md.parent  # later layer wins
    return leaves


def _iter_skill_leaves(agent_name: str, project_type: str):
    """Yield (leaf_name, leaf_path) for every folder containing SKILL.md under the agent's subdirs.

    skills は ``skills/{agent_subdir}/{layer}/`` の dog-first 二層構造で配置される。
    ``layer`` は ``basic`` (常時注入) と ``project_type`` (specialization) の 2 系統。
    同名 SKILL が両層に存在する場合は **project_type が basic を override** する
    (``layered_skill_leaves``)。
    """
    for subdir_name in AGENT_SKILL_DIRS.get(agent_name, []):
        yield from layered_skill_leaves(SKILLS_DIR / subdir_name, project_type).items()


def declared_skill_names(agent_name: str) -> tuple[str, ...]:
    """``agent_name`` の犬が候補として見てよい skill 名（leaf 名）を ``core/`` から導出する。

    user scope（``~/.claude/skills/``）は全犬 + ユーザー手置きが flat に co-locate する
    共有空間なので、``Skill`` を許可した犬には既定で全 skill が見える。その可視範囲を
    「``core/skills/{dog}/`` に置いた物だけ」へ絞るための allow-list がこれ（#1483）。
    Claude backend が ``ClaudeAgentOptions.skills`` へ渡す。

    ``_iter_skill_leaves`` と違い **layer（basic / project_type）を区別せず union** で
    返す。可視範囲の allow-list は superset で安全（install されていない名前はどの
    skill にもマッチしない）であり、``project_type`` を ``StageSpec`` まで引き回さずに
    manifest ロード時点で確定できる利点が勝る。

    manifest 外（ユーザーが ``~/.claude/skills/`` へ手で置いた物）は**含めない**。手置きを暗黙に拾う経路は
    無いままにする（外部 skill を足す口 ``AGENT_EXTERNAL_SKILLS`` は #2946 で公式 PPTX スキルと一緒に消えた）。
    """
    names: set[str] = set()
    for subdir_name in AGENT_SKILL_DIRS.get(agent_name, []):
        root = SKILLS_DIR / subdir_name
        if not root.is_dir():
            continue
        for skill_md in root.rglob("SKILL.md"):
            names.add(skill_md.parent.name)
    return tuple(sorted(names))


def _owned_skill_leaf_names(agent_name: str, project_type: str) -> set[str]:
    """cleanup が削除対象とすべき leaf 名集合を ``core/`` から再導出する。

    inject / cleanup 双方で同じソース (``_iter_skill_leaves``) を参照することで、
    manifest ファイルを介さずに「doggies 所有物」を一意に特定する。
    """
    return {leaf_name for leaf_name, _ in _iter_skill_leaves(agent_name, project_type)}


def _owned_schema_relpaths() -> set[Path]:
    """schema/ に inject される ``.json`` の SCHEMA_DIR 相対パス集合を再導出する。

    flat な JSON だけでなく、サブディレクトリ配下の schema も
    も含めて再帰的に列挙する。cleanup 時はこの相対パスをそのまま
    ``{claude_dir}/schema/`` 配下から削除する。

    Subdir 配下を含めるのは ``_copy_schema`` の暫定対応 (Issue #488) と対称。
    SDK 側で structured-output enforcement が subscription tier でも効くように
    なり次第、本関数も flat-only (``SCHEMA_DIR.iterdir()`` で file のみ) に戻す。
    """
    return {p.relative_to(SCHEMA_DIR) for p in SCHEMA_DIR.rglob("*.json")}


def _candidate_dirs(claude_dir: Path, basename: str) -> Iterator[Path]:
    """`{basename}/` 本体と OneDrive 同期由来の `{basename} <数字>/` 兄弟を yield する。

    cleanup 時に primary と sync 残骸の双方へ leaf 単位削除を適用するための iterator。
    primary が存在しなくても (例: 既に rmdir 済み) 兄弟だけは掃除する。
    """
    primary = claude_dir / basename
    if primary.is_dir():
        yield primary
    if not claude_dir.is_dir():
        return
    for sibling in claude_dir.glob(f"{basename} *"):
        if sibling.is_dir() and _CLOUD_SYNC_DUPLICATE_RE.search(sibling.name):
            yield sibling


def _rmdir_if_empty(dir_path: Path) -> None:
    """ディレクトリが空なら rmdir する。中身があれば触らない。"""
    if dir_path.is_dir() and not any(dir_path.iterdir()):
        dir_path.rmdir()


# user scope の skills 注入先。Claude Code は ``~/.claude/skills/{name}/SKILL.md`` を、
# Codex は ``~/.agents/skills/{name}/SKILL.md`` を personal skill として auto-discover する。
# content-hash manifest はこの ``skills/`` 直下の ``.doggies/manifest.json`` に置く
# （SKILL.md を持たない dotdir は skill discovery に無視されるため安全）。
_MANIFEST_REL = Path(".doggies") / "manifest.json"


def user_skills_root(backend_name: str) -> Path:
    """``backend`` が user scope で skills を discover する ``$HOME`` 直下の dir。

    ``skills_root_subdir`` を ``Path.home()`` 起点に付け替えるだけ
    (claude→``~/.claude``, codex→``~/.agents``)。``Path.home()`` 起点は
    ``config.py`` の user 設定解決（``$HOME/.doggies/config``）と同流儀。
    """
    return Path.home() / skills_root_subdir(backend_name)


def rewrite_skill_name(raw: bytes, name: str) -> bytes:
    """``SKILL.md`` の frontmatter の ``name:`` を ``name`` にする（無ければ足す。frontmatter が無ければ作る）。

    plugin の skill の写し（``sync_skill_leaves(qualify=...)``）が使う。Codex は ``name:`` をそのまま skill 名にし、
    Claude は ``name:`` を見ず ``<plugin>:<dir 名>`` を作る（2026-10-26 実測）ので、写しの ``name:`` を
    ``<plugin>:<leaf>`` にすれば 1 つの写しが両 backend で同じ名前になる（#2768）。
    """
    lines = raw.splitlines(keepends=True)
    eol = b"\r\n" if lines and lines[0].endswith(b"\r\n") else b"\n"
    entry = b"name: " + name.encode("utf-8") + eol
    if not lines or lines[0].rstrip(b"\r\n") != b"---":
        return b"---" + eol + entry + b"---" + eol + raw
    for i in range(1, len(lines)):
        stripped = lines[i].rstrip(b"\r\n")
        if stripped == b"---":
            return b"".join([*lines[:i], entry, *lines[i:]])
        if stripped.startswith(b"name:"):
            return b"".join([*lines[:i], entry, *lines[i + 1 :]])
    return b"---" + eol + entry + b"---" + eol + raw  # 閉じていない frontmatter は本文として扱う


def _hash_leaf(leaf: Path, *, skill_name: str | None = None) -> str:
    """leaf ディレクトリ配下の全ファイルを deterministic に sha256 する。

    相対パスと中身を sorted 順で流し込むため、同一内容なら必ず同一 digest になる。
    manifest と突き合わせて refresh 要否を判定する版管理キー（hash が実質バージョン）。
    ``skill_name`` があれば ``SKILL.md`` の ``name:`` をその値にした中身で数える（``rewrite_skill_name`` で
    書き換えた写しと同じ digest になる）。
    """
    digest = hashlib.sha256()
    for path in sorted(p for p in leaf.rglob("*") if p.is_file()):
        rel = str(path.relative_to(leaf))
        content = path.read_bytes()
        if skill_name is not None and rel == "SKILL.md":
            content = rewrite_skill_name(content, skill_name)
        digest.update(rel.encode("utf-8"))
        digest.update(b"\0")
        digest.update(content)
        digest.update(b"\0")
    return digest.hexdigest()


def _atomic_replace_tree(dst: Path, src: Path, *, skill_name: str | None = None) -> None:
    """``src`` ツリーを ``dst`` へ原子的に差し替える (tmp 構築 → rmtree → ``os.replace``)。

    並走する別 agent が ``dst`` を read 中でも、tmp に完成させてから rename することで
    破断した中間状態を晒さない。tmp の名前は起動ごとに違う（並走する 2 つの install が互いの tmp を
    消さない。#2315）。途中で失敗したら自分の tmp は片付ける。前の版の固定名の tmp の残骸も消す。
    """
    legacy = dst.with_name(f".{dst.name}.doggies-tmp")
    if legacy.exists():
        shutil.rmtree(legacy, ignore_errors=True)
    tmp = dst.with_name(f".{dst.name}.doggies-tmp-{os.getpid()}-{uuid.uuid4().hex[:8]}")
    try:
        shutil.copytree(src, tmp)
        if skill_name is not None:
            skill_md = tmp / "SKILL.md"
            skill_md.write_bytes(rewrite_skill_name(skill_md.read_bytes(), skill_name))
        if dst.exists():
            shutil.rmtree(dst)
        os.replace(tmp, dst)
    finally:
        if tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)


def _read_manifest(path: Path) -> dict[str, str]:
    """``leaf_name -> content hash`` の manifest を読む。無い / 壊れていれば空 dict。"""
    return read_json_dict(path)


def _write_manifest(path: Path, manifest: dict[str, str]) -> None:
    """manifest を原子的に書き出す（``json_store.write_json_atomic``。test が差し替える口なので名前は残す）。"""
    write_json_atomic(path, manifest, sort_keys=True)


def _distributable_leaf_names() -> set[str]:
    """``core/skills/`` が配布しうる全 leaf 名 (犬・layer を問わない和集合)。

    prune の分母。manifest は犬をまたいで 1 ファイルを共有するため、分母を起動中の犬
    (``_iter_skill_leaves(agent_name, ...)``) に依存させると他の犬の leaf が孤児に見えて
    消える。layer も問わないので project_type variant を跨いだ churn も起きない。
    """
    if not SKILLS_DIR.is_dir():
        return set()
    names: set[str] = set()
    for skill_md in SKILLS_DIR.rglob("SKILL.md"):
        names.add(skill_md.parent.name)
    return names


def _prune_owned_leaves(skills_dir: Path, manifest: dict[str, str], names: Iterable[str], *, reason: str) -> list[str]:
    """manifest に載る（doggies が置いた）leaf のうち ``names`` を取り下げる。取り下げた名前を返す。

    手つかず (hash 一致) なら削除し、ユーザーが書き換えていれば実体を残して manifest からだけ外す
    (= 以後ユーザー所有物として扱う)。``manifest`` は in-place に更新する。削除・disown はいずれも
    log に記録する (#1519)。
    """
    removed: list[str] = []
    for leaf_name in sorted(set(names) & set(manifest)):
        leaf = skills_dir / leaf_name
        if leaf.is_dir() and _hash_leaf(leaf) == manifest[leaf_name]:
            shutil.rmtree(leaf, ignore_errors=True)
            log.info("skill を prune しました（%s）: %s", reason, leaf_name)
        else:
            log.info("skill を doggies 管理下から外しました（ユーザー変更あり・実体は保持）: %s", leaf_name)
        del manifest[leaf_name]
        removed.append(leaf_name)
    return removed


def _prune_orphan_skills(skills_dir: Path, manifest: dict[str, str]) -> bool:
    """core から消えた doggies 所有 leaf を user scope から取り下げる (#1479)。

    manifest が所有権の記録なので、載っていない leaf (ユーザーが自分で置いたもの) は
    走査対象外。変更があったかを返す。

    分母が空 = ``core/skills/`` を解決できていない異常時 (frozen ビルドの ``--add-data``
    欠落等) は prune 自体を skip する。ここで全削除に走らせない安全ヒューズ。

    削除・disown・skip はいずれも log に記録する (#1519)。事後に「なぜこの skill が
    消えたのか」を辿れるようにするための観測性で、prune 自体の判定ロジックは変えない。
    """
    distributable = _distributable_leaf_names()
    if not distributable:
        log.warning("core/skills/ を解決できないため prune を skip しました")
        return False
    return bool(_prune_owned_leaves(skills_dir, manifest, set(manifest) - distributable, reason="core から削除済み"))


def _install_leaves(
    skills_dir: Path,
    manifest: dict[str, str],
    leaves: Iterable[tuple[str, Path]],
    *,
    qualify: str | None = None,
) -> list[str]:
    """leaf を ``skills_dir`` 直下へ content-hash guard 付きで写す。写した（新規・更新）名前を返す。

    一致かつ実体ありなら no-op (churn ゼロ)、不一致なら ``_atomic_replace_tree`` で差し替えて
    ``manifest`` を in-place に更新する。同じ leaf 名が 2 度来たら RuntimeError。
    """
    seen: dict[str, Path] = {}
    written: list[str] = []
    for leaf_name, leaf in leaves:
        if leaf_name in seen:
            raise RuntimeError(f"Skill name collision: '{leaf_name}' found at {seen[leaf_name]} and {leaf}")
        seen[leaf_name] = leaf
        skill_name = f"{qualify}:{leaf_name}" if qualify else None
        digest = _hash_leaf(leaf, skill_name=skill_name)
        dst_leaf = skills_dir / leaf_name
        if manifest.get(leaf_name) == digest and dst_leaf.is_dir():
            continue
        _atomic_replace_tree(dst_leaf, leaf, skill_name=skill_name)
        manifest[leaf_name] = digest
        written.append(leaf_name)
    return written


def _install_skills(skills_dir: Path, agent_name: str, project_type: str) -> None:
    """agent-scoped skills を ``skills_dir`` 直下へ content-hash guard 付きで install する。

    Claude Code / Codex は ``skills/{name}/SKILL.md`` の 1 段フラット構造のみを検出する
    ため、ソース側 ``skills/{agent}/{layer}/.../SKILL.md`` (basic + project_type の 2 層)
    のネストは潰し、SKILL.md を含む leaf フォルダを ``skills_dir`` 直下へ配置する。

    各 leaf の hash を manifest と突き合わせ、一致かつ実体ありなら no-op (churn ゼロ)、
    不一致なら ``_atomic_replace_tree`` で差し替えて manifest を更新する。doggies が
    update され source の中身が変われば hash が変わり自動 refresh される (= update 経路)。
    install 後に ``_prune_orphan_skills`` が core から消えた leaf を取り下げる (#1479)。

    leaf 単位の上書きなのでユーザーが ``skills/`` 直下に置いた sibling は保全される。
    layer 内の同名衝突は ``_iter_skill_leaves`` で project_type 後勝ちに解決され、
    AGENT_SKILL_DIRS が複数 subdir を持つケース (cross-subdir 衝突) は RuntimeError。
    """
    skills_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = skills_dir / _MANIFEST_REL
    manifest = _read_manifest(manifest_path)
    changed = bool(_install_leaves(skills_dir, manifest, _iter_skill_leaves(agent_name, project_type)))
    if _prune_orphan_skills(skills_dir, manifest):
        changed = True
    if changed:
        _write_manifest(manifest_path, manifest)


@dataclass(frozen=True)
class SkillSync:
    """``sync_skill_leaves`` の結果（RunLog に残すため）。"""

    #: 新しく写した・中身が変わって写し直した leaf
    written: tuple[str, ...]
    #: 写すものが無かった（同じ中身が既にある）leaf
    unchanged: tuple[str, ...]
    #: 取り下げた leaf（手つかずなら削除、書き換えられていれば管理から外すだけ）
    pruned: tuple[str, ...]
    #: 写さなかった leaf と理由（``invalid_leaf_name`` / ``symlink:<leaf からの相対パス>`` /
    #: ``unmanaged_leaf_exists``）。置き場には今の写しも残さない
    refused: tuple[tuple[str, str], ...] = ()

    @property
    def delivered(self) -> tuple[str, ...]:
        """置き場に今回の中身で並んでいる leaf（LLM の候補に渡してよい集合）。"""
        return tuple(sorted({*self.written, *self.unchanged}))


#: plugin の skill の leaf 名。``.`` で始まる名前（manifest の ``.doggies/`` や tmp と衝突する）・区切り文字・
#: 空白は使えない（SDK は ``Skill(<name>)`` の規則に乗らない名前を拒否する）。
SKILL_LEAF_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")


def leaf_refusal(leaf_name: str, leaf: Path, root: Path) -> str | None:
    """plugin の leaf を写してはいけない理由。写してよければ ``None``。

    symlink は 1 つでもあれば拒否する（ファイルもディレクトリも。``root`` から leaf までの途中の
    ディレクトリも）。写しは参照先の中身を複製するので、plugin の checkout の中の symlink から
    置き場（LLM に grant される）へ外の file を持ち込めてしまう（confinement の迂回。憲章 1）。Windows の
    ジャンクションも同じ理由で拒否する（理由の語は ``symlink:`` のまま。#2999）。
    """
    if not SKILL_LEAF_RE.fullmatch(leaf_name):
        return "invalid_leaf_name"
    try:
        rel = leaf.relative_to(root)
        current = root
        for part in rel.parts:
            current = current / part
            if paths.is_link(current):
                return f"symlink:{current.relative_to(root).as_posix()}"
        for dirpath, dirnames, filenames in os.walk(leaf, followlinks=False):
            for name in (*dirnames, *filenames):
                path = Path(dirpath) / name
                if paths.is_link(path):
                    return f"symlink:{path.relative_to(leaf).as_posix()}"
    except (OSError, ValueError) as exc:
        return f"unreadable:{type(exc).__name__}"
    return None


@contextmanager
def _exclusive(lock_file: Path) -> Iterator[None]:
    """``lock_file`` の排他ロックを取るまで待つ（同じ置き場への同時の sync を 1 本ずつにする。#2315）。

    project の外の置き場を「待って順番に書く」用途なので、OS のファイルロックを直接使う。
    """
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_file, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if os.name == "nt":  # pragma: no cover - Windows だけ
            import msvcrt

            while True:
                try:
                    msvcrt.locking(fd, msvcrt.LK_LOCK, 1)  # type: ignore[attr-defined]
                    break
                except OSError:  # LK_LOCK は 10 秒で諦めるので取れるまで繰り返す
                    continue
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)  # 閉じればロックも外れる


def sync_skill_leaves(
    skills_dir: Path,
    leaves: Mapping[str, Path],
    *,
    keep: Collection[str],
    source_root: Path,
    qualify: str | None = None,
) -> SkillSync:
    """``skills_dir`` の doggies 所有の leaf を ``leaves`` に揃える（plugin の skill の配送。#2315）。

    ``leaves`` を content-hash guard 付きで写し、manifest に載る leaf のうち今回写したものにも ``keep`` にも
    無いものを取り下げる（前の project_type だけの leaf や、plugin から消えた leaf が候補に残らない）。
    ``keep`` は同じ置き場を共有する他の持ち主（同じ plugin の他の犬）の leaf で、触らない。manifest に
    載らないもの（利用者が置いたもの）は触らず、同じ名前の leaf を写すこともしない（``unmanaged_leaf_exists``）。
    leaf の名前が規則に合わないもの・symlink を含むもの（``source_root`` からの途中を含む）は写さず、前の写しも
    取り下げる。同じ ``skills_dir`` への同時の sync は置き場の親の lock file で 1 本ずつにする。
    内蔵の犬の user scope（``install_user_skills``）とは別の ``skills_dir`` にだけ使う。

    ``qualify`` は plugin 名。あれば写しの ``SKILL.md`` の ``name:`` を ``<qualify>:<leaf>`` に書き換える
    （plugin 本体は触らない。hash は書き換えた中身で数えるので、更新・取り下げの判定は今までどおり。#2768）。
    """
    with _exclusive(skills_dir.parent / ".doggies-sync.lock"):
        skills_dir.mkdir(parents=True, exist_ok=True)
        manifest_path = skills_dir / _MANIFEST_REL
        manifest = _read_manifest(manifest_path)
        refused: dict[str, str] = {}
        accepted: dict[str, Path] = {}
        for leaf_name, leaf in sorted(leaves.items()):
            reason = leaf_refusal(leaf_name, leaf, source_root)
            if reason is None and leaf_name not in manifest and (skills_dir / leaf_name).exists():
                reason = "unmanaged_leaf_exists"
            if reason is None:
                accepted[leaf_name] = leaf
            else:
                refused[leaf_name] = reason
                log.warning("plugin の skill を写しませんでした（%s）: %s", reason, leaf_name)
        written = _install_leaves(skills_dir, manifest, sorted(accepted.items()), qualify=qualify)
        stale = set(manifest) - set(accepted) - set(keep)
        pruned = _prune_owned_leaves(skills_dir, manifest, stale, reason="配送の集合から外れた")
        if written or pruned:
            _write_manifest(manifest_path, manifest)
    return SkillSync(
        written=tuple(written),
        unchanged=tuple(sorted(set(accepted) - set(written))),
        pruned=tuple(pruned),
        refused=tuple(sorted(refused.items())),
    )


def withdraw_skill_leaves(skills_dir: Path) -> SkillSync | None:
    """``sync_skill_leaves`` が写した leaf をすべて取り下げる（入っていない plugin の写し。#2373）。

    manifest が無い dir（doggies が写していないもの。旧版の ``setup`` コマンドが置いた ``document-skills`` など）は
    触らずに ``None`` を返す。取り下げは ``sync_skill_leaves`` の prune と同じ規則（手つかずなら削除、書き換え
    られていれば管理から外すだけ）で、manifest が空になれば manifest と、空になった ``.doggies/`` と
    ``skills_dir`` も消す（inject したものだけを消す。親の lock file は他の sync と共有するので残す）。
    """
    manifest_path = skills_dir / _MANIFEST_REL
    if not manifest_path.is_file():
        return None
    result = sync_skill_leaves(skills_dir, {}, keep=(), source_root=skills_dir)
    with _exclusive(skills_dir.parent / ".doggies-sync.lock"):
        if not _read_manifest(manifest_path):
            manifest_path.unlink(missing_ok=True)
            for empty in (manifest_path.parent, skills_dir):
                try:
                    empty.rmdir()
                except OSError:  # 空でない（利用者の物が残る）・既に無い
                    break
    return result


def install_user_skills(agent_name: str, project_type: str, *, backend_name: str = "claude") -> None:
    """agent-scoped skills を **user scope** (``~/.claude/skills/`` 等) へ常駐 install する。

    project scope (``{project}/.claude/skills``) には書かない (#757)。content-hash manifest
    で冪等 (一致時 no-op / 変更時 refresh) なので、各 agent 起動時に毎回呼んでよい。

    ``project_type`` は ``skills/{agent}/{project_type}/`` 層を選択し、basic 層への
    specialization として追加 merge される (同名は project_type が override)。caller 側で
    ``effective_project_type(settings.project)`` を解決して渡す。hash が project_type 差も
    拾うため、別 project_type のプロジェクトを跨いで起動すると active project の variant に
    追従して refresh される。

    既知の制限: global user scope は 1 variant しか保持できないため、異なる project_type の
    プロジェクトを 1 マシンで併用すると last-run-wins になる (今日は strategy 特化 skill が
    0 件のため実害なし)。variant が増えた時点で namespacing を再設計する。

    犬の stage .md / schema は注入しない (#467 / #751)。

    **自分の user scope を持たない confined プロセスでは no-op** (#1565)。confined 子が
    ``~/.claude`` へ書けるか、そこを読むかは **enforcement ごとに違う**ので、判定は
    ``confinement.child_owns_user_scope()``（各 ``Enforcement`` の宣言）に委ねる。この guard は
    host / confined の両世界で走る ENTRYPOINT (``run_post_meeting_minutes`` /
    ``run_listen_worker`` / ``_run_lead_compute``) が呼んでも安全なよう **callee 側**に置く —
    call site ごとに塞ぐと、confined 化する犬が増えるたびに同じ地雷を踏む (#944 S6)。
    """
    # 関数ローカル import（module 直下に置かない）。``services.confinement`` は 3 enforcement を
    # 自己登録のため eager import し、asyncio / click / subprocess を芋づるで引く（実測 +12ms）。
    # ``assets`` は ``commands/project.py`` 等 confinement と無縁な経路からも読まれ、desktop は
    # ``doggies project list --json`` を起動のたびに subprocess 実行するので、その 12ms を毎回払う。
    from doggies.services import confinement

    if confinement.is_confined() and not confinement.child_owns_user_scope():
        # seatbelt / bwrap の子はここに来る。機能損失はゼロ: 子の backend は
        # CLAUDE_CONFIG_DIR / CODEX_HOME が session_tmp 配下へリダイレクトされ（seatbelt）、
        # あるいは ``~/.claude`` が bind されておらず（bwrap）、そもそも user scope を読まない。
        # つまり子側の install は「書けない上に、書けたとしても子が読まない場所へ書く」操作だった。
        # 代わりに host が spawn 直前に install する。confined 子へ skill を届ける配送設計
        # そのものは #1518 の担当。
        #
        # 退役済みの専用ユーザー方式（windows.py。〜#1767 S5b）の子は **ここに来なかった**
        # （``child_owns_user_scope=True``）。別ローカルユーザーの自プロファイルへ書けて、
        # そこから読むため、子自身の install が唯一の経路だった。現在の登録済み enforcement は
        # いずれも ``child_owns_user_scope=False`` なので、この分岐が常に取られる。
        log.debug("この confined プロセスは user scope skills を install しません（host の責務。#1565）")
        return
    _install_skills(user_skills_root(backend_name) / "skills", agent_name, project_type)


def sweep_project_skills(
    project_dir: Path,
    agent_name: str,
    project_type: str,
    *,
    backend_name: str = "claude",
) -> None:
    """project scope に残った doggies 注入物だけを leaf 精度で掃除する常駐 janitor。

    user scope への移行 (#757) 前に project の ``.claude/skills`` / ``.agents/skills`` へ
    inject された leaf や、OneDrive / iCloud 同期由来の ``skills <数字>`` / ``schema <数字>``
    兄弟、過去の ``schema`` 残骸 (#327, #370) を対象とする。leaf 精度なのでユーザー所有
    sibling は保全し、空になった親 dir のみ ``rmdir`` する。何度実行しても無害なので
    起動時に毎回呼ぶ。

    ``backend_name`` は skills の探索 root を決める (``.claude`` / ``.agents``)。schema は
    常に ``.claude`` 配下。
    """
    skill_leaves = _owned_skill_leaf_names(agent_name, project_type)
    schema_relpaths = _owned_schema_relpaths()

    skills_parent = project_dir / skills_root_subdir(backend_name)
    # project_dir が ``$HOME`` のとき project scope と user scope が同一 dir を指す。
    # install 直後の user scope skills を sweep が消す自己破壊を防ぐため skip する。
    if skills_parent.resolve() != user_skills_root(backend_name).resolve():
        for skills_dir in _candidate_dirs(skills_parent, "skills"):
            for leaf_name in skill_leaves:
                shutil.rmtree(skills_dir / leaf_name, ignore_errors=True)
            _rmdir_if_empty(skills_dir)

    claude_dir = project_dir / ".claude"
    for schema_dir in _candidate_dirs(claude_dir, "schema"):
        _cleanup_schema_dir(schema_dir, schema_relpaths)


def _cleanup_schema_dir(schema_dir: Path, schema_relpaths: set[Path]) -> None:
    """``schema_relpaths`` の各 leaf を ``schema_dir`` から削除し、空 dir を片付ける。

    subdir 配下を含めて leaf 単位で unlink し、
    深さ優先 (子から親へ) で空ディレクトリも ``rmdir`` する。
    """
    for relpath in schema_relpaths:
        (schema_dir / relpath).unlink(missing_ok=True)
    parent_dirs = sorted({p.parent for p in schema_relpaths}, key=lambda p: -len(p.parts))
    for relpath in parent_dirs:
        if relpath != Path("."):
            _rmdir_if_empty(schema_dir / relpath)
    _rmdir_if_empty(schema_dir)
