"""``doberman sniff``: 嗅いで調べる。何も書き換えず、LLM も呼ばない（#2583、#3208、#3399）。

未反映の議事録（更新案の台帳、``context_proposals.unconsidered``）と、対象ごとの未整備の件数、しまう予定を返す。
``patrol`` を実行する前に、何がどれだけ未整備かを数える。数え方は ``patrol`` と同じ関数を使い、
画面の件数と実際に処理される件数をずらさない。書くのは RunLog だけで、confined の子も起こさない。
``--target`` を付ければその対象だけを調べる。未反映の
議事録はチャットの入力で整備の対象ではないので、``--target`` によらず常に返す。

- しまう予定 ``bury``: ``patrol --target … --dry-run`` の ``bury`` と同じ関数・同じ形（議事録は
  ``minutes_bury.bury_minutes(dry_run=True)``、フォルダ構成があれば ``bury.bury_minutes(dry_run=True)``）。
  ``movable`` はその ``planned`` の件数
- タグの件数: 対象ごとの走査（``minutes_tags.scan``・``work_tags.scan``・``data_tags.units``）の ``Found.counts``
  （``patrol`` の ``tag`` と同じ）。``incomplete`` はタグを書く物（タグの無い物と欠けたタグ）、``absent`` は
  そのうちタグの無い物、``complete``・``mismatched``（形の合わないタグ。書き換えない）
  ・``unreadable``（タグを読めない物）。Issue #90 より前の desktop が読んだ ``unsupported``・``broken``・
  ``unexamined`` は、desktop が今の欄を読むようになったので出さない（Issue #94。doctor は古い実行の件数として読む）
- 目次: タグから作り直した目次と今の ``.doggies/index/<対象>/ALL_INDEX.md`` を比べる（``tags.index_state``。ID の付け
  直しはしない）
- 整備では直らない物（Issue #94）: 形の合わないタグ ``mismatched_items``（``[{path, reasons}]``、
  ``Found.mismatched``）、元を決められない同じ ID ``duplicates``（``[{id, paths}]``）、指す先の無い参照
  ``broken_links``（``[{path, field, target}]``）。どれも ``patrol --json`` と同じ名前と形で、同じ関数
  （``tags.settle_ids``）で求める。一覧は先頭 ``_SHOWN_ITEMS`` 件までで、総数は ``mismatched``・
  ``duplicates_total``・``broken_links_total``。作業の参照は ``patrol`` と同じくルーチンの目次に載る ID と照らす
  （ルーチンは読むだけ）。``{対象}_sniffed`` には総数だけを残し、1 件ずつは ``{頭}_tag_mismatched``・
  ``{頭}_tag_id_duplicate``・``{対象}_index_link_broken`` が残す
目次の状態は ``current``（同じ）・``stale``（作り直せば変わる）・``unmarked``（人が書いた目次。``patrol`` は
上書きしない）・``missing``・``{対象}_dir_missing``・``skipped``（フォルダ構成が拒否された）。

フォルダ構成 ``MAINTENANCE.md``（#3393、作業は #3574）が議事録・データ・作業の対象フォルダにあれば、
``patrol --json`` と同じ要約 ``maintenance`` を足し、``bury`` を記録済みの判断による振り分けの予定にする（振り分けを
待つ件数は ``bury.judge.remaining``）。拒否されたら件数を数えず 0 にし、``index`` を ``skipped`` にする。無ければ
何も変えない。
``_TARGETS`` の各関数は ``(project, log)`` を受け、``incomplete``・``complete``・``unreadable``（件数）と
``index``（目次の状態の名前）を持つ dict を返す。
対象を足すときは、この形の関数を書いて ``_TARGETS`` に 1 行足す。

RunLog（``run_kind`` は ``sniff``）: 台帳を読んだ後に ``minutes_status``、対象ごとに ``{対象}_sniffed``（件数と目次の
状態。``target`` も持つ）。数えられなかったら ``sniff`` 全体は止めず、その対象を ``{"error": 理由}`` にして
``{対象}_sniff_failed`` を残す。整備の始まりの ``patrol_started`` と、改名前の整備の ``sniff_started`` は決して
出さない（``doctor`` は、改名前の整備の実行フォルダ ``{時刻}-sniff`` を ``sniff_started`` で見分ける、#3399）。

探し方の候補（#3551）: ``sniff_completed`` と ``sniff_unreviewed`` の ``track`` に、自動整備の段 ``track`` が
残した候補と見直しの件数と、1 件 1 行の ``proposals`` を載せる（``track.json`` を読むだけ）。
読めなければ ``{"error": 理由}`` と ``track_sniff_failed``。

目次の一覧（#3608）: 件数を数える前に対象別・探し方別の目次を列挙し、途中経過と完了結果の
``indexes`` に載せる。ルーチンの目次（``target`` が ``routine``、Issue #94）は作業の整備が作るので、作業を調べるときに
並べる。各項目は ``target`` または ``name`` と、実在する通常ファイルの相対パス
``pages``（目次は 1 ファイルなので 0〜1 件。以前の続きのページは並べない、#11）を持つ。列挙の失敗と除外した名前は
RunLog に残す。

基本文脈の字数（#3677）: ``key_context`` に、会話の前置と同じ関数（``context_files.key_context_size``）で数えた
ファイル別の字数 ``files``・合計 ``total``・文字数上限 ``limit``・文字数上限を超えたか ``over``・読めなかったファイルの
名前 ``unreadable`` を載せる。途中経過と完了結果の両方に載せ、RunLog には ``key_context_size`` を残す。

拒まれるユースケースの定義（Issue #93）: ``usecase_definitions`` に、定義のフォルダの状態 ``outcome``（``loaded``・
``absent``・``unreadable``）と、整備で拒まれる定義の名前・理由の名前 ``reason``・``schema`` のときの規則名
``keyword``・場所 ``location`` を ``rejected`` に並べる（整備と同じ ``parse``。読むだけ）。途中経過と完了結果の両方に
載せ、RunLog には ``usecase_definitions_checked``（使える名前と理由の名前だけ）を残す。

開いたときの会話（#3735）: ``waiting`` に、返事を待っている会話を種類 ``kind``（``proposal``・``tidy``）・会話の鍵
``chat_key``・合意の仕方 ``consent``（``apply``・``reply``）で並べ、``proposal_check_failed`` に
更新案の確認の失敗を載せる。

途中経過（``--json --progress``、#3434）: desktop が確定した分から表示できるよう、``sniff_completed`` の前に
``sniff_unreviewed`` と対象ごとの ``sniff_counted`` を出す（``run_sniff``）。付けなければ出力は変わらない。
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from time import perf_counter

from rich.console import Console

from doggies.commands.doberman import (
    bury,
    data_bury,
    data_scan,
    data_tags,
    minutes_bury,
    minutes_tags,
    records,
    routine_tags,
    tags,
    track,
    usecase_index,
    work_bury,
    work_tags,
)
from doggies.commands.doberman import maintenance as layouts
from doggies.commands.doberman.context_proposals import sniff_status, unconsidered
from doggies.commands.doberman.minutes_ledger import MINUTES_RELDIR, _emit, _project
from doggies.commands.doberman.context_files import key_context_size, log_size
from doggies.commands.doberman.chat_lock import SessionLockError
from doggies.domain.doberman import index_page
from doggies.domain.doberman import usecase_index as usecase_paging
from doggies.domain.doberman.definition import Rejection
from doggies.services.runlog import RunLog

_STAGE = "sniff"
#: 人向けの表示で、しまう予定の行き先を出す件数の上限（残りは件数だけ）。
_SHOWN_MOVES = 5
#: ``--json`` に載せる、形の合わないタグ・決められない重複・切れた参照の一覧の上限（超えた分は件数だけ、Issue #94）。
_SHOWN_ITEMS = 20


def _counted(
    kind: tags.Kind, project: Path, found: tags.Found, log: RunLog, known: dict[str, set[str]] | None = None
) -> dict:
    tags.log_found(kind, found, log)
    counts = found.counts()
    _, extra = tags.settle_ids(project, kind, found, log, known=known)
    problems = {
        "mismatched_items": found.mismatched[:_SHOWN_ITEMS],
        "duplicates": extra["duplicates"][:_SHOWN_ITEMS],
        "duplicates_total": len(extra["duplicates"]),
        "broken_links": extra["broken_links"][:_SHOWN_ITEMS],
        "broken_links_total": len(extra["broken_links"]),
    }
    return counts | problems | {"index": tags.index_state(project, kind, found)}


_ZERO = dict.fromkeys(("incomplete", "absent", "complete", "mismatched", "unreadable", "movable"), 0)


def _layout(project: Path, target: str, log: RunLog) -> tuple[layouts.Loaded, dict]:
    """フォルダ構成（#3393）と、``sniff`` に載せる要約（無ければ何も足さない。``patrol --json`` と同じ）。"""
    layout = layouts.load(project, target, log)
    return layout, ({"maintenance": layout.summary()} if layout.outcome != "absent" else {})


