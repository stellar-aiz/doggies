"""``doberman sniff``: 嗅いで調べる。何も書き換えず、LLM も呼ばない（#2583、#3208、#3399）。

未反映の議事録（更新案の台帳、``context_proposals.unconsidered``）と、対象ごとの未整備の件数、しまう予定を返す。
``patrol`` を実行する前に、何がどれだけ未整備かを数える。数え方は ``patrol`` と同じ関数を使い、
画面の件数と実際に処理される件数をずらさない。書くのは RunLog だけで、confined の子も起こさない。
``--target`` を付ければその対象だけを調べる。未反映の
議事録はチャットの入力で整備の対象ではないので、``--target`` によらず常に返す。

- 整備定義: ``definitions.load``（``patrol`` と同じ）。拒否されたら ``patrol`` は議事録の処理全体を止めるので、件数は
  数えず 0 にし、``index`` を ``skipped`` にする。``definition`` は ``patrol --json`` と同じ要約（名前・理由・場所だけ）
- しまう予定 ``bury``: ``patrol --target … --dry-run`` の ``bury`` と同じ関数・同じ形（議事録は
  ``minutes_bury.bury_minutes(dry_run=True)``、フォルダ構成があれば ``bury.bury_minutes(dry_run=True)``）。
  ``movable`` はその ``planned`` の件数
- 未整備: ``minutes_tags.scan``（``tag.incomplete`` と同じ。整備定義の項目も数える）
- 目次: ``minutes_index.scan_entries``（整備定義の項目つき）から作り直した目次を、今の ``.doggies/index/minutes/``
  の目次と比べる（``minutes_index.index_state``。生成の印のある以前の目次 ``Minutes/INDEX.md`` が残っていれば
  ``stale``、#3493）

目次の状態は ``current``（同じ）・``stale``（作り直せば変わる）・``unmarked``（人が書いた目次。``patrol`` は
上書きしない）・``minutes_dir_missing``・``skipped``（整備定義が拒否された）。議事録が 1 件も無く目次も
無いときは ``current`` とする。

対象は ``patrol`` と同じく本体で固定し、``minutes`` と ``work``（#3210。``TAG.md`` の未整備・読めない・整備済み・
空の数、扱えない数 ``unsupported``・決まりに合わない値の数 ``invalid``、整備定義の項目が欠けている数
``fields_missing``（#3255。``incomplete`` の内数）と整備定義の要約 ``definition``、月・年のフォルダへしまう予定
``bury``（#3308。``work_bury.bury_works(dry_run=True)``）と件数 ``movable``。目次は ``work_index.index_state``
（``.doggies/index/work/`` の目次と比べ、生成の印のある以前の目次 ``3_Work/INDEX.md`` が残っていれば ``stale``、
#3569）で、``3_Work`` が無ければ ``work_dir_missing``、整備定義が拒否されたら ``skipped``）と ``data``（#3501。
ファイルの中身を読まない。タグを作る・直すフォルダの数 ``incomplete``、まだ調べていないファイル（直置きを含む）の数
``unexamined``、``TAG.md`` に整備定義の項目が欠けているフォルダの数 ``fields_missing`` を分けて返す。目次は
``data_index.index_state``（``current``・``stale``）で、``2_Data`` が無ければ ``data_dir_missing``、整備定義が
拒否されたら ``skipped``。整備定義の要約 ``definition``、直置きのファイルを移す予定 ``bury`` と ``movable`` も返す）。
フォルダ構成 ``MAINTENANCE.md``（#3393、作業は #3574）が議事録・データ・作業の対象フォルダにあれば、
``patrol --json`` と同じ要約 ``maintenance`` を足し、``bury`` を記録済みの判断による振り分けの予定にする（振り分けを
待つ件数は ``bury.judge.remaining``）。拒否されたら件数を数えず 0 にし、``index`` を ``skipped`` にする。無ければ
何も変えない。
``_TARGETS`` の各関数は ``(project, log)`` を受け、``incomplete``・``complete``・``unsupported``（件数）と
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
``indexes`` に載せる。各項目は ``target`` または ``name`` と、実在する通常ファイルの相対パス
``pages``（目次は 1 ファイルなので 0〜1 件。以前の続きのページは並べない、#11）を持つ。列挙の失敗と除外した名前は
RunLog に残す。

基本文脈の字数（#3677）: ``key_context`` に、会話の前置と同じ関数（``context_files.key_context_size``）で数えた
ファイル別の字数 ``files``・合計 ``total``・文字数上限 ``limit``・文字数上限を超えたか ``over``・読めなかったファイルの
名前 ``unreadable`` を載せる。途中経過と完了結果の両方に載せ、RunLog には ``key_context_size`` を残す。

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
    data_index,
    data_scan,
    definitions,
    minutes_bury,
    minutes_index,
    minutes_tags,
    records,
    track,
    usecase_index,
    work_bury,
    work_index,
    work_tags,
)
from doggies.commands.doberman import maintenance as layouts
from doggies.commands.doberman.context_proposals import sniff_status, unconsidered
from doggies.commands.doberman.minutes_ledger import MINUTES_RELDIR, _emit, _project
from doggies.commands.doberman.context_files import key_context_size, log_size
from doggies.commands.doberman.chat_lock import SessionLockError
from doggies.domain.doberman import data_tag, index_page, work_tag
from doggies.domain.doberman import usecase_index as usecase_paging
from doggies.domain.doberman.definition import Field
from doggies.domain.doberman.minutes_tag import RESERVED_NAMES
from doggies.services.runlog import RunLog

_STAGE = "sniff"
#: 人向けの表示で、しまう予定の行き先を出す件数の上限（残りは件数だけ）。
_SHOWN_MOVES = 5


def _index_state(project: Path, log: RunLog, fields: tuple[Field, ...]) -> str:
    entries, _ = minutes_index.scan_entries(project, fields, log)
    return minutes_index.index_state(project, entries)


def _layout(project: Path, target: str, log: RunLog) -> tuple[layouts.Loaded, dict]:
    """フォルダ構成（#3393）と、``sniff`` に載せる要約（無ければ何も足さない。``patrol --json`` と同じ）。"""
    layout = layouts.load(project, target, log)
    return layout, ({"maintenance": layout.summary()} if layout.outcome != "absent" else {})


