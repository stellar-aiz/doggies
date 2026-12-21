"""``patrol`` のタグの段と 4 つの目次を、議事録・作業・データ・ルーチンで同じ手順で行う（Issue #90）。

タグ（ドッグタグ）の読み書きは共有の ``domain/common/tags.py``（``read_tag``・``write_tag``・``replace_id``）、整備から
見た状態と LLM に聞く Property と答えの検査は ``domain/doberman/tag.py``、目次の頭・並び・照合は
``domain/doberman/index_page.py``（1 行の形と置き場は共有の ``domain/common/index.py``）。ここは、対象ごとのモジュール
（``minutes_tags``・``work_tags``・``data_tags``・``routine_tags``）が走査で作った ``Unit``（タグ 1 つ）を受け取り、
次を行う:

- **タグを書く**（``tag_units``）: タグの無い物・欠けたタグを ``limit`` 件まで。機械の値（ID・日時・題名や名前）を
  決め、LLM には聞く Property（``Tag.asked``）だけを 1 件 1 回聞く（ツールを持たない stage）。``write_tag`` は空の
  キーだけを埋め、先頭の塊を型の定義の順に書き直す。書く直前に読み直し、走査のときのバイト列と違えば書かない
  （``records.replace_if_unchanged``）。形の合わないタグは書き換えず、理由の名前と場所を ``{kind}_tag_mismatched`` に
  残す。ルーチンのタグは書かない（``tag_units`` を呼ばない。書くのは ``work routine-id``）
- **目次を作り直す**（``regenerate_index``）: 同じ ID を付け直してから目次を書く。目次に載せる ID を決めるのは
  この段だけなので、目次だけを作り直す ``patrol --index`` もタグの段を通らない（Issue #334）
  - **ID を付け直す**（``reissue_ids``）: 同じ ID が 2 か所にあれば、書き換える前の目次（``index_rows`` で読んだ
    ID と場所）と照らして元を決め、ほかに新しい ID を付け直す（``replace_id``。``{kind}_tag_id_reissued``）。
    ``bury`` だけの実行（``reissues``）・``sniff``・対象のフォルダが無いとき・ルーチンは付け直さない。
    1 つでも付け直せなければ目次を書かない（``unsettled``。前の目次を残し、次の実行でも元を決められるようにする）
  - **目次を書く**（``write_index``）: ID を持つ型の定義に合うタグだけを 1 行ずつ載せる。タグは書き換えない。
  元を決められない同じ ID は ``{kind}_tag_id_duplicate``、値の形 ``id`` の Property（前の作業・使ったルーチン）の
  指す先がその型の目次に無ければ ``{kind}_index_link_broken``

値（題名・人名・話題）は RunLog に残さない。残すのは場所・ID・Property の名前・理由の名前だけ。
"""

from __future__ import annotations

import asyncio
import os
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from doggies.commands import pinned_files
from doggies.commands.index import shared
from doggies.commands.doberman import excerpt, records, tagging
from doggies.commands.session_lock import pinned_directory, SessionLockError
from doggies.commands.doberman.tagging import Failed
from doggies.domain.common.object_types import ObjectType, ObjectTypes, Rejection, bundled_object_types
from doggies.domain.common.tags import read_tag, replace_id, write_tag
from doggies.domain.doberman import index_page
from doggies.domain.doberman import tag as rules
from doggies.domain.doberman.index_page import Row
from doggies.domain.doberman.tag import Tag
from doggies.services.llm.factory import resolve
from doggies.services.runlog import RunLog
from doggies.utils.object_id import new_id

