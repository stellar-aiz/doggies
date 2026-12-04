"""``doggies project import --restructure`` — 既存コンテンツを標準フォルダへ整理する（#1906）。

「既存フォルダをインポート」の意味論のうち、``--ensure``（#1905）が器を用意する部分に続く
**中身を整える部分**を担う。標準フォルダの外に取り残されたコンテンツを LLM が分類し、
ユーザーが承認した項目だけを Python がプロジェクト内で移動する。

## 二相（プラン → 承認 → 適用）

``shepherd ingest --scan`` の ``--dry-run`` / ``--only``（#1553）と同じ形を採る。ただし
**プランはディスクに残す**（``.doggies/restructure/plan.json``）:

- ``--restructure``（``--dry-run`` は同義の明示指定）— プランを作って保存するだけ。何も動かさない
- ``--restructure --only <name>...`` — **保存済みプラン**から選ばれた項目だけを適用する

プランを残すのは、承認と適用が別プロセスをまたぐからである。適用時に LLM を再実行すると
「ユーザーが承認したプラン」と「実際に適用されたプラン」が別物になりうる。破壊的操作で
それは許容できない（``shepherd lead`` の決定論 sidecar ``1_Communication/lead.json`` と同じ発想）。
副次的に ``--only`` は LLM 0 turn・$0 になる。

**全件適用のショートカットは提供しない。** ``ingest --scan`` は「CLI から直に叩くときは
全件取り込む」が、こちらは他人の資料を LLM の判断で再配置する操作なので、Issue #1906 の
「無言では動かさない」を優先した。全件適用したい場合は ``--only`` に全件を列挙する。

## 安全則（どの経路でも破れない）

- **移動先はプロジェクト内の標準フォルダに限る**。``destination`` は
  ``standard_folders.json`` の ``name`` **集合との完全一致**でしか受け付けない（パスを
  組み立てないので ``..`` も絶対パスも構造的に成立しない）
- **移動元はプロジェクト直下のエントリに限る**。区切り文字を含む名前は拒否し、実体を
  ``resolve()`` して親がプロジェクトであることを再検証する（project 外を指す symlink はここで落ちる）
- **ファイル名は元のまま**。LLM に新しい名前を決めさせない（リネームを語彙から外す。
  ``shepherd/minutes_rename.py`` と同じ思想）
- **上書きしない**。移動先に同名が在れば移動せず ``skipped`` に残す（silent overwrite は禁忌）
- **削除しない**。本モジュールは ``Path.rename`` 以外の FS 変更 API を持たない
- **確信の無いものは動かさない**。``confidence`` が ``_MIN_CONFIDENCE`` 未満、移動先不明、
  パス検証に落ちたものは ``unclassified`` として据え置く

## confinement

LLM を回すのはプラン生成だけで、そこは OS ネイティブ confinement を通す（#1492）。
``project import`` 全体を confined 化することは**できない**: seatbelt/bwrap の
``write_roots`` は ``(project, session_tmp)`` なので、レジストリ
（``~/.doggies/config/projects.json``）への登録が必ず失敗する。よって
``shepherd lead`` と同じ host↔compute 分離を採り、プラン生成だけを内部サブコマンド
``doggies project restructure-plan`` として confined 子で走らせ、host は sidecar を読む。
適用フェーズは LLM を呼ばない純 Python なので host で実行する。
"""

from __future__ import annotations

import asyncio
import json
import os
import unicodedata
from dataclasses import dataclass
from pathlib import Path

import jsonschema

from doggies.assets import SCHEMA_DIR
from doggies.commands.project_stages import PROJECT_RESTRUCTURE
from doggies.domain.common.ports import EffortLevel, PermissionPolicy, TurnResult, current_effort_hint
from doggies.paths import DOGGIES_DIR
from doggies.services import confinement
from doggies.domain.common.json_text import extract_json_block
from doggies.services.llm.factory import resolve
from doggies.services.llm.ports import StageSpec
from doggies.services.runlog import RunLog

# プランの置き場（project 相対）。``.doggies/`` 配下なので走査対象からも外れる。
PLAN_RELPATH = DOGGIES_DIR / "restructure" / "plan.json"

# これ未満の confidence は「分類できなかった」として据え置く。LLM の自己申告なので
# 較正されていない前提で、迷いが見えたら動かさない側へ倒す値にしてある。
_MIN_CONFIDENCE = 0.7

