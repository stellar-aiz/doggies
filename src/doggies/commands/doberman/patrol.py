"""``doberman patrol``: 蓄積した情報を整備する（#3204、#3206、#3399、Issue #336）。

通常の ``patrol`` は bury（しまう）と tag（タグを補う）を行う。
``--tag``・``--bury`` は ``STEPS`` で片方だけを選ぶ。
``tag`` は移動しない。``bury`` はタグを書かず、LLM を呼ぶのは
``MAINTENANCE.md`` でしまう先を選ぶときだけ（日付の整理は
host で動き、子を起こさない）。host が子の前に移して ``--bury-run`` で渡すのは、両方の段を行う ``patrol`` だけ。
``--json`` は ``patrol`` と同じキーのうち、行った段の ``bury``・``tag`` だけを持つ。``bury --target data`` は、
記録済みの判断で決まる直置きのファイルだけを移す（ファイルの値を LLM に聞くのは ``tag`` も行う
実行だけ、#3501）。以下の「段」の説明は ``patrol`` のもので、``tag``・``bury`` はそのうち自分の段だけを行う。

対象（``--target``）は議事録（``minutes``）、作業（``work``）、データ（``data``）。
作業の点検ではルーチンの ID も照合する。データのタグはフォルダの ``TAG.md`` に置く。

タグの段（``minutes_tags.py``、手順は ``tags.py``）は既定で LLM を使い、タグの無い・欠けた議事録を古い順に
``--limit`` 件（既定 20）まで埋める。``--limit 0`` ならタグの補完を省く。
``MAINTENANCE.md`` で
しまう先を LLM に判断させる件数は ``--judge-limit``（省略すると ``--limit`` と同じ）で別に決められる。Desktop は
補完を 20 件か 50 件にし、判断は 20 件までにする（#3433）。LLM を呼ぶときだけ
自分を confined で再実行し、未整備が無い・``--limit 0`` なら檻も LLM も起こさない
（``project_restructure.run_plan`` と同じ形）。
補完に失敗した議事録があっても点検まで進む。失敗があれば目録の公開は見送る。

移動は host で、子を起こす前に 1 回だけ行う。子を起こすときは、host が自分の RunLog で移動し、結果を
``minutes_bury.hand_off``（作業は ``work_bury.hand_off``）で渡してから ``--bury-run <host の run_id>`` を付けて
再実行する。子は移動せず、渡された結果を
``--json`` の ``bury`` に載せる。子を起こさないときは、1 つの RunLog の中で移動から点検まで行う。
何も変更せずに予定の一覧を見るのは ``patrol --sniff``（``sniff.py``）で、この経路は必ず書き込む（``--dry-run`` は
Issue #336 で無くした。開始のイベントの ``mode`` は ``apply`` だけ。旧い RunLog の ``dry_run`` は ``doctor`` が読む）。

タグの Property は同梱の型の定義（``core/object_types.yaml``）だけで決まる。案件ごとの整備定義
（``.doggies/doberman/definitions/``）は読まない（Issue #87・#90。置いてあっても無視する）。

案件のフォルダ構成 ``MAINTENANCE.md``（#3393、``maintenance.py``）の設定を
``.doggies/maintenance/minutes/`` から読む。
拒否されたら何もせずに終了コード 1 で終える（日付の整理へ黙って切り替えない）。読めたら日付の
移動をせず、「補完 → bury（``bury.py``: LLM の判断 → 機械の移動）→ 点検」の順に動く。**移動は host で 1 回だけ、
の例外**: 振り分けの移動は判断の後に、判断をしたプロセスで行う。LLM を呼ぶ実行では confined の子の中で移す（判断が子の
中で決まるため。host が子の後に移すと、子の ``--json`` に移動の結果を載せられない）。host は移動せず、``--bury-run`` も
渡さない。移動に使う操作と関門（上書きしない・同期の途中は見送る・Shepherd の処理中は動かさない）は日付の移動と同じ。
``data`` も同じく ``.doggies/maintenance/data/MAINTENANCE.md`` を読み、
直下のデータを振り分ける（``data_tags.patrol_data``）。
``work`` は ``.doggies/maintenance/work/MAINTENANCE.md`` を読み、作業フォルダごと振り分ける
（#3574、``work_tags.patrol_work``）。段の順は日付の移動と同じ「移動 → 補完 → 点検」。
移動は議事録と同じく判断をしたプロセスで行う。
``MAINTENANCE.md`` が無い議事録は今までと同じに動き、``--json`` のキーも変わらない。

目録はホストがタグの点検後に本人の SQLite にまとめて公開する。旧目次を生成・更新しない。
1 実行 = 1 RunLog（``run_kind`` は工程の名前 ``patrol``・``tag``・``bury``。入口が ``patrol`` の指定になっても
変えない）。RunLog の最初に ``{工程}_started``（対象・host か子か・``mode``・件数・backend・host の run_id）を残し、
途中で止められた実行も ``doctor`` で
何だったかを読めるようにする（#3257）。完了の envelope は ``{工程}_completed``。
段のイベントの ``stage`` は、どの工程でも ``patrol`` のまま。

工程を 1 つだけ頼む入口は ``patrol --bury``・``patrol --tag``（Issue #334）だけで、``run_patrol(verb=…)`` を通る
（独立した動詞 ``bury``・``tag`` は Issue #336 で無くした）。LLM のために自分を confined で再実行するときの子も
``patrol --bury``・``patrol --tag`` で起こす（``_STEP_FLAG``）。

``patrol --index``（``run_index``）は移動・タグ補完・LLM 呼び出しをせずに全対象を点検する。
複製されたタグの ID は付け直す。先にルーチンを点検し、その ID を作業の点検に渡す。
途中で例外が起きても残りの対象を点検し、全対象が成功したときだけ
``object_catalog.refresh`` で本人の SQLite 目録を更新する。公開失敗は全対象の失敗として返す。
run_kind は ``patrol-index``。診断イベントは ``INDEX_DIAGNOSTICS`` を参照。
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

from rich.console import Console

from doggies.commands.doberman import (
    bury,
    data_bury,
    data_scan,
    data_tags,
    event_handlers,
    minutes_bury,
    minutes_tags,
    object_catalog,
    patrol_sources,
    routine_tags,
    tagging,
    tags,
    work_bury,
    work_tags,
)
from doggies.commands.doberman import maintenance as layouts
from doggies.commands.doberman.minutes_ledger import MINUTES_RELDIR, _project
from doggies.domain.doberman.maintenance import Maintenance
from doggies.services import confinement
from doggies.services.runlog import RunLog


def _check_index(project: Path, log: RunLog, reissue: bool = False) -> dict:
    """移動・タグの後の場所で議事録を走査し、タグを点検する。``--json`` の ``index`` に足す値。"""
    patrol_sources.observe(project, "minutes")
    return minutes_tags.regenerate_index(project, log, reissue=reissue)


def _missing_minutes_index(project: Path, log: RunLog) -> dict:
    patrol_sources.observe(project, "minutes")
    log.event_sync("minutes_index_written", stage="patrol", outcome="minutes_dir_missing", listed=0)
    return {"outcome": "minutes_dir_missing", "reason": None, "listed": 0}


#: 工程の名前（``run_patrol`` の ``verb``）→ 行う段（#3399）。``patrol`` は両方を決まった順に、``tag``・``bury`` は
#: 片方だけを行う。
#: ``index`` はどちらも行わず、点検だけを行う（``patrol --index``、Issue #334）。
STEPS: dict[str, frozenset[str]] = {
    "patrol": frozenset({"bury", "tag"}),
    "tag": frozenset({"tag"}),
    "bury": frozenset({"bury"}),
    "index": frozenset(),
}
_BOTH = STEPS["patrol"]
#: confined の子を起こすときに ``patrol`` へ足す指定（Issue #334）。
_STEP_FLAG: dict[str, list[str]] = {"patrol": [], "tag": ["--tag"], "bury": ["--bury"]}


def _patrol_minutes(
    project: Path,
    log: RunLog,
    *,
    limit: int,
    judge_limit: int,
    backend_name: str,
    bury_run: str | None = None,
    steps: frozenset[str] = _BOTH,
) -> dict:
    index: dict = {}
    # フォルダ構成（#3393）は移動より前に読む。拒否されたら何もしない。無ければ載せない。
    layout = layouts.load(project, "minutes", log)
    summary = {"maintenance": layout.summary()} if layout.outcome != "absent" else {}
    if layout.rejection is not None:
        return summary | {
            "bury": minutes_bury.empty_report(dry_run=False),
            "tag": tags.idle("maintenance_rejected", limit, None),
            "index": index | {"outcome": "skipped", "reason": "maintenance_rejected", "listed": 0},
        }
    if layout.classifier is not None:
        return _bury_by_layout(project, log, summary, layout.classifier, limit, judge_limit, backend_name, steps)
    if not (project / MINUTES_RELDIR).is_dir():
        missing = _missing_minutes_index(project, log)
        return summary | {
            "bury": minutes_bury.empty_report(dry_run=False),
            "tag": tags.idle("minutes_dir_missing", limit, None),
            "index": index | missing,
        }
    # 移動は走査より前（点検とタグ補完は移動後の場所で動く）。host が済ませていれば、その結果を載せる。
    # 一覧の無い organize: month（#3613）も日付の整理で、読んだフォルダ構成の要約は載せる。
    result: dict = dict(summary)
    if "bury" in steps:
        if bury_run is None:
            result["bury"] = minutes_bury.bury_minutes(project, log, dry_run=False)
        else:
            result["bury"] = minutes_bury.carried(project, log, bury_run)
    if "tag" in steps:
        result["tag"] = minutes_tags.run_tags(project, log, limit=limit, backend_name=backend_name)
    index |= _check_index(project, log, tags.reissues(steps))
    return result | {"index": index}


def _bury_by_layout(
    project: Path,
    log: RunLog,
    summary: dict,
    maintenance: Maintenance,
    limit: int,
    judge_limit: int,
    backend_name: str,
    steps: frozenset[str] = _BOTH,
) -> dict:
    """``MAINTENANCE.md`` のある議事録の段: タグ → bury（判断と移動）→ 点検。日付の規則では移さない（#3393）。

    タグは ``limit`` 件まで、しまう先の判断は ``judge_limit`` 件まで（#3433）。
    """
    index: dict = {}
    result = dict(summary)
    # タグを判断より前に書く（判断の資料はタグを書いた後の議事録）。``--json`` のキーの並びは日付の整理とそろえる。
    tag = minutes_tags.run_tags(project, log, limit=limit, backend_name=backend_name) if "tag" in steps else None
    # 元の場所と照合できるように、振り分けの前に複製されたタグの ID を付け直す。
    # 解消できない場合は移動と目録の更新を見送り、次回も元の場所を参照できるようにする。
    reissued, unsettled = (
        tags.reissue_ids(project, minutes_tags.KIND, minutes_tags.scan(project), log) if steps == _BOTH else ([], [])
    )
    if unsettled:
        result["bury"] = minutes_bury.empty_report(dry_run=False)
    elif "bury" in steps:
        result["bury"] = bury.bury_minutes(
            project, log, maintenance, limit=judge_limit, backend_name=backend_name, dry_run=False
        )
    if tag is not None:
        result["tag"] = tag
    if unsettled:
        return result | {"index": index | tags.unsettled(minutes_tags.KIND, log, reissued, unsettled)}
    index |= _check_index(project, log, tags.reissues(steps))
    return result | {"index": index | {"reissued": reissued + index["reissued"]}}


HYDRATE = {
    "minutes": ((MINUTES_RELDIR / "**" / "*.md").as_posix(),),
    "work": work_tags.HYDRATE_GLOBS,
    "data": data_scan.HYDRATE_GLOBS,
}


def needs_llm(project: Path, target: str, limit: int, judge_limit: int, steps: frozenset[str] = _BOTH) -> bool:
    """LLM を呼ぶ（= confined で再実行する）か。移動はタグの有無を変えないので、移動の前に決めてよい。

    ``MAINTENANCE.md``（#3393）が読めた対象は、まだ振り分け先を判断していないものがあるときも LLM を呼ぶ。拒否された
    ときは檻を起こさず、host のまま拒否を報告する。``steps`` に無い段の要否は見ない（日付の整理は LLM を使わないので、
    ``bury`` だけの実行が LLM を呼ぶのは ``MAINTENANCE.md`` の判断のときだけ）。補完は ``limit``、判断は
    ``judge_limit`` が 0 なら要らない（#3433）。
    """
    tag, judge = "tag" in steps and limit > 0, "bury" in steps and judge_limit > 0
    if not (tag or judge):
        return False
    if target == "work":
        return _work_needs_llm(project, limit if tag else 0, judge)
    if target == "data":
        layout = layouts.read(project, "data")
        if layout.rejection is not None:
            return False
        if tag and data_tags.needs_llm(project, limit, loose="bury" in steps):
            return True
        return judge and layout.classifier is not None and data_bury.needs_judgement(project, layout.classifier)
    if target != "minutes" or not (project / MINUTES_RELDIR).is_dir():
        return False
    layout = layouts.read(project, "minutes")
    if layout.rejection is not None:
        return False  # 移動も檻も起こさず、host のまま拒否を報告する
    if tag and minutes_tags.scan(project).pending:
        return True
    return judge and layout.classifier is not None and bury.minutes_need_judgement(project, layout.classifier)


def _work_needs_llm(project: Path, limit: int, judge: bool) -> bool:
    """作業: 補完（``limit`` 件）か、``3_Work/MAINTENANCE.md`` の振り分けの判断（#3574）が要るか。"""
    layout = layouts.read(project, "work")
    if layout.rejection is not None:
        return False  # 檻を起こさず、host のまま拒否を報告する
    if work_tags.needs_llm(project, limit, layout.classifier):
        return True
    return judge and layout.classifier is not None and work_bury.needs_judgement(project, layout.classifier)