CONCURRENCY = 6  # digest にならう
#: LLM に渡す資料の上限（境界の行・既存の話題を除く）。超える分は資料を作る側が切る。
MAX_MATERIAL_BYTES = 24_000
#: タグを書く・付け直す・読めないの理由の、人向けの説明（``--json`` と RunLog は名前のまま）。
REASON_TEXT = {
    "call_failed": "LLM を呼び出せませんでした",
    **tagging.REASON_TEXT,
    "invalid_output": "LLM の応答が決まった形ではありませんでした",
    "write_failed": "タグを書き込めませんでした",
    "verify_mismatch": "書いたタグを読み直すと内容が違いました",
    "unexpected_error": "想定外のエラーが起きました",
    "tag_changed": "実行中にタグが書き換えられました",
    "tag_refused": "書こうとしたタグが型の定義に合わないので、書いていません",
    "link": "リンク・ジャンクションなので辿りません",
    "hardlink": "ハードリンクなので書き換えません",
    "unreadable": "開けませんでした",
    "invalid_name": "名前に使えない文字を含みます",
    records.PATH_TOO_LONG: (
        "パスが長すぎます。Windows の 260 文字の上限を超えています。プロジェクトを浅い場所へ移してください"
    ),
    # 形の合わないタグの理由（domain/common/object_types.py の check_object、domain/common/tags.py の read_tag と
    # replace_id、domain/doberman/tag.py の read）
    "not_utf8": "UTF-8 で読めません",
    "no_tag": "先頭に --- で囲んだタグがありません",
    "too_large": "TAG.md が大きすぎます（256 KiB まで）",
    "invalid_frontmatter": "先頭の --- が閉じていないか、「名前: 値」の行の形ではありません",
    "invalid_yaml": "タグを YAML として読めません",
    "not_mapping": "タグが「名前: 値」の形ではありません",
    "yaml_alias": "YAML のアンカー・エイリアスは使えません",
    "duplicate_key": "同じキーが 2 回あります",
    "unknown_key": "型の定義に無いキーがあります",
    "unknown_type": "型の定義に無い型です",
    "missing_id": "ID がありません",
    "bad_id": "ID の形が違います",
    "id_type_mismatch": "ID の前の部分がこの型と合いません",
    "target_type_mismatch": "指す先の ID の型が合いません",
    "not_text": "1 行の文字ではありません",
    "not_list": "一覧ではありません",
    "not_one_line": "改行や制御文字を含みます",
    "blank": "空白だけの値です",
    "too_long": "長すぎます",
    "too_many": "件数が多すぎます",
    "not_datetime": "日時の形が違います",
}


def why(reason: str | None) -> str:
    """理由の名前の人向けの説明。表に無い名前はそのまま返す。"""
    return REASON_TEXT.get(reason or "", reason or "")


@dataclass(frozen=True)
class Kind:
    """対象ごとの違い。``kind`` は型の定義の型の名前で、イベントの名前の頭（``minutes_tagged`` など）にもなる。"""

    kind: str
    label: str  # LLM に渡す資料の呼び名（議事録・作業フォルダ・データのフォルダ・ルーチン）
    spec: object  # stage（``stages.DOBERMAN_TAG_*``）。タグを書かない対象は ``None``
    check_name: Callable[[str], None] | None = None  # タグのファイルの名前の検査（議事録のファイル名）
    after_write: Callable[[Path, Unit, bytes, bytes, RunLog], str | None] | None = None  # 書いた後（台帳の引き継ぎ）
    event: str = ""  # タグのイベントの名前の頭（空なら ``kind``）。データはファイル 1 件の ``data_tag*`` と分ける
    resolve: Callable[[], Callable] | None = None  # backend を起こす関数を返す（テストが対象ごとに差し替える）
    log_root: str = ""  # RunLog の場所の起点（議事録・作業のフォルダ。doctor の ``_RELATIVE_PATHS`` と揃える）

    @property
    def prefix(self) -> str:
        return self.event or self.kind

    @property
    def type(self) -> ObjectType:
        """型の定義の型（同梱の型の定義に無ければ起動の誤りなので止める）。"""
        found = object_types().get(self.kind)
        assert found is not None, self.kind
        return found

    @property
    def page(self) -> index_page.Page:
        """目次の頭の文（``index_page.PAGES``）。"""
        return index_page.PAGES[self.kind]

    @property
    def index_path(self) -> str:
        """目次の場所（案件からの相対。共有の ``index_path`` を引く ``index_page.page_path``）。"""
        return index_page.page_path(self.kind)

    @property
    def index_reldir(self) -> str:
        return self.index_path.rsplit("/", 1)[0]

    def logged(self, location: str) -> str:
        """RunLog に書く場所（``log_root`` からの相対。以前の版のイベントと同じ起点）。"""
        return location.removeprefix(self.log_root)


