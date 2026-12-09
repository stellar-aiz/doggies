"""ユースケースの目次 ``.doggies/index/{usecase}_INDEX.md`` を書く（LLM 不使用、#3351、Issue #93）。

定義 ``.doggies/doberman/definitions/usecases/*.md`` を読み、``domain/doberman/usecase_index.py`` が組み立てた目次を、
データの目次と同じ規則（``records.write_index``。印の無い同じ名前のファイルは置き換えも削除もしない）で書く。
どの対象（データ・議事録・作業）の整備でも、その対象の目次を書いた後に ``patrol.patrol_target`` から呼ぶ（#3572）。

- 集める相手（``sources``）は、3 つの目次 ``.doggies/index/{minutes,work,data}/ALL_INDEX.md`` の行（共有の
  ``index_rows`` で読み、共有の ``index_line`` で書き直すと同じ行になる）。タグは読まず、書き換えない
- 型の目次が無ければ、その型は 0 件。読めなければ（リンク・権限など）、どのユースケースの目次も書かず消さない
  （欠けた一覧で上書きしない）。理由は ``usecase_index_settled`` の ``sources`` に型ごとに残す

- 定義のフォルダが無ければ、定義が全部消えたとみなす。フォルダを掴めない・読めないときは何も書かず、何も消さない
- 拒んだ定義の目次は変えない。ほかの定義は続ける。終了コードは変えない（失敗は RunLog と表示に出す）
- 定義の無い目次は、生成の印があり、frontmatter の ``usecase`` がファイルの名前と同じものだけを消す。
  ``.doggies/index/`` の直下のほかのファイルとサブフォルダには触れない

RunLog: ``usecase_definition_rejected``・``usecase_index_written``・``usecase_index_removed``・
``usecase_index_settled``。名前・件数・理由の名前だけを残し、説明・物の名前・言葉・案内は残さない。使えない名前の定義は
名前も残さない。``usecase_index_written`` には物ごとの件数（``thing_hits``、物の順）と 1 件も集まらなかった物の
位置（``empty_things``、0 始まり）も残す。``usecase_index_settled`` には型ごとの目次の状態（``sources``）・行の数・
使わなかった行の数（``skipped_rows``）、要した時間も残す。
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path

from rich.console import Console

from doggies.commands.doberman import data_tags, records
from doggies.commands.doberman.chat_lock import SessionLockError, pinned_directory
from doggies.domain.common.index import index_line, index_rows
from doggies.domain.common.object_types import bundled_object_types
from doggies.domain.doberman import definition, index_page
from doggies.domain.doberman import usecase_index as usecase
from doggies.domain.doberman.definition import Rejection
from doggies.services.runlog import RunLog

#: ユースケースの定義の置き場（#3351。整備定義の置き場だった ``definitions/`` の下のまま）。
USECASES_RELDIR = Path(".doggies") / "doberman" / "definitions" / "usecases"
#: ユースケースの目次の置き場（型ごとの目次のフォルダの親 ``.doggies/index/``）。
INDEX_RELDIR = Path(data_tags.KIND.index_reldir).parent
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


Parsed = tuple[str, bytes | Rejection, usecase.Usecase | Rejection]


def read_definitions(project: Path) -> tuple[str, list[Parsed], int]:
    """``_read_definitions`` に、検査した結果（``Usecase`` か拒否）を添える。``(名前, 読んだ物, 検査の結果)``。"""
    outcome, found, ignored = _read_definitions(project)
    parsed = [(name, item, item if isinstance(item, Rejection) else usecase.parse(name, item)) for name, item in found]
    return outcome, parsed, ignored


def shown_name(name: str) -> str | None:
    """ログに残してよい名前（決まりに合う名前だけ。合わない名前は利用者の文字列なので残さない）。"""
    return name if usecase.NAME.fullmatch(name) else None


def write_index(
    project: Path, log: RunLog, parsed: usecase.Usecase, found: list[list[usecase.Candidate]], stage: str
) -> dict:
    """定義 1 つの目次を書く。整備（``regenerate``）と会話の道具（``usecase_files``、#3537）が同じ関数で書く。

    ``found`` は ``usecase.hits`` の結果（物ごとの行）。``hits`` は 2 つの欄に載った行を 1 件と数える。
    """
    data = usecase.render(parsed, found)
    written = records.write_index(project, INDEX_RELDIR, data, usecase.index_name(parsed.name))
    hits = len(usecase.distinct(found))
    entry = {"usecase": parsed.name, "outcome": written.outcome, "reason": written.reason, "hits": hits}
    log.event_sync(
        "usecase_index_written",
        stage=stage,
        level="error" if entry["outcome"] in _FAILED else "info",
        **entry,
        thing_hits=[len(rows) for rows in found],
        empty_things=[index for index, rows in enumerate(found) if not rows],
        bytes=len(data),
        **written.failure,
    )
    return entry


def log_rejected(log: RunLog, name: str, found: bytes | Rejection, rejection: Rejection, stage: str) -> dict:
    shown = shown_name(name)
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


def rejected_definitions(project: Path) -> dict:
    """読むだけで、拒まれる定義の名前と理由を返す（``sniff``・整備の画面、Issue #93）。

    ``{"outcome": loaded・absent・unreadable, "rejected": [{name, reason, keyword, location}]}``。
    並びは ``screen`` の順。
    """
    outcome, found, _ignored = read_definitions(project)
    rejected = [
        {"name": name, "reason": parsed.reason, "keyword": parsed.keyword, "location": parsed.location}
        for name, _item, parsed in found
        if isinstance(parsed, Rejection)
    ]
    return {"outcome": outcome, "rejected": rejected}


def remove_orphans(project: Path, log: RunLog, keep: set[str], stage: str) -> list[str]:
    """定義の無い目次（生成の印と ``usecase`` の行があるものだけ）を消す。消したファイルのパス。"""
    removed: list[str] = []
    try:
        with pinned_directory(project, INDEX_RELDIR) as (directory, dir_fd):
            for name in sorted(os.listdir(directory)):
                match = usecase.INDEX.fullmatch(name)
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
class Sources:
    """集める相手（議事録・作業・データの順、各型の中は ``ALL_INDEX`` の順）と、型ごとの目次の状態。"""

    candidates: list[usecase.Candidate] = field(default_factory=list)
    states: dict[str, str] = field(default_factory=dict)  # 型 → loaded・absent・例外の名前
    counts: dict[str, int] = field(default_factory=dict)  # 型 → 行の数
    skipped: dict[str, int] = field(default_factory=dict)  # 型 → 形の合わない行の数


class SourcesUnreadable(ValueError):
    """読めない ``ALL_INDEX.md`` があった。欠けた行で目次を作らないよう、行は渡さない。

    ``targets`` は読めなかった型（``usecase.TARGETS`` の順）、``sources`` は型ごとの状態と、読めた型の数。
    ``ValueError("index_unreadable")`` として扱えるので、見直しの失敗の detail は ``index_unreadable`` のまま。
    """

    def __init__(self, found: Sources) -> None:
        super().__init__("index_unreadable")
        self.targets = [target for target, state in found.states.items() if state not in ("loaded", "absent")]
        self.sources = Sources(states=found.states, counts=found.counts, skipped=found.skipped)


def sources(project: Path) -> Sources:
    """3 つの ``ALL_INDEX.md`` を読み、行を ``usecase.Candidate`` にする。

    整備・会話の保存・見直し・候補の提案が、同じこの関数で読む。全部を読めたとき（無い型は 0 行）だけ返し、
    1 つでも読めなければ ``SourcesUnreadable``（欠けた一覧で目次を作らない決まりを、読む側で守る）。
    """
    types = bundled_object_types()
    found = Sources()
    for target in usecase.TARGETS:
        object_type = types.get(target)
        assert object_type is not None, target
        relative = Path(index_page.page_path(target))
        try:
            with pinned_directory(project, relative.parent) as (directory, dir_fd):
                raw = records.read_optional(directory, dir_fd, relative.name)
        except FileNotFoundError:
            raw = None
        except (OSError, SessionLockError, records.JournalError) as exc:
            found.states[target] = type(exc).__name__
            continue
        found.states[target] = "absent" if raw is None else "loaded"
        rows, found.skipped[target] = index_rows((raw or b"").decode("utf-8", errors="replace"), types, target)
        found.candidates += [
            usecase.Candidate(target, path, index_line(object_type, path, values), usecase.topics_of(values))
            for path, values in rows
        ]
        found.counts[target] = len(rows)
    if any(state not in ("loaded", "absent") for state in found.states.values()):
        raise SourcesUnreadable(found)
    return found


def regenerate(project: Path, log: RunLog) -> dict:
    """ユースケースの目次を書き、定義の無い目次を消す。``--json`` の ``index.usecases``。"""
    started = time.monotonic()
    outcome, found_definitions, ignored = read_definitions(project)
    result: dict = {"outcome": outcome, "reason": None, "definitions": [], "removed": []}
    found = Sources()
    if outcome == "loaded" and found_definitions:
        try:
            found = sources(project)
        except SourcesUnreadable as exc:
            found = exc.sources  # 状態と数だけ（行は無い）。ログに残す
            result |= {"outcome": "source_unreadable", "reason": exc.targets[0]}
    if result["outcome"] == "loaded":
        for name, item, parsed in found_definitions:
            if isinstance(parsed, Rejection):
                result["definitions"].append(log_rejected(log, name, item, parsed, "patrol"))
            else:
                hits = usecase.hits(parsed, found.candidates)
                result["definitions"].append(write_index(project, log, parsed, hits, "patrol"))
    if result["outcome"] in ("loaded", "absent"):
        try:
            keep = {name.casefold() for name, _item, _parsed in found_definitions}
            result["removed"] = remove_orphans(project, log, keep, "patrol")
        except (OSError, SessionLockError, records.JournalError) as exc:
            result |= {"outcome": "remove_failed", "reason": type(exc).__name__}
    counts = [entry["outcome"] for entry in result["definitions"]]
    log.event_sync(
        "usecase_index_settled",
        stage="patrol",
        level="error" if result["outcome"] in ("unreadable", "source_unreadable", "remove_failed") else "info",
        outcome=result["outcome"],
        reason=result["reason"],
        definitions=len(counts),
        written=counts.count("written"),
        unchanged=counts.count("unchanged"),
        rejected=counts.count("rejected"),
        failed=sum(count in _FAILED for count in counts),
        removed=len(result["removed"]),
        ignored=ignored,
        # 型ごとの値は doctor が読める平らな一覧にする（並びは usecase.TARGETS、読まなかった型は absent・0）
        sources=[found.states.get(t, "absent") for t in usecase.TARGETS],
        rows=[found.counts.get(t, 0) for t in usecase.TARGETS],
        skipped_rows=[found.skipped.get(t, 0) for t in usecase.TARGETS],
        elapsed_ms=round((time.monotonic() - started) * 1000),
    )
    return result


def print_result(result: dict | None, console: Console, errors: Console) -> None:
    """人向けの表示: 書いた目次（名前と当たった件数）と、使えなかった定義（名前と理由）を 1 行ずつ。"""
    if result is None:
        return
    if result["outcome"] == "unreadable":
        errors.print(f"ユースケースの定義のフォルダ {USECASES_RELDIR.as_posix()} を読めません。目次は変えていません。")
    if result["outcome"] == "source_unreadable":
        page = index_page.page_path(result["reason"]) if result["reason"] in usecase.TARGETS else result["reason"]
        errors.print(f"{page} を読めないので、ユースケースの目次は変えていません。")
    for entry in result["definitions"]:
        name = entry["usecase"]
        index = (INDEX_RELDIR / usecase.index_name(name)).as_posix()
        if entry["outcome"] == "rejected":
            errors.print(
                f"ユースケースの定義 {(USECASES_RELDIR / f'{name}.md').as_posix()} を使えません: {entry['message']}。"
                "この目次は変えていません。"
            )
        elif entry["outcome"] == "refused_unmarked":
            errors.print(f"{index} は doggies が作ったものではないので、ユースケースの目次を書きませんでした。")
        elif entry["outcome"] == "write_failed":
            errors.print(f"ユースケースの目次 {index} を書き込めませんでした（{entry['reason']}）。")
        else:
            state = "書き込みました" if entry["outcome"] == "written" else "変化なし"
            console.print(f"ユースケースの目次 {index}: 当たった {entry['hits']} 件（{state}）")
    for path in result["removed"]:
        console.print(f"定義の無いユースケースの目次 {path} を消しました。")
    if result["outcome"] == "remove_failed":
        errors.print(f"定義の無いユースケースの目次を消せませんでした（{result['reason']}）。")
