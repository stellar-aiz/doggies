"""``doberman patrol``・``tag``・``bury``: 蓄積した情報を整備する（#3204、#3206、#3399）。

``patrol`` は bury（しまう）と tag（メタデータを補う）を決まった順に行い、目次を作り直す。``tag`` と ``bury``（#3399）
は、同じ関数・同じ順で段を 1 つだけ行い（``STEPS``。合成の関数に ``steps`` を渡す）、目次を作り直す。``tag`` は移動
しない。``bury`` はメタデータを書かず、LLM を呼ぶのは ``MAINTENANCE.md`` でしまう先を選ぶときだけ（日付の整理は
host で動き、子を起こさない）。host が子の前に移して ``--bury-run`` で渡すのは、両方の段を行う ``patrol`` だけ。
``--json`` は ``patrol`` と同じキーのうち、行った段の ``bury``・``tag`` だけを持つ。``bury --target data`` は、
記録済みの判断と以前のメタデータで決まる直置きのファイルだけを移す（ファイルの値を LLM に聞くのは ``tag`` も行う
実行だけ、#3501）。以下の「段」の説明は ``patrol`` のもので、``tag``・``bury`` はそのうち自分の段だけを行う。

利用者が実行したときと、``--all``（#3489）が繰り返すときだけ動く。対象（``--target``）は本体で固定し、``minutes``
と ``work``（#3210、``work_tags.py``）と
``data``（#3212、``data_tags.py``）。``minutes`` の段は「bury（月・年のフォルダへの移動、``minutes_bury.py``、
#3205）→ 走査 → メタデータの補完 → 目次の再生成」。``work`` も同じ形で、移動は ``work_bury.py``（#3308）。
``data`` は「直置きのファイルをフォルダへしまう → フォルダのタグ ``TAG.md`` → 目次 ``.doggies/index/data/``」（#3501）。

メタデータの補完（``minutes_tags.py``）は既定で LLM を使い、frontmatter の欠けた議事録を古い順に ``--limit`` 件
（既定 20）まで埋める。``--limit 0`` なら LLM を使わず、移動と目次の作り直しだけをする。``MAINTENANCE.md`` で
しまう先を LLM に判断させる件数は ``--judge-limit``（省略すると ``--limit`` と同じ）で別に決められる。Desktop は
補完を 20 件か 50 件にし、判断は 20 件までにする（#3433）。LLM を呼ぶときだけ
自分を confined で再実行し、未整備が無い・``--limit 0`` なら檻も LLM も起こさない
（``project_restructure.run_plan`` と同じ形）。
補完に失敗した議事録があっても目次の再生成まで進む。

移動は host で、子を起こす前に 1 回だけ行う。子を起こすときは、host が自分の RunLog で移動し、結果を
``minutes_bury.hand_off``（作業は ``work_bury.hand_off``）で渡してから ``--bury-run <host の run_id>`` を付けて
再実行する。子は移動せず、渡された結果を
``--json`` の ``bury`` に載せる。子を起こさないときは、1 つの RunLog の中で移動から目次まで行う。
``--dry-run`` は何も変更しない（移動・LLM の呼び出し・子の起動・目次の書き込みをしない）。予定の一覧だけを返す。

案件の整備定義 ``.doggies/doberman/definitions/minutes.md``（#3207）があれば移動より前に読み、その項目も補完して
目次に載せる。定義が検証に落ちたら（``--dry-run`` でも）LLM も檻も起こさず、移動・補完・目次のどれも行わずに
終了コード 1 で終える。host と子のどちらも、段の最初に読んで同じ扱いにする。

案件のフォルダ構成 ``MAINTENANCE.md``（#3393、``maintenance.py``）が ``Minutes/`` の直下にあれば、整備定義の次に読む。
拒否されたら整備定義の拒否と同じく何もせずに終了コード 1 で終える（日付の整理へ黙って切り替えない）。読めたら日付の
移動をせず、「補完 → bury（``bury.py``: LLM の判断 → 機械の移動）→ 目次」の順に動く。**移動は host で 1 回だけ、
の例外**: 振り分けの移動は判断の後に、判断をしたプロセスで行う。LLM を呼ぶ実行では confined の子の中で移す（判断が子の
中で決まるため。host が子の後に移すと、子の ``--json`` に移動の結果を載せられない）。host は移動せず、``--bury-run`` も
渡さない。移動に使う操作と関門（上書きしない・同期の途中は見送る・Shepherd の処理中は動かさない）は日付の移動と同じ。
``data`` も同じく ``2_Data/MAINTENANCE.md`` を読み、直下のデータを振り分ける（``data_tags.patrol_data``）。
``work`` は ``3_Work/MAINTENANCE.md`` を読み、作業フォルダごと振り分ける（#3574、``work_tags.patrol_work``）。段の順は
日付の移動と同じ「移動 → 補完 → 目次」で、移動は議事録と同じく判断をしたプロセスで行う。
``MAINTENANCE.md`` が無い議事録は今までと同じに動き、``--json`` のキーも変わらない。

``work`` と ``data`` も、整備定義 ``definitions/work.md``・``definitions/data.md``（#3255）を段の最初に読む
（``work_tags.patrol_work``・``data_tags.patrol_data``）。拒否されたら、その対象の整備だけを止める。ほかの対象は自分の定義だけを読むので、互いの拒否に影響されない。

議事録の目次 ``.doggies/index/minutes/ALL_INDEX.md``（#3493、``minutes_index.py``）は派生物で、生成の印がある既存の
目次だけを置き換える（1 ファイル、#11）。内容が同じなら書かない。置き換えに失敗しても元の目次は残る（#3019）。
1 実行 = 1 RunLog（``run_kind`` はコマンドの動詞 ``patrol``・``tag``・``bury``）。RunLog の最初に ``{動詞}_started``
（対象・host か子か・``--dry-run`` か・件数・backend・host の run_id）を残し、途中で止められた実行も ``doctor`` で
何だったかを読めるようにする（#3257）。完了の envelope は ``{動詞}_completed``。
段のイベントの ``stage`` は、どの動詞でも ``patrol`` のまま。
"""

