"""``DoggiesWindowsSubprocessTransport`` と注入セレクタのテスト（#1786）。

macOS 上で実行される前提のため、実際に Windows プロセスを spawn するテストは書かない。
プラットフォーム非依存な部分（injection セレクタの分岐条件、行フレーミング、
sync ヘルパー）だけを ``monkeypatch`` で検証する。
"""

from __future__ import annotations

import subprocess
import sys
from typing import Any, cast

from doggies.services.llm.backend.claude import ClaudeBackend
from doggies.services.llm.backend.windows_transport import (
    _STDOUT_EOF,
    DoggiesWindowsSubprocessTransport,
)
from doggies.services.llm.ports import StageModelConfig, StageSpec
from doggies.domain.common.permissions import NoBashPolicy
from doggies.domain.common.ports import EffortLevel
from claude_agent_sdk._internal.transport.subprocess_cli import _parse_stdout_line


def _spec() -> StageSpec:
    return StageSpec(
        name="test.stage",
        models=StageModelConfig(claude="opus"),
        allowed_tools=("Read",),
        permission_policy=NoBashPolicy(),
        agent_id="agent-x",
        skill_names=(),
    )


class _CtxStub:
    def cwd(self) -> str:
        return "/tmp"

    def model_hint(self) -> str:
        return "opus"

    def effort_hint(self) -> EffortLevel | None:
        return None

    def system_prompt(self) -> str:
        return "You are a test agent."

    def allowed_tools(self) -> tuple[str, ...]:
        return ("Read",)

    def permission_policy(self):
        return NoBashPolicy()

    def extra_args(self) -> dict[str, str | None]:
        return {}

    def output_schema(self) -> dict | None:
        return None

    def env(self) -> dict[str, str]:
        return {}


class TestMaybeWindowsTransportSelector:
    """``ClaudeBackend._maybe_windows_transport`` は **win32 の confined 実行**で
    custom transport を返す（#1788 / #1939）。

    tool-gate で SDK 既定の Proactor transport が close されず GC ノイズを出すことが
    確認されたため、platform + is_confined で選ぶ。"""

    def test_none_when_not_confined(self, monkeypatch):
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setattr("doggies.services.confinement.is_confined", lambda: False)

        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())

        assert backend._maybe_windows_transport(backend._build_options()) is None

    def test_none_on_non_windows_even_when_confined(self, monkeypatch):
        # seatbelt / bwrap（非 win32）は SDK 既定 transport のまま（回帰なし）。
        monkeypatch.setattr("doggies.services.confinement.is_confined", lambda: True)
        if sys.platform == "win32":
            monkeypatch.setattr(sys, "platform", "darwin")

        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())

        assert backend._maybe_windows_transport(backend._build_options()) is None

    def test_returns_custom_transport_when_confined_on_win32(self, monkeypatch):
        """tool-gate の transport 終了ノイズを防ぐため win32 + confined で注入する。 # [LOGIC]"""
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setattr("doggies.services.confinement.is_confined", lambda: True)

        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())

        transport = backend._maybe_windows_transport(backend._build_options())

        assert isinstance(transport, DoggiesWindowsSubprocessTransport)


class _FakeStdin:
    def __init__(self) -> None:
        self.written = b""
        self.flush_called = False

    def write(self, data: bytes) -> None:
        self.written += data

    def flush(self) -> None:
        self.flush_called = True


class _FakePopen:
    """``subprocess.Popen`` の代わりに使う最小限のフェイク。属性は ``Any`` 型にして、
    ``_attach`` で ``subprocess.Popen`` へ ``cast`` してから transport に差し込む。"""

    def __init__(
        self,
        *,
        stdout_lines: list[bytes] | None = None,
        stdin: Any = None,
        wait_raises: bool = False,
    ) -> None:
        self.stdout: Any = iter(stdout_lines) if stdout_lines is not None else None
        self.stdin: Any = stdin
        self.returncode: int | None = None
        self._wait_raises = wait_raises

    def wait(self, timeout: float | None = None) -> int:
        if self._wait_raises:
            raise subprocess.TimeoutExpired(cmd="fake", timeout=timeout or 0)
        return 0


def _make_transport() -> DoggiesWindowsSubprocessTransport:
    # 親 __init__ が読むのは ``options.cli_path`` / ``options.cwd`` / ``options.max_buffer_size``
    # だけ（connect()/_build_command() はこれらのテストでは呼ばない）。小さな stand-in で足りる。
    class _Options:
        env: dict[str, str] = {}
        cli_path = None
        cwd = None
        max_buffer_size = None
        stderr = None

    return DoggiesWindowsSubprocessTransport(prompt=None, options=_Options())