def dates_on_host(project: Path, target: str) -> bool:
    """日付で移す対象か（``MAINTENANCE.md`` が無いか、一覧の無い ``organize: month`` の議事録と作業、#3613）。
    この移動は host が子を起こす前に行う。"""
    if target not in ("minutes", "work"):
        return False
    layout = layouts.read(project, target)
    return layout.rejection is None and layout.classifier is None


def bury_on_host(project: Path, target: str) -> str:
    """子を起こす前に host で移動し、結果を子へ渡す。host の run_id を返す。"""
    with RunLog(cwd=project, dog="doberman", run_kind="patrol") as log:
        log.event_sync("patrol_started", stage="patrol", target=target, role="host_bury", mode="apply")
        if target == "work":
            work_bury.hand_off(project, log, work_bury.bury_works(project, log, dry_run=False))
        else:
            minutes_bury.hand_off(project, log, minutes_bury.bury_minutes(project, log, dry_run=False))
        return log.run_id


def _failed(result: dict) -> bool:
    """動かせなかった・タグや判断に失敗した・点検に失敗した・フォルダ構成を拒否した。

    拒否は ``maintenance`` の要約から読む（``tag`` の無い ``bury`` だけの実行でも同じに効く）。
    """
    tag, report = result.get("tag") or {}, result.get("bury") or {}
    failed = tags.index_failed(result["index"]) or tag.get("failed", 0) > 0 or bool(report.get("failed"))
    failed = failed or (result.get("maintenance") or {}).get("outcome") == "rejected"
    return failed or bool((report.get("judge") or {}).get("failed"))


