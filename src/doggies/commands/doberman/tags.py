"""``patrol`` の札の段と 3 つの目次を、議事録・作業・データで同じ手順で行う（Issue #90）。

tag はドッグタグ（迷子札）。札の規則（読み・書き足し・LLM に聞く項目と応答の検査）は ``domain/doberman/tag.py``、
目次の行の形は ``domain/doberman/index_page.py``。ここは、対象ごとのモジュール（``minutes_tags``・``work_tags``・
``data_tags``）が走査で作った ``Unit``（札 1 枚）を受け取り、次を行う:

- **札を書く**（``tag_units``）: 札の無い物・欠けた札を ``limit`` 件まで。機械の値（ID・日時・題名や名前）を決め、
  LLM には欠けた ``maker_or_maintenance`` の項目だけを 1 件 1 回聞く（ツールを持たない stage）。書く直前に読み直し、
  走査のときのバイト列と違えば書かない（``records.replace_if_unchanged``）。形の合わない札は書き換えず、理由の名前と
  場所を ``{kind}_tag_mismatched`` に残す
- **目次を作る**（``write_index``）: ID を持つ宣言に合う札だけを 1 行ずつ載せる。同じ ID が 2 か所にあれば、書き換える
  前の目次と照らして元を決め、ほかに新しい ID を付け直す（``{kind}_tag_id_reissued``。決められなければ
  ``{kind}_tag_id_duplicate``）。前の作業の ID が作業の目次に無ければ ``{kind}_index_link_broken``

値（題名・人名・話題）は RunLog に残さない。残すのは場所・ID・項目の名前・理由の名前だけ。
"""

from __future__ import annotations

import asyncio
import os
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from hashlib import sha256
from pathlib import Path, PurePosixPath
from typing import Any

from doggies.commands.doberman import records, tagging
from doggies.commands.doberman.chat_lock import SessionLockError, pinned_directory
from doggies.commands.doberman.tagging import Failed
from doggies.domain.common.tags import Declaration, generic_declaration, llm_fields
from doggies.domain.doberman import index_page
from doggies.domain.doberman import tag as rules
from doggies.domain.doberman.index_page import Row
from doggies.domain.doberman.tag import Tag
from doggies.services.llm.factory import resolve
from doggies.services.runlog import RunLog
from doggies.utils.tag_id import new_id

CONCURRENCY = 6  # digest にならう
#: LLM に渡す資料の上限（境界の行・既存の話題を除く）。超える分は資料を作る側が切る。
MAX_MATERIAL_BYTES = 24_000
#: 札を書く・付け直す・読めないの理由の、人向けの説明（``--json`` と RunLog は名前のまま）。
REASON_TEXT = {
    "call_failed": "LLM を呼び出せませんでした",
    **tagging.REASON_TEXT,
    "invalid_output": "LLM の応答が決まった形ではありませんでした",
    "write_failed": "札を書き込めませんでした",
    "verify_mismatch": "書いた札を読み直すと内容が違いました",
    "unexpected_error": "想定外のエラーが起きました",
    "tag_changed": "実行中に札が書き換えられました",
    "compose_failed": "組み立てた札が規則に合わないので、書いていません",
    "id_line_not_simple": "ID の行が 1 行の形ではないので、付け直していません",
    "link": "リンク・ジャンクションなので辿りません",
    "hardlink": "ハードリンクなので書き換えません",
    "unreadable": "開けませんでした",
    "invalid_name": "名前に使えない文字を含みます",
    records.PATH_TOO_LONG: (
        "パスが長すぎます。Windows の 260 文字の上限を超えています。プロジェクトを浅い場所へ移してください"
    ),
    # 形の合わない札の理由（domain/common/tags.py の check_values と domain/doberman/tag.py の read）
    "not_utf8": "UTF-8 で読めません",
    "no_frontmatter": "先頭に --- で囲んだ項目がありません",
    "invalid_frontmatter": "先頭の --- が閉じていないか、項目の形ではありません",
    "invalid_yaml": "項目を YAML として読めません",
    "not_mapping": "項目が「名前: 値」の形ではありません",
    "yaml_alias": "YAML のアンカー・エイリアスは使えません",
    "duplicate_key": "同じ項目名が 2 回あります",
    "unknown_field": "宣言に無い項目があります（古い形の札かもしれません）",
    "missing_id": "ID の項目が空です",
    "bad_id": "ID の形が違います",
    "wrong_prefix": "ID の接頭辞が型と合いません",
    "not_text": "1 行の文字ではありません",
    "not_list": "一覧ではありません",
    "too_long": "長すぎます",
    "too_many": "件数が多すぎます",
    "breaks_line": "改行や制御文字を含みます",
    "bad_datetime": "日時の形が違います",
    "bad_link": "指す先の ID の形が違います",
}