@dataclass(frozen=True)
class Unit:
    """タグ 1 つ。``location`` はプロジェクトからの相対の場所（フォルダは ``/`` で終わる）。"""

    location: str
    reldir: str  # タグのファイルのあるフォルダ（プロジェクトからの相対）
    name: str  # タグのファイルの名前（議事録はそのファイル、ほかは TAG.md）
    data: bytes | None  # 走査のときのバイト列（無ければ None）
    tag: Tag
    machine: dict = field(default_factory=dict)  # 新しいタグに書く機械の値（ID 以外）
    material: Callable[[], str] | None = None  # LLM に渡す資料を作る（呼ぶときだけ読む）

    @property
    def needs_writing(self) -> bool:
        return self.tag.state in ("absent", "incomplete")


@dataclass(frozen=True)
class Found:
    """走査の結果。``unreadable`` はタグを読めなかった物（``{"path", "reason"}``）。"""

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
        """``patrol`` と ``sniff`` が同じに数える件数。``incomplete`` はタグを書く物（タグの無い物と欠けたタグ）で、
        ``absent`` はそのうちタグの無い物。``tagged`` は型の定義に合うタグの付いた物（揃ったタグと欠けたタグ。
        Issue #115 の画面の状態）。"""
        return {
            "incomplete": len(self.pending),
            "absent": self.count("absent"),
            "complete": self.count("complete"),
            "tagged": self.count("complete") + self.count("incomplete"),
            "mismatched": self.count("mismatched"),
            "unreadable": len(self.unreadable),
        }


def object_types() -> ObjectTypes:
    return bundled_object_types()


def read_unit(
    kind: Kind, location: str, reldir: str, name: str, data: bytes | None, machine: dict, material=None
) -> Unit:  # noqa: ANN001
    tag = rules.read(data, object_types(), kind.kind)
    return Unit(location, reldir, name, data, tag, machine, material)


def known_topics(units: list[Unit]) -> list[str]:
    """タグに書かれた話題（多く使われている順）。"""
    counts: Counter[str] = Counter()
    for unit in units:
        if unit.tag.state in ("complete", "incomplete"):
            counts.update(Row(unit.location, unit.tag.values | {"id": ""}).topics)
    return rules.known_topics(counts)


def log_found(kind: Kind, found: Found, log: RunLog) -> None:
    """読めなかった物と形の合わないタグを 1 件ずつ残す（値ではなく理由の名前）。"""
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
# タグを書く
# ---------------------------------------------------------------------------


def _write(project: Path, kind: Kind, unit: Unit, new: bytes) -> str | None:
    """読んだときのままなら置き換える。書けば ``None``、書かなければ ``unchanged``・``tag_changed``。"""
    check = kind.check_name or pinned_files.check_name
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


async def _ask(
    project: Path, kind: Kind, unit: Unit, keys: tuple[str, ...], known: list[str], backend_name: str, log: RunLog
) -> dict[str, object]:
    object_type = kind.type
    material = unit.material() if unit.material else ""
    material = material.encode("utf-8")[:MAX_MATERIAL_BYTES].decode("utf-8", "ignore")
    prompt = rules.build_prompt(kind.label, material, known, object_type, keys)
    await log.event(
        f"{kind.prefix}_tag_started",
        stage="patrol",
        file=kind.logged(unit.location),
        input_bytes=len(prompt.encode()),
        asked=keys,
    )
    schema = rules.answer_schema(object_type, keys)
    backend = kind.resolve() if kind.resolve else resolve
    pending = tagging.ask(
        backend, kind.spec, schema, prompt, project=project, backend_name=backend_name, log=log, stage="patrol"
    )
    turn = await tagging.call(pending)
    answers, keyword = rules.check_answers(tagging.structured(turn), object_types(), kind.kind, keys, known)
    if answers is None:
        raise Failed("invalid_output", detail=keyword)
    return answers


