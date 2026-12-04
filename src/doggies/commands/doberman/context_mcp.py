"""One Doberman-owned MCP tool set for Claude in-process and Codex stdio.

``usecase`` reads, saves and deletes usecase definitions (#3537, ``usecase_files``) and declines the candidates
and reviews that ``patrol --all`` found (#3551, #3559).

The first result of ``maintenance`` and ``usecase`` in one tool set carries the procedure for that work
(``procedures``, #3714); the event ``context_procedure_sent`` names which one.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from doggies.commands.doberman import (
    context_files,
    context_proposals,
    maintenance_files,
    minutes_ledger,
    procedures,
    usecase_files,
)
from doggies.commands.doberman.maintenance import TARGET_DIRS
from doggies.commands.work.find import KINDS, find_work_candidates
from doggies.domain.doberman import usecase_index as usecase
from doggies.domain.doberman.track import CANDIDATE_ID
from doggies.services.project_memory import ProjectMemory, tool_schema, usage
from doggies.services.llm.ports import InProcessTool
from doggies.services.runlog import RunLog, current_runlog

CONTEXT_SCHEMA = {
    "type": "object",
    "properties": {
        "command": {"type": "string", "enum": ["read", "write", "propose", "no_change"]},
        "path": {"type": "string", "enum": ["charter.md", "stakeholders.md"]},
        "expected": {"type": "string"},
        "text": {"type": "string"},
    },
    "required": ["command"],
    "if": {"properties": {"command": {"const": "no_change"}}},
    "then": {"maxProperties": 1},
    "else": {"required": ["path"]},
    "additionalProperties": False,
}
# 経緯の置き場（#3731）。追記だけで、path も版も取らない
HISTORY_SCHEMA = {
    "type": "object",
    "properties": {"command": {"type": "string", "enum": ["read", "append"]}, "text": {"type": "string"}},
    "required": ["command"],
    "additionalProperties": False,
}
MEMORY_SCHEMA = tool_schema(writable=True)
USECASE_SCHEMA = {
    "type": "object",
    "properties": {
        "command": {"type": "string", "enum": list(usecase_files.COMMANDS)},
        "name": {"type": "string", "pattern": f"^{usecase.NAME.pattern}$"},
        "expected": {"type": "string"},
        "description": usecase.SCHEMA["properties"]["description"],
        "find": usecase.SCHEMA["properties"]["find"],
        "guide": {"type": "string", "maxLength": usecase.MAX_GUIDE_CHARS},
        "candidate": {"type": "string", "pattern": f"^{CANDIDATE_ID.pattern}$"},
    },
    # decline は name を取らない。命令ごとの必須は ``_required`` が見る（#3551）
    "required": ["command"],
    "additionalProperties": False,
}
MAINTENANCE_SCHEMA = {
    "type": "object",
    "properties": {
        "command": {"type": "string", "enum": ["read", "save"]},
        "target": {"type": "string", "enum": list(TARGET_DIRS)},
        "expected": {"type": "string"},
        "organize": {"enum": [None, "month"]},
        "folders": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"name": {"type": "string"}, "description": {"type": "string"}},
                "required": ["name", "description"],
                "additionalProperties": False,
            },
        },
        "criteria": {"type": "string"},
    },
    "required": ["command", "target"],
    "additionalProperties": False,
    "if": {"properties": {"command": {"const": "save"}}},
    "then": {"required": ["expected", "organize", "folders", "criteria"]},
    "else": {"maxProperties": 2},
}
_MAINTENANCE_INPUT = Draft202012Validator(MAINTENANCE_SCHEMA)
_MAINTENANCE_DESCRIPTION = (
    "議事録（minutes）・データ（data）・作業（work）の整理ルールを read で確認し、利用者の合意後に save する。"
    "save の expected は利用者に提示した案を作ったときの version（新規は missing）。承認後の read の版に差し替えない。"
)
WORK_FIND_SCHEMA = {
    "type": "object",
    "properties": {"kind": {"type": "string", "enum": list(KINDS)}, "query": {"type": "string", "minLength": 1}},
    "required": ["kind", "query"],
    "additionalProperties": False,
}
_WORK_FIND_DESCRIPTION = "案件の実在する作業を作業名・ルーチン名・言葉で検索する（読み取り専用）。"
_USECASE_DESCRIPTION = (
    "探し方（ユースケース）を決めるときは最初に start を呼ぶ（候補と見直しを返す）。"
    "定義を read / save / delete し、断られた候補・残す見直しは decline に candidate（id）を渡す。"
    "書けるのは定義だけで、値（description・find・guide）を渡す。"
    "save・delete の expected は read の version（新規は missing）。"
)


_CONTEXT_FILE_DESCRIPTION = (
    "プロジェクト基本文脈の charter.md・stakeholders.md の 2 ファイルだけを read / write する。"
    "write は、合意した部分だけを改めた全文を text に、直前の read の version を expected に渡す。"
    "conflict が返ったら読み直し、今の内容に合わせて提案し直す。"
    "propose と no_change は、依頼に添えた指示で使うよう求められた自動の更新案の会話でだけ使う"
    "（ほかの会話では受け付けない）。"
    "その会話では write せず、propose に expected と提案する全文を渡し、更新不要と確認できた場合だけ no_change を使う。"
)


_HISTORY_DESCRIPTION = (
    "0_KeyContext/history.md（もう有効でない経緯の置き場）を read し、1 件（2,000 字まで）を text で append する。"
    "1 件は、何が（旧 → 新。新が無ければ完了・失効）、いつ・なぜ（変わった日と根拠。議事録の名前か利用者の判断）、"
    "元の場所（charter.md・stakeholders.md の何の節か）に答える。見出し名・書式は自由だが見出しは ### 以下。"
    "## の日付の見出しは道具が付ける移した日。"
)


@dataclass(frozen=True)
class _ToolDefinition:
    schema: dict
    description: str


_TOOLS = {
    "context_file": _ToolDefinition(
        CONTEXT_SCHEMA,
        _CONTEXT_FILE_DESCRIPTION,
    ),
    "history": _ToolDefinition(HISTORY_SCHEMA, _HISTORY_DESCRIPTION),
    "minutes_read": _ToolDefinition(
        {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
            "additionalProperties": False,
        },
        "更新案の根拠となる議事録を、プロジェクト相対パスで読む。",
    ),
    # 更新案の会話では書き込みを断る決まりがあるので、共有メモリの道具を自分で持つ（#3682）。説明と入力の形は共有のもの
    "memory": _ToolDefinition(MEMORY_SCHEMA, usage(writable=True)),
    "work_find": _ToolDefinition(WORK_FIND_SCHEMA, _WORK_FIND_DESCRIPTION),
    "usecase": _ToolDefinition(USECASE_SCHEMA, _USECASE_DESCRIPTION),
    "maintenance": _ToolDefinition(MAINTENANCE_SCHEMA, _MAINTENANCE_DESCRIPTION),
}
#: 更新案の会話でも使える読むだけの命令（``usecase`` の ``start`` は候補と見直しを読む、#3714）。
_READ_ONLY_COMMANDS = ("read", "list", "search", "start")
#: 会話に出す道具の名前（Claude の許可ツールと Codex の enabled_tools の正）。
TOOL_NAMES: tuple[str, ...] = tuple(_TOOLS)
_TYPES: dict[str, type] = {"limit": int, "find": list}
_TYPE_NAMES = {str: "文字列", int: "整数", list: "配列"}


def codex_config(project: Path, chat_key: str | None = None) -> dict:
    args = (
        ["tool", "doberman-context-mcp"]
        if getattr(sys, "frozen", False)
        else ["-m", "doggies.commands.doberman.context_mcp"]
    )
    if chat_key:
        args.append(chat_key)
    return {
        "mcp_servers": {
            "doberman_context": {
                "command": sys.executable,
                "args": args,
                "cwd": str(project.resolve()),
                "enabled_tools": list(TOOL_NAMES),
            }
        }
    }


def _required(name: str, args: dict[str, Any]) -> list[str]:
    """命令ごとの必須の引数。``usecase`` の decline は candidate、ほかは name（#3551 の前と同じ）。"""
    if name == "context_file":
        return ["command", "path"]
    if name != "usecase":
        return list(_TOOLS[name].schema["required"])
    command = args.get("command")
    return ["command"] if command == "start" else ["command", "candidate" if command == "decline" else "name"]