def why(reason: str | None) -> str:
    """理由の名前の人向けの説明。表に無い名前はそのまま返す。"""
    return REASON_TEXT.get(reason or "", reason or "")


@dataclass(frozen=True)
class Kind:
    """対象ごとの違い。``kind`` は宣言の型の名前で、イベントの名前の頭（``minutes_tagged`` など）にもなる。"""

    kind: str
    label: str  # LLM に渡す資料の呼び名（議事録・作業フォルダ・データのフォルダ）
    spec: object  # stage（``stages.DOBERMAN_TAG_*``）
    index_reldir: str
    title: str
    intro: str
    bare_is_absent: bool = False  # frontmatter の無いファイルを札の無い物とみなす（議事録）
    check_name: Callable[[str], None] | None = None  # 札のファイルの名前の検査（議事録のファイル名）
    after_write: Callable[[Path, Unit, bytes, bytes, RunLog], str | None] | None = None  # 書いた後（台帳の引き継ぎ）
    event: str = ""  # 札のイベントの名前の頭（空なら ``kind``）。データはファイル 1 件の ``data_tag*`` と分ける
    resolve: Callable[[], Callable] | None = None  # backend を起こす関数を返す（テストが対象ごとに差し替える）
    log_root: str = ""  # RunLog の場所の起点（議事録・作業のフォルダ。doctor の ``_RELATIVE_PATHS`` と揃える）

    @property
    def prefix(self) -> str:
        return self.event or self.kind

    def logged(self, location: str) -> str:
        """RunLog に書く場所（``log_root`` からの相対。以前の版のイベントと同じ起点）。"""
        return location.removeprefix(self.log_root)


@dataclass(frozen=True)
class Unit:
    """札 1 枚。``location`` はプロジェクトからの相対の場所（フォルダは ``/`` で終わる）。"""

    location: str
    reldir: str  # 札のファイルのあるフォルダ（プロジェクトからの相対）
    name: str  # 札のファイルの名前（議事録はそのファイル、ほかは TAG.md）
    data: bytes | None  # 走査のときのバイト列（無ければ None）
    tag: Tag
    machine: dict = field(default_factory=dict)  # 新しい札に書く機械の値（ID 以外）
    material: Callable[[], str] | None = None  # LLM に渡す資料を作る（呼ぶときだけ読む）

    @property
    def needs_writing(self) -> bool:
        return self.tag.state in ("absent", "incomplete")


@dataclass(frozen=True)
class Found:
    """走査の結果。``unreadable`` は札を読めなかった物（``{"path", "reason"}``）。"""

    units: list[Unit]
    unreadable: list[dict] = field(default_factory=list)

    def count(self, state: str) -> int:
        return sum(unit.tag.state == state for unit in self.units)

    @property
    def pending(self) -> list[Unit]:
        return [unit for unit in self.units if unit.needs_writing]

    @property
    def mismatched(self) -> list[dict]:
        return [
            {"path": unit.location, "reasons": sorted({problem.reason for problem in unit.tag.problems})}
            for unit in self.units
            if unit.tag.state == "mismatched"
        ]

    def counts(self) -> dict[str, int]:
        """``patrol`` と ``sniff`` が同じに数える件数。``incomplete`` は札を書く物（札の無い物と欠けた札）で、
        ``absent`` はそのうち札の無い物。"""
        return {
            "incomplete": len(self.pending),
            "absent": self.count("absent"),
            "complete": self.count("complete"),
            "mismatched": self.count("mismatched"),
            "unreadable": len(self.unreadable),
        }


def declaration() -> Declaration:
    return generic_declaration()


def read_unit(
    kind: Kind, location: str, reldir: str, name: str, data: bytes | None, machine: dict, material=None
) -> Unit:  # noqa: ANN001
    tag = rules.read(data, declaration(), kind.kind, bare_is_absent=kind.bare_is_absent)
    return Unit(location, reldir, name, data, tag, machine, material)