def compose(kind: Kind, unit: Unit, values: dict[str, object]) -> bytes:
    """``values`` で空のキーを埋めたタグのバイト列（共有の ``write_tag``）。書いた後に読み直して確かめる。

    書けなければ ``tag_refused``（理由の名前は ``detail``）、読み直して型の定義に合わない・ID が違えば
    ``verify_mismatch``。
    """
    new = write_tag(unit.data, object_types(), kind.kind, values)
    if isinstance(new, Rejection):
        raise Failed("tag_refused", detail=new.reason)
    after = read_tag(new, object_types(), kind.kind)
    if after.state != "ok" or after.id != (unit.tag.id or values.get("id")):
        raise Failed("verify_mismatch", detail=after.state)
    return new


async def _tag_one(
    project: Path, kind: Kind, unit: Unit, known: list[str], backend_name: str, gate: asyncio.Semaphore, log: RunLog
) -> dict:
    """1 件にタグを書いて結果を返す。失敗は ``failed`` として返し、例外にしない（中断だけは伝える）。"""
    started = time.monotonic()
    result: dict = {"path": unit.location, "outcome": "written", "reason": None}
    values: dict[str, object] = dict(unit.machine) if unit.tag.state == "absent" else {}
    if unit.tag.needs_id:
        values["id"] = new_id(kind.kind)
    keys = unit.tag.asked
    try:
        if keys:
            async with gate:
                values |= await _ask(project, kind, unit, keys, known, backend_name, log)
        new = compose(kind, unit, values)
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
    added = [key for key in kind.type.keys if key in values]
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
    """タグを書かなかった実行の ``tag``（``limit_zero``・``nothing_to_do``・対象のフォルダが無い）。"""
    found = found or Found([])
    zero = dict.fromkeys(("processed", "written", "changed", "failed"), 0)
    return {
        "outcome": outcome,
        "limit": limit,
        **found.counts(),
        **zero,
        "remaining": len(found.pending),
        "mismatched_items": found.mismatched,
        "unreadable_items": found.unreadable,
        "results": [],
    }


def tag_units(project: Path, kind: Kind, found: Found, log: RunLog, *, limit: int, backend_name: str) -> dict:
    """タグの無い物・欠けたタグを ``limit`` 件まで書き、``--json`` の ``tag`` を返す。"""
    pending = found.pending
    selected = tagging.untried(pending, f"{kind.prefix}_tag", lambda unit: unit.location)[: max(limit, 0)]
    counts: dict[str, Any] = found.counts()
    log.event_sync(f"{kind.prefix}_tag_scanned", stage="patrol", **counts, selected=len(selected), limit=limit)
    if not selected:
        result = idle("limit_zero" if pending and limit <= 0 else "nothing_to_do", limit, found)
        # 同じ実行の前の段（しまう先の判断）で提供元が止めたなら、そのことをタグの段の結果にも残す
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
    return kind.index_path


def _legacy_places(project: Path, kind: Kind) -> dict[str, list[str]]:
    """書き換える前の目次の ID → 場所（目次に書いた形）。目次が無い・読めない・生成の印が無ければ空。"""
    try:
        with pinned_directory(project, Path(kind.index_reldir)) as (directory, dir_fd):
            data = pinned_files.read_optional(directory, dir_fd, index_page.NAME)
    except (OSError, SessionLockError, records.JournalError):
        return {}
    return index_page.previous_places((data or b"").decode("utf-8", "replace"), object_types(), kind.kind)


