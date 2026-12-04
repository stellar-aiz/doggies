"""Windows で長い指示文を一時ファイルで渡し、起動の失敗の本当の理由を残す（#3358）。

``sys.platform`` を差し替えるので、どの OS の CI でも動く。実際の ``claude`` CLI は起動しない。
"""

from dataclasses import replace
from pathlib import Path

import pytest
from claude_agent_sdk import ClaudeAgentOptions, CLINotFoundError

from doggies.domain.common.permissions import DefaultBashDenyPolicy
from doggies.services import runlog as runlog_mod
from doggies.services.llm.backend import BackendFailure
from doggies.services.llm.backend import claude
from tests.services.llm.backend.test_claude import _CtxStub, _FakeRunLog, _spec

_LONG = "あ" * (claude._SYSTEM_PROMPT_ARG_LIMIT_CHARS + 1)


class _PromptCtx(_CtxStub):
    def __init__(self, prompt: str, **kwargs) -> None:
        super().__init__(**kwargs)
        self._prompt = prompt

    def system_prompt(self) -> str:
        return self._prompt


class _FakeClient:
    """``ClaudeSDKClient`` の代わり。受け取った options と、接続の時点の指示文ファイルの中身を残す。"""

    seen: list["_FakeClient"] = []

    def __init__(self, options: ClaudeAgentOptions, transport=None) -> None:
        self.options = options
        self.file_bytes: bytes | None = None
        _FakeClient.seen.append(self)

    async def __aenter__(self):
        prompt = self.options.system_prompt
        if isinstance(prompt, dict) and prompt["type"] == "file":
            with open(prompt["path"], "rb") as f:
                self.file_bytes = f.read()
        return self

    async def __aexit__(self, *exc) -> None:
        return None


class _FakeCrashClient(_FakeClient):
    """起動を OS が拒んだときの SDK の形（``FileNotFoundError`` を ``CLINotFoundError`` に包む）。"""

    async def __aenter__(self):
        await super().__aenter__()
        cause = FileNotFoundError(2, "The filename or extension is too long")
        cause.winerror = 206  # pyright: ignore[reportAttributeAccessIssue] — 型定義では win32 だけの属性
        raise CLINotFoundError("Claude Code not found at: claude.exe") from cause


@pytest.fixture
def fake_runlog(tmp_path, monkeypatch):
    fake = _FakeRunLog(stderr_path=tmp_path / "claude-stderr.log")
    monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
    return fake


@pytest.fixture
def temp_dir(tmp_path, monkeypatch):
    path = tmp_path / "temp"
    path.mkdir()
    monkeypatch.setattr(claude.tempfile, "tempdir", str(path))
    return path


@pytest.fixture(autouse=True)
def _fake_client(monkeypatch):
    _FakeClient.seen = []
    monkeypatch.setattr(claude, "ClaudeSDKClient", _FakeClient)


def _windows(monkeypatch) -> None:
    monkeypatch.setattr(claude.sys, "platform", "win32")


def _events(fake: _FakeRunLog, name: str) -> list[dict]:
    return [event for event in fake.events if event["name"] == name]


@pytest.mark.asyncio
async def test_long_prompt_goes_through_a_file_on_windows(monkeypatch, fake_runlog, temp_dir):
    """AC-2: 引数の本文ではなくファイルの指定で渡り、中身は Windows の追記を含む指示文（BOM なし）と一致する。"""
    _windows(monkeypatch)
    spec = replace(_spec(DefaultBashDenyPolicy()), allowed_tools=("Read", "Bash"))
    backend = claude.ClaudeBackend(spec=spec, ctx=_PromptCtx(_LONG, tools=spec.allowed_tools))
    expected = backend._build_options().system_prompt
    assert isinstance(expected, str) and expected.startswith(_LONG) and "PowerShell" in expected

    async with backend:
        client = _FakeClient.seen[-1]
        prompt = client.options.system_prompt
        assert isinstance(prompt, dict) and prompt["type"] == "file"
        assert [p.name for p in temp_dir.iterdir()] == [Path(prompt["path"]).name]

    assert client.file_bytes == expected.encode("utf-8")
    [event] = _events(fake_runlog, "system_prompt_file")
    assert event["chars"] == len(expected)
    assert event["limit_chars"] == claude._SYSTEM_PROMPT_ARG_LIMIT_CHARS
    assert event["file"] == Path(prompt["path"]).name
    assert list(temp_dir.iterdir()) == []  # AC-4（単体）: 正常に終わったら消える


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("platform", "prompt"),
    [("win32", "短い指示文"), ("darwin", _LONG), ("linux", _LONG)],
    ids=["win32-short", "darwin-long", "linux-long"],  # 長い指示文を id にすると環境変数の上限を超える
)
async def test_prompt_stays_an_argument(platform, prompt, monkeypatch, fake_runlog, temp_dir):
    """AC-3: 短い指示文と Windows 以外は今までどおり文字列で渡り、ファイルも記録も作らない。"""
    monkeypatch.setattr(claude.sys, "platform", platform)
    async with claude.ClaudeBackend(spec=_spec(), ctx=_PromptCtx(prompt)):
        assert _FakeClient.seen[-1].options.system_prompt == prompt
    assert list(temp_dir.iterdir()) == []
    assert _events(fake_runlog, "system_prompt_file") == []


