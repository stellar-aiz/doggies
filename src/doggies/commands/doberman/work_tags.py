"""``patrol --target work``: 各作業の ``TAG.md`` の欠けた項目を埋め、目次 ``.doggies/index/work/ALL_INDEX*.md`` を作る
（#3210・#3569。書き込みは ``work_index.py``）。

tag はドッグタグ（迷子札）。作業フォルダ 1 つごとに、これは何かを決まった項目で書いて付ける。

単位は作業フォルダ 1 つ。``3_Work/`` の直下と、日付で移した先（``YYYYMM/``・``YYYY/YYYYMM/`` の下。
``work_bury.py``、#3308）のフォルダを作業にする。直下の ``Routine/``（ルーチンの定義、#3380）は作業に
しない。作業はフォルダ名（``name``。``continues`` と作成日時は名前で決まる）と、``3_Work/`` からの場所（``place``）を
分けて持ち、``TAG.md`` の読み書きは実際の場所で行う。新しい識別子は作らない。同じ名前が別の場所にあれば、場所ごとに
別の作業になる。ドット・``_`` で始まるものは、どの深さでも単位にしない。リンク・ジャンクションは辿らない。

``TAG.md``（形式は ``domain/doberman/work_tag.py``）は作った犬（Husky、#3242）がまず書く。Doberman は、
``TAG.md`` が無い・欠けている（``summary`` が無い・空）・読めない作業だけを新しい順に ``limit``
件まで処理し、空の項目だけを埋める。値のある項目は、Husky が書いたものでも人が直したものでも書き換えない。
1 作業につきツールを持たない ``doberman-tag-work`` stage を 1 回呼び（同時に ``CONCURRENCY`` 件まで）、聞いた
項目の値だけを受け取る。LLM に渡すのは機械が作った資料（機械の項目、``TAG.md`` にすでにある値、ファイルの一覧、
テキストの冒頭の抜粋、前の作業の候補のフォルダ名）だけで、PPTX・Excel・PDF の中身は渡さない。空のフォルダ
（``TAG.md`` 以外のファイルが無い）には書かず、LLM も呼ばない。

読めない ``TAG.md`` は、元のバイト列を ``.doggies/doberman/work-tag-backups/<作業名>-<sha256 の先頭 16 桁>.md``
へ退避できてから作り直す（同じ中身は重ねて退避しない。退避に失敗したら書かない）。書く直前に ``TAG.md`` を
読み直し、読んだときと違えば書かない。``TAG.md`` の本文・既存の項目・改行は変えない。作業フォルダの中で
書くのは ``TAG.md`` だけ。1 件の失敗は理由を RunLog に残して次へ進む。値（概要など）は RunLog に残さない。
LLM を呼ぶのは confined の子の中だけ（``patrol.run_patrol`` が再実行する）。

案件の整備定義 ``.doggies/doberman/definitions/work.md``（#3255）があれば段の最初に読み、拒否されたら作業の整備
だけを止める。定義の項目は ``TAG.md`` の ``project_fields`` の下に書き、項目が欠けた作業も未整備に数える
（``summary`` があれば、欠けた案件の項目だけを聞く）。

段の順は、整備定義 → 移動（``work_bury.bury_works``。host で 1 回だけ。confined の子は host の結果を受け取る）→
走査 → 補完 → 目次。定義が拒否されたら移動もしない。``3_Work/MAINTENANCE.md``（#3574）が読めたら、移動は
``work_bury.bury_works_by_layout`` の振り分け（判断した子の中、LLM を呼ばない実行は host）になり、走査は一覧の
フォルダの中の 1 段も作業として読む。拒否されたら移動・補完・目次のどれもしない。

``scan`` は LLM を使わない。未整備の件数を数える側（``doberman sniff``）からも呼べる。
"""

from __future__ import annotations

import asyncio
import os
import re
import time
from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path
from typing import Any

from rich.console import Console

from doggies.commands.doberman import (
    bury,
    definitions,
    minutes_bury,
    patrol_sources,
    records,
    stages,
    tagging,
    work_bury,
    work_index,
    work_sources,
)
from doggies.commands.doberman import maintenance as layouts
from doggies.commands.doberman.chat_lock import SessionLockError, pinned_directory
from doggies.commands.doberman.tagging import Failed
from doggies.commands.doberman.work_bury import WORK_RELDIR, period_like
from doggies.commands.work.folders import is_work_folder
from doggies.domain.doberman import maintenance as rules
from doggies.domain.doberman import project_fields, work_tag
from doggies.domain.doberman.definition import Definition, Field
from doggies.domain.doberman.maintenance import Maintenance
from doggies.domain.doberman.work_tag import EXCERPT_BYTES, TAG_NAME, Shape, WorkTag
from doggies.paths import is_link
from doggies.services.llm.factory import resolve
from doggies.services.runlog import RunLog

