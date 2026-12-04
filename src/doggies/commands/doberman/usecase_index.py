"""ユースケースの目次 ``.doggies/index/{usecase}_INDEX*.md`` を書く（LLM 不使用、#3351）。

定義 ``.doggies/doberman/definitions/usecases/*.md`` を読み、``domain/doberman/usecase_index.py`` が組み立てたページを、
データの目次と同じ規則（``records.write_pages``。印の無い同じ名前のファイルは置き換えも削除もしない）で書く。
どの対象（データ・議事録・作業）の整備でも、その対象の目次を書いた後に ``patrol.patrol_target`` から呼ぶ（#3572）。

- 当てる相手（``targets``）は、通った定義の条件に出てくる対象だけを走査して作る（データだけの定義なら議事録・作業は
  読まない）。並びはデータ・議事録・作業の順で、各対象の中はその ``ALL_INDEX`` の行の順
- 議事録・作業の行は整備定義の項目で変わるので、その整備定義が拒まれている対象は使えないとし、その対象を条件に持つ
  目次は変えない（``skipped``・``target_unavailable``）。データの行と当てる値は整備定義に依らない

- 定義のフォルダが無ければ、定義が全部消えたとみなす。フォルダを掴めない・読めないときは何も書かず、何も消さない
- 拒んだ定義の目次は変えない。ほかの定義は続ける。終了コードは変えない（失敗は RunLog と表示に出す）
- 定義の無い目次は、生成の印があり、frontmatter の ``usecase`` がファイルの名前と同じものだけを消す。
  ``.doggies/index/`` の直下のほかのファイルとサブフォルダには触れない

RunLog: ``usecase_definition_rejected``・``usecase_index_written``・``usecase_index_removed``・
``usecase_index_settled``。名前・件数・理由の名前だけを残し、説明・言葉・案内は残さない。使えない名前の定義は名前も残さない。
``usecase_index_settled`` には走査した対象・使えなかった対象の名前、対象ごとの相手の数、要した時間も残す。
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from functools import partial
from hashlib import sha256
from pathlib import Path

from rich.console import Console

from doggies.commands.doberman import (
    data_index,
    data_scan,
    definitions,
    minutes_index,
    records,
    work_index,
    work_tags,
)
from doggies.commands.doberman.chat_lock import SessionLockError, pinned_directory
from doggies.commands.doberman.definitions import DEFINITIONS_RELDIR
from doggies.domain.doberman import data_index as data_paging
from doggies.domain.doberman import definition, minutes_tag, work_tag
from doggies.domain.doberman import minutes_index as minutes_paging
from doggies.domain.doberman import usecase_index as usecase
from doggies.domain.doberman import work_index as work_paging
from doggies.domain.doberman.definition import Rejection
from doggies.services.runlog import RunLog

USECASES_RELDIR = DEFINITIONS_RELDIR / "usecases"
INDEX_RELDIR = Path(data_paging.RELDIR).parent
_FAILED = ("refused_unmarked", "write_failed")


def _read_one(directory: Path, dir_fd: int, name: str) -> bytes | Rejection:
    try:
        with os.fdopen(records._open_file(directory, dir_fd, name, os.O_RDONLY), "rb") as stream:
            return stream.read(definition.MAX_FILE_BYTES + 1)
    except records.JournalError:
        return Rejection("unsafe_entry")
    except OSError:
        return Rejection("unreadable")


def definition_names(names: list[str]) -> list[str]:
    """フォルダの中の名前のうち、定義として数えるもの（``.md`` で、ドットで始まらない）の名前を、``.md`` を除いて。"""
    return [name[:-3] for name in sorted(names) if name.endswith(".md") and not name.startswith(".")]


def _read_definitions(project: Path) -> tuple[str, list[tuple[str, bytes | Rejection]], int]:
    """``(absent / loaded / unreadable, [(名前, バイト列か拒否)], 数えなかったファイルの数)``。"""
    try:
        with pinned_directory(project, USECASES_RELDIR) as (directory, dir_fd):
            names = os.listdir(directory)
            stems = definition_names(names)
            found = [
                (stem, rejection or _read_one(directory, dir_fd, f"{stem}.md"))
                for stem, rejection in usecase.screen(stems)
            ]
    except FileNotFoundError:
        return "absent", [], 0
    except (OSError, SessionLockError, records.JournalError):
        return "unreadable", [], 0
    return "loaded", found, len(names) - len(stems)


def write_index(project: Path, log: RunLog, parsed: usecase.Usecase, hits: list[usecase.Candidate], stage: str) -> dict:
    """定義 1 つの目次を書く。整備（``regenerate``）と会話の道具（``usecase_files``、#3537）が同じ関数で書く。"""
    pages = usecase.render_pages(parsed, hits)

    def removed(name: str) -> None:
        log.event_sync(
            "usecase_index_removed", stage=stage, usecase=parsed.name, reason="page_gone",
            file=(INDEX_RELDIR / name).as_posix(),
        )  # fmt: skip

    entry = {"usecase": parsed.name, "outcome": None, "reason": None, "hits": len(hits), "pages": len(pages)}
    name_of = partial(usecase.page_name, parsed.name)
    pattern = usecase.page_pattern(parsed.name)
    written = records.write_pages(project, INDEX_RELDIR, pages, name_of, pattern, removed)
    entry |= {"outcome": written.outcome, "reason": written.reason}
    log.event_sync(
        "usecase_index_written",
        stage=stage,
        level="error" if entry["outcome"] in _FAILED else "info",
        **entry,
        bytes=sum(len(page) for page in pages),
        **written.failure,
    )
    return entry