def known_topics(units: list[Unit]) -> list[str]:
    """札に書かれた話題（多く使われている順）。"""
    counts: Counter[str] = Counter()
    for unit in units:
        if unit.tag.state in ("complete", "incomplete"):
            counts.update(Row(unit.location, unit.tag.values | {"id": ""}).topics)
    return rules.known_topics(counts)


def log_found(kind: Kind, found: Found, log: RunLog) -> None:
    """読めなかった物と形の合わない札を 1 件ずつ残す（値ではなく理由の名前）。"""
    for item in found.unreadable:
        log.event_sync(
            f"{kind.prefix}_tag_unreadable",
            stage="patrol",
            level="warning",
            file=kind.logged(item["path"]),
            reason=item["reason"],
        )
    for item in found.mismatched:
        log.event_sync(
            f"{kind.prefix}_tag_mismatched",
            stage="patrol",
            level="warning",
            file=kind.logged(item["path"]),
            reasons=item["reasons"],
        )


# ---------------------------------------------------------------------------
# 札を書く
# ---------------------------------------------------------------------------


def _write(project: Path, kind: Kind, unit: Unit, new: bytes) -> str | None:
    """読んだときのままなら置き換える。書けば ``None``、書かなければ ``unchanged``・``tag_changed``。"""
    check = kind.check_name or records._filename
    with pinned_directory(project, Path(unit.reldir)) as (directory, dir_fd):
        return records.replace_if_unchanged(directory, dir_fd, unit.name, unit.data, new, check=check)


def safe_write(project: Path, kind: Kind, unit: Unit, new: bytes) -> str | None:
    try:
        return _write(project, kind, unit, new)
    except OSError as exc:
        winerror = getattr(exc, "winerror", None)
        raise Failed("write_failed", detail=type(exc).__name__, errno=exc.errno, winerror=winerror) from exc
    except records.Mismatch as exc:
        raise Failed(str(exc), detail=str(exc)) from exc
    except (SessionLockError, records.JournalError) as exc:
        raise Failed("write_failed", detail=str(exc)) from exc


def _asked_keys(unit: Unit, kind: Kind) -> tuple[str, ...]:
    tag_type = declaration().type(kind.kind)
    assert tag_type is not None
    names = tuple(item.name for item in llm_fields(tag_type))
    return names if unit.tag.state == "absent" else tuple(key for key in names if key in unit.tag.missing)


async def _ask(
    project: Path, kind: Kind, unit: Unit, keys: tuple[str, ...], known: list[str], backend_name: str, log: RunLog
) -> dict[str, object]:
    tag_type = declaration().type(kind.kind)
    assert tag_type is not None
    material = unit.material() if unit.material else ""
    material = material.encode("utf-8")[:MAX_MATERIAL_BYTES].decode("utf-8", "ignore")
    prompt = rules.build_prompt(kind.label, material, known, tag_type, keys)
    await log.event(
        f"{kind.prefix}_tag_started",
        stage="patrol",
        file=kind.logged(unit.location),
        input_bytes=len(prompt.encode()),
        asked=keys,
    )
    schema = rules.answer_schema(tag_type, keys)
    backend = kind.resolve() if kind.resolve else resolve
    pending = tagging.ask(
        backend, kind.spec, schema, prompt, project=project, backend_name=backend_name, log=log, stage="patrol"
    )
    turn = await tagging.call(pending)
    answers, keyword = rules.check_answers(tagging.structured(turn), declaration(), kind.kind, keys, known)
    if answers is None:
        raise Failed("invalid_output", detail=keyword)
    return answers