BACKUP_RELDIR = Path(".doggies") / "doberman" / "work-tag-backups"
CONCURRENCY = 6  # digest にならう
HYDRATE_GLOBS = tuple(f"{WORK_RELDIR.as_posix()}/**/*{suffix}" for suffix in work_tag.EXCERPT_SUFFIXES)
_NAME = re.compile(r"[^\\/:*?\"<>|\x00-\x1f]+\.md")
_TARGET_STATES = ("incomplete", "broken")


def _md_name(name: str) -> None:
    """``<作業名>.md``（日本語可。退避の名前と作業名の検査）だけを通す。一時ファイルは ``records`` の短い名前。"""
    if not _NAME.fullmatch(name) or name.startswith(".") or name.removesuffix(".md").endswith((".", " ")):
        raise records.JournalError("invalid_filename")


@dataclass(frozen=True)
class Work:
    name: str  # 作業フォルダ名
    place: str  # 3_Work/ からの場所（``<名前>``・``YYYYMM/<名前>``・``YYYY/YYYYMM/<名前>``）
    entries: tuple[tuple[str, int], ...]  # (作業からの相対パス, バイト数)。TAG.md は含めない
    shape: Shape
    tag: WorkTag | None  # TAG.md の状態。無ければ None
    raw: bytes | None  # 読んだときの TAG.md のバイト列
    path_problem: str | None = None  # TAG.md（読めないものは退避先も）を書けない理由（``path_too_long``、#3255）

    limit_reached: bool = False

    @property
    def state(self) -> str:
        """``empty``（書かない）/ ``complete`` / ``incomplete`` / ``broken`` / ``unsupported``（書き換えない）。"""
        if not self.entries:
            return "empty"
        if self.path_problem:
            return "unsupported"
        return self.tag.state if self.tag is not None else "incomplete"


@dataclass(frozen=True)
class Scan:
    works: list[Work]  # 新しい順
    unsupported: list[dict]  # {"path": 3_Work/ からの場所, "reason": 理由の名前}

    @property
    def incomplete(self) -> list[Work]:
        """処理する（TAG.md が無い・欠けている・読めない）作業。"""
        return [work for work in self.works if work.state in _TARGET_STATES]

    def count(self, state: str) -> int:
        return sum(work.state == state for work in self.works)

    @property
    def complete(self) -> int:
        return self.count("complete")

    @property
    def fields_missing(self) -> int:
        """読める ``TAG.md`` に、整備定義の項目が欠けている作業の数（``incomplete`` の内数、#3255）。"""
        return sum(t.state == "incomplete" and bool(t.tag and t.tag.missing_fields) for t in self.works)

    @property
    def invalid(self) -> list[dict]:
        return [{"path": t.place, "fields": list(t.tag.invalid)} for t in self.works if t.tag and t.tag.invalid]


def _newest_first(works: list[Work]) -> list[Work]:
    ordered = sorted(works, key=lambda t: (t.name, t.place))
    return sorted(ordered, key=lambda t: t.shape.created_at or "", reverse=True)


def _work(project: Path, place: str, fields: tuple[Field, ...] = ()) -> Work:
    name = place.rsplit("/", 1)[-1]
    _md_name(f"{name}.md")
    source = work_sources.read(project, place, fields)
    tag = work_tag.read_tag(source.raw, fields) if source.raw is not None else None
    return Work(name, place, source.entries, source.shape, tag, source.raw, limit_reached=source.limit_reached)