def _only(result: dict, steps: frozenset[str]) -> dict:
    """行わなかった段のキー（拒否などで入れた仮の ``bury``・``tag``）を落とす。``patrol`` では何も落ちない。"""
    return {key: value for key, value in result.items() if key not in _BOTH or key in steps}


def patrol_target(
    project: Path,
    log: RunLog,
    target: str,
    *,
    limit: int,
    judge_limit: int,
    backend_name: str,
    bury_run: str | None = None,
    steps: frozenset[str] = _BOTH,
    routine_ids: set[str] | None = None,
) -> dict:
    """1 対象の段を今のプロセスで行い、``--json`` と同じ形の結果を返す（``patrol --all`` も使う、#3489）。

    ``routine_ids`` は作業の点検で照合するルーチンの ID（``work_tags.regenerate_index``。作業だけが使う）。
    """
    patrol_sources.observe(project, target)  # 定義の拒否で点検のための走査に入らない場合の印
    return _patrol_one(
        project, log, target, limit=limit, judge_limit=judge_limit, backend_name=backend_name,
        bury_run=bury_run, steps=steps, routine_ids=routine_ids,
    )  # fmt: skip


def _patrol_one(
    project: Path,
    log: RunLog,
    target: str,
    *,
    limit: int,
    judge_limit: int,
    backend_name: str,
    bury_run: str | None,
    steps: frozenset[str],
    routine_ids: set[str] | None = None,
) -> dict:
    if target == "data":
        return data_tags.patrol_data(
            project, log, limit=limit, judge_limit=judge_limit, backend_name=backend_name, steps=steps
        )
    if target == "work":
        # 判断（judge_limit）は 3_Work/MAINTENANCE.md の振り分けだけが使う（#3574）。
        return work_tags.patrol_work(
            project,
            log,
            limit=limit,
            judge_limit=judge_limit,
            backend_name=backend_name,
            bury_run=bury_run,
            steps=steps,
            routine_ids=routine_ids,
        )
    return _patrol_minutes(
        project,
        log,
        limit=limit,
        judge_limit=judge_limit,
        backend_name=backend_name,
        bury_run=bury_run,
        steps=steps,
    )