from __future__ import annotations

import sys
from pathlib import Path

from rich.console import Console

from doggies.commands.doberman import (
    bury,
    data_bury,
    data_report,
    data_scan,
    data_tags,
    definitions,
    event_handlers,
    minutes_bury,
    minutes_index,
    minutes_tags,
    patrol_sources,
    records,
    tagging,
    usecase_index,
    work_bury,
    work_tags,
)
from doggies.commands.doberman import maintenance as layouts
from doggies.commands.doberman.minutes_ledger import MINUTES_RELDIR, _project
from doggies.domain.doberman import data_tag, work_tag
from doggies.domain.doberman.definition import Field
from doggies.domain.doberman.maintenance import Maintenance
from doggies.domain.doberman.minutes_tag import RESERVED_NAMES
from doggies.services import confinement
from doggies.services.runlog import RunLog

_FAILED = minutes_index.FAILED


def _write_index(project: Path, log: RunLog, fields: tuple[Field, ...]) -> dict:
    """移動・補完の後の場所で議事録を走査し、目次を作り直す。``--json`` の ``index`` に足す値。"""
    patrol_sources.observe(project, "minutes")
    entries, unreadable = minutes_index.scan_entries(project, fields, log)
    return minutes_index.regenerate_index(project, entries, log) | {
        "scanned": len(entries),
        "listed": len(entries),
        "frontmatter_unreadable": [entry.path for entry in entries if entry.problem is not None],
        "unreadable": unreadable,
    }


def _missing_minutes_index(project: Path, log: RunLog, fields: tuple[Field, ...], dry_run: bool) -> dict:
    if not dry_run and (project / minutes_index.INDEX_PATH).is_file():
        return _write_index(project, log, fields)
    log.event_sync("minutes_index_written", stage="patrol", outcome="minutes_dir_missing", listed=0)
    return {"outcome": "minutes_dir_missing", "reason": None, "scanned": 0, "listed": 0}


#: コマンドの動詞 → 行う段（#3399）。``patrol`` は両方を決まった順に、``tag``・``bury`` は片方だけを行う。
STEPS: dict[str, frozenset[str]] = {
    "patrol": frozenset({"bury", "tag"}),
    "tag": frozenset({"tag"}),
    "bury": frozenset({"bury"}),
}
_BOTH = STEPS["patrol"]