def _places(root: Path, unsupported: list[dict], layout: Maintenance | None = None) -> list[str]:
    """作業の場所（``3_Work/`` からの相対）。リンクと読めない月・年のフォルダは ``unsupported`` に残す。

    ``YYYYMM/`` と ``YYYY/YYYYMM/`` は月・年のフォルダとして降り、その中のフォルダを作業とする（移動の規則、
    ``work_bury.py``）。月・年の形の名前でも、``is_work_folder`` に当たるものは作業として扱い、中へ降りない。
    月・年のフォルダ自体は作業にしない。ドット・``_`` で始まるものは、どの深さでも除く。``3_Work/`` 直下の
    ``Routine/``（ルーチンの定義の置き場、#3380）は中へ降りずに除く（除いたことは移動の段が ``work_bury_kept`` の
    理由 ``routine_definitions`` で残す）。

    ``layout``（``3_Work/MAINTENANCE.md``、#3574）があれば、``3_Work/`` 直下の一覧の名前のフォルダは作業にせず、
    その中の 1 段のフォルダを作業とする（月・年のフォルダは探さない）。
    """
    found: list[str] = []

    def visit(directory: Path, prefix: str, *, months: bool, years: bool, top: bool = False) -> None:
        for child in sorted(directory.iterdir(), key=lambda p: p.name):
            place = f"{prefix}{child.name}"
            if child.name.startswith((".", "_")) or place == work_bury.ROUTINE_DIRNAME:
                continue
            if is_link(child):
                unsupported.append({"path": place, "reason": "link"})
                continue
            if not child.is_dir():
                continue
            if top and layout is not None and rules.listed(layout, child.name):
                try:
                    visit(child, f"{place}/", months=False, years=False)
                except OSError:
                    unsupported.append({"path": place, "reason": "unreadable"})
                continue
            period = (months or years) and period_like(child.name) and not is_work_folder(child)
            month = period and months and minutes_bury._folder_month(child.name) is not None
            year = period and years and bool(minutes_bury._YEAR.fullmatch(child.name))
            if not (month or year):
                found.append(place)
                continue
            try:
                # 月のフォルダの中は作業だけ、年のフォルダの中は月のフォルダだけを降りる。
                visit(child, f"{place}/", months=year, years=False)
            except OSError:
                unsupported.append({"path": place, "reason": "unreadable"})

    visit(root, "", months=True, years=True, top=True)
    return found


def _writable(project: Path, work: Work) -> Work:
    """書く必要のある作業で、``TAG.md``（読めないものは退避先も）のパスが上限を超えるなら扱えないものにする。

    LLM を呼ぶ前に分かるので、呼んでから書けずに終わることをなくす（#3255）。整備定義の項目だけが欠けた作業も
    ``TAG.md`` を置き換えるので、同じ判定を通る。
    """
    if work.state not in _TARGET_STATES:
        return work
    places = [(project / WORK_RELDIR / work.place, TAG_NAME)]
    if work.state == "broken":
        places.append((project / BACKUP_RELDIR, f"{work.name}-{'0' * 16}.md"))
    if all(records.fits(directory, name) for directory, name in places):
        return work
    return replace(work, path_problem=records.PATH_TOO_LONG)


def scan(
    project: Path, log: RunLog | None = None, fields: tuple[Field, ...] = (), layout: Maintenance | None = None
) -> Scan:
    """作業を走査して ``TAG.md`` の状態を決める（LLM 不使用）。``log`` があれば扱えないものを残す。

    ``fields`` は案件の整備定義の項目（#3255）。``layout`` は ``3_Work/MAINTENANCE.md``（#3574、``_places``）。
    """
    root = project / WORK_RELDIR
    works: list[Work] = []
    unsupported: list[dict] = []
    for place in _places(root, unsupported, layout) if root.is_dir() else []:
        try:
            work = _work(project, place, fields)
            works.append(work)
            if work.state in _TARGET_STATES and work.limit_reached:
                work_sources.log_limit(place, len(work.entries), log)
        except records.JournalError as exc:
            unsupported.append(
                {"path": place, "reason": "invalid_name" if str(exc) == "invalid_filename" else "unsafe_tag"}
            )
        except (OSError, SessionLockError):
            unsupported.append({"path": place, "reason": "unreadable"})
    works = _newest_first([_writable(project, work) for work in works])
    unsupported += [
        {"path": t.place, "reason": t.path_problem or (t.tag.reason if t.tag else None)}
        for t in works
        if t.state == "unsupported"
    ]
    found = Scan(works, unsupported)
    if log is not None:
        for item in unsupported:
            log.event_sync(
                "work_tag_unsupported", stage="patrol", level="warning", file=item["path"], reason=item["reason"]
            )
        for item in found.invalid:
            log.event_sync(
                "work_tag_value_invalid", stage="patrol", level="warning", file=item["path"], fields=item["fields"]
            )
    return found


def needs_llm(project: Path, limit: int, fields: tuple[Field, ...] = (), layout: Maintenance | None = None) -> bool:
    """LLM を呼ぶ（= confined で再実行する）か。"""
    if limit <= 0 or not (project / WORK_RELDIR).is_dir():
        return False
    return bool(scan(project, fields=fields, layout=layout).incomplete)


def _excerpts(project: Path, work: Work) -> tuple[list[tuple[str, str, bool]], list[str]]:
    """抜粋 ``(相対パス, 文字, 途中で切ったか)`` と、読めなかった・UTF-8 でなかったファイル。"""
    excerpts, skipped = [], []
    for rel in work_tag.excerpt_paths(list(work.entries), work.shape):
        try:
            with (project / WORK_RELDIR / work.place / rel).open("rb") as stream:
                data = stream.read(EXCERPT_BYTES + 1)
        except OSError:
            skipped.append(rel)
            continue
        truncated = len(data) > EXCERPT_BYTES
        if (text := work_tag.excerpt_text(data[:EXCERPT_BYTES], truncated)) is None:
            skipped.append(rel)
            continue
        excerpts.append((rel, text, truncated))
    return excerpts, skipped