def log_rejected(log: RunLog, name: str, found: bytes | Rejection, rejection: Rejection, stage: str) -> dict:
    shown = name if usecase.NAME.fullmatch(name) else None
    data = found if isinstance(found, bytes) else b""
    log.event_sync(
        "usecase_definition_rejected",
        stage=stage,
        level="error",
        usecase=shown,
        reason=rejection.reason,
        keyword=rejection.keyword,
        location=rejection.location,
        sha256=sha256(data).hexdigest() if data else None,
        bytes=len(data),
    )
    return {"usecase": name, "outcome": "rejected", "reason": rejection.reason, "message": usecase.describe(rejection)}


def remove_orphans(project: Path, log: RunLog, keep: set[str], stage: str) -> list[str]:
    """定義の無い目次（生成の印と ``usecase`` の行があるものだけ）を消す。消したファイルのパス。"""
    removed: list[str] = []
    try:
        with pinned_directory(project, INDEX_RELDIR) as (directory, dir_fd):
            for name in sorted(os.listdir(directory)):
                match = usecase.PAGE.fullmatch(name)
                if match is None or match[1].casefold() in keep:
                    continue
                current = records._read_optional(directory, dir_fd, name)
                if current is None or not usecase.is_index_of(current.decode("utf-8", errors="replace"), match[1]):
                    continue
                records.unlink(directory, dir_fd, name)
                path = (INDEX_RELDIR / name).as_posix()
                log.event_sync(
                    "usecase_index_removed", stage=stage, usecase=match[1], reason="definition_gone", file=path
                )
                removed.append(path)
    except FileNotFoundError:
        return removed
    return removed


@dataclass
class Targets:
    """当てる相手（データ・議事録・作業の順）と、走査した・使えなかった対象。"""

    candidates: list[usecase.Candidate] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)  # 走査した対象 → 相手の数
    unavailable: dict[str, str] = field(default_factory=dict)  # 使えなかった対象 → 理由の名前
    untagged: int | None = None  # タグの無い・読めないデータのフォルダの数（データを走査したときだけ）


def _data(project: Path, found: Targets) -> list[usecase.Candidate]:
    scanned = data_scan.scan(project)
    tags = {folder.path: folder.tag for folder in scanned.folders}
    entries = data_index.folder_entries(scanned)
    listed = [
        usecase.candidate("data", path, line, [path, *tag.texts()])
        for path, line in data_paging.index_lines(entries)
        if (tag := tags.get(path)) is not None and tag.problem is None
    ]
    found.untagged = len(entries) - len(listed)
    return listed


def _extra(fields: tuple[definition.Field, ...]) -> tuple[tuple[str, str], ...]:
    return tuple((item.name, item.label) for item in fields)


def _minutes(project: Path, loaded: definitions.Loaded) -> list[usecase.Candidate]:
    entries, _unreadable = minutes_index.scan_entries(project, loaded.fields)
    return [
        usecase.candidate("minutes", entry.path, line, minutes_paging.texts(entry))
        for entry, line, _cut in minutes_paging.index_lines(entries)
    ]


def _work(project: Path, loaded: definitions.Loaded) -> list[usecase.Candidate]:
    extra = _extra(loaded.fields)
    entries = work_index.work_entries(work_tags.scan(project, fields=loaded.fields))
    return [
        usecase.candidate("work", entry.place, line, work_paging.texts(entry, extra))
        for entry, line, _cut in work_paging.index_lines(entries, extra)
    ]


_RESERVED = {"minutes": minutes_tag.RESERVED_NAMES, "work": work_tag.RESERVED_NAMES}


def targets(project: Path, needed: set[str] | list[str]) -> Targets:
    """``needed`` の対象だけを走査し、当てる相手を ``TARGETS`` の順に並べる（会話の保存と整備が同じ関数で作る）。

    議事録・作業の整備定義が拒まれていれば、その対象は走査せず ``unavailable`` に理由の名前を入れる。
    """
    found = Targets()
    for target in usecase.TARGETS:
        if target not in needed:
            continue
        if target == "data":
            listed = _data(project, found)
        else:
            loaded = definitions.read(project, target, reserved=_RESERVED[target])
            if loaded.rejection is not None:
                found.unavailable[target] = "definition_rejected"
                continue
            listed = _minutes(project, loaded) if target == "minutes" else _work(project, loaded)
        found.candidates += listed
        found.counts[target] = len(listed)
    return found