def _patrol_minutes(
    project: Path,
    log: RunLog,
    *,
    limit: int,
    judge_limit: int,
    backend_name: str,
    dry_run: bool = False,
    bury_run: str | None = None,
    steps: frozenset[str] = _BOTH,
) -> dict:
    index: dict = {"path": minutes_index.INDEX_PATH}
    # 整備定義（#3207）は移動より前に読む。使えなければ移動・補完・目次のどれもしない（fail closed）。
    loaded = definitions.load(project, "minutes", log, reserved=RESERVED_NAMES)
    if loaded.rejection is not None:
        # 子で拒否したとき（host が読んだ後に書き換えられた）も、host がした移動の結果は載せる。
        bury = minutes_bury.carried(project, log, bury_run) if bury_run else None
        return {
            "definition": loaded.summary(),
            "bury": bury or minutes_bury.empty_report(dry_run=dry_run),
            "tag": {"outcome": "definition_rejected", "limit": limit, "processed": 0, "remaining": 0, "failed": 0},
            "index": index | {"outcome": "skipped", "reason": "definition_rejected", "scanned": 0, "listed": 0},
        }
    # フォルダ構成（#3393）も移動より前に読む。拒否されたら整備定義の拒否と同じく何もしない。無ければ載せない。
    layout = layouts.load(project, "minutes", log)
    summary = {"definition": loaded.summary()} | (
        {"maintenance": layout.summary()} if layout.outcome != "absent" else {}
    )
    if layout.rejection is not None:
        return summary | {
            "bury": minutes_bury.empty_report(dry_run=dry_run),
            "tag": {"outcome": "maintenance_rejected", "limit": limit, "processed": 0, "remaining": 0, "failed": 0},
            "index": index | {"outcome": "skipped", "reason": "maintenance_rejected", "scanned": 0, "listed": 0},
        }
    if layout.classifier is not None:
        return _bury_by_layout(
            project, log, summary, layout.classifier, loaded, limit, judge_limit, backend_name, dry_run, steps
        )
    if not (project / MINUTES_RELDIR).is_dir():
        missing = _missing_minutes_index(project, log, loaded.fields, dry_run)
        return summary | {
            "bury": minutes_bury.empty_report(dry_run=dry_run),
            "tag": {"outcome": "minutes_dir_missing", "limit": limit, "processed": 0, "remaining": 0, "failed": 0},
            "index": index | missing,
        }
    # 移動は走査より前（目次とメタデータの補完は移動後の場所で動く）。host が済ませていれば、その結果を載せる。
    # 一覧の無い organize: month（#3613）も日付の整理で、読んだフォルダ構成の要約は載せる。
    result: dict = dict(summary)
    if "bury" in steps:
        if bury_run is None:
            result["bury"] = minutes_bury.bury_minutes(project, log, dry_run=dry_run)
        else:
            result["bury"] = minutes_bury.carried(project, log, bury_run)
    if dry_run:
        if "tag" in steps:
            result["tag"] = _dry_tag(project, loaded, limit)
        return result | {"index": index | {"outcome": "dry_run", "reason": None}}
    if "tag" in steps:
        result["tag"] = minutes_tags.run_tags(
            project, log, limit=limit, backend_name=backend_name, definition=loaded.definition
        )
    index |= _write_index(project, log, loaded.fields)
    return result | {"index": index}


def _dry_tag(project: Path, loaded: definitions.Loaded, limit: int) -> dict:
    """``--dry-run`` の ``tag``: 未整備の件数だけ（LLM を呼ばず、何も書かない）。"""
    incomplete = len(minutes_tags.scan(project, loaded.definition)[0])
    return {
        "outcome": "dry_run",
        "limit": limit,
        "incomplete": incomplete,
        "processed": 0,
        "failed": 0,
        "remaining": incomplete,
    }


