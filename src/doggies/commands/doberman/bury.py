"""``patrol`` の bury の段で、``MAINTENANCE.md`` のフォルダ構成に従って議事録・データ・作業をしまう（#3393、#3574）。

bury（しまう）は日付の移動（``minutes_bury.py``）と同じ犬の動作で、違うのは移動先の決め方だけである。対象フォルダ
（``1_Communication/Minutes/``・``2_Data/``・``3_Work/``）の直下に ``MAINTENANCE.md``（``maintenance.py``）が
読めたとき、その対象では日付の規則の代わりに、どのフォルダへしまうかを LLM が 1 件ずつ選び（ツールの無い stage
``doberman-bury``。返せるのは一覧の名前か「決められない」だけ）、移動は機械が日付の移動と同じ部品（rename・関門・
報告）で行う。利用者向けの言葉は「振り分け」。

## 段の並び

「メタデータの補完（tag）→ 判断（LLM）→ 移動（機械）→ 目次」。判断はメタデータの後に行い、データはそのメタデータ
（種類・概要・話題）を資料にする。作業だけは日付の移動と同じ「移動 → 補完 → 目次」の順のままで、``TAG.md`` の
無い作業は名前と成果物のファイル名で判断する（#3574）。移動は、判断をしたのと同じプロセスで、判断の後に 1 回だけ
行う。LLM を呼ぶ実行では confined の子の中で移動する（日付の移動は host が子を起こす前に行うが、こちらは判断が子の
中で決まるため。子は project を書けるので、移動に使う操作と関門は日付の移動と同じ）。LLM を呼ばない実行
（``--limit 0``・判断の要るものが無い）は host で、記録済みの判断だけを移す。``--dry-run`` は LLM を呼ばず、何も
書かず、記録済みの判断による移動の予定と、まだ判断していないもの（``awaiting_judgement``）を返す。

## 判断の記録

判断は ``.doggies/doberman/bury/{target}.json`` に、内容の sha256 ごとに残す（``{"format": 1, "maintenance_sha256",
"items": {sha256: フォルダの名前 か "_undecided"}}``）。日付の移動で host が子へ結果を渡す受け渡しのファイル
``.doggies/doberman/patrol/bury.json``（``minutes_bury.hand_off``）とは別のもので、置き場のフォルダも違う。

- ``maintenance_sha256`` が今の ``MAINTENANCE.md`` と違えば、記録全体を使わない（``bury_store_reset``。一覧や基準を
  書き換えたら、まだしまっていないものを判断し直す）
- 読めない・壊れている・同期の競合で形が違う記録は「記録なし」として扱い、名前を残す（``bury_store_unreadable``・
  ``bury_store_invalid``）。今の一覧に無い名前の判断は捨てる（``dropped``）。記録が原因で誤った場所へ移すことは無い
- 内容が変われば（議事録の補完・手での編集）別の記録になり、判断し直す。移動は内容を変えないので記録はそのまま
- ``_undecided`` と記録したものは、内容か ``MAINTENANCE.md`` が変わるまで LLM に聞き直さない（理由 ``undecided``）
- 移せなかったもの（``still_changing``・``destination_exists`` など）は、次の実行が記録どおりにやり直す（LLM なし）

## しまう対象（候補）

- 議事録: ``Minutes/`` 直下の議事録（``.md``。``MAINTENANCE.md``・ドットで始まるものを除く。名前と先頭の frontmatter
  では除かない、#35）と、
  月・年のフォルダ（``YYYYMM/``・``YYYY/``・``YYYY/YYYYMM/``）の中の議事録。同じ stem の ``.pdf`` は一緒に移す。
  移動先は ``Minutes/<フォルダ>/<同じ名前>``（月・年のフォルダの中にあったものも 1 段にそろえる。空になった
  月・年のフォルダは消さない）
- データ: ``2_Data/`` 直下のファイルだけ（``data_bury.bury_data``）。フォルダは動かさない。どこにも当てはまらない
  ものは ``{YYYYMMDD}_{短い名前}/`` へ移す（``layout: "folder"``、#3501）
- 作業（#3574）: ``3_Work/`` 直下と、月・年のフォルダ（``YYYYMM/``・``YYYY/YYYYMM/``）の中の作業フォルダを、
  フォルダごと移す（``work_bury.bury_works_by_layout``）。作業フォルダは、名前が正しい日付の ``YYYYMMDD_`` で
  始まるか、直下に ``v{n}/`` を持つフォルダ（``TAG.md`` だけでは作業にしない）。直下の作業のうち、名前の日付が
  今日のものは動かさない（``current_day``）。資料は作業の名前・``TAG.md`` の概要・最新版の成果物のファイル名で、
  ファイルの本文は渡さない。作業はフォルダなので、判断の記録の鍵は資料の sha256（資料が変われば判断し直す）。
  ``Routine/`` は作業にしない。移動先は ``3_Work/<フォルダ>/<同じ名前>``
- 一覧にあるフォルダの中と、それ以外の利用者のフォルダの中は動かさない

使う操作は rename とフォルダの作成だけで、名前を変えない・上書きしない・削除しない・対象フォルダの外へ出さない。
移動先のパスは機械が一覧の名前から組み立てる。

## RunLog

移動・予定・動かさなかったもの・失敗・件数のまとめは、日付の移動と同じ形のイベント（議事録は ``minutes_buried``・
``minutes_bury_planned``・``minutes_bury_kept``・``minutes_bury_failed``・``minutes_bury_completed``、データは
``data_buried``・``data_bury_planned``・``data_bury_kept``・``data_bury_failed``・``data_bury_completed``、作業は
``work_buried``・``work_bury_planned``・``work_bury_kept``・``work_bury_failed``・``work_bury_completed``）に
``layout: "maintenance"`` を付けて残す。``layout`` の無いイベントは日付の整理である。移動と予定には移動先のフォルダの
名前（``to_folder``）、まとめには判断の件数を足す。判断は ``{target}_bury_judge_started``・``{target}_bury_judged``
（選んだフォルダの名前）・``{target}_bury_judge_failed`` で、1 件を指すキーは動かさなかったものと同じ ``path``
（対象フォルダからの相対）。資料・基準・説明の本文は残さない。

## 動かさなかった理由（``{target}_bury_kept`` の ``reason``）

日付の移動と同じ理由（``linked_entry``・``linked_destination``・``destination_exists``・``duplicate_name``・
``correction_in_flight``・``session_busy``・``session_lock_unavailable``・``still_changing``・``not_minutes``・
``hidden``）に、次を足す。

| 理由 | 意味 |
|---|---|
| ``undecided`` | LLM が、どのフォルダにも当てはまらないと判断した |
| ``awaiting_judgement`` | まだ判断していない（``--dry-run``・``--limit 0``・今回の上限を超えた・判断に失敗した） |
| ``awaiting_metadata`` | データの値（種類・概要・短い名前）がまだ無い（判断と移す先の名前の資料にする） |
| ``path_too_long`` | 移した後のフルパスが 260 文字以上になる（データ、#3501） |
| ``listed_folder`` | 一覧にあるフォルダ（中は動かさない） |
| ``user_folder`` | 一覧に無い利用者のフォルダ（中は動かさない） |
| ``chat_attachments`` | ``2_Data/ChatAttachments/``（Husky のチャット添付の置き場。動かさない） |
| ``maintenance_file`` | ``MAINTENANCE.md`` そのもの |
| ``unreadable`` | 中身を読めない（判断の資料を作れない） |
| ``current_day`` | 名前の日付が今日の、直下の作業（書き込みの途中でありうる。作業） |

作業では、日付の移動の理由（``work_bury.py`` の表の ``routine_definitions``・``reserved_name``・``not_work``・
``path_too_long``・``still_changing`` など）も同じ名前で使う。

``--json`` では、日付の移動と同じ ``bury`` に ``layout: "maintenance"`` と判断の結果 ``judge``（``judged``・
``undecided``・``failed``・``remaining``・``limit``・``results``）が加わる。
"""