async def _tag_one(
    project: Path, kind: Kind, unit: Unit, known: list[str], backend_name: str, gate: asyncio.Semaphore, log: RunLog
) -> dict:
    """1 件に札を書いて結果を返す。失敗は ``failed`` として返し、例外にしない（中断だけは伝える）。"""
    tag_type = declaration().type(kind.kind)
    assert tag_type is not None and tag_type.prefix is not None
    started = time.monotonic()
    result: dict = {"path": unit.location, "outcome": "written", "reason": None}
    values: dict[str, object] = dict(unit.machine) if unit.tag.state == "absent" else {}
    if unit.tag.state == "absent" or "id" in unit.tag.missing:
        values["id"] = new_id(tag_type.prefix)
    keys = _asked_keys(unit, kind)
    try:
        if keys:
            async with gate:
                values |= await _ask(project, kind, unit, keys, known, backend_name, log)
        new = rules.compose(unit.data, unit.tag, tag_type, values)
        if problem := rules.check_composed(
            unit.data, unit.tag, new, declaration(), kind.kind, bare_is_absent=kind.bare_is_absent
        ):
            raise Failed("compose_failed", detail=problem)
        skipped = safe_write(project, kind, unit, new)
    except Failed as failure:
        if isinstance(failure, tagging.Deferred):
            return result | {"outcome": "deferred", "reason": failure.reason, "detail": failure.stop_reason}
        await log.event(
            f"{kind.prefix}_tag_failed",
            stage="patrol",
            level="error",
            file=kind.logged(unit.location),
            reason=failure.reason,
            **failure.fields,
        )
        return result | {"outcome": "failed", "reason": failure.reason, "detail": failure.fields.get("detail")}
    if skipped == "tag_changed":
        await log.event(f"{kind.prefix}_tag_changed", stage="patrol", level="warning", file=kind.logged(unit.location))
        return result | {"outcome": "changed", "reason": skipped}
    after = kind.after_write(project, unit, unit.data or b"", new, log) if kind.after_write else None
    added = [item.name for item in tag_type.fields if item.name in values]
    empty = [key for key in added if values[key] in ("", [])]
    await log.event(
        f"{kind.prefix}_tagged",
        stage="patrol",
        file=kind.logged(unit.location),
        id=values.get("id") or unit.tag.id,
        mode="new" if unit.tag.state == "absent" else "fill",
        added=added,
        empty=empty,
        asked=list(keys),
        ledger=after,
        elapsed_ms=int((time.monotonic() - started) * 1000),
    )
    return result | {"outcome": skipped or "written", "added": added, "empty": empty, "ledger": after}


async def _tag_all(
    project: Path, kind: Kind, selected: list[Unit], known: list[str], backend_name: str, log: RunLog
) -> list[dict]:
    gate = asyncio.Semaphore(CONCURRENCY)
    calls = [asyncio.create_task(_tag_one(project, kind, unit, known, backend_name, gate, log)) for unit in selected]
    return await tagging.settle(
        calls, [unit.location for unit in selected], log, failed_event=f"{kind.prefix}_tag_failed"
    )


def idle(outcome: str, limit: int, found: Found | None) -> dict:
    """札を書かなかった実行の ``tag``（``dry_run``・``limit_zero``・``nothing_to_do``・対象のフォルダが無い）。"""
    base = found.counts() if found else dict.fromkeys(Found([]).counts(), 0)
    zero = dict.fromkeys(("processed", "written", "changed", "failed"), 0)
    pending = len(found.pending) if found else 0
    return {
        "outcome": outcome,
        "limit": limit,
        **base,
        **zero,
        "remaining": pending,
        "mismatched_items": found.mismatched if found else [],
        "unreadable_items": found.unreadable if found else [],
        "results": [],
    }


def tag_units(project: Path, kind: Kind, found: Found, log: RunLog, *, limit: int, backend_name: str) -> dict:
    """札の無い物・欠けた札を ``limit`` 件まで書き、``--json`` の ``tag`` を返す。"""
    pending = found.pending
    selected = tagging.untried(pending, f"{kind.prefix}_tag", lambda unit: unit.location)[: max(limit, 0)]
    counts: dict[str, Any] = found.counts()
    log.event_sync(f"{kind.prefix}_tag_scanned", stage="patrol", **counts, selected=len(selected), limit=limit)
    if not selected:
        result = idle("limit_zero" if pending and limit <= 0 else "nothing_to_do", limit, found)
        # 同じ実行の前の段（しまう先の判断）で提供元が止めたなら、そのことを札の段の結果にも残す
        return result | ({"halted": halted, "unprocessed": 0} if (halted := tagging.deferred_by()) else {})
    known = known_topics(found.units)
    results = asyncio.run(_tag_all(project, kind, selected, known, backend_name, log))
    outcomes = Counter(item["outcome"] for item in results)
    numbers: dict[str, Any] = {
        "processed": len(results) - outcomes["deferred"],
        "written": outcomes["written"],
        "changed": outcomes["changed"],
        "failed": outcomes["failed"],
        "remaining": len(pending) - outcomes["written"] - outcomes["unchanged"],
    }
    if halted := tagging.deferred_by():
        numbers.update(halted=halted, unprocessed=outcomes["deferred"])
    log.event_sync(f"{kind.prefix}_tag_settled", stage="patrol", **numbers)
    if numbers["failed"]:
        log.mark_failed(f"{kind.prefix}_tag_failed", count=numbers["failed"])
    return idle("processed", limit, found) | numbers | {"results": results}