def _bury_by_layout(
    project: Path,
    log: RunLog,
    summary: dict,
    maintenance: Maintenance,
    loaded: definitions.Loaded,
    limit: int,
    judge_limit: int,
    backend_name: str,
    dry_run: bool,
    steps: frozenset[str] = _BOTH,
) -> dict:
    """``MAINTENANCE.md`` のある議事録の段: 補完 → bury（判断と移動）→ 目次。日付の規則では移さない（#3393）。

    補完は ``limit`` 件まで、しまう先の判断は ``judge_limit`` 件まで（#3433）。
    """
    index: dict = {"path": minutes_index.INDEX_PATH}
    result = dict(summary)
    if dry_run:
        if "bury" in steps:
            result["bury"] = bury.bury_minutes(
                project, log, maintenance, limit=judge_limit, backend_name=backend_name, dry_run=True
            )
        if "tag" in steps:
            result["tag"] = _dry_tag(project, loaded, limit)
        return result | {"index": index | {"outcome": "dry_run", "reason": None}}
    # 補完を判断より前に行う（判断の資料は補完後の議事録）。``--json`` のキーの並びは日付の整理とそろえる。
    tag = (
        minutes_tags.run_tags(project, log, limit=limit, backend_name=backend_name, definition=loaded.definition)
        if "tag" in steps
        else None
    )
    if "bury" in steps:
        result["bury"] = bury.bury_minutes(
            project, log, maintenance, limit=judge_limit, backend_name=backend_name, dry_run=False
        )
    if tag is not None:
        result["tag"] = tag
    index |= _write_index(project, log, loaded.fields)
    return result | {"index": index}


HYDRATE = {
    "minutes": ((MINUTES_RELDIR / "**" / "*.md").as_posix(),),
    "work": work_tags.HYDRATE_GLOBS,
    "data": data_scan.HYDRATE_GLOBS,
}


def needs_llm(project: Path, target: str, limit: int, judge_limit: int, steps: frozenset[str] = _BOTH) -> bool:
    """LLM を呼ぶ（= confined で再実行する）か。移動はメタデータの有無を変えないので、移動の前に決めてよい。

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
        loaded = definitions.read(project, "data", reserved=data_tag.RESERVED_NAMES)
        layout = layouts.read(project, "data")
        if loaded.rejection is not None or layout.rejection is not None:
            return False
        if tag and data_scan.needs_llm(project, limit, loaded.fields, loose="bury" in steps):
            return True
        return judge and layout.classifier is not None and data_bury.needs_judgement(project, layout.classifier)
    if target != "minutes" or not (project / MINUTES_RELDIR).is_dir():
        return False
    loaded = definitions.read(project, "minutes", reserved=RESERVED_NAMES)
    layout = layouts.read(project, "minutes")
    if loaded.rejection is not None or layout.rejection is not None:
        return False  # 移動も檻も起こさず、host のまま拒否を報告する
    if tag and minutes_tags.scan(project, loaded.definition)[0]:
        return True
    return judge and layout.classifier is not None and bury.minutes_need_judgement(project, layout.classifier)


def _work_needs_llm(project: Path, limit: int, judge: bool) -> bool:
    """作業: 補完（``limit`` 件）か、``3_Work/MAINTENANCE.md`` の振り分けの判断（#3574）が要るか。"""
    loaded = definitions.read(project, "work", reserved=work_tag.RESERVED_NAMES)
    layout = layouts.read(project, "work")
    if loaded.rejection is not None or layout.rejection is not None:
        return False  # 檻を起こさず、host のまま拒否を報告する
    if work_tags.needs_llm(project, limit, loaded.fields, layout.classifier):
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
    """動かせなかった・補完や判断に失敗した・目次を書けなかった・定義かフォルダ構成を拒否した。

    拒否は ``definition``・``maintenance`` の要約から読む（``tag`` の無い ``bury`` だけの実行でも同じに効く）。
    """
    tag, report = result.get("tag") or {}, result.get("bury") or {}
    failed = result["index"]["outcome"] in _FAILED or tag.get("failed", 0) > 0 or bool(report.get("failed"))
    rejected = result["definition"]["outcome"] == "rejected"
    failed = failed or rejected or (result.get("maintenance") or {}).get("outcome") == "rejected"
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
    dry_run: bool = False,
    bury_run: str | None = None,
    steps: frozenset[str] = _BOTH,
) -> dict:
    """1 対象の段を今のプロセスで行い、``--json`` と同じ形の結果を返す（``patrol --all`` も使う、#3489）。

    その対象の目次を作り直したら、ユースケースの目次も作り直す（``index.usecases``。どの対象の後にも、#3572）。
    """
    patrol_sources.observe(project, target)  # 定義の拒否で目次の走査に入らない場合の印
    result = _patrol_one(
        project, log, target, limit=limit, judge_limit=judge_limit, backend_name=backend_name, dry_run=dry_run,
        bury_run=bury_run, steps=steps,
    )  # fmt: skip
    if result["index"]["outcome"] in _REINDEXED:
        result["index"]["usecases"] = usecase_index.regenerate(project, log)
    return result