async def _ask_values(
    project: Path,
    work: Work,
    target: WorkTag,
    candidates: list[str],
    backend_name: str,
    gate: asyncio.Semaphore,
    log: RunLog,
    definition: Definition | None = None,
) -> dict | None:
    """LLM に聞いた値。大きすぎて LLM に渡さなかったら ``None``。

    聞くのは欠けた項目だけ（``summary`` があれば、欠けた案件の項目だけ。``continues`` は聞かない）。
    大きさの上限は資料の部分だけで比べ、案件の定義の節は別枠にする（#3255）。
    """
    excerpts, skipped = _excerpts(project, work)
    keys = target.missing + target.missing_fields
    fields = definition.fields if definition else ()
    prompt = work_tag.build_prompt(
        work.name,
        work.shape,
        list(work.entries),
        excerpts,
        target.values,
        candidates,
        keys,
        definition,
        limit_reached=work.limit_reached,
    )
    section = len(project_fields.prompt_section(definition).encode("utf-8"))
    size = len(prompt.encode("utf-8")) - section
    if size > work_tag.MAX_INPUT_BYTES:
        return None
    async with gate:
        await log.event(
            "work_tag_started",
            stage="patrol",
            file=work.place,
            input_bytes=size,
            definition_bytes=section,
            listed_files=len(work.entries),
            excerpts=len(excerpts),
            candidates=len(candidates),
            skipped=skipped,
        )
        schema = work_tag.output_schema(keys, fields)
        turn = await tagging.call(
            tagging.ask(
                resolve, stages.DOBERMAN_TAG_WORK, schema, prompt,
                project=project, backend_name=backend_name, log=log, stage="patrol",
            )
        )  # fmt: skip
    answers, keyword = work_tag.check_output(tagging.structured(turn), keys, set(candidates), fields)
    if keyword == "continues_not_in_list":
        raise Failed(keyword)
    if answers is None:
        raise Failed("invalid_output", detail=keyword)
    return answers


def _back_up(project: Path, work: Work) -> str:
    """読めない ``TAG.md`` の元のバイト列を退避し、退避先のファイル名を返す。同じ中身がすでにあれば重ねない。"""
    assert work.raw is not None
    name = f"{work.name}-{sha256(work.raw).hexdigest()[:16]}.md"
    with pinned_directory(project, BACKUP_RELDIR, create=True) as (directory, dir_fd):
        if (kept := records.read_optional(directory, dir_fd, name, check=_md_name)) is not None:
            if kept != work.raw:
                raise Failed("backup_mismatch")
            return name
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        with os.fdopen(records._open_file(directory, dir_fd, name, flags, check=_md_name), "wb") as stream:
            stream.write(work.raw)
            stream.flush()
            os.fsync(stream.fileno())
        if records.read_optional(directory, dir_fd, name, check=_md_name) != work.raw:
            raise Failed("backup_mismatch")
    return name


def _write(project: Path, work: Work, target: WorkTag, values: dict, fields: tuple[Field, ...] = ()) -> str | None:
    """``TAG.md`` が読んだときのままなら書く。書けたら ``None``、書かなかったらその理由の名前。"""
    base = None if work.state == "broken" else work.raw
    data = work_tag.compose(base, target, values)
    if problem := work_tag.check_composed(base, target, data, fields):
        raise Failed("compose_failed", detail=problem)
    with pinned_directory(project, WORK_RELDIR / work.place) as (directory, dir_fd):
        if records.read_optional(directory, dir_fd, TAG_NAME) != work.raw:
            return "tag_changed"
        records.replace_file(directory, dir_fd, TAG_NAME, data)
        if records.read_optional(directory, dir_fd, TAG_NAME) != data:
            raise Failed("verify_mismatch")
    return None


def _safe(action, *args):  # noqa: ANN001, ANN202 - 書き込みの OSError を 1 件の失敗にする
    try:
        return action(*args)
    except OSError as exc:
        winerror = getattr(exc, "winerror", None)
        raise Failed("write_failed", detail=type(exc).__name__, errno=exc.errno, winerror=winerror) from exc
    except (SessionLockError, records.JournalError) as exc:
        raise Failed("write_failed", detail=str(exc)) from exc