def run_patrol(
    dir: str,
    *,
    target: str,
    limit: int = 20,
    judge_limit: int | None = None,
    backend_name: str = "claude",
    json_output: bool = False,
    bury_run: str | None = None,
    verb: str = "patrol",
) -> int:
    """対象を整備し、終了コードを返す（0 = 問題なし、1 = 動かせなかった・補完に失敗した・点検に失敗した）。

    ``verb`` は工程の名前（``patrol``・``tag``・``bury``、#3399。CLI の ``patrol``・``patrol --tag``・
    ``patrol --bury``）で、行う段（``STEPS``）と run_kind・開始と完了の
    イベントの名前を決める。``tag``・``bury`` は ``patrol`` の段を 1 つだけ、同じ順・同じ関数で行い、タグを点検する。
    ``judge_limit`` は ``MAINTENANCE.md`` の判断の上限で、``None`` なら ``limit`` と同じ（#3433）。
    """
    steps = STEPS[verb]
    project = _project(dir, json_output)
    judge = limit if judge_limit is None else judge_limit
    if not confinement.is_confined() and needs_llm(project, target, limit, judge, steps):
        # 日付の移動は議事録と作業の段で、host が子を起こす前に行う。data は日付で移動しないので --bury-run を
        # 渡さない。MAINTENANCE.md の読めた議事録は、子が判断の後に振り分ける（host は移動しない、#3393）。
        # host が移すのは、移動と LLM の段の両方を行う patrol だけ（bury だけで LLM が要るのは MAINTENANCE.md の
        # 判断で、その移動は子が行う。tag だけなら移動しない）。
        by_date = dates_on_host(project, target)
        bury_run = bury_on_host(project, target) if by_date and steps == _BOTH else None
        bury_args = ["--bury-run", bury_run] if bury_run else []
        argv = ["doberman", "patrol", confinement.PROJECT_PLACEHOLDER, *_STEP_FLAG[verb]]
        argv += ["--target", target, "--limit", str(limit)]
        # 判断の上限は、--limit と別に指定されたときだけ子へ渡す（--judge-limit を持つのは patrol だけ）。
        judge_args = ["--judge-limit", str(judge_limit)] if judge_limit is not None else []
        rc = confinement.reexec_confined(
            [*argv, *judge_args, "--backend", backend_name, *(["--json"] if json_output else []), *bury_args],
            project_dir=project,
            backend_name=backend_name,
            hydrate_globs=HYDRATE[target],
        )
        if rc is not None:
            if rc == 0:
                with RunLog(cwd=project, dog="doberman", run_kind="index") as log:
                    return int(not object_catalog.refresh(project, log, (target,)))
            return rc
    with RunLog(cwd=project, dog="doberman", run_kind=verb) as log:
        # 何の実行かを最初に残す。途中で止められても doctor で読める（#3257）。
        log.event_sync(
            f"{verb}_started",
            stage="patrol",
            target=target,
            role="child" if confinement.is_confined() else "host",
            mode="apply",
            limit=limit,
            judge_limit=judge,
            backend=backend_name,
            bury_run=bury_run,
        )
        gate_token = (
            tagging.CALL_GATE.set(tagging.CallGate(frozenset({"provider_rate_limited"}), defer_unsent=True))
            if target == "data"
            else None
        )
        try:
            result = patrol_target(
                project,
                log,
                target,
                limit=limit,
                judge_limit=judge,
                backend_name=backend_name,
                bury_run=bury_run,
                steps=steps,
            )
        finally:
            if gate_token is not None:
                tagging.CALL_GATE.reset(gate_token)
        failed = _failed(result)
        if not failed and not object_catalog.refresh(project, log, (target,)):
            failed = True
            result["index"].update(outcome="error", reason="object_catalog_failed")
    result = _only(result, steps)
    if json_output:
        level = "error" if failed else "info"
        envelope = event_handlers.envelope(f"{verb}_completed", {"target": target, **result}, level=level)
        event_handlers.write_jsonl_line(sys.stdout, envelope)
        return int(failed)
    # 議事録の名前の ``[...]`` を rich の書式として解釈させない。長い行やパスは折り返さない。
    console = Console(highlight=False, markup=False, soft_wrap=True)
    errors = Console(stderr=True, highlight=False, markup=False, soft_wrap=True)
    _print_target(target, result, console, errors)
    return int(failed)