def _buried(report: dict) -> dict:
    """しまう予定（``patrol --dry-run`` の ``bury``）と、その件数 ``movable``。"""
    return {"movable": len(report["planned"]), "bury": report}


def _minutes(project: Path, log: RunLog) -> dict:
    layout, extra = _layout(project, "minutes", log)
    if layout.rejection is not None:
        return _ZERO | extra | {"index": "skipped"}
    if not (project / MINUTES_RELDIR).is_dir():
        return _ZERO | {"index": "minutes_dir_missing"}
    counted = _counted(minutes_tags.KIND, project, minutes_tags.scan(project), log)
    return counted | _buried(_planned(project, log, layout)) | extra


def _planned(project: Path, log: RunLog, layout: layouts.Loaded) -> dict:
    """しまう予定。フォルダ構成があれば記録済みの判断による振り分け、無ければ月・年のフォルダへの移動。"""
    if layout.classifier is None:
        return minutes_bury.bury_minutes(project, log, dry_run=True)
    return bury.bury_minutes(project, log, layout.classifier, limit=0, backend_name="", dry_run=True)


def _work(project: Path, log: RunLog) -> dict:
    """作業の ``TAG.md``（#3210）。``patrol --target work --dry-run`` と同じ走査と数え方。"""
    layout, extra = _layout(project, "work", log)
    if layout.rejection is not None:
        return _ZERO | extra | {"index": "skipped"}
    if not (project / work_bury.WORK_RELDIR).is_dir():
        return _ZERO | {"index": "work_dir_missing"}
    # 使ったルーチンは、patrol と同じくルーチンの目次に載る ID と照らす（読むだけ。0 件でも空の集合で照らす）。
    _, routine_ids = routine_tags.scan_known(project, log)
    routines = {routine_tags.KIND.kind: routine_ids}
    found = work_tags.scan(project, layout=layout.classifier)
    counted = _counted(work_tags.KIND, project, found, log, known=routines)
    planned = work_bury.run(project, log, layout.classifier, judge_limit=0, backend_name="", dry_run=True)
    return counted | _buried(planned) | extra