from __future__ import annotations

import asyncio
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from hashlib import sha256
from pathlib import Path

from rich.console import Console

from doggies.commands.doberman import minutes_bury, records, stages, tagging
from doggies.commands.doberman.minutes_ledger import MINUTES_RELDIR, _minutes_files, minutes_exclusion
from doggies.commands.doberman.chat_lock import SessionLockError
from doggies.domain.doberman import data_tag
from doggies.domain.doberman import maintenance as rules
from doggies.domain.doberman.maintenance import UNDECIDED, Maintenance
from doggies.paths import is_reparse_point
from doggies.services import confinement
from doggies.services.llm.factory import resolve
from doggies.services.runlog import RunLog

#: 判断の記録の置き場。受け渡しのファイル ``.doggies/doberman/patrol/bury.json`` とは別のフォルダ。
STORE_RELDIR = Path(".doggies") / "doberman" / "bury"
STORE_FORMAT = 1
CONCURRENCY = 6  # digest にならう
#: 議事録を判断の資料にするときに渡す先頭の文字数。
MAX_MATERIAL_CHARS = 8000
_STAGE = "patrol"
#: 候補にしなかったものの理由を受け取る（``Report.kept``。host の判定では何もしない）。
Kept = Callable[[Path, str], None]

#: 判断の資料の見出し（対象 → 見出し）。
KINDS = {"minutes": "議事録", "data": "データ", "work": "作業"}