#: 更新案の会話で、書かずに案へ預ける（または読む）呼び出し → (引数の名前, 処理)。#3732 で history の append を足した。
_PROPOSAL_CALLS: dict[tuple[str, Any], tuple[set[str], Callable[[Path, str, dict], dict]]] = {
    ("minutes_read", None): ({"path"}, lambda project, _key, args: minutes_ledger.read_source(project, args["path"])),
    ("context_file", "no_change"): (
        {"command"},
        lambda project, key, _args: context_proposals.stage_no_change(project, key),
    ),
    ("context_file", "propose"): (
        {"command", "path", "expected", "text"},
        lambda project, key, args: context_proposals.stage(project, key, args["path"], args["expected"], args["text"]),
    ),
    ("history", "append"): (
        {"command", "text"},
        lambda project, key, args: context_proposals.stage_history(project, key, args["text"]),
    ),
}


class DobermanTools:
    def __init__(self, project: Path, chat_key: str | None = None) -> None:
        self.project = project
        self.chat_key = chat_key
        self.memory = ProjectMemory(project, writable=True)
        # 手順を添えた道具の名前。この道具の集まり（会話のプロセス）で 1 回だけ添える（#3714）
        self.procedures_sent: set[str] = set()

    def _restricted_operation(self, name: str, args: dict[str, Any]) -> dict | None:
        """更新案の会話と、返事の前の整理の会話（#3735）は書く命令を拒む。台帳は 1 回だけ読む。"""
        mode = context_proposals.restriction(self.project, self.chat_key)
        if mode is None:
            return None
        if mode == "proposal" and (result := self._proposal_operation(name, args)) is not None:
            return result
        if name != "work_find" and args.get("command") not in _READ_ONLY_COMMANDS:
            context_proposals.event(f"context_{mode}_write_denied", tool=name)
            return {"ok": False, "reason": f"{mode}_read_only"}
        return None

    def _proposal_operation(self, name: str, args: dict[str, Any]) -> dict | None:
        """更新案の会話だけの命令（議事録を読む・案を置く・変更なし）。"""
        chat_key = str(self.chat_key)
        command = args.get("command")
        if (staging := _PROPOSAL_CALLS.get((name, command))) is not None:
            fields, handler = staging
            if set(args) != fields or not all(isinstance(v, str) for v in args.values()):
                return _invalid_params(name)
            return handler(self.project, chat_key, args)
        return None

    def call(self, name: str, args: dict[str, Any]) -> dict:
        result = self._call(name, args)
        procedure = procedures.BY_TOOL.get(name)
        # 断られた結果には添えない（更新案の会話の拒否・引数の誤りで 1 回きりを使わない）
        if procedure is None or name in self.procedures_sent or not result["ok"]:
            return result
        self.procedures_sent.add(name)
        if (log := current_runlog()) is not None:
            log.event_sync("context_procedure_sent", stage="reframe", procedure=name)
        return result | {"procedure": procedure}

    def _call(self, name: str, args: dict[str, Any]) -> dict:
        if (result := self._restricted_operation(name, args)) is not None:
            return result
        if name == "maintenance":
            return _maintenance(self.project, args)
        definition = _TOOLS.get(name)
        if (
            definition is None
            or set(args) - set(definition.schema["properties"])
            or set(_required(name, args)) - set(args)
            or not all(type(value) is _TYPES.get(key, str) for key, value in args.items())
        ):
            # 説明は usecase だけに付ける（context_file・memory の返しは変えない）
            return _invalid_params(name, _problem(USECASE_SCHEMA, args) if name == "usecase" else None)
        if name == "usecase" and args["command"] == "start" and set(args) != {"command"}:
            return _invalid_params(name, "start には command だけを渡してください")
        if name in ("work_find", "minutes_read"):
            return _search(self.project, name, args)
        if name == "context_file":
            return context_files.operate(self.project, **args)
        if name == "history":
            return _history(self.project, args)
        if name == "usecase":
            return usecase_files.operate(self.project, **args)
        try:
            return self.memory.operate(**args)
        except TypeError:
            return _invalid_params(name)