def _buried(report: dict) -> dict:
    """しまう予定（``patrol --dry-run`` の ``bury``）と、その件数 ``movable``。"""
    return {"movable": len(report["planned"]), "bury": report}


def _minutes(project: Path, log: RunLog) -> dict:
    loaded = definitions.load(project, "minutes", log, reserved=RESERVED_NAMES)
    nothing = {"incomplete": 0, "complete": 0, "unsupported": 0, "movable": 0, "definition": loaded.summary()}
    if loaded.rejection is not None:
        return nothing | {"index": "skipped"}
    layout, extra = _layout(project, "minutes", log)
    if layout.rejection is not None:
        return nothing | extra | {"index": "skipped"}
    if not (project / MINUTES_RELDIR).is_dir():
        return nothing | {"index": "minutes_dir_missing"}
    # stellar:debt(perf) sniff は全件を 3 回読む（台帳のハッシュ・メタデータ・目次）。upgrade: 読み取りを共有する
    targets, complete, unsupported = minutes_tags.scan(project, loaded.definition)
    return (
        {
            "incomplete": len(targets),
            "complete": complete,
            "unsupported": len(unsupported),
            "index": _index_state(project, log, loaded.fields),
            "definition": loaded.summary(),
        }
        | _buried(_planned(project, log, layout))
        | extra
    )


def _planned(project: Path, log: RunLog, layout: layouts.Loaded) -> dict:
    """しまう予定。フォルダ構成があれば記録済みの判断による振り分け、無ければ月・年のフォルダへの移動。"""
    if layout.classifier is None:
        return minutes_bury.bury_minutes(project, log, dry_run=True)
    return bury.bury_minutes(project, log, layout.classifier, limit=0, backend_name="", dry_run=True)


def _work(project: Path, log: RunLog) -> dict:
    """作業の ``TAG.md``（#3210）。``patrol --target work --dry-run`` と同じ走査と数え方。

    整備定義（#3255）は ``patrol`` と同じく読み、拒否されたら件数を数えず 0 にし、``index`` を ``skipped`` にする。
    """
    loaded = definitions.load(project, "work", log, reserved=work_tag.RESERVED_NAMES)
    counted = ("incomplete", "broken", "fields_missing", "complete", "empty", "unsupported", "invalid", "movable")
    zero = dict.fromkeys(counted, 0)
    zero |= {"definition": loaded.summary()}
    if loaded.rejection is not None:
        return zero | {"index": "skipped"}
    layout, extra = _layout(project, "work", log)
    if layout.rejection is not None:
        return zero | extra | {"index": "skipped"}
    root = project / work_tags.WORK_RELDIR
    if not root.is_dir():
        return zero | {"index": "work_dir_missing"}
    found = work_tags.scan(project, log, loaded.fields, layout.classifier)
    index = work_index.index_state(project, found, loaded.fields)
    planned = work_bury.run(project, log, layout.classifier, judge_limit=0, backend_name="", dry_run=True)
    return (
        work_tags.counts(found)
        | {
            "unsupported": len(found.unsupported),
            "invalid": len(found.invalid),
            "index": index,
            "definition": loaded.summary(),
        }
        | _buried(planned)
        | extra
    )


