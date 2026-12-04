"""``shepherd correct`` の中立な tool 定義（議事録のリネーム、#1463）。

``StageContext.custom_tools()`` から接続部へ渡し、Claude 接続部が SDK tool に変換する。

設計上の不変則:

- **tool は 1 つだけ**。引数は ``new_name``（ファイル名のみ）で、**対象議事録は tool 引数に
  現れない**。handler が対話中の対象（``MinutesTarget``）を閉包で持つため、モデルは他の
  議事録・他ディレクトリのファイルをリネームできない
- **Bash を開けない**。stage は ``permission_policy: no_bash`` のままで、リネームという
  「Edit/Write では表現できない操作」だけをこの tool として穴開けする（#1382 現象 (4)）
- 追随（sidecar / session / 台帳 / PDF）は ``minutes_rename`` に閉じ、tool は薄い配管に徹する
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from doggies.commands.shepherd.minutes_rename import MinutesRenameError, rename_minutes
from doggies.services.llm.ports import InProcessTool

MINUTES_SERVER_KEY = "minutes"
_RENAME_TOOL = "rename_minutes"

_RENAME_DESCRIPTION = (
    "編集対象の議事録のファイル名を変更する。ファイル名の変更はこの tool でしか実行できない"
    "（Edit / Write では表現できず、Bash も使えない）。同名のファイルが既に在る場合は失敗する。"
)

_RENAME_SCHEMA = {
    "type": "object",
    "properties": {
        "new_name": {
            "type": "string",
            "description": (
                "新しいファイル名。パスを含めずファイル名のみ。"
                "`YYYYMMDD_HHMM_`（会議日 + 会議開始時刻）の prefix と `.md` 拡張子は必須"
            ),
        },
    },
    "required": ["new_name"],
}


class MinutesTarget:
    """対話中の編集対象議事録を指す可変ハンドル。

    リネームで対象パスが変わるため、``correct`` 側（before/after スナップショット・
    ``turn_completed`` の ``minutes_path``）と tool handler が同じ最新パスを見るための共有点。
    """

    def __init__(self, path: Path) -> None:
        self.path = path


def _text_result(payload: dict, *, is_error: bool = False) -> dict[str, Any]:
    """MCP tool 応答（text content 1 個）を組み立てる。"""
    result: dict[str, Any] = {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}]}
    if is_error:
        result["is_error"] = True
    return result


def build_minutes_tools(project_dir: Path, target: MinutesTarget) -> list[InProcessTool]:
    """``project_dir`` / 対象議事録に閉じた tool 定義を作る。

    テストは戻り値の ``.handler`` を直接呼んで検証する。
    """

    async def rename(args: dict[str, Any]) -> dict[str, Any]:
        try:
            result = rename_minutes(project_dir, current=target.path, new_name=str(args.get("new_name") or ""))
        except MinutesRenameError as e:
            return _text_result({"ok": False, "error": str(e)}, is_error=True)
        # 以降のターン・スナップショットが新パスを見るよう、共有ハンドルを差し替える。
        target.path = (project_dir / result.new_rel).resolve()
        return _text_result(
            {
                "ok": True,
                "minutes_path": result.new_rel,
                "followups": result.followups,
                "warnings": result.warnings,
            }
        )

    return [InProcessTool(MINUTES_SERVER_KEY, _RENAME_TOOL, _RENAME_DESCRIPTION, _RENAME_SCHEMA, rename)]