async def _tag_one(
    project: Path,
    work: Work,
    candidates: list[str],
    backend_name: str,
    gate: asyncio.Semaphore,
    log: RunLog,
    definition: Definition | None = None,
) -> dict:
    """1 作業を処理して結果を返す。失敗は ``failed`` として返し、例外にしない（中断だけは伝える）。"""
    fields = definition.fields if definition else ()
    broken = work.tag.reason if work.state == "broken" and work.tag else None
    target = work_tag.read_tag(None, fields) if broken or work.tag is None else work.tag
    prefix = f"{project_fields.KEY}."
    result: dict = {
        "path": work.place,
        "outcome": "written",
        # ``new``（TAG.md が無い・読めないので作る。読めないものは退避して作り直す）/ ``fill``（既存の TAG.md に、
        # 欠けた項目だけを書き足す。概要か案件の項目か、を問わない）。データの mode と同じ名前（#3295）。
        "mode": "new" if broken or work.tag is None else "fill",
        "reason": None,
        "asked": list(target.missing) + [prefix + name for name in target.missing_fields],
        "present": list(target.values),
        "backup": None,
        "broken": broken,
    }
    started = time.monotonic()
    try:
        values = await _ask_values(project, work, target, candidates, backend_name, gate, log, definition)
        if values is None:
            await log.event("work_tag_skipped", stage="patrol", level="warning", file=work.place, reason="too_large")
            return result | {"outcome": "skipped", "reason": "too_large", "asked": []}
        if broken:
            result["backup"] = _safe(_back_up, project, work)
            await log.event(
                "work_tag_backed_up",
                stage="patrol",
                level="warning",
                file=work.place,
                reason=broken,
                backup=f"{BACKUP_RELDIR.as_posix()}/{result['backup']}",
            )
        skipped = _safe(_write, project, work, target, values, fields)
    except Failed as failure:
        await log.event(
            "work_tag_failed", stage="patrol", level="error", file=work.place, reason=failure.reason, **failure.fields
        )
        return result | {"outcome": "failed", "reason": failure.reason, "detail": failure.fields.get("detail")}
    if skipped is not None:
        await log.event("work_tag_changed", stage="patrol", level="warning", file=work.place, reason=skipped)
        return result | {"outcome": "changed", "reason": skipped}
    await log.event(
        "work_tagged",
        stage="patrol",
        file=work.place,
        mode=result["mode"],
        asked=result["asked"],
        present=result["present"],
        broken=broken,
        elapsed_ms=int((time.monotonic() - started) * 1000),
    )
    return result


async def _tag(
    project: Path, found: Scan, selected: list[Work], backend_name: str, log: RunLog, definition: Definition | None
) -> list[dict]:
    gate = asyncio.Semaphore(CONCURRENCY)
    # 同じ名前が別の場所にあっても、前の作業の候補（フォルダ名）は 1 つにする。
    dated = list(dict.fromkeys((work.name, work.shape.created_at) for work in found.works))
    calls = []
    for work in selected:
        candidates = work_tag.continues_candidates(work.name, work.shape.created_at, dated)
        shortlist = candidates[: work_tag.MAX_OTHER_WORKS]
        coroutine = _tag_one(project, work, shortlist, backend_name, gate, log, definition)
        calls.append(asyncio.create_task(coroutine))
    return await tagging.settle(calls, [work.place for work in selected], log, failed_event="work_tag_failed")


def counts(found: Scan) -> dict[str, Any]:
    """未整備（読めないものを含む）・読めない・整備済み・空の作業の数。``patrol`` と ``sniff`` が同じものを使う。"""
    return {
        "incomplete": len(found.incomplete),
        "broken": found.count("broken"),
        "fields_missing": found.fields_missing,
        "complete": found.complete,
        "empty": found.count("empty"),
    }


def _scanned(found: Scan, log: RunLog, *, selected: int, limit: int) -> dict[str, Any]:
    scanned = counts(found)
    log.event_sync(
        "work_tag_scanned",
        stage="patrol",
        works=len(found.works),
        **scanned,
        unsupported=len(found.unsupported),
        selected=selected,
        limit=limit,
    )
    return scanned | {"unsupported": found.unsupported, "invalid": found.invalid}