# ---------------------------------------------------------------------------
# 目次
# ---------------------------------------------------------------------------


def index_path(kind: Kind) -> str:
    return f"{kind.index_reldir}/{index_page.NAME}"


def previous_places(project: Path, kind: Kind) -> dict[str, list[str]]:
    """書き換える前の目次の ID → 場所（目次に書いた形）。目次が無い・読めない・生成の印が無ければ空。"""
    try:
        with pinned_directory(project, Path(kind.index_reldir)) as (directory, dir_fd):
            data = records.read_optional(directory, dir_fd, index_page.NAME)
    except (OSError, SessionLockError, records.JournalError):
        return {}
    places: dict[str, list[str]] = {}
    for location, tag_id, _ in index_page.parse((data or b"").decode("utf-8", "replace")):
        places.setdefault(tag_id, []).append(location)
    return places


def rows_of(found: Found) -> list[Row]:
    """目次に載せる札（宣言に合い、ID を持つもの）。"""
    return [
        Row(unit.location, unit.tag.values)
        for unit in found.units
        if unit.tag.state in ("complete", "incomplete") and unit.tag.id
    ]


def _reissue(project: Path, kind: Kind, unit: Unit, log: RunLog) -> str | None:
    """``unit`` の ID を付け直す。付け直したら新しい ID、できなければ ``None``（理由は RunLog）。"""
    tag_type = declaration().type(kind.kind)
    assert tag_type is not None and tag_type.prefix is not None and unit.data is not None
    old, fresh = unit.tag.id, new_id(tag_type.prefix)
    new = rules.reissue(unit.data, unit.tag, fresh)
    try:
        if new is None:
            raise Failed("id_line_not_simple")
        if rules.read(new, declaration(), kind.kind, bare_is_absent=kind.bare_is_absent).id != fresh:
            raise Failed("compose_failed")
        if (skipped := safe_write(project, kind, unit, new)) == "tag_changed":
            raise Failed("tag_changed")
    except Failed as failure:
        log.event_sync(
            f"{kind.prefix}_tag_id_reissue_failed",
            stage="patrol",
            level="error",
            file=kind.logged(unit.location),
            id=old,
            reason=failure.reason,
        )
        return None
    ledger = kind.after_write(project, unit, unit.data, new, log) if kind.after_write and not skipped else None
    log.event_sync(
        f"{kind.prefix}_tag_id_reissued",
        stage="patrol",
        level="warning",
        file=kind.logged(unit.location),
        old_id=old,
        new_id=fresh,
        ledger=ledger,
    )
    return fresh


def settle_ids(project: Path, kind: Kind, found: Found, log: RunLog, *, reissue: bool) -> tuple[list[Row], dict]:
    """同じ ID の札を決め、目次に載せる行と、``index`` に足す値（付け直し・決められない重複・切れた参照）を返す。

    ``reissue`` が偽（``sniff``・``--dry-run``・``bury`` だけの実行）なら書き換えず、数えるだけ。
    """
    tag_type = declaration().type(kind.kind)
    assert tag_type is not None
    rows = rows_of(found)
    to_reissue, undecided = index_page.duplicates(rows, previous_places(project, kind))
    by_place = {unit.location: unit for unit in found.units}
    reissued: list[dict] = []
    for place, old in sorted(to_reissue.items()):
        fresh = _reissue(project, kind, by_place[place], log) if reissue else None
        if fresh is not None:
            reissued.append({"path": place, "old_id": old, "new_id": fresh})
    if reissued:
        renamed = {item["path"]: item["new_id"] for item in reissued}
        rows = [replace(row, values=row.values | {"id": renamed[row.location]}) if row.location in renamed else row
                for row in rows]  # fmt: skip
    for tag_id, places in undecided:
        log.event_sync(
            f"{kind.prefix}_tag_id_duplicate",
            stage="patrol",
            level="warning",
            id=tag_id,
            files=[kind.logged(place) for place in places],
            decided=False,
        )
    broken = index_page.broken_links(tag_type, rows, {row.id for row in rows})
    for place, name, target in broken:
        log.event_sync(
            f"{kind.kind}_index_link_broken",
            stage="patrol",
            level="warning",
            file=kind.logged(place),
            field=name,
            target=target,
        )
    extra = {
        "reissued": reissued,
        "pending_reissue": len(to_reissue) - len(reissued),
        "duplicates": [{"id": tag_id, "paths": places} for tag_id, places in undecided],
        "broken_links": [{"path": place, "field": name, "target": target} for place, name, target in broken],
    }
    return rows, extra


