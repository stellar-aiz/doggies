"""標準入出力でやり取りする道具が、Windows の cp932 既定でも UTF-8 で応じることを数え上げて守る（#22）。

送る側と受ける側が同じ既定の文字コードを使うと誤りが打ち消し合うので、子プロセスには
``PYTHONIOENCODING=cp932`` ``PYTHONUTF8=0`` を強制し、UTF-8 のバイトで送る。
"""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from doggies.cli import tool

SRC = Path(__file__).resolve().parents[2] / "src" / "doggies"

#: ``doggies tool`` の ``-mcp`` 道具のうち、JSON-RPC を自前で読むもの → 起動引数。
SELF_READ = {
    "memory-mcp": [],
    "doberman-context-mcp": [],
    "shepherd-project-mcp": ["receipt.jsonl"],
}
#: 標準入出力を MCP ライブラリ（バイト層）に任せ、自前で文字として読まないもの。
LIBRARY_STDIO = {"husky-research-mcp", "shepherd-doctor-guides-mcp"}
#: 引数で対象を固定する道具（個別の試験で CP932 を確かめる: test_shepherd_minutes_mcp.py）。
COVERED_ELSEWHERE = {"shepherd-minutes-mcp"}


def test_every_registered_mcp_tool_is_in_the_table():
    registered = {name for name in tool.commands if name.endswith("-mcp")}
    unknown = registered - SELF_READ.keys() - LIBRARY_STDIO - COVERED_ELSEWHERE
    assert not unknown, f"対象表に無い -mcp の道具: {sorted(unknown)}（stdin を UTF-8 に固定して表に載せる）"
    assert not (SELF_READ.keys() | LIBRARY_STDIO | COVERED_ELSEWHERE) - registered


@pytest.mark.parametrize("name", sorted(SELF_READ))
def test_self_reading_mcp_tools_answer_in_utf8_under_cp932(name, tmp_path):
    env = {**os.environ, "PYTHONIOENCODING": "cp932", "PYTHONUTF8": "0"}
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "日本語の道具", "arguments": {}}},
    ]
    result = subprocess.run(
        [sys.executable, "-c", "from doggies.cli import cli; cli()", "tool", name, *SELF_READ[name]],
        cwd=tmp_path,
        env=env,
        input="\n".join(json.dumps(r, ensure_ascii=False) for r in requests).encode("utf-8") + b"\n",
        capture_output=True,
        timeout=60,
        check=True,
    )
    replies = [json.loads(line) for line in result.stdout.decode("utf-8").splitlines()]
    assert [reply["id"] for reply in replies] == [1, 2, 3]
    assert replies[2]["error"]["code"] == -32602


def _reads_stdin_as_text(node: ast.AST) -> ast.expr | ast.stmt | None:
    """``for x in sys.stdin`` / ``sys.stdin.read(...)`` / ``sys.stdin.readline(...)``（``.buffer`` は対象外）。"""

    def is_stdin(n: ast.AST) -> bool:
        return (
            isinstance(n, ast.Attribute)
            and n.attr == "stdin"
            and isinstance(n.value, ast.Name)
            and n.value.id in {"sys", "_sys"}
        )

    if isinstance(node, ast.For) and is_stdin(node.iter):
        return node
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in {"read", "readline", "readlines"}
        and is_stdin(node.func.value)
    ):
        return node
    return None


def _pins_stdin(fn: ast.AST, before_line: int) -> bool:
    for node in ast.walk(fn):
        if (
            isinstance(node, ast.Call)
            and getattr(node.func, "id", getattr(node.func, "attr", None)) == "pin_utf8_streams"
            and node.lineno < before_line
            and any(isinstance(a, ast.Attribute) and a.attr == "stdin" for a in node.args)
        ):
            return True
    return False


def test_text_reads_of_stdin_pin_utf8_first():
    offenders = []
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in ast.walk(fn):
                read = _reads_stdin_as_text(node)
                if read is not None and not _pins_stdin(fn, read.lineno):
                    offenders.append(f"{path.relative_to(SRC.parent.parent)}:{read.lineno}")
    assert not offenders, f"pin_utf8_streams(sys.stdin) より前に文字として読んでいる: {offenders}"