#: ``patrol --index``（run_kind ``patrol-index``、Issue #334）の診断の語彙（``doberman doctor`` が読む。形は
#: ``(名前の欄, 数の欄, パスの欄, 失敗か)``）。開始時は点検対象 ``targets``、
#: 例外時は ``target`` と例外の型名 ``reason``、終了時は失敗した対象 ``failed`` と
#: 対象別の結果 ``outcomes``（「名前:結果」）を残す。
INDEX_DIAGNOSTICS = {
    "patrol_index_started": (("targets",), (), (), False),
    "patrol_index_target_failed": (("target", "reason"), (), (), True),
    "patrol_index_completed": (("failed", "outcomes"), (), (), False),
}
INDEXES = {"minutes": "議事録", "work": "作業", "routine": "ルーチン", "data": "データ"}


def _index_only(project: Path, log: RunLog, name: str, regenerate: Callable[[], dict]) -> dict:
    """1 対象を点検し、例外は型名を添えた ``error`` として返す。"""
    try:
        return regenerate()
    except Exception as exc:  # 1 つの失敗で残りの対象の結果まで失わない
        reason = type(exc).__name__
        log.event_sync("patrol_index_target_failed", stage="patrol", level="error", target=name, reason=reason)
        log.mark_failed("patrol_index_target_failed", target=name)
        return {"outcome": "error", "reason": reason}