def _search(project: Path, name: str, args: dict) -> dict:
    if name == "minutes_read":
        return minutes_ledger.read_source(project, args["path"])
    try:
        return {"ok": True, "candidates": find_work_candidates(project, args["kind"], args["query"])}
    except ValueError:
        return _invalid_params(name)
    except OSError as exc:
        return {"ok": False, "reason": type(exc).__name__}


def _history(project: Path, args: dict[str, Any]) -> dict:
    if args["command"] == "read" and set(args) == {"command"}:
        return context_files.read_history(project)
    if args["command"] == "append":
        return context_files.append_history(project, args.get("text", ""))
    return _invalid_params("history")


def _maintenance(project: Path, args: dict[str, Any]) -> dict:
    if _MAINTENANCE_INPUT.is_valid(args):
        return maintenance_files.operate(project, **args)
    target = args.get("target")
    if (log := current_runlog()) is not None:
        log.event_sync(
            "maintenance_rule_rejected",
            stage="reframe",
            target=target if isinstance(target, str) and target in TARGET_DIRS else "unknown",
            reason="invalid_params",
            location="arguments",
        )
    return {
        "ok": False,
        "reason": "invalid_params",
        "location": "arguments",
        "message": "read は command・target のみ、save は expected・organize・folders・criteria も指定します。",
    }


