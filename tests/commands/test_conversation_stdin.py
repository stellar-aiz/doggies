"""会話のプロセスが標準入力から読む命令（Husky と Doberman で共有。Issue #388）。"""

import asyncio
import json
import subprocess
import sys
import threading

import pytest

from doggies.commands import conversation_host


def test_stdin_commands_reads_real_subprocess_pipe():
    """Windows の匿名 pipe も通す。SDK や資格情報を使わない。"""
    script = """
import asyncio, json
from doggies.commands import conversation_host as session
session._STDIN_LINE_LIMIT = 64
async def main():
    commands = [command async for command in session.stdin_commands()]
    print(json.dumps(commands))
asyncio.run(main())
"""
    lines = [
        {"type": "prompt", "text": "こんにちは"},
        {"type": "stop"},
        {"type": "close"},
    ]
    data = b"\n".join(json.dumps(line, ensure_ascii=False).encode() for line in lines)
    data += b"\n\nnot-json\n[]\n" + b"x" * 70 + b"\n" + b'{"type":"stop"}\n'
    result = subprocess.run([sys.executable, "-c", script], input=data, capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    assert json.loads(result.stdout) == [
        *lines,
        {"type": "invalid", "reason": "invalid_json"},
        {"type": "invalid", "reason": "not_an_object"},
        {"type": "invalid", "reason": "line_too_large"},
        {"type": "stop"},
    ]


@pytest.mark.parametrize("fail_after_line", [False, True])
def test_stdin_commands_propagates_pipe_error(monkeypatch, fail_after_line):
    class BrokenPipe:
        def __init__(self):
            self.buffer = self
            self.lines = [b'{"type":"prompt","text":"hello"}\n'] if fail_after_line else []

        def readline(self, _limit):
            if self.lines:
                return self.lines.pop(0)
            raise OSError("read failed")

    monkeypatch.setattr(conversation_host.sys, "stdin", BrokenPipe())

    async def read():
        commands = conversation_host.stdin_commands()
        if fail_after_line:
            assert await commands.__anext__() == {"type": "prompt", "text": "hello"}
        with pytest.raises(OSError, match="read failed"):
            await asyncio.wait_for(commands.__anext__(), timeout=1)

    asyncio.run(read())


def test_stdin_commands_reports_startup_error(monkeypatch):
    class BrokenInput:
        @property
        def buffer(self):
            raise OSError("pipe unavailable")

    monkeypatch.setattr(conversation_host.sys, "stdin", BrokenInput())

    async def read():
        with pytest.raises(OSError, match="pipe unavailable"):
            await conversation_host.stdin_commands().__anext__()

    asyncio.run(read())


def test_oversized_open_pipe_reports_invalid_without_waiting_for_eof():
    script = """
import asyncio, json
from doggies.commands import conversation_host as session
session._STDIN_LINE_LIMIT = 64
async def main():
    async for command in session.stdin_commands():
        print(json.dumps(command), flush=True)
        break
asyncio.run(main())
"""
    process = subprocess.Popen(
        [sys.executable, "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    try:
        assert process.stdin is not None and process.stdout is not None
        process.stdin.write(b"x" * 70)
        process.stdin.flush()
        output: list[bytes] = []
        stdout = process.stdout
        reader = threading.Thread(target=lambda: output.append(stdout.readline()), daemon=True)
        reader.start()
        reader.join(timeout=10)
        assert not reader.is_alive(), "reader waited for EOF after the size limit"
        assert json.loads(output[0]) == {"type": "invalid", "reason": "line_too_large"}
    finally:
        process.kill()
        process.wait(timeout=5)


def test_integer_over_the_digit_limit_is_invalid_and_reading_continues(monkeypatch):
    """桁数の上限（既定 4300 桁）を超えた整数の行は invalid_json にして、次の行を読み続ける。"""
    import io
    import types

    data = b'{"n": ' + b"9" * 5000 + b"}\n" + b'{"type":"stop"}\n'
    monkeypatch.setattr(conversation_host.sys, "stdin", types.SimpleNamespace(buffer=io.BytesIO(data)))

    async def collect():
        return [command async for command in conversation_host.stdin_commands()]

    assert asyncio.run(collect()) == [{"type": "invalid", "reason": "invalid_json"}, {"type": "stop"}]


def test_invalid_utf8_is_rejected_without_rewriting_the_prompt(monkeypatch):
    """不正な UTF-8 を含む行は置き換えて受け付けず invalid_json にし、次の行を読み続ける。"""
    import io
    import types

    data = b'{"type":"prompt","text":"\xff"}\n' + b'{"type":"stop"}\n'
    monkeypatch.setattr(conversation_host.sys, "stdin", types.SimpleNamespace(buffer=io.BytesIO(data)))

    async def collect():
        return [command async for command in conversation_host.stdin_commands()]

    assert asyncio.run(collect()) == [{"type": "invalid", "reason": "invalid_json"}, {"type": "stop"}]