def _attach(transport: DoggiesWindowsSubprocessTransport, popen: _FakePopen) -> None:
    # ``_popen`` は ``subprocess.Popen | None`` 型。フェイクは duck-typed なので cast で差す。
    transport._popen = cast("subprocess.Popen[bytes]", popen)


class TestPumpStdoutFraming:
    """``_pump_stdout`` は生の byte 行をそのまま queue へ積み、末尾に ``_STDOUT_EOF`` を置く。"""

    def test_enqueues_raw_lines_then_eof(self):
        transport = _make_transport()
        _attach(transport, _FakePopen(stdout_lines=[b'{"a":1}\n', b"not-json\n", b'{"b":2}\n']))

        transport._pump_stdout()

        items = []
        while True:
            item = transport._stdout_queue.get_nowait()
            items.append(item)
            if item is _STDOUT_EOF:
                break

        assert items == [b'{"a":1}\n', b"not-json\n", b'{"b":2}\n', _STDOUT_EOF]

    def test_parsed_via_parse_stdout_line(self):
        transport = _make_transport()
        _attach(transport, _FakePopen(stdout_lines=[b'{"a":1}\n', b"not-json\n", b'{"b":2}\n']))
        transport._pump_stdout()

        parsed = []
        while True:
            item = transport._stdout_queue.get_nowait()
            if item is _STDOUT_EOF:
                break
            parsed.append(_parse_stdout_line(item.decode("utf-8", "replace")))

        assert parsed == [{"a": 1}, None, {"b": 2}]


class TestWriteSync:
    def test_writes_and_flushes_stdin(self):
        transport = _make_transport()
        fake_stdin = _FakeStdin()
        _attach(transport, _FakePopen(stdin=fake_stdin))

        transport._write_sync(b'{"type":"x"}\n')

        assert fake_stdin.written == b'{"type":"x"}\n'
        assert fake_stdin.flush_called is True


class TestWaitTimeout:
    def test_returns_none_on_timeout(self):
        transport = _make_transport()
        _attach(transport, _FakePopen(wait_raises=True))

        assert transport._wait_timeout(0.01) is None

    def test_returns_returncode_when_no_timeout(self):
        transport = _make_transport()
        _attach(transport, _FakePopen(wait_raises=False))

        assert transport._wait_timeout(5.0) == 0


class TestConnectSessionStateEnv:
    async def test_session_state_default_and_explicit_values(self, monkeypatch):
        import os
        from claude_agent_sdk import ClaudeAgentOptions

        captured = []

        def popen(*args, **kwargs):
            captured.append(kwargs["env"])
            return _FakePopen()

        monkeypatch.setattr(subprocess, "Popen", popen)
        monkeypatch.setattr(DoggiesWindowsSubprocessTransport, "_pump_stdout", lambda self: None)
        for key in list(os.environ):
            if key.upper() == "CLAUDE_CODE_SDK_READS_SESSION_STATE":
                monkeypatch.delenv(key)
        for explicit in (
            {},
            {"CLAUDE_CODE_SDK_READS_SESSION_STATE": "0"},
            {"claude_code_sdk_reads_session_state": "0"},
        ):
            transport = DoggiesWindowsSubprocessTransport(
                prompt="test",
                options=ClaudeAgentOptions(cli_path="fake-claude", env=explicit),
            )
            await transport.connect()
            env = captured[-1]
            keys = [key for key in env if key.upper() == "CLAUDE_CODE_SDK_READS_SESSION_STATE"]
            assert len(keys) == 1
            assert env[keys[0]] == ("0" if explicit else "1")

    async def test_inherited_case_insensitive_value_is_preserved(self, monkeypatch):
        from claude_agent_sdk import ClaudeAgentOptions

        captured = {}

        def popen(*args, **kwargs):
            captured.update(kwargs["env"])
            return _FakePopen()

        # Windows では同じ変数なので、先に消してから小文字の綴りで置く。
        monkeypatch.delenv("CLAUDE_CODE_SDK_READS_SESSION_STATE", raising=False)
        monkeypatch.setenv("claude_code_sdk_reads_session_state", "0")
        monkeypatch.setattr(subprocess, "Popen", popen)
        monkeypatch.setattr(DoggiesWindowsSubprocessTransport, "_pump_stdout", lambda self: None)
        transport = DoggiesWindowsSubprocessTransport(
            prompt="test",
            options=ClaudeAgentOptions(cli_path="fake-claude"),
        )
        await transport.connect()
        # Windows の os.environ はキーを大文字に揃えるので、綴りを問わず 1 つだけ・継いだ値のままかを見る。
        keys = [key for key in captured if key.upper() == "CLAUDE_CODE_SDK_READS_SESSION_STATE"]
        assert len(keys) == 1
        assert captured[keys[0]] == "0"