def previous_places(project: Path, kind: Kind, rows: list[Row], log: RunLog) -> dict[str, list[str]]:
    """重複があるときだけ全員の前版を照合する。履歴が割れたらどちらも元と決めない。"""
    ids = {key for key, count in Counter(row.id for row in rows).items() if count > 1}
    if not ids:
        return {}
    try:
        migrated, places = shared.object_history(project, ids)
        if not migrated:
            for key, paths in _legacy_places(project, kind).items():
                if key in ids:
                    places.setdefault(key, []).extend(paths)
    except shared.READ_ERRORS as exc:
        log.event_sync(
            "object_history", stage="patrol", level="warning", reason=shared.failure_reason(exc), count=len(ids)
        )
        return {}
    for key in ids:
        count = len(set(places.get(key, ())))
        if count != 1:
            log.event_sync(
                "object_history",
                stage="patrol",
                level="warning",
                reason="conflict" if count else "no_history",
                count=count,
            )
    return places


def rows_of(found: Found) -> list[Row]:
    """目次に載せるタグ（型の定義に合い、ID を持つもの）。"""
    return [
        Row(unit.location, unit.tag.values)
        for unit in found.units
        if unit.tag.state in ("complete", "incomplete") and unit.tag.id
    ]


def _reissue(project: Path, kind: Kind, unit: Unit, log: RunLog) -> str | None:
    """``unit`` の ID を付け直す（共有の ``replace_id``）。付け直したら新しい ID、
    できなければ ``None``（理由は RunLog）。"""
    assert unit.data is not None
    old, fresh = unit.tag.id, new_id(kind.kind)
    try:
        new = replace_id(unit.data, object_types(), kind.kind, fresh)
        if isinstance(new, Rejection):
            raise Failed(new.reason)
        if read_tag(new, object_types(), kind.kind).id != fresh:
            raise Failed("verify_mismatch")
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


def reissue_ids(project: Path, kind: Kind, found: Found, log: RunLog) -> tuple[list[dict], list[dict]]:
    """同じ ID のタグのうち、元でない側に新しい ID を付け直す。付け直した ``{"path", "old_id", "new_id"}`` と、
    付け直せなかった ``{"path", "id"}``（理由は ``{kind}_tag_id_reissue_failed``）を返す。

    目次を作り直す段（``regenerate_index``）が、目次を書く前の走査（``found``）で呼ぶ。元は書き換える前の目次
    （``previous_places``）と照らして
    決める（``index_page.duplicates``）。決められない重複は書き換えず、目次の段が ``{kind}_tag_id_duplicate`` で残す。
    """
    rows = rows_of(found)
    to_reissue, _ = index_page.duplicates(rows, previous_places(project, kind, rows, log))
    by_place = {unit.location: unit for unit in found.units}
    reissued: list[dict] = []
    failed: list[dict] = []
    for place, old in sorted(to_reissue.items()):
        if (fresh := _reissue(project, kind, by_place[place], log)) is not None:
            reissued.append({"path": place, "old_id": old, "new_id": fresh})
        else:
            failed.append({"path": place, "id": old})
    return reissued, failed


def settle_ids(
    project: Path, kind: Kind, found: Found, log: RunLog, *, known: dict[str, set[str]] | None = None
) -> tuple[list[Row], dict]:
    """目次に載せる行と、``index`` に足す値（決められない重複・切れた参照）を返す。タグは書き換えない。

    ``known`` はほかの型の目次に載る ID（作業の使ったルーチンを照らすルーチンの ID）。自分の型の ID は行から足す。
    """
    rows = rows_of(found)
    _, undecided = index_page.duplicates(rows, previous_places(project, kind, rows, log))
    for object_id, places in undecided:
        log.event_sync(
            f"{kind.prefix}_tag_id_duplicate",
            stage="patrol",
            level="warning",
            id=object_id,
            files=[kind.logged(place) for place in places],
            decided=False,
        )
    targets = (known or {}) | {kind.kind: {row.id for row in rows}}
    broken = index_page.broken_links(kind.type, rows, targets)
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
        "duplicates": [{"id": object_id, "paths": places} for object_id, places in undecided],
        "broken_links": [{"path": place, "field": name, "target": target} for place, name, target in broken],
    }
    return rows, extra


#: 形の合わないタグ・決められない重複・切れた参照の一覧に載せる上限（超えた分は件数だけ、Issue #94）。
SHOWN_PROBLEMS = 20