def _data(project: Path, log: RunLog) -> dict:
    """データのタグ（#3501）。``patrol --target data --dry-run`` と同じ走査と数え方で、中身は読まない。"""
    layout, extra = _layout(project, "data", log)
    if layout.rejection is not None:
        return _ZERO | extra | {"index": "skipped"}
    if not (project / data_scan.DATA_RELDIR).is_dir():
        return _ZERO | {"index": "data_dir_missing"}
    found = data_tags.units(project, data_scan.scan(project, log))
    report, _ = data_bury.bury_data(
        project, log, layout.maintenance, limit=0, judge_limit=0, backend_name="", dry_run=True
    )
    return _counted(data_tags.KIND, project, found, log) | _buried(report) | extra


_TARGETS = {"minutes": _minutes, "work": _work, "data": _data}
#: 対象ごとの目次のフォルダ（#3608）。
_INDEX_DIRS = {
    "minutes": Path(minutes_tags.KIND.index_reldir),
    "work": Path(work_tags.KIND.index_reldir),
    "data": Path(data_tags.KIND.index_reldir),
    "routine": Path(routine_tags.KIND.index_reldir),
}


#: 対象ごとの目次の名前（1 ファイル、#11）。以前の続きのページは並べない（patrol が消し、残っていれば ``stale``）。
_INDEX_NAME = re.compile(re.escape(index_page.NAME))


def list_indexes(project: Path, targets: tuple[str, ...], log: RunLog) -> list[dict]:
    """件数の集計と独立して、開ける対象別・探し方別の目次を列挙する。``pages`` は 0〜1 件（形は desktop と共有）。"""
    indexes = []
    # ルーチンの目次は作業の整備が作る（``work_tags.write_index``）ので、作業を調べるときに並べる（Issue #94）。
    for target in (*targets, "routine") if "work" in targets else targets:
        try:
            found, refused = records.list_pages(project, _INDEX_DIRS[target], _INDEX_NAME)
        except (OSError, SessionLockError, records.JournalError) as exc:
            log.event_sync(
                "target_index_list_failed", stage=_STAGE, level="error", target=target, reason=type(exc).__name__
            )
            continue
        pages = [path for _, path in found]
        log.event_sync("target_index_listed", stage=_STAGE, target=target, pages=pages, refused=refused)
        if pages:
            indexes.append({"target": target, "pages": pages})
    return indexes + _usecases(project, log)