#: 人向けの表示の理由の説明（日付の移動の説明に足す）。
REASON_TEXT = minutes_bury._REASON_TEXT | {
    "undecided": "どのフォルダにも当てはまらないと判断しました",
    "awaiting_judgement": "まだ振り分け先を判断していません",
    "awaiting_metadata": "まだ中身を調べていないので、移す先を決めていません",
    "path_too_long": "移した後のパスが Windows の 260 文字の上限を超えるので、移しません",
    "user_folder": "一覧に無いフォルダです（中は動かしません）",
    "unreadable": "中身を読めません",
    "invalid_name": "名前に制御文字を含みます",
    "current_day": "今日の作業です（書き込みの途中かもしれないので、明日以降に振り分けます）",
}


def events(target: str) -> dict[str, str]:
    """移動のイベントの名前。議事録は日付の移動と同じ名前（``minutes_bury.EVENTS``）。"""
    return {
        "kept": f"{target}_bury_kept",
        "planned": f"{target}_bury_planned",
        "moved": f"{target}_buried",
        "failed": f"{target}_bury_failed",
    }


@dataclass(frozen=True)
class Candidate:
    source: Path  # 対象フォルダからの相対
    digest: str  # 内容の sha256（判断の記録の鍵）
    material: str  # 判断の資料（LLM に渡す。RunLog には残さない）


class Report(minutes_bury._Report):
    """日付の移動の報告に ``layout``（``maintenance``、データを 1 件ずつのフォルダへ移すときは ``folder``、#3501）を
    付け、移動先のフォルダの名前（``to_folder``）を載せる。"""

    def __init__(self, log: RunLog, target: str, dry_run: bool, layout: str = "maintenance") -> None:
        super().__init__(log, date.today(), dry_run, events(target))
        self.fields = {"layout": layout}
        self.data |= {"layout": layout, "stayed_current_month": None}

    def moved(self, move: minutes_bury._Move, layout: str | None = None) -> None:
        planned = self.data["dry_run"]
        self.data["planned" if planned else "moved"].append(move.record())
        self.log.event_sync(
            self.events["planned" if planned else "moved"],
            stage=_STAGE,
            **move.record(),
            to_folder=move.destination.parts[0],
            **(self.fields | ({"layout": layout} if layout else {})),
        )


# ---------------------------------------------------------------------------
# 判断の記録
# ---------------------------------------------------------------------------