def run_tags(
    project: Path,
    log: RunLog,
    *,
    limit: int,
    backend_name: str,
    definition: Definition | None = None,
    layout: Maintenance | None = None,
) -> dict:
    """``TAG.md`` が無い・欠けた・読めない作業を新しい順に ``limit`` 件まで処理し、``--json`` の ``tag`` を返す。

    ``definition`` は検証済みの整備定義（無ければ ``None``）。定義の項目が欠けた作業も処理する。
    """
    found = scan(project, log, definition.fields if definition else (), layout)
    targets = found.incomplete
    selected = tagging.untried(targets, "work_tag", lambda work: work.place)[:limit]
    scanned = _scanned(found, log, selected=len(selected), limit=limit)
    results = asyncio.run(_tag(project, found, selected, backend_name, log, definition)) if selected else []
    outcomes = [item["outcome"] for item in results]
    counts: dict[str, Any] = {
        "processed": len(results),
        "written": outcomes.count("written"),
        # written のうち、既存の TAG.md に欠けた項目を書き足した件数（データの filled と同じ名前、#3295）
        "filled": sum(item["outcome"] == "written" and item["mode"] == "fill" for item in results),
        "changed": outcomes.count("changed"),
        "skipped": outcomes.count("skipped"),
        "failed": outcomes.count("failed"),
        "remaining": len(targets) - outcomes.count("written"),
    }
    backed_up = [{"path": item["path"], "backup": item["backup"], "reason": item["broken"]} for item in results]
    backed_up = [item for item in backed_up if item["backup"]]
    log.event_sync("work_tag_settled", stage="patrol", **counts, backed_up=len(backed_up))
    if counts["failed"]:
        log.mark_failed("work_tag_failed", count=counts["failed"])
    return {
        "outcome": "processed" if selected else ("limit_zero" if targets else "nothing_to_do"),
        "limit": limit,
        **scanned,
        **counts,
        "backed_up": backed_up,
        "backup_dir": BACKUP_RELDIR.as_posix(),
        "results": results,
    }


def _regenerate_index(
    project: Path, log: RunLog, fields: tuple[Field, ...] = (), layout: Maintenance | None = None
) -> dict:
    patrol_sources.observe(project, "work")
    found = scan(project, fields=fields, layout=layout)
    log.event_sync(
        "work_index_scanned",
        stage="patrol",
        works=len(found.works),
        complete=found.complete,
        incomplete=len(found.incomplete),
    )
    return work_index.regenerate_index(project, found, log, fields)


def _nothing(outcome: str, limit: int) -> dict:
    """走査しなかった実行の ``tag``（``work_dir_missing``・``definition_rejected``）。"""
    zero = dict.fromkeys(("processed", "written", "filled", "changed", "skipped", "failed"), 0)
    counts = dict.fromkeys(("incomplete", "broken", "fields_missing", "complete", "empty", "remaining"), 0)
    tag = {"outcome": outcome, "limit": limit, **counts, **zero, "unsupported": [], "invalid": []}
    return tag | {"backed_up": [], "backup_dir": BACKUP_RELDIR.as_posix(), "results": []}