def _usecases(project: Path, log: RunLog) -> list[dict]:
    """探し方ごとの目次（名前順、#3608）。1 つの探し方に目次は 1 ファイル（#11）。"""
    try:
        found, refused = records.list_pages(project, usecase_index.INDEX_RELDIR, usecase_paging.INDEX)
    except (OSError, SessionLockError, records.JournalError) as exc:
        reason = type(exc).__name__
        log.event_sync("usecase_index_list_failed", stage=_STAGE, level="error", reason=reason)
        return []
    listed = [{"name": match[1], "pages": [path]} for match, path in found]
    log.event_sync(
        "usecase_index_listed",
        stage=_STAGE,
        usecases=[item["name"] for item in listed],
        pages=[path for item in listed for path in item["pages"]],
        refused=refused,
    )
    return listed


def _usecase_definitions(project: Path, log: RunLog) -> dict:
    """拒まれるユースケースの定義（読むだけ、Issue #93）。読めなければ ``outcome`` が ``unreadable``。"""
    try:
        found = usecase_index.rejected_definitions(project)
    except Exception as exc:  # 1 つの欄の失敗で sniff 全体を止めない
        found = {"outcome": "unreadable", "reason": type(exc).__name__, "rejected": []}
    log.event_sync(
        "usecase_definitions_checked",
        stage=_STAGE,
        level="warning" if found["rejected"] or found["outcome"] == "unreadable" else "info",
        outcome=found["outcome"],
        # doctor が読める名前の一覧にする。reasons は拒んだ定義の並びの理由、usecases は記録してよい名前だけ
        reason=found.get("reason"),
        reasons=[item["reason"] for item in found["rejected"]],
        usecases=[name for item in found["rejected"] if (name := usecase_index.shown_name(item["name"]))],
    )
    return found


#: 要約・予定は、読み込みと bury の段が自分のイベント（maintenance_* / *_bury_*）で残している。
#: 形の合わないタグ・重複・切れた参照の一覧は、``{kind}_tag_mismatched`` などが 1 件ずつ残している。
_NOT_COUNTS = ("maintenance", "bury", "mismatched_items", "duplicates", "broken_links")


def collect(
    project: Path,
    log: RunLog,
    targets: tuple[str, ...] = tuple(_TARGETS),
    on_counted: Callable[[str, dict], None] | None = None,
) -> dict:
    """対象ごとの未整備の件数としまう予定。数えられなかった対象は ``{"error": 理由}``。

    ``on_counted`` は 1 対象を数え終える（失敗も含む）たびに、その対象の名前と結果で呼ぶ（#3434 の途中経過）。
    """
    result: dict = {}
    for target in targets:
        started = perf_counter()
        try:
            result[target] = _TARGETS[target](project, log)
        except Exception as exc:  # 1 対象の失敗で未反映の議事録の件数まで失わない
            reason = type(exc).__name__
            log.event_sync(
                f"{target}_sniff_failed",
                stage=_STAGE,
                level="error",
                target=target,
                reason=reason,
                elapsed_ms=round((perf_counter() - started) * 1000),
            )
            result[target] = {"error": reason}
        else:
            counts = {key: value for key, value in result[target].items() if key not in _NOT_COUNTS}
            log.event_sync(
                f"{target}_sniffed",
                stage=_STAGE,
                target=target,
                elapsed_ms=round((perf_counter() - started) * 1000),
                **counts,
            )
        if on_counted is not None:
            on_counted(target, result[target])
    return result