# #3612: 既存のナレッジは、分類も移動もしない。
_RETIRED_KNOWLEDGE = "3_Knowledge"

# プロンプトへ載せる内容サンプルの上限（バイト）。分類に効くのは冒頭だけで、増やすほど
# トークン費用と「本文を読ませている」ような誤解が増える。
_EXCERPT_BYTES = 512

# ディレクトリエントリで名前を列挙する子の上限。
_DIR_PREVIEW_CHILDREN = 10

# 分類不能の理由。``reason``（LLM の言い分）とは別に、Python 側がなぜ据え置いたかを残す。
CAUSE_LOW_CONFIDENCE = "low_confidence"
CAUSE_UNKNOWN_DESTINATION = "unknown_destination"
CAUSE_UNSAFE_PATH = "unsafe_path"

# 適用をスキップした理由。
SKIP_NOT_SELECTED = "not_selected"
SKIP_MISSING = "missing"
SKIP_COLLISION = "collision"
SKIP_ERROR = "error"


# ---------------------------------------------------------------------------
# 標準フォルダ（分類の正本）
# ---------------------------------------------------------------------------


def _standard_folders() -> list[dict]:
    """``core/schema/standard_folders.json`` の ``folders``（分類定義の正本）。

    分類先の語彙をここ以外から作らない。``commands/project._create_standard_folders``
    と同じファイルを読むので、フォルダを足せば ensure と分類が同時に追随する。
    """
    schema = json.loads((SCHEMA_DIR / "standard_folders.json").read_text(encoding="utf-8"))
    return list(schema.get("folders", []))


def standard_folder_names() -> frozenset[str]:
    """標準フォルダ名の集合。``destination`` はこの集合との完全一致でしか受け付けない。"""
    return frozenset(f["name"] for f in _standard_folders())


# ---------------------------------------------------------------------------
# 走査
# ---------------------------------------------------------------------------


def scan_loose_entries(project_dir: Path) -> list[Path]:
    """プロジェクト直下の「標準フォルダの外に取り残されたエントリ」を名前昇順で返す。

    直下だけを見る（再帰しない）。標準フォルダの**中**の配置はそのフォルダの担当者
    （犬・スキル）の領分で、インポート時の整理が踏み込む話ではない。

    ドットで始まる名前は辿らない。``.doggies/`` は doggies 自身の作業領域であり、
    ``.git`` などユーザーの道具立ても分類の対象ではない。

    整列キーは NFC 正規化した名前にする（macOS が NFD で書いた日本語名と、他所で NFC と
    して扱われた同じ名前が別物に見える事故が既知。``recordings._scan_candidates`` と同じ畳み込み）。
    """
    excluded = standard_folder_names() | {_RETIRED_KNOWLEDGE}
    entries = [
        entry for entry in project_dir.iterdir() if not entry.name.startswith(".") and entry.name not in excluded
    ]
    return sorted(entries, key=lambda p: unicodedata.normalize("NFC", p.name))


def _excerpt(entry: Path) -> str:
    """テキストとして読めるファイルの冒頭抜粋。読めなければ空文字。

    拡張子の allow-list ではなく**実際に UTF-8 として復号できるか**で判定する。既存資料の
    拡張子は当てにならず（``.md`` のバイナリも ``.dat`` のテキストもありうる）、一覧を
    保守し続ける羽目になるため。
    """
    try:
        raw = entry.open("rb").read(_EXCERPT_BYTES)
    except OSError:
        return ""
    if b"\x00" in raw:
        return ""
    try:
        return raw.decode("utf-8").strip()
    except UnicodeDecodeError:
        return ""


def _entry_brief(entry: Path) -> str:
    """1 エントリぶんのプロンプト行。名前・種別・サイズ（or 子）・抜粋を 1 ブロックにする。"""
    if entry.is_dir():
        try:
            children = sorted(c.name for c in entry.iterdir())[:_DIR_PREVIEW_CHILDREN]
        except OSError:
            children = []
        listing = ", ".join(children) if children else "（読み取れませんでした）"
        return f"- `{entry.name}`（フォルダ）\n  - 中身: {listing}"

    try:
        size = entry.stat().st_size
    except OSError:
        size = 0
    lines = [f"- `{entry.name}`（ファイル・{size} バイト）"]
    excerpt = _excerpt(entry)
    if excerpt:
        lines.append("  - 冒頭抜粋:\n```\n" + excerpt + "\n```")
    else:
        lines.append("  - 冒頭抜粋: なし（テキストとして読めませんでした）")
    return "\n".join(lines)


