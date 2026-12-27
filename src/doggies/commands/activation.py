"""``doggies activation status`` / ``doggies activation import <file>`` — 利用の許諾を確かめる・読み込む。

検証・置き場・ファイルの形は ``services/activation.py`` が正本。ここは CLI と desktop の入口だけを持つ。
呼ぶのは fat の desktop の起動時と、その許諾の画面。CLI を直接使う経路は、この結果で何も止めない。

- ``--json`` は 1 行の envelope ``activation_status`` を stdout に出す。``import`` は同じ envelope に ``imported``
  （読み込んだファイルの結果）を足す
- 終了コードは、``allowed`` なら 0、そうでなければ 1
- どの犬のものでもなく project にも属さないので、RunLog は home の下（``~/.doggies/logs/activation/``）に置く。
  ``activation_checked``（この PC のアカウント、置き場、ファイルごとの結果）と、``import`` のときは
  ``activation_imported``（選んだファイルのパス、結果、写したか）を残す。名簿の中身は残さない（件数だけ）。
  語彙は共有の診断の手引き（``core/doctor/shared/activation.md``）
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from rich.console import Console

from doggies.commands.jsonl_wire import write_utf8_line
from doggies.services import activation
from doggies.services.jsonl_envelope import envelope
from doggies.services.runlog import RunLog

console = Console(highlight=False)

#: RunLog の ``dog``。
RUNLOG_DOG = "activation"

_RESULT_LABELS = {
    "ok": "使えます",
    "unreadable": "読めません",
    "malformed": "activation key file の形ではありません",
    "unsupported_format": "この版では読めない形式です",
    "public_key_missing": "このビルドには検証用の公開鍵が入っていません",
    "bad_signature": "署名が合いません",
    "not_yet_effective": "まだ開始の時刻になっていません",
    "expired": "期限が切れています",
    "account_not_listed": "この PC のアカウントが一覧にありません",
    "store_unwritable": "置き場に書けません",
}


def _print_text(result: dict) -> None:
    account = result["account"]
    console.print("この PC のアカウント: " + json.dumps(account, ensure_ascii=False), markup=False)
    imported = result.get("imported")
    if imported is not None:
        console.print(f"読み込み: {_RESULT_LABELS.get(imported['result'], imported['result'])}", markup=False)
    for entry in result["files"]:
        console.print(f"  {entry['file']}  {_RESULT_LABELS.get(entry['result'], entry['result'])}", markup=False)
    console.print(
        "許諾: " + ("あり" if result["allowed"] else "なし"),
        markup=False,
        style=None if result["allowed"] else "yellow",
    )


def run(source: Path | None = None, *, json_output: bool = False) -> int:
    """``source`` があれば読み込んでから、置き場を確かめて結果を出す。許諾が無ければ終了コード 1。"""
    with RunLog(
        cwd=Path.home(), local_only=True, dog=RUNLOG_DOG, run_kind="import" if source is not None else "status"
    ) as log:
        imported = None
        if source is not None:
            imported = activation.import_file(source)
            log.event_sync(
                "activation_imported",
                level="info" if imported["stored"] != "refused" else "warning",
                source=str(source),
                **imported,
            )
        result = activation.status()
        log.event_sync("activation_checked", level="info" if result["allowed"] else "warning", **result)
        log.write_summary(allowed=result["allowed"], files=len(result["files"]))
        if imported is not None:
            result = {**result, "imported": imported}
    if json_output:
        write_utf8_line(sys.stdout, json.dumps(envelope("activation_status", result), ensure_ascii=False))
    else:
        _print_text(result)
    return 0 if result["allowed"] else 1