def _data(project: Path, log: RunLog) -> dict:
    """データのタグ（#3501）。``patrol --target data --dry-run`` と同じ走査と数え方で、中身は読まない。

    整備定義（#3255）は ``patrol`` と同じく読み、拒否されたら件数を数えず 0 にし、``index`` を ``skipped`` にする。
    ``incomplete``・``fields_missing``・``complete`` はフォルダ、``unexamined`` はファイル（直置きを含む）の数。
    """
    loaded = definitions.load(project, "data", log, reserved=data_tag.RESERVED_NAMES)
    zero = dict.fromkeys(("incomplete", "fields_missing", "unexamined", "complete", "gone", "unsupported"), 0)
    zero |= {"definition": loaded.summary()}
    if loaded.rejection is not None:
        return zero | {"index": "skipped"}
    layout, extra = _layout(project, "data", log)
    if layout.rejection is not None:
        return zero | extra | {"index": "skipped", "movable": 0}
    if not (project / data_scan.DATA_RELDIR).is_dir():
        return zero | {"index": "data_dir_missing"}
    found = data_scan.scan(project, log, loaded.fields)
    report, _ = data_bury.bury_data(
        project, log, layout.maintenance, limit=0, judge_limit=0, backend_name="", dry_run=True
    )
    extra |= _buried(report)
    numbers = {key: value for key, value in data_scan.counts(found).items() if key != "folders"}
    return numbers | {"index": data_index.index_state(project, found), "definition": loaded.summary()} | extra


_TARGETS = {"minutes": _minutes, "work": _work, "data": _data}
#: 対象ごとの目次のフォルダ（#3608）。
_INDEX_DIRS = {
    "minutes": minutes_index.INDEX_RELDIR,
    "work": work_index.INDEX_RELDIR,
    "data": data_index.INDEX_RELDIR,
}


#: 対象ごとの目次の名前（1 ファイル、#11）。以前の続きのページは並べない（patrol が消し、残っていれば ``stale``）。
_INDEX_NAME = re.compile(re.escape(index_page.NAME))


def list_indexes(project: Path, targets: tuple[str, ...], log: RunLog) -> list[dict]:
    """件数の集計と独立して、開ける対象別・探し方別の目次を列挙する。``pages`` は 0〜1 件（形は desktop と共有）。"""
    indexes = []
    for target in targets:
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


#: 要約・予定は、読み込みと bury の段が自分のイベント（definition_* / maintenance_* / *_bury_*）で残している。
_NOT_COUNTS = ("definition", "maintenance", "bury")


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


def _print_minutes(console: Console, minutes: dict) -> None:
    if "error" in minutes:
        console.print(f"議事録の未整備の件数を数えられませんでした（{minutes['error']}）")
    elif (definition := minutes["definition"])["outcome"] == "rejected":
        console.print(f"整備定義 {definition['path']} を使えないため、議事録を整備できません: {definition['message']}")
    else:
        _print_moves(console, "月別フォルダへ移す予定の議事録", minutes)
        console.print(f"メタデータが未整備の議事録: {minutes['incomplete']} 件")
        if minutes["index"] == "stale":
            console.print("目次は古くなっています（doggies doberman patrol --target minutes で作り直せます）")


def _print_work(console: Console, work: dict) -> None:
    """作業の ``TAG.md``（#3210）。整備定義が拒否されていれば、件数の代わりに理由を出す（#3255）。"""
    if "error" in work:
        console.print(f"作業の未整備の件数を数えられませんでした（{work['error']}）")
    elif (definition := work["definition"])["outcome"] == "rejected":
        console.print(f"整備定義 {definition['path']} を使えないため、作業を整備できません: {definition['message']}")
    elif work["index"] != "work_dir_missing":
        _print_moves(console, "しまう予定の作業", work)
        console.print(f"TAG.md が未整備の作業: {work['incomplete']} 件（うち読めないもの {work['broken']} 件）")
        if work["fields_missing"]:
            console.print(f"うち、案件の項目が欠けている作業: {work['fields_missing']} 件")
        if work["invalid"]:
            console.print(f"TAG.md の値が決まりに合わない作業: {work['invalid']} 件（書き換えません）")
        if work["index"] == "stale":
            console.print("作業の目次は古くなっています（doggies doberman patrol --target work で作り直せます）")


def _print_data(console: Console, data: dict) -> None:
    """データのタグ（#3501）。タグを作る・直すフォルダの数と、まだ調べていないファイルの数を分けて出す。"""
    if "error" in data:
        console.print(f"データの未整備の件数を数えられませんでした（{data['error']}）")
    elif (definition := data["definition"])["outcome"] == "rejected":
        console.print(f"整備定義 {definition['path']} を使えないため、データを整備できません: {definition['message']}")
    elif data["index"] != "data_dir_missing":
        if "bury" in data:
            _print_moves(console, "しまう予定のデータ", data)
        console.print(f"タグを作る・直すフォルダ: {data['incomplete']} 件")
        if data["fields_missing"]:
            console.print(f"案件の項目が欠けているフォルダ: {data['fields_missing']} 件")
        console.print(f"まだ調べていないデータ: {data['unexamined']} 件（調べるときにファイルの中身を読みます）")
        if data["index"] == "stale":
            console.print("データの目次は古くなっています（doggies doberman patrol --target data で作り直せます）")