def skip_entry(log: RunLog, parsed: usecase.Usecase, found: Targets, stage: str) -> dict | None:
    """使えない対象を条件に持つ定義なら、目次を変えずにその旨を残した結果を返す。使えれば ``None``。"""
    target = next((t for t in usecase.targets_of(parsed) if t in found.unavailable), None)
    if target is None:
        return None
    entry = {"usecase": parsed.name, "outcome": "skipped", "reason": "target_unavailable", "target": target}
    log.event_sync("usecase_index_written", stage=stage, level="warning", **entry, detail=found.unavailable[target])
    return entry | {"hits": None, "pages": None}


def regenerate(project: Path, log: RunLog) -> dict:
    """ユースケースの目次を書き、定義の無い目次を消す。``--json`` の ``index.usecases``。"""
    started = time.monotonic()
    outcome, found_definitions, ignored = _read_definitions(project)
    result: dict = {"outcome": outcome, "reason": None, "definitions": [], "removed": []}
    found = Targets()
    if outcome != "unreadable":
        parsed_all = [
            (name, item, item if isinstance(item, Rejection) else usecase.parse(name, item))
            for name, item in found_definitions
        ]
        needed = {t for _, _, p in parsed_all if isinstance(p, usecase.Usecase) for t in usecase.targets_of(p)}
        found = targets(project, needed)
        for name, item, parsed in parsed_all:
            if isinstance(parsed, Rejection):
                result["definitions"].append(log_rejected(log, name, item, parsed, "patrol"))
            elif (skipped := skip_entry(log, parsed, found, "patrol")) is not None:
                result["definitions"].append(skipped)
            else:
                hits = usecase.hits(parsed, found.candidates)
                result["definitions"].append(write_index(project, log, parsed, hits, "patrol"))
        try:
            keep = {name.casefold() for name, _ in found_definitions}
            result["removed"] = remove_orphans(project, log, keep, "patrol")
        except (OSError, SessionLockError, records.JournalError) as exc:
            result |= {"outcome": "remove_failed", "reason": type(exc).__name__}
    counts = [entry["outcome"] for entry in result["definitions"]]
    log.event_sync(
        "usecase_index_settled",
        stage="patrol",
        level="error" if outcome == "unreadable" or result["outcome"] == "remove_failed" else "info",
        outcome=result["outcome"],
        reason=result["reason"],
        definitions=len(counts),
        written=counts.count("written"),
        unchanged=counts.count("unchanged"),
        rejected=counts.count("rejected"),
        skipped=counts.count("skipped"),
        failed=sum(count in _FAILED for count in counts),
        removed=len(result["removed"]),
        ignored=ignored,
        untagged=found.untagged,
        targets=list(found.counts),
        unavailable=list(found.unavailable),
        data=found.counts.get("data"),
        minutes=found.counts.get("minutes"),
        work=found.counts.get("work"),
        elapsed_ms=round((time.monotonic() - started) * 1000),
    )
    return result


def unavailable_message(target: str) -> str:
    """使えない対象の説明（「〜ので、」まで）。"""
    path = (DEFINITIONS_RELDIR / f"{target}.md").as_posix()
    return f"{usecase.label(target)}の整備定義 {path} を使えないので、"


def print_result(result: dict | None, console: Console, errors: Console) -> None:
    """人向けの表示: 書いた目次（名前と当たった件数）と、使えなかった定義（名前と理由）を 1 行ずつ。"""
    if result is None:
        return
    if result["outcome"] == "unreadable":
        errors.print(f"ユースケースの定義のフォルダ {USECASES_RELDIR.as_posix()} を読めません。目次は変えていません。")
    for entry in result["definitions"]:
        name = entry["usecase"]
        index = (INDEX_RELDIR / usecase.page_name(name, 1)).as_posix()
        if entry["outcome"] == "rejected":
            errors.print(
                f"ユースケースの定義 {(USECASES_RELDIR / f'{name}.md').as_posix()} を使えません: {entry['message']}。"
                "この目次は変えていません。"
            )
        elif entry["outcome"] == "refused_unmarked":
            errors.print(f"{index} は doggies が作ったものではないので、ユースケースの目次を書きませんでした。")
        elif entry["outcome"] == "write_failed":
            errors.print(f"ユースケースの目次 {index} を書き込めませんでした（{entry['reason']}）。")
        elif entry["outcome"] == "skipped":
            errors.print(f"ユースケースの目次 {index} は、{unavailable_message(entry['target'])}変えていません。")
        else:
            state = "書き込みました" if entry["outcome"] == "written" else "変化なし"
            console.print(f"ユースケースの目次 {index}: 当たった {entry['hits']} 件、{entry['pages']} 枚（{state}）")
    for path in result["removed"]:
        console.print(f"定義の無いユースケースの目次 {path} を消しました。")
    if result["outcome"] == "remove_failed":
        errors.print(f"定義の無いユースケースの目次を消せませんでした（{result['reason']}）。")