def index_bytes(kind: Kind, rows: list[Row]) -> bytes:
    tag_type = declaration().type(kind.kind)
    assert tag_type is not None
    return index_page.render(tag_type, rows, kind.title, kind.intro)


def _log_cut_lines(kind: Kind, rows: list[Row], log: RunLog) -> None:
    """1 行の上限に収めるために列を切った行を、場所・切った列の名前・行の大きさで残す（値は残さない）。"""
    tag_type = declaration().type(kind.kind)
    assert tag_type is not None
    for row, line, cut in index_page.index_lines(tag_type, rows):
        if cut:
            log.event_sync(
                f"{kind.kind}_index_row_truncated",
                stage="patrol",
                level="warning",
                file=kind.logged(row.location),
                columns=list(cut),
                bytes=len(line.encode()),
            )


#: 目次を書けなかった outcome → ``mark_failed`` の名前。
FAILED = {"refused_unmarked": "index_unmarked", "write_failed": "index_write_failed"}


def write_index(project: Path, kind: Kind, found: Found, log: RunLog, *, reissue: bool = True) -> dict:
    """目次を作り直し、``--json`` の ``index`` を返す（``{kind}_index_written``）。"""
    rows, extra = settle_ids(project, kind, found, log, reissue=reissue)
    _log_cut_lines(kind, rows, log)
    data = index_bytes(kind, rows)
    written = records.write_index(project, Path(kind.index_reldir), data, index_page.NAME)
    numbers = {
        "listed": len(rows),
        "not_listed": len(found.units) - len(rows),
        "mismatched": found.count("mismatched"),
        "unreadable": len(found.unreadable),
        "reissued": len(extra["reissued"]),
        "duplicates": len(extra["duplicates"]),
        "broken_links": len(extra["broken_links"]),
    }
    level = "error" if written.outcome in FAILED else "info"
    reason = "index_not_generated_by_doggies" if written.outcome == "refused_unmarked" else written.reason
    log.event_sync(
        f"{kind.kind}_index_written",
        stage="patrol",
        level=level,
        outcome=written.outcome,
        reason=reason,
        bytes=len(data),
        **numbers,
        **written.failure,
    )
    if written.outcome in FAILED:
        log.mark_failed(FAILED[written.outcome], path=index_path(kind))
    return {"path": index_path(kind), "outcome": written.outcome, "reason": reason, **numbers} | {
        key: extra[key] for key in ("reissued", "duplicates", "broken_links")
    }


def index_state(project: Path, kind: Kind, found: Found) -> str:
    """今の目次が ``current``・``stale``・``unmarked`` のどれか（``sniff``。何も書かない）。

    対象が 1 つも無ければ、目次が無いことを古さに数えない。
    """
    rows = rows_of(found)
    data = index_bytes(kind, rows)
    return records.index_state(project, Path(kind.index_reldir), data, empty_ok=not found.units)


def digest(data: bytes | None) -> str:
    return sha256(data or b"").hexdigest()


def read_file(path: Path) -> tuple[bytes | None, str | None]:
    """札のファイルのバイト列か、読めない理由（リンク・ハードリンク・パスが長すぎる・開けない）。無ければ両方 None。"""
    from doggies.paths import is_link

    try:
        if is_link(path):
            return None, "link"
        if not path.exists():
            return None, None if records.fits(path.parent, path.name) else records.PATH_TOO_LONG
        if not path.is_file():
            return None, "unreadable"
        if path.stat().st_nlink != 1:
            return None, "hardlink"
        if not records.fits(path.parent, path.name):
            return None, records.PATH_TOO_LONG
        return path.read_bytes(), None
    except OSError:
        return None, "unreadable"