def run_sniff(dir: str, *, target: str | None = None, json_output: bool = False, progress: bool = False) -> None:
    """未反映の議事録を古い順に返し、対象ごとの未整備の件数としまう予定を添える。

    ``progress``（``--json`` と併せて使う、#3434）なら、最後の ``sniff_completed`` の前に、確定した分から
    ``sniff_unreviewed``（未反映の議事録と、これから数える対象 ``targets``）と、対象ごとの ``sniff_counted``
    （``target`` と、``sniff_completed`` の ``sniff.{対象}`` と同じ ``counts``）を 1 行ずつ出す。付けなければ出力は
    今までどおり ``sniff_completed`` の 1 行だけ。途中経過は画面の表示のためで、RunLog の語彙は増やさない
    （同じ時点に ``minutes_status``・``{対象}_sniffed`` が残る）。
    """
    project = _project(dir, json_output)
    targets = (target,) if target else tuple(_TARGETS)
    streaming = json_output and progress
    with RunLog(cwd=project, dog="doberman", run_kind="sniff") as log:
        found = unconsidered(project)
        proposal_status = sniff_status(project, found)
        kinds = [minutes.kind for minutes in found]
        log.event_sync("minutes_status", stage="ledger", new=kinds.count("new"), revised=kinds.count("revised"))
        listed = [{"path": minutes.path, "kind": minutes.kind} for minutes in found]
        candidates = track.sniff_status(project, log)
        indexes = list_indexes(project, targets, log)
        definitions = _usecase_definitions(project, log)
        key_context = key_context_size(project)
        log_size(log, _STAGE, key_context)
        if streaming:
            payload = {
                "unreviewed": listed,
                **proposal_status,
                "key_context": key_context,
                "targets": list(targets),
                "track": candidates,
                "indexes": indexes,
                "usecase_definitions": definitions,
            }
            _emit("sniff_unreviewed", payload, json_output=True)
        counts = collect(
            project,
            log,
            targets,
            (lambda name, value: _emit("sniff_counted", {"target": name, "counts": value}, json_output=True))
            if streaming
            else None,
        )
    payload = {
        "unreviewed": listed,
        **proposal_status,
        "key_context": key_context,
        "sniff": counts,
        "track": candidates,
        "indexes": indexes,
        "usecase_definitions": definitions,
    }
    if json_output:
        _emit("sniff_completed", payload, json_output=True)
        return
    # 議事録の名前の ``[...]`` を rich の書式として解釈させない。
    console = Console(highlight=False, markup=False)
    console.print(
        f"基本文脈の字数: 合計 {key_context['total']:,} 字（文字数上限は {key_context['limit']:,} 字）"
        + ("。文字数上限を超えています" if key_context["over"] else "")
    )
    console.print(f"未反映の議事録: {len(found)} 件")
    for minutes in found:
        console.print(f"- {minutes.path}（{minutes.kind_label}）")
    for item in definitions["rejected"]:
        rejection = Rejection(item["reason"], item["keyword"], item["location"])
        console.print(f"使えないユースケースの定義: {item['name']}（{usecase_paging.describe(rejection)}）")
    if candidates.get("candidates"):
        console.print(f"探し方の候補: {candidates['candidates']} 件（doggies doberman marking で確かめられます）")
    printers = {"minutes": _print_minutes, "work": _print_work, "data": _print_data}
    for name in targets:
        printers[name](console, counts[name])


def _print_moves(console: Console, label: str, counts: dict) -> None:
    """しまう予定の件数と、最初の数件の行き先（対象フォルダからの相対）。"""
    planned = (counts.get("bury") or {}).get("planned", [])
    console.print(f"{label}: {len(planned)} 件")
    for move in planned[:_SHOWN_MOVES]:
        console.print(f"- {move['from']} → {move['to']}")
    if len(planned) > _SHOWN_MOVES:
        console.print(f"- ほか {len(planned) - _SHOWN_MOVES} 件")


def _print_counts(console: Console, label: str, counts: dict, target: str) -> None:
    console.print(f"タグを書く{label}: {counts['incomplete']} 件（うちタグの無いもの {counts['absent']} 件）")
    if counts["mismatched"]:
        console.print(f"形の合わないタグ: {counts['mismatched']} 件（書き換えません。消せば次の整備で付け直します）")
    if counts["unreadable"]:
        console.print(f"タグを読めない{label}: {counts['unreadable']} 件")
    if counts.get("duplicates_total"):
        console.print(f"同じ ID のタグが複数あり、どれが元か決められないもの: {counts['duplicates_total']} 件")
    if counts.get("broken_links_total"):
        console.print(f"指す先が見つからない参照: {counts['broken_links_total']} 件")
    if counts["index"] == "stale":
        console.print(f"目次は古くなっています（doggies doberman patrol --target {target} で作り直せます）")


def _print_minutes(console: Console, minutes: dict) -> None:
    if "error" in minutes:
        console.print(f"議事録の未整備の件数を数えられませんでした（{minutes['error']}）")
    elif minutes["index"] not in ("skipped", "minutes_dir_missing"):
        _print_moves(console, "月別フォルダへ移す予定の議事録", minutes)
        _print_counts(console, "議事録", minutes, "minutes")


def _print_work(console: Console, work: dict) -> None:
    if "error" in work:
        console.print(f"作業の未整備の件数を数えられませんでした（{work['error']}）")
    elif work["index"] not in ("skipped", "work_dir_missing"):
        _print_moves(console, "しまう予定の作業", work)
        _print_counts(console, "作業", work, "work")


def _print_data(console: Console, data: dict) -> None:
    if "error" in data:
        console.print(f"データの未整備の件数を数えられませんでした（{data['error']}）")
    elif data["index"] not in ("skipped", "data_dir_missing"):
        if "bury" in data:
            _print_moves(console, "しまう予定のデータ", data)
        _print_counts(console, "データのフォルダ", data, "data")