def read_store(project: Path, target: str, maintenance: Maintenance, log: RunLog | None) -> dict[str, str]:
    """今の ``MAINTENANCE.md`` での判断（内容の sha256 → フォルダの名前か ``UNDECIDED``）。使えなければ空。"""

    def note(event: str, **fields: object) -> None:
        if log is not None:
            log.event_sync(event, stage=_STAGE, level="warning", target=target, **fields)

    try:
        document = records.read_document(project, STORE_RELDIR, f"{target}.json")
    except (OSError, ValueError, SessionLockError, records.JournalError) as exc:
        note("bury_store_unreadable", reason=type(exc).__name__)
        return {}
    if document is None:
        return {}
    items = document.get("items")
    if document.get("format") != STORE_FORMAT or not isinstance(items, dict):
        note("bury_store_invalid", reason="format")
        return {}
    if document.get("maintenance_sha256") != maintenance.sha256:
        if log is not None:
            log.event_sync("bury_store_reset", stage=_STAGE, target=target, judged=len(items))
        return {}
    allowed = {*maintenance.names, UNDECIDED}
    kept = {
        key: value
        for key, value in items.items()
        if data_tag.is_sha(key) and isinstance(value, str) and value in allowed
    }
    if dropped := len(items) - len(kept):
        note("bury_store_invalid", reason="dropped", dropped=dropped)
    return kept


def _write_store(project: Path, target: str, maintenance: Maintenance, items: dict[str, str], log: RunLog) -> None:
    document = {"format": STORE_FORMAT, "maintenance_sha256": maintenance.sha256, "items": items}
    try:
        records.publish_document(project, STORE_RELDIR, f"{target}.json", document)
    except (OSError, SessionLockError, records.JournalError) as exc:
        # 書けなくても、この実行の判断で移すのは正しい。次の実行は判断し直す。
        log.event_sync(
            "bury_store_write_failed", stage=_STAGE, level="warning", target=target, reason=type(exc).__name__
        )


# ---------------------------------------------------------------------------
# 判断（LLM。confined の子の中だけ）
# ---------------------------------------------------------------------------


async def _judge_one(
    project: Path,
    target: str,
    maintenance: Maintenance,
    candidate: Candidate,
    backend_name: str,
    gate: asyncio.Semaphore,
    log: RunLog,
) -> dict:
    path = candidate.source.as_posix()
    prompt = rules.build_prompt(maintenance, KINDS[target], candidate.material, candidate.digest)
    started = time.monotonic()
    try:
        async with gate:
            await log.event(f"{target}_bury_judge_started", stage=_STAGE, path=path, input_bytes=len(prompt.encode()))
            schema = rules.output_schema(maintenance)
            turn = await tagging.call(
                tagging.ask(
                    resolve, stages.DOBERMAN_BURY, schema, prompt,
                    project=project, backend_name=backend_name, log=log, stage=_STAGE,
                )
            )  # fmt: skip
        folder, keyword = rules.check_output(tagging.structured(turn), maintenance)
        if folder is None:
            raise tagging.Failed("invalid_output", detail=keyword)
    except Exception as exc:  # 1 件の失敗は理由を残して次へ。tagging.settle の後始末と違い、1 件のキーは path
        failure = (
            exc if isinstance(exc, tagging.Failed) else tagging.Failed("unexpected_error", detail=type(exc).__name__)
        )
        if isinstance(failure, tagging.Deferred):
            return {"path": path, "outcome": "deferred", "reason": failure.reason, "detail": failure.stop_reason}
        await log.event(
            f"{target}_bury_judge_failed",
            stage=_STAGE,
            level="error",
            path=path,
            reason=failure.reason,
            **failure.fields,
        )
        return {"path": path, "outcome": "failed", "reason": failure.reason}
    await log.event(
        f"{target}_bury_judged",
        stage=_STAGE,
        path=path,
        folder=folder,
        elapsed_ms=int((time.monotonic() - started) * 1000),
    )
    return {"path": path, "outcome": "judged", "folder": folder, "digest": candidate.digest}