def build_prompt(entries: list[Path]) -> str:
    """分類に必要な材料をすべてインラインで載せた user prompt を組み立てる。

    stage はツールを持たない（``tools: []``）ので、モデルが見るのはこの文字列だけである。
    判定材料を prompt に閉じ込めるのは doberman の前例（#801/#803）と同じ流儀で、
    「走査したつもりの範囲」と「モデルが実際に見た範囲」を一致させるための構えでもある。
    """
    folders = "\n".join(f"- `{f['name']}`: {f['description']}" for f in _standard_folders())
    listing = "\n".join(_entry_brief(e) for e in entries)
    return (
        "以下のプロジェクトフォルダで、標準フォルダの外に取り残されているエントリを、"
        "どの標準フォルダへ移すべきか判断してください。\n\n"
        f"## 標準フォルダ（この一覧が分類先の正本）\n{folders}\n\n"
        f"## 未整理エントリ（{len(entries)} 件）\n{listing}\n"
    )


# ---------------------------------------------------------------------------
# プラン（LLM 出力の検証済み表現）
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RestructureItem:
    """``restructure_plan.json`` 準拠の 1 項目（agent contract 部分のみ）。

    適用結果（moved / skipped）は system 合成値なので含めない（schema ⊆ domain type）。
    """

    source: str
    destination: str
    confidence: float
    reason: str

    def to_dict(self) -> dict:
        return {
            "source": self.source,
            "destination": self.destination,
            "confidence": self.confidence,
            "reason": self.reason,
        }


def _plan_schema() -> dict:
    return json.loads((SCHEMA_DIR / "restructure_plan.json").read_text(encoding="utf-8"))


def plan_output_schema() -> dict:
    """adapter の ``output_schema()`` 用に restructure_plan schema を返す。"""
    return _plan_schema()


def _validated_items(raw: object) -> list[RestructureItem] | None:
    """``raw`` を restructure_plan として validate し、項目へ写す。不正なら ``None``。

    LLM の出力（``parse_plan``）と保存済み sidecar（``load_plan``）の**両方**がここを通る。
    sidecar は自分が書いたものだが、ユーザーが手で触ることも他プロセスが壊すこともあるので、
    「一度検証したから以後は信じる」にはしない。
    """
    try:
        jsonschema.validate(instance=raw, schema=_plan_schema())
    except (jsonschema.ValidationError, jsonschema.SchemaError):
        return None
    items = raw["items"]  # type: ignore[index]  # validate 済み（schema の type: object + required）
    return [
        RestructureItem(
            source=item["source"],
            destination=item["destination"],
            confidence=float(item["confidence"]),
            reason=item["reason"],
        )
        for item in items
    ]


def parse_plan(result: TurnResult) -> list[RestructureItem] | None:
    """turn の結果を ``restructure_plan`` として parse + validate する。

    Soft fail: 抽出 / parse / validate のいずれかに失敗したら ``None``（``parse_lead`` と
    同じ流儀）。structured output が効いていればそれを、効いていなければ最終テキストを読む。
    """
    raw: object = result.structured_output
    if not isinstance(raw, dict):
        try:
            raw = json.loads(extract_json_block(result.text))
        except (json.JSONDecodeError, TypeError, ValueError):
            return None
    return _validated_items(raw)


def plan_path(project_dir: Path) -> Path:
    return project_dir / PLAN_RELPATH


def save_plan(project_dir: Path, items: list[RestructureItem]) -> Path:
    """プランを sidecar へ書き、そのパスを返す。"""
    path = plan_path(project_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"items": [i.to_dict() for i in items]}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return path


def load_plan(project_dir: Path) -> list[RestructureItem] | None:
    """保存済みプランを読む。無い / 壊れていれば ``None``。"""
    path = plan_path(project_dir)
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return _validated_items(raw)


# ---------------------------------------------------------------------------
# パス検証（移動が通る唯一の関門）
# ---------------------------------------------------------------------------


def _safe_child_name(source: str) -> str | None:
    """``source`` が「プロジェクト直下の 1 エントリ名」として妥当なら返す。でなければ ``None``。

    パスではなく**名前**しか受け付けないことで、``..`` も絶対パスも下位パスも語彙から外す。
    """
    if not source or source in (".", ".."):
        return None
    if any(ch in source for ch in ("/", "\\", "\x00")):
        return None
    if Path(source).is_absolute() or len(Path(source).parts) != 1:
        return None
    return source