def run_index(dir: str, *, json_output: bool = False) -> int:
    """全対象を点検して目録を更新する。点検または公開に失敗すると 1、成功すると 0 を返す。

    ``--json`` の ``patrol_index_completed`` は ``indexes`` に、議事録・作業・ルーチン・データの順で対象別の
    ``target``・``path``・``outcome``・``reason``・``failed`` と、``patrol --json`` の ``index`` と同じ件数を持つ。
    議事録・作業・データは、同じ ID を付け直したタグ ``reissued`` も持つ。
    点検に失敗した対象には ``failed`` が立つ。目録の公開に失敗すると全対象が ``object_catalog_failed`` になる。
    """
    project = _project(dir, json_output)
    with RunLog(cwd=project, dog="doberman", run_kind="patrol-index") as log:
        log.event_sync("patrol_index_started", stage="patrol", targets=list(INDEXES))
        routine_ids: set[str] | None = None  # 点検に失敗した場合は作業の点検時に再取得する

        def routines() -> dict:
            nonlocal routine_ids
            index, routine_ids = routine_tags.regenerate_index(project, log)
            return index

        def of(target: str) -> dict:
            result = patrol_target(
                project, log, target, limit=0, judge_limit=0, backend_name="", steps=STEPS["index"],
                routine_ids=routine_ids,
            )  # fmt: skip
            return {key: value for key, value in result["index"].items() if key != "routines"}

        made = {"routine": _index_only(project, log, "routine", routines)}
        for target in ("minutes", "work", "data"):
            made[target] = _index_only(project, log, target, lambda target=target: of(target))
        indexes = [
            {"target": name}
            | made[name]
            | {
                "failed": tags.index_failed(made[name])
                or made[name]["outcome"] == "error"
                or made[name].get("reason") == "maintenance_rejected"
            }
            for name in INDEXES
        ]
        failed = [item["target"] for item in indexes if item["failed"]]
        if not failed and not object_catalog.refresh(project, log):
            for item in indexes:
                item.update(failed=True, outcome="error", reason="object_catalog_failed")
                failed.append(item["target"])
        level = "error" if failed else "info"
        log.event_sync(
            "patrol_index_completed",
            stage="patrol",
            level=level,
            failed=failed,
            outcomes=[f"{item['target']}:{item['outcome']}" for item in indexes],
        )
    if json_output:
        envelope = event_handlers.envelope("patrol_index_completed", {"indexes": indexes}, level=level)
        event_handlers.write_jsonl_line(sys.stdout, envelope)
        return int(bool(failed))
    console = Console(highlight=False, markup=False, soft_wrap=True)
    errors = Console(stderr=True, highlight=False, markup=False, soft_wrap=True)
    for item, label in zip(indexes, INDEXES.values(), strict=True):
        console.print(f"{label}の目次:")
        if item["outcome"] == "skipped":
            errors.print("フォルダ構成（MAINTENANCE.md）を読めなかったので、作り直しませんでした。")
        tags.print_index(item, console, errors)
    return int(bool(failed))