def problem_lists(duplicates: list, broken_links: list) -> dict:
    """決められない重複と切れた参照の一覧（先頭 :data:`SHOWN_PROBLEMS` 件と総数）。

    ``sniff --json`` と台帳が同じ形で使う。
    形の合わないタグの一覧は ``sniff --json`` だけが載せる（台帳は画面に出す物だけを持つ、Issue #355）。
    """
    return {
        "duplicates": duplicates[:SHOWN_PROBLEMS],
        "duplicates_total": len(duplicates),
        "broken_links": broken_links[:SHOWN_PROBLEMS],
        "broken_links_total": len(broken_links),
    }


def index_bytes(kind: Kind, rows: list[Row]) -> bytes:
    return index_page.render(kind.type, rows, kind.page.title, kind.page.intro)


#: 目次を書けなかった outcome → ``mark_failed`` の名前。
FAILED = {
    "refused_unmarked": "index_unmarked",
    "write_failed": "index_write_failed",
    "reissue_failed": "index_reissue_failed",
}


def write_index(
    project: Path,
    kind: Kind,
    found: Found,
    log: RunLog,
    *,
    known: dict[str, set[str]] | None = None,
) -> dict:
    """目次を作り直し、``--json`` の ``index`` を返す（``{kind}_index_written``）。タグは書き換えない。"""
    rows, extra = settle_ids(project, kind, found, log, known=known)
    data = index_bytes(kind, rows)
    written = records.write_index(project, Path(kind.index_reldir), data, index_page.NAME)
    numbers = {
        "listed": len(rows),
        "not_listed": len(found.units) - len(rows),
        "mismatched": found.count("mismatched"),
        "unreadable": len(found.unreadable),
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
        key: extra[key] for key in ("duplicates", "broken_links")
    }


def index_failed(index: dict) -> bool:
    """目次を書けなかったか（``--json`` の ``index`` から読む。この判定はここにだけ置く、Issue #334）。"""
    return index["outcome"] in FAILED


def reissues(steps: frozenset[str]) -> bool:
    """この実行の目次の段が同じ ID を付け直すか。``bury`` だけの実行はタグを書き換えない。"""
    return steps != frozenset({"bury"})


def regenerate_index(
    project: Path,
    kind: Kind,
    scan: Callable[[], Found],
    log: RunLog,
    *,
    reissue: bool,
    known: dict[str, set[str]] | None = None,
) -> dict:
    """同じ ID を付け直してから（``reissue``）目次を作り直し、``--json`` の ``index`` を返す。

    付け直したタグは ``reissued``（``{"path", "old_id", "new_id"}``）。付け直したら、走査し直してから目次を書く。
    付け直せないタグがあれば書かない（``unsettled``）。
    """
    found = scan()
    reissued, failed = reissue_ids(project, kind, found, log) if reissue else ([], [])
    if failed:
        return unsettled(kind, log, reissued, failed)
    if reissued:
        found = scan()
    return write_index(project, kind, found, log, known=known) | {"reissued": reissued}


def unsettled(kind: Kind, log: RunLog, reissued: list[dict], failed: list[dict]) -> dict:
    """同じ ID を付け直せなかったので目次を書かなかった、という ``index``（``outcome`` は ``reissue_failed``）。

    同じ ID が 2 か所に残ったまま目次を書き直すと、次からどちらが元かを決められなくなる。前の目次を残す。
    付け直せなかったタグは ``reissue_failed``（``{"path", "id"}``）。
    """
    reason = "tag_id_reissue_failed"
    log.event_sync(
        f"{kind.kind}_index_written", stage="patrol", level="error", outcome="reissue_failed", reason=reason, listed=0
    )
    log.mark_failed(FAILED["reissue_failed"], path=index_path(kind), count=len(failed))
    return {
        "path": index_path(kind),
        "outcome": "reissue_failed",
        "reason": reason,
        "listed": 0,
        "duplicates": [],
        "broken_links": [],
        "reissued": reissued,
        "reissue_failed": failed,
    }