async def _judge_all(
    project: Path, target: str, maintenance: Maintenance, candidates: list[Candidate], backend_name: str, log: RunLog
) -> list[dict]:
    gate = asyncio.Semaphore(CONCURRENCY)
    calls = [
        asyncio.create_task(_judge_one(project, target, maintenance, candidate, backend_name, gate, log))
        for candidate in candidates
    ]
    paths = [candidate.source.as_posix() for candidate in candidates]
    return await tagging.settle(calls, paths, log, failed_event=f"{target}_bury_judge_failed")


def unjudged(candidates: list[Candidate], store: dict[str, str]) -> list[Candidate]:
    """まだ判断していない候補（同じ内容は 1 回だけ聞く）。"""
    seen: dict[str, Candidate] = {}
    for candidate in candidates:
        if candidate.digest not in store:
            seen.setdefault(candidate.digest, candidate)
    return list(seen.values())


def judge(
    project: Path,
    log: RunLog,
    target: str,
    maintenance: Maintenance,
    candidates: list[Candidate],
    *,
    limit: int,
    backend_name: str,
    dry_run: bool,
) -> tuple[dict[str, str], dict]:
    """記録を読み、まだ判断していない候補を ``limit`` 件まで LLM に聞いて記録に足す。``(判断, --json の bury.judge)``。

    ``dry_run``・``limit`` 0・confined の子の外では LLM を呼ばず、記録済みの判断だけを返す。
    """
    store = read_store(project, target, maintenance, log)
    pending = unjudged(candidates, store)
    # LLM は confined の子の中でだけ呼ぶ（host は ``patrol.needs_llm`` で子を起こす。間に増えたものは次の実行へ）。
    asking = not dry_run and limit > 0 and confinement.is_confined()
    selected = tagging.untried(pending, f"{target}_bury_judge", lambda c: c.source.as_posix())[:limit] if asking else []
    results = asyncio.run(_judge_all(project, target, maintenance, selected, backend_name, log)) if selected else []
    judged = [item for item in results if item["outcome"] == "judged"]
    for item in judged:
        store[item["digest"]] = item["folder"]
    if judged:
        # 今の候補の判断だけを残す（移し終えたもの・消えたものの判断で記録が膨らまないように）。
        present = {candidate.digest for candidate in candidates}
        _write_store(project, target, maintenance, {k: v for k, v in store.items() if k in present}, log)
    summary = {
        "judged": len(judged),
        "undecided": sum(item["folder"] == UNDECIDED for item in judged),
        "failed": sum(item["outcome"] == "failed" for item in results),
        "remaining": len(pending) - len(judged),
        "limit": limit,
        "results": [{key: item.get(key) for key in ("path", "outcome", "folder", "reason")} for item in results],
    }
    if summary["failed"]:
        log.mark_failed(f"{target}_bury_judge_failed", count=summary["failed"])
    return store, summary


def decide(candidates: list[Candidate], store: dict[str, str], report: Report) -> list[tuple[Candidate, str]]:
    """記録済みの判断から、移す候補と移動先のフォルダ。判断の無いもの・決められなかったものは報告に残す。"""
    moves = []
    for candidate in candidates:
        folder = store.get(candidate.digest)
        if folder is None:
            report.kept(candidate.source, "awaiting_judgement")
        elif folder == UNDECIDED:
            report.kept(candidate.source, "undecided")
        else:
            moves.append((candidate, folder))
    return moves


def complete(log: RunLog, target: str, report: Report, judged: dict) -> dict:
    """件数のまとめを残し、``--json`` の ``bury``（判断の結果 ``judge`` つき）を返す。"""
    data = report.data | {"judge": judged}
    log.event_sync(
        f"{target}_bury_completed",
        stage=_STAGE,
        today=data["today"],
        mode="dry_run" if data["dry_run"] else "apply",
        moved=len(data["moved"]),
        planned=len(data["planned"]),
        kept=len(data["kept"]),
        failed=len(data["failed"]),
        judged=judged["judged"],
        undecided=judged["undecided"],
        judge_failed=judged["failed"],
        remaining=judged["remaining"],
        **report.fields,
    )
    if data["failed"]:
        log.mark_failed(f"{target}_bury_failed", count=len(data["failed"]))
    return data