#: 対象の目次を作り直そうとした outcome（ユースケースの目次も作り直す）。拒否・--dry-run・フォルダが無いときは除く。
_REINDEXED = frozenset(("written", "unchanged", "refused_unmarked", "write_failed"))


def _patrol_one(
    project: Path,
    log: RunLog,
    target: str,
    *,
    limit: int,
    judge_limit: int,
    backend_name: str,
    dry_run: bool,
    bury_run: str | None,
    steps: frozenset[str],
) -> dict:
    if target == "data":
        return data_tags.patrol_data(
            project, log, limit=limit, judge_limit=judge_limit, backend_name=backend_name, dry_run=dry_run, steps=steps
        )
    if target == "work":
        # 判断（judge_limit）は 3_Work/MAINTENANCE.md の振り分けだけが使う（#3574）。
        return work_tags.patrol_work(
            project,
            log,
            limit=limit,
            judge_limit=judge_limit,
            backend_name=backend_name,
            dry_run=dry_run,
            bury_run=bury_run,
            steps=steps,
        )
    return _patrol_minutes(
        project,
        log,
        limit=limit,
        judge_limit=judge_limit,
        backend_name=backend_name,
        dry_run=dry_run,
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
    dry_run: bool = False,
    bury_run: str | None = None,
    verb: str = "patrol",
) -> int:
    """対象を整備し、終了コードを返す（0 = 問題なし、1 = 動かせなかった・補完に失敗した・目次を書けなかった）。

    ``verb`` はコマンドの動詞（``patrol``・``tag``・``bury``、#3399）で、行う段（``STEPS``）と run_kind・開始と完了の
    イベントの名前を決める。``tag``・``bury`` は ``patrol`` の段を 1 つだけ、同じ順・同じ関数で行い、目次を作り直す。
    ``judge_limit`` は ``MAINTENANCE.md`` の判断の上限で、``None`` なら ``limit`` と同じ（#3433）。
    """
    steps = STEPS[verb]
    project = _project(dir, json_output)
    judge = limit if judge_limit is None else judge_limit
    if not dry_run and not confinement.is_confined() and needs_llm(project, target, limit, judge, steps):
        # 日付の移動は議事録と作業の段で、host が子を起こす前に行う。data は日付で移動しないので --bury-run を
        # 渡さない。MAINTENANCE.md の読めた議事録は、子が判断の後に振り分ける（host は移動しない、#3393）。
        # host が移すのは、移動と LLM の段の両方を行う patrol だけ（bury だけで LLM が要るのは MAINTENANCE.md の
        # 判断で、その移動は子が行う。tag だけなら移動しない）。
        by_date = dates_on_host(project, target)
        bury_run = bury_on_host(project, target) if by_date and steps == _BOTH else None
        bury_args = ["--bury-run", bury_run] if bury_run else []
        argv = ["doberman", verb, confinement.PROJECT_PLACEHOLDER, "--target", target, "--limit", str(limit)]
        # 判断の上限は、--limit と別に指定されたときだけ子へ渡す（--judge-limit を持つのは patrol だけ）。
        judge_args = ["--judge-limit", str(judge_limit)] if judge_limit is not None else []
        rc = confinement.reexec_confined(
            [*argv, *judge_args, "--backend", backend_name, *(["--json"] if json_output else []), *bury_args],
            project_dir=project,
            backend_name=backend_name,
            hydrate_globs=HYDRATE[target],
        )
        if rc is not None:
            return rc
    with RunLog(cwd=project, dog="doberman", run_kind=verb) as log:
        # 何の実行かを最初に残す。途中で止められても doctor で読める（#3257）。
        log.event_sync(
            f"{verb}_started",
            stage="patrol",
            target=target,
            role="child" if confinement.is_confined() else "host",
            mode="dry_run" if dry_run else "apply",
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
                dry_run=dry_run,
                bury_run=bury_run,
                steps=steps,
            )
        finally:
            if gate_token is not None:
                tagging.CALL_GATE.reset(gate_token)
    result = _only(result, steps)
    failed = _failed(result)
    if json_output:
        level = "error" if failed else "info"
        envelope = event_handlers.envelope(f"{verb}_completed", {"target": target, **result}, level=level)
        event_handlers.write_jsonl_line(sys.stdout, envelope)
        return int(failed)
    # 議事録の名前の ``[...]`` を rich の書式として解釈させない。長い行やパスは折り返さない。
    console = Console(highlight=False, markup=False, soft_wrap=True)
    errors = Console(stderr=True, highlight=False, markup=False, soft_wrap=True)
    if target in ("work", "data"):
        (work_tags if target == "work" else data_report).print_result(result, console, errors)
    else:
        _print_minutes(result, console, errors)
    usecase_index.print_result((result.get("index") or {}).get("usecases"), console, errors)
    return int(failed)