def index_state(project: Path, kind: Kind, found: Found) -> str:
    """今の目次が ``current``・``stale``・``unmarked`` のどれか（``sniff``。何も書かない）。

    対象が 1 つも無ければ、目次が無いことを古さに数えない。
    """
    rows = rows_of(found)
    data = index_bytes(kind, rows)
    return records.index_state(project, Path(kind.index_reldir), data, empty_ok=not found.units)


def read_file(path: Path) -> tuple[bytes | None, str | None]:
    """タグのファイルのバイト列か、読めない理由（リンク・ハードリンク・パスが長すぎる・開けない）。

    無ければ両方 None。
    """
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
                data = stream.read(excerpt_bytes + 1)
            text = excerpt.decode(data[:excerpt_bytes], len(data) > excerpt_bytes)
        except OSError:
            continue
        if text is None:  # バイナリ・UTF-8 でも cp932 でもない
            continue
        lines += ["", f"## {name} の先頭", text]
        shown += 1
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 人向けの表示（``--json`` なし）
# ---------------------------------------------------------------------------


def print_tag(tag: dict | None, index: dict, label: str, console, errors) -> None:  # noqa: ANN001
    """タグの段と目次の結果。``label`` は対象の呼び名（議事録・作業・データのフォルダ）。"""
    if tag is not None:
        _print_outcome(tag, label, console)
        for item in tag["results"]:
            if item["outcome"] == "failed":
                errors.print(f"- タグを書けなかった{label}: {item['path']}（{why(item['reason'])}）")
            elif item["outcome"] == "changed":
                console.print(f"- 書かなかった{label}: {item['path']}（{why(item['reason'])}）")
        for item in tag.get("mismatched_items", []):
            reasons = "、".join(why(reason) for reason in item["reasons"])
            console.print(
                f"- 形の合わないタグ（書き換えていません。消せば次の実行で付け直します）: {item['path']}（{reasons}）"
            )
        for item in tag.get("unreadable_items", []):
            console.print(f"- タグを読めない{label}: {item['path']}（{why(item['reason'])}）")
    print_index(index, console, errors)


def _print_outcome(tag: dict, label: str, console) -> None:  # noqa: ANN001
    outcome, pending = tag["outcome"], tag["incomplete"]
    if outcome == "nothing_to_do":
        console.print(f"タグを書く必要のある{label}はありません。")
    elif outcome == "limit_zero":
        console.print(f"--limit 0 のため、タグを書きませんでした（タグの無い・欠けた{label} {pending} 件）。")
    elif outcome == "processed":
        console.print(
            f"{label}のタグを書きました: {tag['processed']} 件を処理し、{tag['written']} 件を書きました"
            f"（残り {tag['remaining']} 件）。"
        )
        if tag["remaining"]:
            console.print("続きは同じコマンドをもう一度実行してください。")


def print_index(index: dict, console, errors) -> None:  # noqa: ANN001
    """目次の結果（``patrol --index`` は目次ごとにこれだけを出す、Issue #334）。"""
    outcome = index["outcome"]
    for item in index.get("reissued", []):
        console.print(
            f"- 複製されたタグに新しい ID を付けました: {item['path']}（{item['old_id']} → {item['new_id']}）"
        )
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
        "reissue_failed": (
            f"同じ ID のタグに新しい ID を付けられなかったので、{index['path']} は書きませんでした。"
            "元の内容は残っています。"
        ),
        "no_routines": "ルーチンがありません。目次は作りませんでした。",
        "error": f"{index['path']} を作り直せませんでした（{index['reason']}）。",
    }
    (errors if outcome in (*FAILED, "error") else console).print(messages[outcome])
    for item in index.get("reissue_failed", []):
        errors.print(f"- 新しい ID を付けられなかったタグ: {item['path']}（{item['id']}）")
    for item in index.get("duplicates", []):
        console.print(
            f"- 同じ ID のタグが複数あります（どれが元か決められないので、どれも書き換えていません）: {item['id']}"
            f"（{'、'.join(item['paths'])}）"
        )
    for item in index.get("broken_links", []):
        console.print(f"- 指す先が見つからない参照: {item['path']} の {item['field']}（{item['target']}）")