def _invalid_params(name: str, message: str | None = None) -> dict:
    if (log := current_runlog()) is not None:
        log.event_sync("context_tool_rejected", stage="reframe", tool=name, reason="invalid_params")
    return {"ok": False, "reason": "invalid_params"} | ({"message": message} if message else {})


def _problem(schema: dict, args: dict[str, Any]) -> str:
    """引数のどこが違うかの説明（引数の名前と型だけ。値は含めない）。"""
    allowed = list(schema["properties"])
    if set(args) - set(allowed):
        return f"知らない引数があります。使えるのは {'・'.join(allowed)} だけです"
    if missing := [key for key in _required("usecase", args) if key not in args]:
        return f"{'・'.join(missing)} が要ります"
    wrong = [key for key, value in args.items() if type(value) is not _TYPES.get(key, str)]
    return "・".join(f"{key} は{_TYPE_NAMES[_TYPES.get(key, str)]}" for key in wrong) + "で渡してください"


def build_tools(project: Path, chat_key: str | None = None) -> list[InProcessTool]:
    operations = DobermanTools(project, chat_key)

    def handler(name: str):
        async def run(args: dict[str, Any]) -> dict[str, Any]:
            return _claude_result(operations.call(name, args))

        return run

    return [
        InProcessTool("doberman_context", name, tool.description, tool.schema, handler(name))
        for name, tool in _TOOLS.items()
    ]


def _claude_result(result: dict) -> dict:
    return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}], "is_error": not result["ok"]}


def _dispatch(message: dict, tools: DobermanTools) -> dict | None:
    request_id = message.get("id")
    if request_id is None:
        return None
    method = message.get("method")
    if method == "initialize":
        result = {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "doggies-doberman-context", "version": "1.0"},
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {
            "tools": [
                {"name": name, "description": tool.description, "inputSchema": tool.schema}
                for name, tool in _TOOLS.items()
            ]
        }
    elif method == "tools/call":
        params = message.get("params")
        args = params.get("arguments") if isinstance(params, dict) else None
        name = params.get("name") if isinstance(params, dict) else None
        if not isinstance(args, dict) or name not in _TOOLS:
            _invalid_params(name if isinstance(name, str) and name in _TOOLS else "unknown")
            return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32602, "message": "invalid_params"}}
        result = _claude_result(tools.call(name, args))
        result["isError"] = result.pop("is_error")
    else:
        return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32601, "message": "method_not_found"}}
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def main(chat_key: str | None = None) -> None:
    # MCP stdio is UTF-8 regardless of the host's Windows code page.
    for stream in (sys.stdin, sys.stdout):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8")
    project = Path.cwd()
    tools = DobermanTools(project, chat_key)
    for line in sys.stdin:
        try:
            message = json.loads(line)
            if isinstance(message, dict):
                # Codex terminates stdio servers without a graceful EOF. A
                # short RunLog per tool call has a truthful terminal status.
                if message.get("method") == "tools/call":
                    with RunLog(cwd=project, dog="doberman", run_kind="context-operation"):
                        response = _dispatch(message, tools)
                else:
                    response = _dispatch(message, tools)
                if response is not None:
                    print(json.dumps(response, ensure_ascii=False), flush=True)
        except (ValueError, TypeError):
            continue


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else None)
