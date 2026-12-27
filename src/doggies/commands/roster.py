"""``doggies roster import`` — 名簿のフォルダから選んだ人を、案件の ``0_KeyContext/team.md`` へ取り込む（#3621）。

名簿の形・``team.md`` の作り方・置き換えの規則は ``services/roster.py`` が正本。ここは CLI と desktop の入口だけを持つ。

- ``--json`` は 1 行の envelope ``roster_imported`` を stdout に出す。失敗も同じ event（``result=failed``）
- 終了コードは、``created`` / ``unchanged`` / ``replaced`` / ``dry_run`` が 0、``not_replaced`` / ``failed`` が 1
- 一覧だけを返す動詞は持たない。``--dry-run`` が、束と人の一覧・今回の選択・今の ``team.md`` と同じか違うかを返す
- 案件の RunLog（``~/.doggies/logs/projects/<案件キー>/project/``、``roster-import``）に ``roster_import`` を 1 つ残す。
  名簿のフォルダ・結果・理由・バイト数と、束ごとの名前・選んだ人数・全員の人数・読めない理由を残す。人の名前と本文は残さない
  （``missing`` も束の名前と件数だけ）。登録されていない案件には RunLog のフォルダも作らない
"""

from __future__ import annotations

import json
import sys
from contextlib import nullcontext
from pathlib import Path

from rich.console import Console

from doggies.commands.jsonl_wire import write_utf8_line
from doggies.services.jsonl_envelope import envelope
from doggies.services.project_registry import registered_org_id
from doggies.services.roster import import_roster
from doggies.services.runlog import RunLog

console = Console(highlight=False)

_RESULT_LABELS = {
    "created": "team.md を作りました",
    "unchanged": "team.md は名簿と同じです（何も変えていません）",
    "replaced": "team.md を名簿の内容で置き換えました",
    "not_replaced": "team.md は名簿と違います。置き換えるには --yes を付けてください（案件側で直した内容は消えます）",
    "failed": "取り込めませんでした",
}
_STATE_LABELS = {
    "absent": "team.md はまだありません",
    "same": "team.md は名簿と同じです",
    "differs": "team.md は名簿と違います",
}


def _log_fields(result: dict) -> dict:
    """RunLog に残す項目。人の名前と本文は残さない。"""
    missing = result.get("missing", [])
    return {
        "roster_dir": result["roster_dir"],
        "result": result["result"],
        "reason": result.get("reason"),
        "state": result.get("state"),
        "bytes": result.get("bytes"),
        "bundles": [
            {
                "unit": bundle["unit"],
                "selected": bundle["selected_count"],
                "total": bundle["total"],
                "error": bundle.get("error"),
            }
            for bundle in result.get("bundles", [])
        ],
        "missing_units": sorted({item["unit"] for item in missing}),
        "missing_count": len(missing),
    }


def _print_text(result: dict, ok: bool) -> None:
    for bundle in result.get("bundles", []):
        if bundle.get("error"):
            console.print(f"{bundle['unit']}  読めません（{bundle['error']}）", markup=False, style="red")
        elif bundle["people"]:
            console.print(f"{bundle['unit']}  {bundle['selected_count']} / {bundle['total']} 人", markup=False)
            for person in bundle["people"]:
                console.print(f"  [{'x' if person['selected'] else ' '}] {person['name']}", markup=False)
        else:
            console.print(f"{bundle['unit']}  {'入れる' if bundle['selected'] else '入れない'}", markup=False)
    for item in result.get("missing", []):
        target = f"{item['unit']}:{item['name']}" if item["name"] else item["unit"]
        console.print(f"名簿に見つかりません: {target}", markup=False, style="yellow")
    if result["result"] == "dry_run":
        console.print(_STATE_LABELS[result["state"]], markup=False)
    elif result["result"] == "failed":
        console.print(f"{_RESULT_LABELS['failed']}: {result['reason']}", markup=False, style="red")
    else:
        console.print(_RESULT_LABELS[result["result"]], markup=False, style=None if ok else "yellow")


def run_import(project: Path, folder: Path, only: list[str], *, dry_run: bool, yes: bool, json_output: bool) -> int:
    """取り込みを実行して結果を出す。``not_replaced`` と ``failed`` は終了コード 1。"""
    project = project.resolve()
    # 登録されていないフォルダには、記録のフォルダも作らない（取り込み自体は service が同じ理由で拒む）
    registered = registered_org_id(project) is not None
    with RunLog(cwd=project, dog="project", run_kind="roster-import") if registered else nullcontext() as log:
        result = import_roster(project, folder, only, dry_run=dry_run, yes=yes)
        if log is not None:
            log.event_sync("roster_import", dry_run=dry_run, **_log_fields(result))
            if result["result"] == "failed":
                log.mark_failed("roster_import_failed", cause=result["reason"])
    ok = result["result"] not in ("failed", "not_replaced")
    if json_output:
        write_utf8_line(sys.stdout, json.dumps(envelope("roster_imported", result), ensure_ascii=False))
    else:
        _print_text(result, ok)
    return 0 if ok else 1