def patrol_work(
    project: Path,
    log: RunLog,
    *,
    limit: int,
    backend_name: str,
    dry_run: bool = False,
    bury_run: str | None = None,
    steps: frozenset[str] = frozenset({"bury", "tag"}),
    judge_limit: int | None = None,
) -> dict:
    """``patrol --target work`` の段: 整備定義 → フォルダ構成 → 移動 → ``TAG.md`` の補完 → 目次。

    ``dry_run`` なら何も変えない。

    案件の整備定義 ``.doggies/doberman/definitions/work.md``（#3255）は段の最初に読む。拒否されたら
    （``--dry-run`` でも）移動せず、LLM を呼ばず、``TAG.md`` も目次も書かない（``tag.outcome`` は
    ``definition_rejected``、終了コード 1）。``bury_run`` は host が移動を済ませた実行の run_id（confined の子だけ）。
    結果の ``bury`` は移動の結果（議事録の ``bury`` と同じ形）。``steps`` は行う段（``tag``・``bury`` だけの実行、
    #3399）。行わない段は呼ばない（結果から落とすのは ``patrol.run_patrol``）。

    フォルダ構成 ``3_Work/MAINTENANCE.md``（#3574）は整備定義の次に読む。拒否されたら議事録と同じく移動・補完・目次の
    どれもしない（``maintenance_rejected``）。読めたら日付の移動の代わりに ``work_bury.bury_works_by_layout`` で
    振り分け（判断は ``judge_limit`` 件まで。``None`` なら ``limit``）、走査は一覧のフォルダの中も読む。段の順は同じ。
    """
    index: dict = {"path": work_index.INDEX_PATH}
    loaded = definitions.load(project, "work", log, reserved=work_tag.RESERVED_NAMES)
    summary = {"definition": loaded.summary()}
    if loaded.rejection is not None:
        # 子で拒否したとき（host が読んだ後に書き換えられた）も、host がした移動の結果は載せる。
        moved = work_bury.carried(project, log, bury_run) if bury_run else minutes_bury.empty_report(dry_run=dry_run)
        skipped = {"outcome": "skipped", "reason": "definition_rejected", "works": 0}
        return summary | {"bury": moved, "tag": _nothing("definition_rejected", limit), "index": index | skipped}
    found_layout = layouts.load(project, "work", log)
    if found_layout.outcome != "absent":
        summary |= {"maintenance": found_layout.summary()}
    if found_layout.rejection is not None:
        moved = work_bury.carried(project, log, bury_run) if bury_run else minutes_bury.empty_report(dry_run=dry_run)
        skipped = {"outcome": "skipped", "reason": "maintenance_rejected", "works": 0}
        return summary | {"bury": moved, "tag": _nothing("maintenance_rejected", limit), "index": index | skipped}
    layout = found_layout.classifier  # 一覧の無い organize: month は日付の整理（#3613）
    # 移動は走査より前（補完と目次は移動後の場所で動く）。host が済ませていれば、その結果を載せる。
    judge = limit if judge_limit is None else judge_limit
    moved = (
        work_bury.run(
            project, log, layout, judge_limit=judge, backend_name=backend_name, dry_run=dry_run, bury_run=bury_run
        )
        if "bury" in steps
        else None
    )
    result = summary | ({"bury": moved} if moved is not None else {})
    zero = dict.fromkeys(("processed", "written", "filled", "changed", "skipped", "failed"), 0)
    if dry_run:
        # bury だけの実行は件数（目次の works）だけを数え、TAG.md の走査のイベントは残さない。
        found = scan(project, log if "tag" in steps else None, loaded.fields, layout)
        if "tag" in steps:
            scanned = _scanned(found, log, selected=0, limit=limit)
            tag = {"outcome": "dry_run", "limit": limit, **scanned, **zero, "remaining": scanned["incomplete"]}
            result["tag"] = tag | {"backed_up": [], "backup_dir": BACKUP_RELDIR.as_posix(), "results": []}
        dry = {"outcome": "dry_run", "reason": None, "works": len(found.works)}
        return result | {"index": index | dry}
    if not (project / WORK_RELDIR).is_dir():
        missing = {"outcome": "work_dir_missing", "reason": None, "works": 0}
        if (project / work_index.INDEX_PATH).is_file():
            missing = _regenerate_index(project, log, loaded.fields, layout)
        else:
            log.event_sync("work_index_written", stage="patrol", outcome="work_dir_missing", listed=0)
        return result | {"tag": _nothing("work_dir_missing", limit), "index": index | missing}
    if "tag" in steps:
        result["tag"] = run_tags(
            project, log, limit=limit, backend_name=backend_name, definition=loaded.definition, layout=layout
        )
    return result | {"index": index | _regenerate_index(project, log, loaded.fields, layout)}


#: 利用者に見せる理由の説明。``--json`` と RunLog は名前のまま出し、人向けの表示はこの表だけから説明を引く
#: （対応の無い名前はそのまま出す）。読めない ``TAG.md`` の理由（``work_tag.read_tag``）は全部この表に載せる（#3257）。
_REASONS = {
    "call_failed": "LLM を呼び出せませんでした",
    **tagging.REASON_TEXT,
    "invalid_output": "LLM の応答が決まった形ではありませんでした",
    "continues_not_in_list": "前の作業として、候補に無い名前が返りました",
    "write_failed": "TAG.md を書き込めませんでした",
    "compose_failed": "TAG.md を組み立てられませんでした",
    "verify_mismatch": "書いた TAG.md を読み直すと内容が違いました",
    "backup_mismatch": "読めない TAG.md を退避できませんでした",
    "unexpected_error": "想定外のエラーが起きました",
    "tag_changed": "実行中に TAG.md が書き換えられました",
    "too_large": "資料が大きすぎるので LLM には渡しませんでした",
    "link": "リンク・ジャンクションなので辿りません",
    "invalid_name": "フォルダ名に使えない文字があります",
    "unreadable": "フォルダを読めません",
    "unsafe_tag": "TAG.md がリンクなどの安全でない形です",
    "empty_value_form": "TAG.md の空の項目の書き方を読み取れません。値を書くか、その行を消してください",
    "not_utf8": "UTF-8 ではありませんでした",
    "invalid_frontmatter": "先頭の --- で囲んだ項目の形が壊れていました",
    "invalid_yaml": "先頭の --- で囲んだ項目を YAML として読めませんでした",
    "not_mapping": "項目が「名前: 値」の形ではありませんでした",
    "project_fields_inline": "TAG.md の project_fields が 1 行で書かれているので、案件の項目を書き足せません",
    "project_fields_not_mapping": "TAG.md の project_fields が「名前: 値」の形ではないので、案件の項目を書き足せません",
    records.PATH_TOO_LONG: (
        "TAG.md を書く場所のパスが長すぎます。Windows の 260 文字の上限を超えています。"
        "プロジェクトを浅い場所へ移してください"
    ),
}