# ---------------------------------------------------------------------------
# 議事録
# ---------------------------------------------------------------------------


def _minutes_entry(root: Path, relative: Path, kept: Kept) -> Path | None:
    """直下か、月・年のフォルダの中のファイル 1 つ。候補の議事録ならその相対パス。"""
    entry = root / relative
    if entry.name.startswith("."):
        return None
    if is_reparse_point(entry):
        kept(relative, "linked_entry")
    elif entry.is_dir():
        kept(relative, "user_folder")
    elif entry.name.endswith(".pdf") and entry.with_suffix(".md").is_file():
        return None  # 議事録と一緒に扱う
    elif reason := minutes_exclusion(entry.name, top=len(relative.parts) == 1):
        kept(relative, reason)
    else:
        return relative
    return None


def _period_files(root: Path, folder: Path, kept: Kept, *, year: bool) -> list[Path]:
    """月のフォルダ（``year`` なら年のフォルダ）の中の候補。年のフォルダの中は月のフォルダへも降りる。"""
    found: list[Path] = []
    for entry in sorted((root / folder).iterdir(), key=lambda p: p.name):
        relative = folder / entry.name
        if year and entry.is_dir() and not is_reparse_point(entry) and minutes_bury._folder_month(entry.name):
            found += _period_files(root, relative, kept, year=False)
        elif path := _minutes_entry(root, relative, kept):
            found.append(path)
    return found


def _minutes_folder(root: Path, entry: Path, maintenance: Maintenance, kept: Kept) -> list[Path]:
    """``Minutes/`` 直下のフォルダ 1 つ。月・年のフォルダなら中の候補、それ以外は理由を残して空。"""
    name = Path(entry.name)
    if rules.listed(maintenance, entry.name):
        kept(name, "listed_folder")
    elif minutes_bury._folder_month(entry.name):
        return _period_files(root, name, kept, year=False)
    elif minutes_bury._YEAR.fullmatch(entry.name):
        return _period_files(root, name, kept, year=True)
    else:
        kept(name, "user_folder")
    return []


def _minutes_sources(root: Path, maintenance: Maintenance, kept: Kept) -> list[Path]:
    """``Minutes/`` の候補（相対パス）。候補でないものは理由を報告に残す。"""
    found: list[Path] = []
    for entry in sorted(root.iterdir(), key=lambda p: p.name):
        name = Path(entry.name)
        if entry.name.startswith("."):
            kept(name, "hidden")
        elif is_reparse_point(entry):
            kept(name, "linked_entry")
        elif entry.is_dir():
            found += _minutes_folder(root, entry, maintenance, kept)
        elif path := _minutes_entry(root, name, kept):
            found.append(path)
    return found


def _minutes_candidates(root: Path, sources: list[Path], kept: Kept) -> list[Candidate]:
    candidates = []
    for source in sources:
        try:
            data = (root / source).read_bytes()
            text = data.decode("utf-8", errors="replace")
        except OSError:
            kept(source, "unreadable")
            continue
        material = f"ファイル名: {source.name}\n\n{text[:MAX_MATERIAL_CHARS]}"
        candidates.append(Candidate(source, sha256(data).hexdigest(), material))
    return candidates


def minutes_candidates(project: Path, maintenance: Maintenance, kept: Kept) -> list[Candidate]:
    root = project / MINUTES_RELDIR
    if is_reparse_point(root) or not root.resolve().is_relative_to(project.resolve()):
        kept(Path("."), "linked_entry")
        return []
    return _minutes_candidates(root, _minutes_sources(root, maintenance, kept), kept)


def needs_judgement(project: Path, target: str, maintenance: Maintenance, candidates: list[Candidate]) -> bool:
    return bool(unjudged(candidates, read_store(project, target, maintenance, None)))