def resolve_destination(project_dir: Path, source: str, destination: str) -> Path | None:
    """移動先の絶対パスを返す。安全則のいずれかに触れるなら ``None``。

    ここが移動の唯一の関門である。``apply_plan`` はこの関数が返したパスにしか rename しない。
    """
    if destination not in standard_folder_names():
        return None
    name = _safe_child_name(source)
    if name is None or name == _RETIRED_KNOWLEDGE:
        return None

    root = project_dir.resolve()
    folder = (root / destination).resolve()
    # 標準フォルダ自体が project 外を指す symlink だった場合を弾く。
    if folder.parent != root:
        return None
    src = (root / name).resolve()
    # 実体が project 直下でない（project 外を指す symlink 等）なら動かさない。
    if src.parent != root:
        return None
    dest = (folder / name).resolve()
    if dest.parent != folder:
        return None
    return dest


# ---------------------------------------------------------------------------
# 適用
# ---------------------------------------------------------------------------


@dataclass
class ApplyReport:
    """適用結果。``moved`` 以外は「なぜ動かさなかったか」を必ず持つ。"""

    moved: list[dict]
    skipped: list[dict]
    unclassified: list[dict]

    def to_payload(self) -> dict:
        return {"moved": self.moved, "skipped": self.skipped, "unclassified": self.unclassified}


def _norm(value: str) -> str:
    return unicodedata.normalize("NFC", value)


def _classify(project_dir: Path, item: RestructureItem) -> tuple[Path | None, str]:
    """項目を「移動先」か「据え置きの理由」に振り分ける。"""
    if item.destination not in standard_folder_names():
        return None, CAUSE_UNKNOWN_DESTINATION
    if item.confidence < _MIN_CONFIDENCE:
        return None, CAUSE_LOW_CONFIDENCE
    dest = resolve_destination(project_dir, item.source, item.destination)
    if dest is None:
        return None, CAUSE_UNSAFE_PATH
    return dest, ""


def plan_payload(project_dir: Path, items: list[RestructureItem]) -> dict:
    """プラン提示用の payload（何が動く候補で、何が据え置きか）。ファイルは触らない。"""
    actionable: list[dict] = []
    unclassified: list[dict] = []
    for item in items:
        dest, cause = _classify(project_dir, item)
        if dest is None:
            unclassified.append({**item.to_dict(), "cause": cause})
            continue
        actionable.append(item.to_dict())
    return {
        "items": actionable,
        "unclassified": unclassified,
        "plan_path": str(plan_path(project_dir)),
    }


def apply_plan(project_dir: Path, items: list[RestructureItem], *, only: tuple[str, ...]) -> ApplyReport:
    """承認された項目だけをプロジェクト内で移動する。

    ``only`` は承認された項目の ``source`` 名（NFC で照合）。空タプルは「何も承認されていない」
    であって「全件承認」ではない（全件適用のショートカットは意図的に持たない。module docstring 参照）。
    """
    root = project_dir.resolve()
    wanted = {_norm(k) for k in only}
    report = ApplyReport(moved=[], skipped=[], unclassified=[])

    for item in items:
        dest, cause = _classify(root, item)
        if dest is None:
            report.unclassified.append({**item.to_dict(), "cause": cause})
            continue
        if _norm(item.source) not in wanted:
            report.skipped.append({**item.to_dict(), "cause": SKIP_NOT_SELECTED})
            continue
        src = root / item.source
        if not src.exists():
            # プラン作成後に消えた / 名前が変わった。動かせないので報告に残す。
            report.skipped.append({**item.to_dict(), "cause": SKIP_MISSING})
            continue
        if dest.exists():
            # silent overwrite は禁忌。移動先の既存物には一切触れない（#1906 AC-3）。
            report.skipped.append({**item.to_dict(), "cause": SKIP_COLLISION})
            continue
        try:
            src.rename(dest)
        except OSError as exc:  # 権限・別デバイス等。1 件の失敗で残りを止めない
            report.skipped.append({**item.to_dict(), "cause": SKIP_ERROR, "message": str(exc)})
            continue
        report.moved.append({**item.to_dict(), "moved_to": f"{item.destination}/{item.source}"})

    return report