def _why(reason: str | None) -> str:
    return _REASONS.get(reason or "", reason or "")


def print_result(result: dict, console: Console, errors: Console) -> None:
    """人向けの表示（``--json`` なし）。行わなかった段（``tag``・``bury`` だけの実行で無いキー）は表示しない。"""
    tag, index = result.get("tag"), result["index"]
    if (definition := result["definition"])["outcome"] == "rejected":
        errors.print(f"整備定義 {definition['path']} を使えません: {definition['message']}。")
        errors.print("直すか、ファイルを外してから、もう一度実行してください。作業の整備はしませんでした。")
        return
    if bury.print_rejected(result, "作業", errors):
        return
    if "bury" in result and not bury.print_result(result, console, errors, reasons=work_bury._REASON_TEXT):
        work_bury.print_report(result["bury"], console, errors)
    if index["outcome"] == "dry_run":
        if tag is None:
            console.print("何も変更していません（--dry-run）。")
            return
        console.print(
            f"何も変更していません（--dry-run）。LLM も呼んでいません（TAG.md の未整備 {tag['incomplete']} 件"
            f"（うち読めないもの {tag['broken']} 件）、整備済み {tag['complete']} 件）。"
        )
        _print_items(tag, console, errors)
        return
    if tag is not None:
        _print_tag(tag, console, errors)
    messages = {
        "written": f"目次を書き込みました: {index['path']}（{index.get('works', 0)} 件、{index.get('pages', 1)} 枚）",
        "unchanged": f"目次は最新です（変化なし、{index.get('works', 0)} 件）: {index['path']}",
        "work_dir_missing": f"{WORK_RELDIR.as_posix()} がありません。目次は作りませんでした。",
        "refused_unmarked": (
            f"{index['path'].rsplit('/', 1)[0]} に doggies が作ったものではないファイルがあるので、書きませんでした。"
        ),
        "write_failed": f"{index['path']} を書き込めませんでした（{index['reason']}）。元の内容は残っています。",
    }
    (errors if index["outcome"] in work_index.FAILED else console).print(messages[index["outcome"]])
    if message := records.legacy_message(index, work_index.LEGACY):
        console.print(message)


def _print_tag(tag: dict, console: Console, errors: Console) -> None:
    """``TAG.md`` の補完の結果（``--dry-run`` でない実行）。"""
    if tag["outcome"] == "nothing_to_do":
        console.print("TAG.md を作る・埋める必要のある作業はありません。")
    elif tag["outcome"] == "limit_zero":
        console.print(
            f"--limit 0 のため、LLM を使った TAG.md の補完はしませんでした（未整備 {tag['incomplete']} 件）。"
        )
    elif tag["outcome"] == "processed" and (filled := tag["filled"]):
        # 作った件数と、既存の TAG.md に欠けた項目を書き足した件数を分けて出す（データと同じ形、#3295）
        console.print(
            f"作業の TAG.md を整備しました: {tag['processed']} 件を処理し、TAG.md を {tag['written'] - filled} 件"
            f"作り、既存の {filled} 件に欠けた項目を書き足しました（残り {tag['remaining']} 件）。"
        )
    elif tag["outcome"] == "processed":
        console.print(
            f"作業の TAG.md を補いました: {tag['processed']} 件を処理し、{tag['written']} 件を書きました"
            f"（残り {tag['remaining']} 件）。"
        )
    if tag["outcome"] == "processed" and tag["remaining"]:
        console.print("続きは同じコマンドをもう一度実行してください。")
    if tag["backed_up"]:
        console.print(
            f"読めなかった TAG.md を退避して作り直しました: {len(tag['backed_up'])} 件（退避先: {tag['backup_dir']}/）"
        )
    _print_items(tag, console, errors)


def _print_items(tag: dict, console: Console, errors: Console) -> None:
    """作業ごとの、失敗・見送り・退避と、扱えないもの・決まりに合わない値。"""
    for item in tag["results"]:
        if item["outcome"] == "failed":
            errors.print(f"- TAG.md を補えなかった作業: {item['path']}（{_why(item['reason'])}）")
        elif item["outcome"] in ("changed", "skipped"):
            console.print(f"- 書かなかった作業: {item['path']}（{_why(item['reason'])}）")
        if item["backup"]:
            console.print(f"  - 元の TAG.md（{_why(item['broken'])}）の退避先: {tag['backup_dir']}/{item['backup']}")
    for item in tag["unsupported"]:
        console.print(f"- TAG.md を扱えない作業: {item['path']}（{_why(item['reason'])}）")
    for item in tag["invalid"]:
        fields = ", ".join(item["fields"])
        console.print(f"- TAG.md の値が決まりに合わない作業（書き換えていません）: {item['path']}（{fields}）")