@pytest.mark.asyncio
async def test_file_is_removed_when_the_body_raises(monkeypatch, fake_runlog, temp_dir):
    """AC-4（単体）: ターンの途中で例外が出ても消える。"""
    _windows(monkeypatch)
    with pytest.raises(RuntimeError):
        async with claude.ClaudeBackend(spec=_spec(), ctx=_PromptCtx(_LONG)):
            assert len(list(temp_dir.iterdir())) == 1
            raise RuntimeError("turn failed")
    assert list(temp_dir.iterdir()) == []


@pytest.mark.asyncio
async def test_launch_failure_removes_file_and_records_the_os_cause(monkeypatch, fake_runlog, temp_dir):
    """AC-4（単体）・AC-5: 起動に失敗してもファイルは消え、元の例外の型とエラー番号が残る。"""
    _windows(monkeypatch)
    monkeypatch.setattr(claude, "ClaudeSDKClient", _FakeCrashClient)
    with pytest.raises(BackendFailure) as excinfo:
        async with claude.ClaudeBackend(spec=_spec(), ctx=_PromptCtx(_LONG)):
            pass
    assert list(temp_dir.iterdir()) == []
    [failure] = _events(fake_runlog, "backend_failure")
    assert failure["error_type"] == "CLINotFoundError"
    assert failure["cause_type"] == "FileNotFoundError"
    assert failure["cause_errno"] == 2
    assert failure["cause_winerror"] == 206
    assert "cause: FileNotFoundError:" in str(excinfo.value)
    assert "The filename or extension is too long" in str(excinfo.value)


@pytest.mark.asyncio
async def test_launch_failure_without_cause_adds_no_cause_fields(monkeypatch, fake_runlog):
    """元の例外が無い失敗には ``cause_*`` を書かない（今の記録を変えない）。"""

    class _NoCause(_FakeClient):
        async def __aenter__(self):
            raise CLINotFoundError("Claude Code not found")

    monkeypatch.setattr(claude, "ClaudeSDKClient", _NoCause)
    with pytest.raises(BackendFailure) as excinfo:
        async with claude.ClaudeBackend(spec=_spec(), ctx=_CtxStub()):
            pass
    [failure] = _events(fake_runlog, "backend_failure")
    assert not {key for key in failure if key.startswith("cause_")}
    assert "cause:" not in str(excinfo.value)


@pytest.mark.asyncio
async def test_cleanup_failure_is_recorded_and_does_not_raise(monkeypatch, fake_runlog, temp_dir):
    """消せなくても続行し、ファイル名と理由を残す。"""
    _windows(monkeypatch)

    def deny(self, missing_ok=False):
        raise PermissionError(13, "denied")

    async with claude.ClaudeBackend(spec=_spec(), ctx=_PromptCtx(_LONG)):
        monkeypatch.setattr(claude.Path, "unlink", deny)
    [event] = _events(fake_runlog, "system_prompt_file_cleanup_failed")
    assert event["level"] == "warning"
    assert event["error_type"] == "PermissionError"
    assert event["errno"] == 13
    assert event["file"].startswith("doggies-system-prompt-")