def _print_minutes(result: dict, console: Console, errors: Console) -> None:
    """議事録の段の人向けの表示（``--json`` なし）。拒否は ``_failed`` が終了コード 1 にする。

    行わなかった段（``tag``・``bury`` だけの実行で無いキー）は表示しない。
    """
    index, tag = result["index"], result.get("tag")
    if (definition := result["definition"])["outcome"] == "rejected":
        errors.print(f"整備定義 {definition['path']} を使えません: {definition['message']}。")
        errors.print("直すか、ファイルを外してから、もう一度実行してください。議事録の整備はしませんでした。")
        return
    if bury.print_rejected(result, "議事録", errors):
        return
    if "bury" in result and not bury.print_result(result, console, errors):
        minutes_bury.print_report(result["bury"], console, errors)
    if index["outcome"] == "dry_run":
        pending = f"（メタデータの未整備 {tag['incomplete']} 件）" if tag else ""
        console.print(f"何も変更していません（--dry-run）。LLM も呼んでいません{pending}。")
        return
    if tag is not None:
        _print_tag(tag, console, errors)
    messages = {
        "written": f"目次を書き込みました: {index['path']}（{index['listed']} 件）",
        "unchanged": f"目次は最新です（変化なし、{index['listed']} 件）: {index['path']}",
        "minutes_dir_missing": f"{MINUTES_RELDIR.as_posix()} がありません。目次は作りませんでした。",
        "refused_unmarked": (
            f"{index['path'].rsplit('/', 1)[0]} に doggies が作ったものではないファイルがあるので、書きませんでした。"
        ),
        "write_failed": f"{index['path']} を書き込めませんでした（{index['reason']}）。元の内容は残っています。",
    }
    (errors if index["outcome"] in _FAILED else console).print(messages[index["outcome"]])
    for path in index.get("frontmatter_unreadable", []):
        console.print(f"- frontmatter を読めなかった議事録: {path}")
    for path in index.get("unreadable", []):
        console.print(f"- 読めなかった議事録: {path}")


#: 補完の失敗の理由のうち、名前だけでは分かりにくいものの説明（#3260）。ほかは名前をそのまま出す。
_TAG_REASONS = {
    **tagging.REASON_TEXT,
    records.PATH_TOO_LONG: (
        "議事録を書き換える場所のパスが長すぎます。Windows の 260 文字の上限を超えています。"
        "プロジェクトを浅い場所へ移してください"
    ),
}


def _print_tag(tag: dict, console: Console, errors: Console) -> None:
    if tag["outcome"] == "nothing_to_do":
        console.print("メタデータ（参加者・議題など）の補完が必要な議事録はありません。")
    elif tag["outcome"] == "limit_zero":
        console.print(
            f"--limit 0 のため、LLM を使ったメタデータの補完はしませんでした（未整備 {tag['incomplete']} 件）。"
        )
    elif tag["outcome"] == "processed":
        console.print(
            f"議事録のメタデータを補完しました: {tag['processed']} 件を処理し、{tag['written']} 件に書き足しました"
            f"（残り {tag['remaining']} 件）。"
        )
        if tag["remaining"]:
            console.print("続きは同じコマンドをもう一度実行してください。")
    for item in tag.get("results", []):
        if item["outcome"] == "failed":
            reason = _TAG_REASONS.get(item["reason"], item["reason"])
            errors.print(f"- メタデータを補完できなかった議事録: {item['path']}（{reason}）")
        elif item["outcome"] == "changed":
            console.print(f"- 実行中に内容が変わったため書かなかった議事録: {item['path']}")
    for item in tag.get("unsupported", []):
        reason = _TAG_REASONS.get(item["reason"], item["reason"])
        console.print(f"- メタデータを書き足せない議事録: {item['path']}（{reason}）")