class _Print(NamedTuple):
    """対象ごとの人向けの表示の違い。"""

    name: str  # 整備の呼び名（拒否の文）
    label: str  # タグの段の呼び名
    dated: Callable[[dict, Console, Console], None] | None = None  # 日付の整理の報告（データは日付で整理しない）
    reasons: dict[str, str] | None = None  # 振り分けの理由の、対象に固有の説明


_PRINTS = {
    "minutes": _Print("議事録", "議事録", minutes_bury.print_report),
    "work": _Print("作業", "作業", work_bury.print_report, work_bury._REASON_TEXT),
    "data": _Print("データ", "データのフォルダ"),
}


def _print_target(target: str, result: dict, console: Console, errors: Console) -> None:
    """対象の段の人向けの表示（``--json`` なし）。拒否は ``_failed`` が終了コード 1 にする。

    行わなかった段（``tag``・``bury`` だけの実行で無いキー）は表示しない。移動は ``MAINTENANCE.md`` による振り分けの
    結果（``bury.print_result``）、無ければ日付の整理の報告を出す。
    """
    shown = _PRINTS[target]
    if bury.print_rejected(result, shown.name, errors):
        return
    if "bury" in result and not bury.print_result(result, console, errors, reasons=shown.reasons) and shown.dated:
        shown.dated(result["bury"], console, errors)
    tags.print_tag(result.get("tag"), result["index"], shown.label, console, errors)