# ---------------------------------------------------------------------------
# プラン生成（LLM。host は confined 子を起こす）
# ---------------------------------------------------------------------------


class _RestructureStageContext:
    """``project-restructure`` stage の ``StageContext``。

    stage はツールを持たず、判定材料は user prompt にインラインで載る（``build_prompt``）。
    そのため cwd は「どこで走ったか」を示すだけで、モデルがそこを読むことはない。
    """

    def __init__(self, *, cwd: Path, spec: StageSpec) -> None:
        self._cwd = cwd
        self._spec = spec

    def cwd(self) -> str:
        return str(self._cwd)

    def model_hint(self) -> str | None:
        return None

    def effort_hint(self) -> EffortLevel | None:
        return current_effort_hint()

    def system_prompt(self) -> str:
        return self._spec.system_prompt

    def allowed_tools(self) -> tuple[str, ...]:
        return self._spec.allowed_tools

    def permission_policy(self) -> PermissionPolicy:
        return self._spec.permission_policy

    def extra_args(self) -> dict[str, str | None]:
        return {}

    def output_schema(self) -> dict | None:
        return plan_output_schema()

    def env(self) -> dict[str, str]:
        return dict(os.environ)


async def _run_turn(project_dir: Path, entries: list[Path], *, backend_name: str) -> TurnResult:
    spec = PROJECT_RESTRUCTURE
    ctx = _RestructureStageContext(cwd=project_dir, spec=spec)
    backend = resolve(spec, ctx=ctx, backend_name=backend_name)
    async with backend as be:
        return await be.turn(build_prompt(entries))


def _compute_plan(project_dir: Path, entries: list[Path], *, backend_name: str) -> int:
    """confined 子の compute 経路: LLM を 1 turn 回して sidecar を書くだけ。

    ``entries`` が非空であることは ``run_plan`` が保証する（空なら子を起こさない）。
    """
    with RunLog(cwd=project_dir, dog="project", run_kind="restructure-plan") as runlog:
        runlog.event_sync("restructure_plan_start", stage="restructure", backend=backend_name, entries=len(entries))
        try:
            result = asyncio.run(_run_turn(project_dir, entries, backend_name=backend_name))
        except Exception as exc:
            runlog.event_sync("error", stage="restructure", level="error", kind=type(exc).__name__, message=str(exc))
            runlog.write_summary(check_type="restructure-plan", status="failed", error=str(exc))
            raise
        items = parse_plan(result)
        if items is None:
            # soft-fail: 壊れた出力からプランを捏造しない。sidecar も書かない
            # （書くと「承認済みプラン」が壊れた内容で確定してしまう）。
            runlog.event_sync("restructure_invalid", stage="restructure", level="warning", session_id=result.session_id)
            runlog.write_summary(check_type="restructure-plan", status="invalid_response", session_id=result.session_id)
            return 1
        save_plan(project_dir, items)
        runlog.event_sync("restructure_planned", stage="restructure", session_id=result.session_id, planned=len(items))
        runlog.write_summary(
            check_type="restructure-plan",
            status="completed",
            session_id=result.session_id,
            planned=len(items),
        )
    return 0


def run_plan(project_dir: Path, *, backend_name: str = "claude") -> int:
    """プランを生成して sidecar に書く。host 経路ではここで confined 子を起こす（#1492）。

    既に confined の中なら ``reexec_confined`` が ``None`` を返して in-process の
    ``_compute_plan`` へ落ちる（無限再帰しない）。

    走査は confined 子を起こす**前**に行う。整理対象が 0 件なら LLM も要らないので、
    sandbox プロセスを起こす意味が無い（実測で、既に整った既存プロジェクトへの
    ``--restructure`` が毎回 sandbox 起動ぶんだけ待たされていた）。この関数は host でも
    子でも同じ入口なので、判定はここ 1 箇所で足りる。
    """
    entries = scan_loose_entries(project_dir)
    if not entries:
        # 整理対象が無いのは正常な結末。空プランを確定させて終わる。
        save_plan(project_dir, [])
        return 0
    rc = confinement.reexec_confined(
        ["project", "restructure-plan", confinement.PROJECT_PLACEHOLDER, "--backend", backend_name],
        project_dir=project_dir,
        backend_name=backend_name,
    )
    if rc is not None:
        return rc
    return _compute_plan(project_dir, entries, backend_name=backend_name)