def folder_material(root: Path, names: list[str], *, excerpts: int = 3, excerpt_bytes: int = 2_000) -> str:
    """フォルダの資料: 中のファイルの名前の一覧と、文字のファイル（``.md``・``.txt``・``.csv``）数件の先頭。"""
    lines = ["## 中のファイル", *(f"- {name}" for name in names[:200])]
    if len(names) > 200:
        lines.append(f"- …ほか {len(names) - 200} 件")
    shown = 0
    for name in names:
        if shown >= excerpts or PurePosixPath(name).suffix.lower() not in (".md", ".txt", ".csv"):
            continue
        path = root / name
        try:
            if os.path.islink(path) or not path.is_file():
                continue
            with path.open("rb") as stream:
                text = stream.read(excerpt_bytes).decode("utf-8", "ignore")
        except OSError:
            continue
        lines += ["", f"## {name} の先頭", text]
        shown += 1
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 人向けの表示（``--json`` なし）
# ---------------------------------------------------------------------------


def print_tag(tag: dict | None, index: dict, label: str, console, errors) -> None:  # noqa: ANN001
    """札の段と目次の結果。``label`` は対象の呼び名（議事録・作業・データのフォルダ）。"""
    if tag is not None:
        _print_outcome(tag, label, console)
        for item in tag["results"]:
            if item["outcome"] == "failed":
                errors.print(f"- 札を書けなかった{label}: {item['path']}（{why(item['reason'])}）")
            elif item["outcome"] == "changed":
                console.print(f"- 書かなかった{label}: {item['path']}（{why(item['reason'])}）")
        for item in tag.get("mismatched_items", []):
            reasons = "、".join(why(reason) for reason in item["reasons"])
            console.print(
                f"- 形の合わない札（書き換えていません。消せば次の実行で付け直します）: {item['path']}（{reasons}）"
            )
        for item in tag.get("unreadable_items", []):
            console.print(f"- 札を読めない{label}: {item['path']}（{why(item['reason'])}）")
    _print_index(index, console, errors)


def _print_outcome(tag: dict, label: str, console) -> None:  # noqa: ANN001
    outcome, pending = tag["outcome"], tag["incomplete"]
    if outcome == "dry_run":
        console.print(
            f"何も変更していません（--dry-run）。LLM も呼んでいません（札を書く{label} {pending} 件"
            f"（うち札の無いもの {tag['absent']} 件）、整った札 {tag['complete']} 件、"
            f"形の合わない札 {tag['mismatched']} 件）。"
        )
    elif outcome == "nothing_to_do":
        console.print(f"札を書く必要のある{label}はありません。")
    elif outcome == "limit_zero":
        console.print(f"--limit 0 のため、札を書きませんでした（札の無い・欠けた{label} {pending} 件）。")
    elif outcome == "processed":
        console.print(
            f"{label}の札を書きました: {tag['processed']} 件を処理し、{tag['written']} 件を書きました"
            f"（残り {tag['remaining']} 件）。"
        )
        if tag["remaining"]:
            console.print("続きは同じコマンドをもう一度実行してください。")


def _print_index(index: dict, console, errors) -> None:  # noqa: ANN001
    outcome = index["outcome"]
    if outcome == "dry_run":
        return
    if outcome == "skipped" or outcome.endswith("_dir_missing"):
        if outcome != "skipped":
            console.print("対象のフォルダがありません。目次は作りませんでした。")
        return
    messages = {
        "written": f"目次を書き込みました: {index['path']}（{index.get('listed', 0)} 件）",
        "unchanged": f"目次は最新です（変化なし、{index.get('listed', 0)} 件）: {index['path']}",
        "refused_unmarked": (
            f"{index['path'].rsplit('/', 1)[0]} に doggies が作ったものではないファイルがあるので、書きませんでした。"
        ),
        "write_failed": f"{index['path']} を書き込めませんでした（{index['reason']}）。元の内容は残っています。",
    }
    (errors if outcome in FAILED else console).print(messages[outcome])
    for item in index.get("reissued", []):
        console.print(f"- 複製された札に新しい ID を付けました: {item['path']}（{item['old_id']} → {item['new_id']}）")
    for item in index.get("duplicates", []):
        console.print(
            f"- 同じ ID の札が複数あります（どれが元か決められないので、どれも書き換えていません）: {item['id']}"
            f"（{'、'.join(item['paths'])}）"
        )
    for item in index.get("broken_links", []):
        console.print(f"- 指す先が見つからない参照: {item['path']} の {item['field']}（{item['target']}）")