def minutes_need_judgement(project: Path, maintenance: Maintenance) -> bool:
    """host の判定: まだ判断していない議事録があるか（RunLog には書かない）。"""
    if not (project / MINUTES_RELDIR).is_dir():
        return False
    candidates = minutes_candidates(project, maintenance, lambda *_: None)
    return needs_judgement(project, "minutes", maintenance, candidates)


def bury_minutes(
    project: Path, log: RunLog, maintenance: Maintenance, *, limit: int, backend_name: str, dry_run: bool
) -> dict:
    """議事録を ``MAINTENANCE.md`` のフォルダへしまう。``--json`` の ``bury``。

    ``dry_run``・``limit`` 0 は LLM を呼ばない。
    """
    root = project / MINUTES_RELDIR
    report = Report(log, "minutes", dry_run)
    candidates = minutes_candidates(project, maintenance, report.kept)
    store, judged = judge(
        project, log, "minutes", maintenance, candidates, limit=limit, backend_name=backend_name, dry_run=dry_run
    )
    moves = decide(candidates, store, report)
    if moves:
        names = Counter(path.name for path in _minutes_files(root, project))
        targets = minutes_bury._correction_targets(project, log)
        ready = []
        for candidate, folder in moves:
            move = minutes_bury._file_move(root, candidate.source, Path(folder))
            if isinstance(move, str):
                report.kept(candidate.source, move)
            elif reason := minutes_bury._blocked(root, move, names=names, targets=targets):
                report.kept(candidate.source, reason)
            else:
                ready.append(move)
        if dry_run:
            for move in ready:
                report.moved(move)
        else:
            minutes_bury._apply_all(project, root, ready, report)
    return complete(log, "minutes", report, judged)


# ---------------------------------------------------------------------------
# 人向けの表示（--json と RunLog は理由の名前のまま）
# ---------------------------------------------------------------------------


def print_rejected(result: dict, kind: str, errors: Console) -> bool:
    """``MAINTENANCE.md`` が拒否されていれば理由と場所を出して ``True``。"""
    layout = result.get("maintenance")
    if not layout or layout["outcome"] != "rejected":
        return False
    errors.print(f"フォルダ構成 {layout['path']} を使えません: {layout['message']}。")
    errors.print(f"直すか、ファイルを外してから、もう一度実行してください。{kind}の整備はしませんでした。")
    return True


def print_result(result: dict, console: Console, errors: Console, *, reasons: dict[str, str] | None = None) -> bool:
    """``MAINTENANCE.md`` による判断と移動の結果を出して ``True``。日付の整理の結果なら何もせず ``False``。

    ``reasons`` は対象に固有の理由の説明（作業の ``work_bury._REASON_TEXT`` など）で、共通の説明に足す。
    """
    report = result.get("bury")
    if not report or (judged := report.get("judge")) is None:
        return False
    if report.get("layout") == "folder":
        verb = "移す予定です（何も変更していません）" if report["dry_run"] else "移しました"
        console.print(f"直置きのデータを、1 件ずつ日付と短い名前のフォルダへ{verb}。")
    else:
        verb = "振り分ける予定です（何も変更していません）" if report["dry_run"] else "振り分けました"
        console.print(f"フォルダ構成 {result['maintenance']['path']} に従って{verb}。")
    if judged["judged"]:
        console.print(
            f"振り分け先を {judged['judged']} 件判断しました（どれにも当てはまらないもの {judged['undecided']} 件）。"
        )
    for item in judged["results"]:
        if item["outcome"] == "failed":
            errors.print(f"- 振り分け先を判断できなかったもの: {item['path']}（{item['reason']}）")
    if judged["remaining"]:
        console.print(f"まだ振り分け先を判断していないもの {judged['remaining']} 件。続きは同じコマンドで行います。")
    minutes_bury.print_report(report, console, errors, reasons=REASON_TEXT | (reasons or {}))
    return True
