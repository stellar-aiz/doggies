"""``husky chat``（#2684）の unit test。

実 LLM は fake backend で置き換え、stdin の命令列（prompt / stop / close / EOF）に対する wire の列・
journal・会話 1 件の記録・鍵の挙動を決定論で検証する。実 CLI との end-to-end は Issue の AC-1〜AC-9 の実測。
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import click
import pytest
from rich.console import Console
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands import chat_title
from doggies.commands.husky import journal as state
from doggies.commands.husky import doctor
from doggies.commands.husky import journal as journal_module
from doggies.commands.husky import chat as chat_module
from doggies.commands.husky import preflight
from doggies.commands.husky.journal import HISTORY_RELDIR, SESSIONS_RELDIR, read_chat_record, write_chat_record
from doggies.commands.husky.chat_lock import SessionBusy, acquire_chat_lock
from doggies.domain.common.ports import TurnResult
from doggies.services import confinement
from doggies.services.llm.backend import TurnBudgetExhausted
from doggies.services.runlog import current_runlog
from tests.skills.test_desk_research_check import load_script


def _saved(project: Path) -> list[dict]:
    """保存した全会話のターン（会話ごとの履歴の行、Issue #384）。"""
    return [
        json.loads(line)
        for path in sorted((project / HISTORY_RELDIR).glob("*.jsonl"))
        for line in path.read_text(encoding="utf-8").splitlines()
    ]


def _saved_turn(project: Path, turn_key: str) -> dict:
    return next(turn for turn in _saved(project) if turn["run_id"] == turn_key)


def test_stdin_commands_reads_real_subprocess_pipe():
    """Windows の匿名 pipe も通す。SDK や資格情報を使わない。"""
    script = """
import asyncio, json
from doggies.commands.husky import chat as session
session._STDIN_LINE_LIMIT = 64
async def main():
    commands = [command async for command in session._stdin_commands()]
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

    monkeypatch.setattr(chat_module.sys, "stdin", BrokenPipe())

    async def read():
        commands = chat_module._stdin_commands()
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

    monkeypatch.setattr(chat_module.sys, "stdin", BrokenInput())

    async def read():
        with pytest.raises(OSError, match="pipe unavailable"):
            await chat_module._stdin_commands().__anext__()

    asyncio.run(read())


def test_oversized_open_pipe_reports_invalid_without_waiting_for_eof():
    script = """
import asyncio, json
from doggies.commands.husky import chat as session
session._STDIN_LINE_LIMIT = 64
async def main():
    async for command in session._stdin_commands():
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


# 本物の会話のプロセス（檻の子の経路）を偽の backend で動かす子（#3298）。LLM も資格情報も使わない。
# 引数は ``project key mode``。``mode`` が ``fail`` なら backend を開くところで失敗させる。
REAL_CHAT_CHILD = r"""
import os, sys
os.environ["DOGGIES_IN_CONTAINER"] = "1"
from doggies.commands import chat_title
from doggies.commands.husky import chat as m
from doggies.domain.common.ports import TurnResult

project, key, mode = sys.argv[1:4]
for name in ("install_user_skills", "sweep_project_skills", "ensure_office_shims"):
    setattr(m, name, lambda *a, **k: None)
for name in ("auth_preflight", "deck_preflight", "plugin_skills_preflight", "bind_preflight"):
    setattr(m, name, lambda *a, **k: [])
m.resolve_project_type = lambda *a: "default"
m.chat_tool_roots = lambda: ()

class Backend:
    async def __aenter__(self):
        if mode == "fail":
            raise RuntimeError("backend_open_failed")
        return self
    async def __aexit__(self, *args):
        return False
    async def turn(self, prompt):
        return TurnResult(text="answer", session_id="sess-1")
    async def interrupt(self):
        pass

async def no_title(*args, **kwargs):
    return None

m.resolve_backend = lambda spec, *, ctx, backend_name: Backend()
chat_title.generate = no_title
m.run_chat(project, chat_key=key, backend_name="claude", json_output=True)
"""


@dataclasses.dataclass
class ClosedProcess:
    returncode: int
    events: list[str]
    stderr: str


def drive_real_chat(argv: list[str], *, keep_stdin_open: bool) -> ClosedProcess:
    """本物の会話のプロセスを起動し、``ready`` で ``close`` を送って終わるのを待つ（#3298）。

    ``keep_stdin_open`` なら、終わるまで標準入力を開いたままにする（スクリプトと端末の画面の呼び方）。
    閉じるなら desktop と同じく ``close`` の直後に閉じる。標準入力・標準出力・標準エラーは本物のパイプ。
    """
    process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert process.stdin is not None and process.stdout is not None and process.stderr is not None
    stdin, stdout, stderr = process.stdin, process.stdout, process.stderr
    events: list[str] = []
    errors: list[bytes] = []
    drain = threading.Thread(target=lambda: errors.append(stderr.read()), daemon=True)
    drain.start()

    def read_wire() -> None:
        for line in stdout:
            event = json.loads(line)["event"]
            events.append(event)
            if event == "ready":
                stdin.write(b'{"type": "close"}\n')
                stdin.flush()
                if not keep_stdin_open:
                    stdin.close()

    reader = threading.Thread(target=read_wire, daemon=True)
    reader.start()
    try:
        returncode = process.wait(timeout=60)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        with contextlib.suppress(OSError):
            stdin.close()
    reader.join(timeout=5)
    drain.join(timeout=5)
    return ClosedProcess(returncode, events, b"".join(errors).decode("utf-8", errors="replace"))


def _real_chat(tmp_path: Path, mode: str = "ok") -> tuple[list[str], Path, str]:
    project = tmp_path / "project"
    project.mkdir()
    script = tmp_path / "husky_child.py"
    script.write_text(REAL_CHAT_CHILD, encoding="utf-8")
    key = state.new_chat_key()
    return [sys.executable, str(script), str(project), key, mode], project, key


@pytest.mark.parametrize("keep_stdin_open", [True, False])
def test_closed_chat_process_exits_zero_without_fatal(tmp_path, keep_stdin_open):
    """#3298 AC-1 / AC-3 / AC-4: 閉じた会話は、標準入力が開いていても閉じていても、0 で黙って終わる。"""
    argv, project, key = _real_chat(tmp_path)
    closed = drive_real_chat(argv, keep_stdin_open=keep_stdin_open)

    assert closed.returncode == 0, closed.stderr
    assert "Fatal Python error" not in closed.stderr
    assert closed.events[-1] == "chat_ended"
    run = next((project / ".doggies/logs/husky").glob("*-chat"))
    summary = json.loads((run / "summary.json").read_text(encoding="utf-8"))
    assert summary["status"] == "completed" and summary["ended_reason"] == "closed"
    assert read_chat_record(project, key) is not None
    # 鍵のファイルは設計上残る（``session_lock``）。解放されていれば、同じ鍵をすぐに取り直せる。
    with acquire_chat_lock(project, key):
        pass


def test_failed_chat_process_keeps_a_nonzero_exit(tmp_path):
    """#3298 AC-6: 会話が失敗で終わったら、今までどおり 0 以外で終わる。"""
    argv, _project, _key = _real_chat(tmp_path, "fail")
    closed = drive_real_chat(argv, keep_stdin_open=True)

    assert closed.returncode != 0
    assert "chat_ended" in closed.events


class _Script:
    """fake backend の振る舞いをテスト側から操る台本。"""

    def __init__(self) -> None:
        self.open_gate: asyncio.Event | None = None  # 立っていれば __aenter__ が待つ（ready 前の窓を作る）
        self.fail_open: Exception | None = None  # 立っていれば __aenter__ が（open_gate の後で）失敗する
        self.hold_turns = False  # turn() を interrupt() まで待たせる（streaming 中の窓を作る）
        self.fail_turn: Exception | None = None
        self.turns: list[str] = []
        self.interrupts = 0
        self.opened = 0
        self.closed = 0
        self.ctx: Any = None
        self.reported_session_id: str | None = None
        self.announce_on_open = False  # Codex のように backend を開く間に ``session_id`` を名乗る
        self.codex_auth_reasons: tuple[str, ...] = ()
        self.on_turn: Any = None  # turn() の入口で呼ぶ（依頼を送る時点の記録を覗く）


class _FakeChatBackend:
    """実 backend（``claude.py``）が RunLog へ流す ``session_id`` / ``prompt_sent`` / ``tool_use`` を模す。"""

    def __init__(self, script: _Script, ctx: Any) -> None:
        self._script = script
        self._interrupted = asyncio.Event()
        script.ctx = ctx
        # 接続部が中立な会話 ID を CLI 引数へ変換する。台本で別 ID も名乗らせられる。
        self.session_id = (
            script.reported_session_id or ctx.requested_session_id() or ctx.resume_session_id() or "sess-1"
        )

    async def __aenter__(self) -> "_FakeChatBackend":
        if self._script.open_gate is not None:
            await self._script.open_gate.wait()
        if self._script.fail_open is not None:
            raise self._script.fail_open
        self._script.opened += 1
        for reason in self._script.codex_auth_reasons:
            runlog = current_runlog()
            assert runlog is not None
            runlog.event_sync("codex_auth_preflight", stage=chat_module.stages.HUSKY_CHAT.name, reason=reason)
        if self._script.announce_on_open:
            runlog = current_runlog()
            assert runlog is not None
            runlog.event_sync("session_id", stage="chat", session_id=self.session_id)
        return self

    async def __aexit__(self, *args: object) -> bool:
        self._script.closed += 1
        return False

    async def turn(self, prompt: str) -> TurnResult:
        if self._script.on_turn is not None:
            self._script.on_turn()
        runlog = current_runlog()
        assert runlog is not None
        runlog.event_sync("session_id", stage="chat", session_id=self.session_id)
        runlog.event_sync("prompt_sent", stage="chat")
        runlog.event_sync("tool_use", stage="chat", tool="Read", input_hint="notes.md")
        self._script.turns.append(prompt)
        if self._script.fail_turn is not None:
            raise self._script.fail_turn
        if self._script.hold_turns:
            self._interrupted.clear()
            await self._interrupted.wait()
            return TurnResult(text="途中まで", session_id=self.session_id, stopped=True)
        return TurnResult(text=f"答え {len(self._script.turns)}", session_id=self.session_id)

    async def interrupt(self) -> None:
        self._script.interrupts += 1
        self._interrupted.set()


class _Wire:
    """wire の列を捕まえ、driver が「このイベントが n 回出た」を待てるようにする。"""

    def __init__(self) -> None:
        self.records: list[dict] = []

    def write(self, _out: object, record: dict) -> None:
        self.records.append(record)

    def events(self, name: str) -> list[dict]:
        return [r["payload"] for r in self.records if r["event"] == name]

    async def seen(self, name: str, count: int = 1) -> dict:
        while len(self.events(name)) < count:
            await asyncio.sleep(0.001)
        return self.events(name)[count - 1]


# この module のテストは、会話を作った端末で開き直す（Issue #383）。別の端末の会話は test_conversation_history が扱う。
THIS_CLIENT = "c" * 32


@pytest.fixture(autouse=True)
def _this_client(monkeypatch):
    original = chat_module._chat

    async def opened_here(*args, client_id: str | None = THIS_CLIENT, **kwargs):
        return await original(*args, client_id=client_id, **kwargs)

    monkeypatch.setattr(chat_module, "_chat", opened_here)


@pytest.fixture(autouse=True)
def _fresh_console(monkeypatch):
    """``run_chat(json_output=True)`` は module の ``_console`` を stderr 用に差し替えて戻さない。どのテストが
    先に走っても、各テストは stdout の console から始める（非 json の出力を stdout で検査するため）。"""
    monkeypatch.setattr(chat_module, "_console", Console())


class _TitleModel:
    """``chat-title`` stage の代わり（#182）。呼ばれた入力を数え、``hold`` の間は応答を遅らせる。

    既定の ``result`` は ``None``（生成失敗）なので、題名は表示文の冒頭（代替題名）になる。
    """

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.result: str | None = None
        self.hold = False

    async def generate(self, prompt: str, **_kwargs) -> str | None:
        self.calls.append(prompt)
        while self.hold:
            await asyncio.sleep(0.001)
        return self.result


@pytest.fixture
def title_model(monkeypatch) -> _TitleModel:
    model = _TitleModel()
    monkeypatch.setattr(chat_title, "generate", model.generate)
    return model


@pytest.fixture
def harness(tmp_path, monkeypatch, title_model):
    """host 側の前処理と実 provider を潰し、``_session`` を檻の子として駆動できるようにする。"""
    project = tmp_path / "project"
    project.mkdir()
    for name in ("install_user_skills", "sweep_project_skills", "ensure_office_shims"):
        monkeypatch.setattr(chat_module, name, lambda *_a, **_k: None)
    monkeypatch.setattr(chat_module, "resolve_project_type", lambda *_a: "default")
    monkeypatch.setattr(chat_module, "chat_tool_roots", lambda: ())
    monkeypatch.setattr(
        chat_module, "withdraw_legacy_office_shims", lambda: {"withdrawn": [], "kept": [], "failed": []}
    )
    for name in ("auth_preflight", "deck_preflight", "plugin_skills_preflight", "bind_preflight"):
        monkeypatch.setattr(chat_module, name, lambda *_a, **_k: [])
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    script = _Script()
    monkeypatch.setattr(chat_module, "_new_session_id", lambda: "sess-1")
    monkeypatch.setattr(
        chat_module, "resolve_backend", lambda spec, *, ctx, backend_name: _FakeChatBackend(script, ctx)
    )

    wire = _Wire()
    monkeypatch.setattr(chat_module, "write_jsonl_line", wire.write)
    return project, script, wire


def _run(project: Path, key: str, commands, *, backend_name: str = "claude", json_output: bool = True) -> None:
    asyncio.run(
        chat_module._chat(
            project,
            key,
            backend_name=backend_name,
            json_output=json_output,
            plugin_report=None,
            binds=None,
            commands=commands,
        )
    )


async def _commands(*steps):
    """``steps`` の各要素は dict（stdin の 1 行）か awaitable（待ってから次へ）。"""
    for step in steps:
        if isinstance(step, dict):
            yield step
        else:
            await step


def _chat_events(project: Path) -> list[dict]:
    run = next((project / ".doggies/logs/husky").glob("*-chat"))
    return [json.loads(line) for line in (run / "events.jsonl").read_text(encoding="utf-8").splitlines()]


def test_codex_chat_omits_deck_warning_and_keeps_other_preflight(harness, monkeypatch):
    project, _script, wire = harness
    monkeypatch.setattr(chat_module, "deck_preflight", preflight.deck_preflight)
    monkeypatch.setattr(
        chat_module,
        "auth_preflight",
        lambda **_kwargs: [preflight.PreflightWarning("auth_test", "auth", "認証警告", "認証を確認", "認証の見出し")],
    )

    _run(project, state.new_chat_key(), _commands(wire.seen("ready"), {"type": "close"}), backend_name="codex")

    assert [warning["key"] for warning in wire.events("preflight_warning")] == ["auth_test"]


def test_preflight_and_journal_timings_reach_the_runlog(harness, monkeypatch):
    """#2915 AC-7: preflight の項目ごとと全体の所要、出した警告の key、journal の所要が RunLog に残る。"""
    project, _script, wire = harness
    monkeypatch.setattr(
        chat_module,
        "auth_preflight",
        lambda **_kwargs: [preflight.PreflightWarning("auth_test", "auth", "認証警告", "認証を確認", "認証の見出し")],
    )

    _run(
        project,
        state.new_chat_key(),
        _commands(
            wire.seen("ready"), {"type": "prompt", "text": "Hello"}, wire.seen("turn_completed"), {"type": "close"}
        ),
    )

    events = _chat_events(project)
    checked = [e["payload"] for e in events if e["event"] == "preflight_checked"]
    assert [c["check"] for c in checked] == ["auth", "deck", "plugin_skills", "bind"]
    assert [c["warnings"] for c in checked] == [["auth_test"], [], [], []]
    assert all(isinstance(c["seconds"], float) for c in checked)
    (completed,) = [e["payload"] for e in events if e["event"] == "preflight_completed"]
    assert isinstance(completed["seconds"], float)
    names = [e["event"] for e in events]
    assert names.index("preflight_completed") < names.index("turn_queued")
    (turn,) = [e["payload"] for e in events if e["event"] == "turn_completed"]
    assert isinstance(turn["journal_seconds"], float) and turn["history_persisted"] is True
    # ロック機構は撤去済み（#2915）。返答の後に locks/ を作りも読みもしない。
    assert not (project / ".doggies/locks").exists()


@pytest.mark.parametrize("after_ready", [False, True])
def test_stdin_reader_failure_ends_once_without_usable_ready(harness, after_ready):
    project, _script, wire = harness

    async def failing_commands():
        if after_ready:
            await wire.seen("ready")
        raise OSError("pipe failed")
        yield {}  # pragma: no cover — keeps the async generator shape

    _run(project, state.new_chat_key(), failing_commands())
    assert len(wire.events("ready")) == int(after_ready)
    assert [error["reason"] for error in wire.events("error")] == ["stdin_reader_failed"]
    assert [ended["reason"] for ended in wire.events("chat_ended")] == ["stdin_failed"]
    assert [event["event"] for event in _chat_events(project)].count("chat_ended") == 1


def test_three_prompts_share_one_backend_chat_and_journal(harness):
    project, script, wire = harness
    key = state.new_chat_key()
    _run(
        project,
        key,
        _commands(
            wire.seen("ready"),
            {"type": "prompt", "text": "一つ目"},
            wire.seen("turn_completed", 1),
            {"type": "prompt", "text": "二つ目"},
            wire.seen("turn_completed", 2),
            {"type": "prompt", "text": "三つ目"},
            wire.seen("turn_completed", 3),
            wire.seen("chat_titled"),
            {"type": "close"},
        ),
    )

    assert [r["event"] for r in wire.records][:3] == ["stream_started", "chat_started", "ready"]
    assert wire.events("chat_started")[0] == {
        "project_dir": str(project),
        "chat_key": key,
        "resume_session_id": None,
    }
    assert wire.events("ready") == [{"session_id": None, "resumed": False}]
    completed = wire.events("turn_completed")
    assert [c["session_id"] for c in completed] == ["sess-1"] * 3
    assert [c["text"] for c in completed] == ["答え 1", "答え 2", "答え 3"]
    assert all(c["history_persisted"] and not c["stopped"] for c in completed)
    turn_keys = [c["turn_key"] for c in completed]
    assert len(set(turn_keys)) == 3 and all(state.TURN_KEY_RE.fullmatch(k) for k in turn_keys)
    assert [p["turn_key"] for p in wire.events("prompt_sent")] == turn_keys
    assert [t["turn_key"] for t in wire.events("tool_activity")] == turn_keys
    assert wire.events("chat_ended") == [{"chat_key": key, "reason": "closed", "turns": 3}]
    # backend は会話で 1 回だけ開き、1 回だけ閉じる。
    assert (script.opened, script.closed) == (1, 1)
    assert script.turns[0].endswith("# 依頼\n一つ目") and "# 依頼\n三つ目" in script.turns[2]
    # 記録 1 件: session_id は backend が名乗った瞬間、タイトルは最初の依頼から一度だけ書かれる（#174 / #182）。
    titled = wire.events("chat_titled")
    assert titled == [{"run_id": turn_keys[0], "turn_key": turn_keys[0], "title": "一つ目", "source": "fallback"}]
    record = read_chat_record(project, key)
    assert record is not None and record["session_id"] == "sess-1" and record["title"] == "一つ目"
    # 履歴は 1 会話 1 ファイル、確定したターン 1 つにつき 1 行（Issue #384）。
    assert [path.name for path in (project / HISTORY_RELDIR).iterdir()] == [f"{key}.jsonl"]
    assert [t["run_id"] for t in _saved(project)] == turn_keys
    # 旧状態層は作らない。
    assert not (project / ".doggies/chat/husky/conversations").exists()
    assert not (project / ".doggies/chat/husky/in-flight").exists()
    events = _chat_events(project)
    assert [e["event"] for e in events if e["event"] == "turn_completed"] == ["turn_completed"] * 3
    ended = [e for e in events if e["event"] == "chat_ended"]
    assert len(ended) == 1 and ended[0]["payload"]["reason"] == "closed"  # 鍵の解放（resource）はこの後


def test_stop_before_ready_drops_the_prompt_without_sending(harness):
    project, script, wire = harness
    script.open_gate = asyncio.Event()
    key = state.new_chat_key()

    async def release_backend():
        await wire.seen("turn_stopped")
        assert script.open_gate is not None
        script.open_gate.set()

    _run(
        project,
        key,
        _commands(
            {"type": "prompt", "text": "送る前に止める"},
            {"type": "stop"},
            release_backend(),
            wire.seen("ready"),
            {"type": "prompt", "text": "次の発言"},
            wire.seen("turn_completed"),
            {"type": "close"},
        ),
    )

    stopped = wire.events("turn_stopped")
    assert len(stopped) == 1 and stopped[0]["stop_result"] == "not_sent"
    assert len(wire.events("prompt_sent")) == 1  # 捨てた prompt は送られていない
    assert len(script.turns) == 1 and "次の発言" in script.turns[0]
    assert wire.events("turn_completed")[0]["session_id"] == "sess-1"
    assert script.interrupts == 0
    phases = [e["payload"]["phase"] for e in _chat_events(project) if e["event"] == "turn_stop_requested"]
    assert phases == ["before_dispatch"]
    assert len(_saved(project)) <= 1


def test_stop_during_a_turn_interrupts_and_the_next_turn_runs_untouched(harness):
    project, script, wire = harness
    script.hold_turns = True
    key = state.new_chat_key()

    async def release_hold():
        await wire.seen("turn_completed", 1)
        script.hold_turns = False

    _run(
        project,
        key,
        _commands(
            wire.seen("ready"),
            {"type": "prompt", "text": "長い答え"},
            wire.seen("prompt_sent"),
            {"type": "stop"},
            release_hold(),
            {"type": "prompt", "text": "続き"},
            wire.seen("turn_completed", 2),
            wire.seen("chat_titled"),
            {"type": "close"},
        ),
    )

    first, second = wire.events("turn_completed")
    assert first["stopped"] is True and first["stop_result"] == "stopped" and first["text"] == "途中まで"
    assert second["stopped"] is False and second["stop_result"] is None
    assert script.interrupts == 1
    # 止めたターンも journal に残る（途中までの答え、stopped 印）。
    stopped_turn = _saved_turn(project, first["turn_key"])
    assert stopped_turn["stopped"] is True and stopped_turn["reply"] == "途中まで"
    # 止めたターンでも送った最初の依頼から題名を決め、続きでは変わらない（#174 / #182）。
    assert wire.events("chat_titled") == [
        {"run_id": first["turn_key"], "turn_key": first["turn_key"], "title": "長い答え", "source": "fallback"}
    ]
    events = _chat_events(project)
    assert [e["payload"]["phase"] for e in events if e["event"] == "turn_stop_requested"] == ["after_dispatch"]
    assert [e["payload"]["stop_result"] for e in events if e["event"] == "turn_stopped"] == ["stopped"]


def test_stdin_eof_closes_the_chat(harness):
    project, script, wire = harness
    key = state.new_chat_key()
    _run(project, key, _commands(wire.seen("ready"), {"type": "prompt", "text": "一言"}, wire.seen("turn_completed")))

    assert wire.events("chat_ended") == [{"chat_key": key, "reason": "stdin_closed", "turns": 1}]
    assert script.closed == 1
    summary = json.loads(
        next((project / ".doggies/logs/husky").glob("*-chat/summary.json")).read_text(encoding="utf-8")
    )
    assert summary["ended_reason"] == "stdin_closed" and summary["turns"] == 1


def test_stop_while_idle_and_bad_lines_are_recorded_not_fatal(harness):
    project, script, wire = harness
    key = state.new_chat_key()
    _run(
        project,
        key,
        _commands(
            wire.seen("ready"),
            {"type": "stop"},
            {"type": "invalid", "reason": "invalid_json"},
            {"type": "dance"},
            {"type": "prompt", "text": "   "},
            {"type": "prompt", "text": "本物"},
            wire.seen("turn_completed"),
            {"type": "close"},
        ),
    )

    assert len(script.turns) == 1 and wire.events("turn_stopped") == []
    events = _chat_events(project)
    assert [e["payload"]["phase"] for e in events if e["event"] == "turn_stop_requested"] == ["idle"]
    assert [e["payload"]["reason"] for e in events if e["event"] == "stdin_rejected"] == [
        "invalid_json",
        "unknown_type",
        "empty_prompt",
    ]


def test_existing_record_resumes_the_same_conversation(harness):
    project, script, wire = harness
    key = state.new_chat_key()
    write_chat_record(
        project, chat_key=key, session_id="sess-old", title="前のタイトル", backend="claude", client_id=THIS_CLIENT
    )
    _run(
        project,
        key,
        _commands(
            wire.seen("ready"), {"type": "prompt", "text": "続きを"}, wire.seen("turn_completed"), {"type": "close"}
        ),
    )

    assert wire.events("chat_started")[0]["resume_session_id"] == "sess-old"
    assert wire.events("ready") == [{"session_id": "sess-old", "resumed": True}]
    assert script.ctx.resume_session_id() == "sess-old"
    assert "resume" not in script.ctx.extra_args()
    # resume ターンは基本文脈（0_KeyContext）を前置しない。タイトルは既にあるので作らない。
    assert "プロジェクト文脈" not in script.turns[0]
    assert wire.events("chat_titled") == []
    (turn,) = _saved(project)
    assert turn["resume_session_id"] == "sess-old" and turn["session_id"] == "sess-old"
    record = read_chat_record(project, key)
    assert record is not None and record["session_id"] == "sess-old" and record["title"] == "前のタイトル"


def test_prompt_accepted_before_a_failed_open_is_rejected_once(harness):
    """Issue #386: ready 前に受け付けた依頼も、会話が始まらずに終わったら終わりが 1 つ出る。"""
    project, script, wire = harness
    script.open_gate = asyncio.Event()
    script.fail_open = RuntimeError("backend_open_failed")
    key = state.new_chat_key()

    async def release_backend():
        await wire.seen("turn_queued")
        assert script.open_gate is not None
        script.open_gate.set()

    with pytest.raises(SystemExit):
        _run(
            project,
            key,
            _commands({"type": "prompt", "text": "始まらない"}, release_backend(), wire.seen("chat_ended")),
        )

    (rejected,) = wire.events("turn_rejected")
    assert rejected["reason"] == "chat_ended" and rejected["stop_result"] == "not_sent"
    assert rejected["turn_key"] == wire.events("turn_queued")[0]["turn_key"]
    order = [r["event"] for r in wire.records if r["event"] in {"turn_rejected", "chat_ended"}]
    assert order == ["turn_rejected", "chat_ended"]
    assert script.turns == []


def test_turn_failure_ends_the_chat_with_error(harness):
    project, script, wire = harness
    script.fail_turn = RuntimeError("provider down")
    key = state.new_chat_key()
    with pytest.raises(SystemExit) as excinfo:
        _run(
            project,
            key,
            _commands(wire.seen("ready"), {"type": "prompt", "text": "落ちる"}, wire.seen("chat_ended")),
        )

    assert excinfo.value.code == 1
    error = wire.events("error")[0]
    assert error["message"] == "provider down" and error["kind"] == "RuntimeError"
    assert state.TURN_KEY_RE.fullmatch(error["turn_key"])
    assert wire.events("chat_ended") == [{"chat_key": key, "reason": "error", "turns": 0}]
    assert script.closed == 1
    events = _chat_events(project)
    failed = next(e for e in events if e["event"] == "turn_failed")
    assert failed["payload"]["kind"] == "RuntimeError" and failed["payload"]["turn_key"] == error["turn_key"]


def test_failed_stream_fragment_is_not_saved_as_a_reply(harness):
    project, script, wire = harness
    key = state.new_chat_key()

    def stream_fragment():
        log = current_runlog()
        assert log is not None
        log.event_sync("response_started", stage="chat", response_id="response", seq=0)
        log.event_sync("response_text_delta", stage="chat", response_id="response", seq=1, text="未確定の断片")
        log.event_sync(
            "response_finished",
            stage="chat",
            response_id="response",
            seq=2,
            text="未確定の断片",
            outcome="failed",
            reason="provider_error",
        )

    script.on_turn = stream_fragment
    script.fail_turn = RuntimeError("provider down")
    with pytest.raises(SystemExit):
        _run(
            project,
            key,
            _commands(wire.seen("ready"), {"type": "prompt", "text": "調べて"}, wire.seen("chat_ended")),
        )

    failed = wire.events("turn_failed")[0]
    assert failed["text"] == "未確定の断片"
    turn = _saved_turn(project, failed["turn_key"])
    assert turn["reply"] == ""
    run = next((project / ".doggies/logs/husky").glob("*-chat"))
    assert doctor.inspect_run(project, run)["response_stream"] == [
        {
            "started": True,
            "delta_count": 1,
            "finished": True,
            "turn_key": failed["turn_key"],
            "outcome": "failed",
            "reason": "provider_error",
        }
    ]


def test_non_json_chat_prints_only_the_final_answer(harness, capsys):
    project, script, _wire = harness
    key = state.new_chat_key()

    def stream_fragment():
        log = current_runlog()
        assert log is not None
        log.event_sync("response_started", stage="chat", response_id="response", seq=0)
        log.event_sync("response_text_delta", stage="chat", response_id="response", seq=1, text="途中の")
        log.event_sync(
            "response_finished", stage="chat", response_id="response", seq=2, text="途中の", outcome="completed"
        )

    script.on_turn = stream_fragment

    async def commands():
        yield {"type": "prompt", "text": "聞く"}
        for _ in range(500):
            if _saved(project):
                break
            await asyncio.sleep(0.01)
        else:
            pytest.fail("turn did not settle")
        yield {"type": "close"}

    _run(
        project,
        key,
        commands(),
        json_output=False,
    )
    stdout = capsys.readouterr().out
    assert "途中の" not in stdout
    assert stdout.count("答え 1") == 1


@pytest.mark.parametrize(
    ("auth_reasons", "method", "guidance"),
    [
        (("api_key_not_verified", "api_key_registered"), "api_key", "組織・プロジェクトの課金設定"),
        (("login_status_ok",), "cli_login", "サブスクリプション利用枠"),
        ((), "unknown", "シークレット設定"),
    ],
)
def test_codex_quota_error_explains_observed_auth_and_doctor_correlates_turn(harness, auth_reasons, method, guidance):
    from doggies.services.llm.backend import ProviderSpendLimit

    project, script, wire = harness
    script.codex_auth_reasons = auth_reasons
    script.announce_on_open = True
    script.fail_turn = ProviderSpendLimit("Quota exceeded.", raw_message="Quota exceeded.")

    def record_stop():
        runlog = current_runlog()
        assert runlog is not None
        runlog.event_sync(
            "turn_execution_stopped",
            stage="chat",
            provider="codex",
            reason="provider_spend_limit",
            provider_cause="usageLimitExceeded",
            result="private provider response",
        )

    script.on_turn = record_stop
    with pytest.raises(SystemExit) as caught:
        _run(
            project,
            state.new_chat_key(),
            _commands(wire.seen("ready"), {"type": "prompt", "text": "private prompt"}),
            backend_name="codex",
        )
    assert caught.value.code == 1
    assert len(script.turns) == 1
    (error,) = wire.events("error")
    assert error["kind"] == "ProviderSpendLimit"
    assert error["message"].startswith("Quota exceeded.")
    assert guidance in error["message"]
    run = next((project / ".doggies/logs/husky").glob("*-chat"))
    report = doctor.inspect_run(project, run)
    assert [stop for stop in report["stops"] if stop["event"] == "turn_execution_stopped"] == [
        {
            "event": "turn_execution_stopped",
            "provider": "codex",
            "reason": "provider_spend_limit",
            "provider_cause": "usageLimitExceeded",
            "turn_key": error["turn_key"],
            "codex_auth_method": method,
        },
    ]
    assert "private" not in json.dumps(report)


@pytest.mark.parametrize(
    ("partial", "limit_name"),
    [("途中までの答え", "max_cost_usd"), ("", "max_cost_usd"), ("途中までの答え", "subagents.max_total")],
)
def test_limit_stop_keeps_the_partial_reply_before_ending(harness, partial, limit_name):
    """上限停止でも依頼と途中の答えを stopped として残し、wire に出してから error で終える（#2707 AC-3）。

    Codex のサブエージェントの上限名（点を含む、#3680）も停止理由として記録に残る。
    """
    project, script, wire = harness
    script.fail_turn = TurnBudgetExhausted(
        "上限で停止", limit_name=limit_name, raw_message="budget", partial_text=partial
    )
    key = state.new_chat_key()
    with pytest.raises(SystemExit):
        _run(
            project,
            key,
            _commands(wire.seen("ready"), {"type": "prompt", "text": "調べて"}, wire.seen("chat_ended")),
        )

    order = [r["event"] for r in wire.records if r["event"] in {"turn_completed", "error", "chat_ended"}]
    assert order == ["turn_completed", "error", "chat_ended"]
    completed = wire.events("turn_completed")[0]
    assert completed["text"] == partial and completed["stopped"] is True and completed["stop_result"] == "limit"
    assert completed["history_persisted"] is True and completed["session_id"] == "sess-1"
    assert wire.events("error")[0]["turn_key"] == completed["turn_key"]
    assert wire.events("chat_ended") == [{"chat_key": key, "reason": "error", "turns": 0}]
    turn = _saved_turn(project, completed["turn_key"])
    assert turn["prompt"] == "調べて" and turn["reply"] == partial and turn["stopped"] is True
    assert turn["stop_reason"] == limit_name
    assert state.chat_turns_for(project, key)[0]["stop_reason"] == limit_name
    names = [e["event"] for e in _chat_events(project) if e.get("stage") == "chat-host"]
    assert names.index("turn_failed") < names.index("turn_completed")
    report = doctor.inspect_run(project, next((project / ".doggies/logs/husky").glob("*-chat")))
    step = next(s for s in report["chat"] if s["event"] == "turn_completed")
    assert step["stopped"] is True and step["stop_result"] == "limit" and step["history_persisted"] is True


def test_second_process_on_the_same_key_is_refused(harness):
    project, _script, wire = harness
    key = state.new_chat_key()
    with acquire_chat_lock(project, key):
        with pytest.raises(SessionBusy):
            _run(project, key, _commands({"type": "close"}))
    assert wire.records == []  # 鍵を取る前なので wire には何も出ない（WireErrorCommand が error を流す）


def test_doctor_reads_the_chat_run(harness):
    project, script, wire = harness
    script.hold_turns = True
    key = state.new_chat_key()

    async def release_hold():
        await wire.seen("turn_completed", 1)
        script.hold_turns = False

    _run(
        project,
        key,
        _commands(
            wire.seen("ready"),
            {"type": "prompt", "text": "止める"},
            wire.seen("prompt_sent"),
            {"type": "stop"},
            release_hold(),
            {"type": "prompt", "text": "続き"},
            wire.seen("turn_completed", 2),
            {"type": "close"},
        ),
    )

    run = next((project / ".doggies/logs/husky").glob("*-chat"))
    report = doctor.inspect_run(project, run)
    assert report["status"] == "completed"
    names = [step["event"] for step in report["chat"]]
    assert names[:8] == [
        "chat_origin",
        "chat_opened",
        *["preflight_checked"] * 4,
        "preflight_completed",
        "backend_opened",
    ]
    assert names[8] == "turn_queued"
    assert names[-2:] == ["backend_closed", "chat_ended"]
    # 停止は chat と同じ語彙（``user_stop``）に ``turn_key`` が付いて並ぶ。
    stop = next(step for step in report["user_stop"] if step["event"] == "turn_stop_requested")
    assert stop["phase"] == "after_dispatch" and state.TURN_KEY_RE.fullmatch(stop["turn_key"])
    assert [s["stop_result"] for s in report["user_stop"] if s["event"] == "turn_stopped"] == ["stopped"]
    assert [s["stopped"] for s in report["chat"] if s["event"] == "turn_completed"] == [True, False]
    assert report["chat"][-1] == {"event": "chat_ended", "reason": "closed", "turns": 2}
    # 本文・タイトル・再開 token は表示しない。
    assert "止める" not in json.dumps(report, ensure_ascii=False) and "sess-1" not in json.dumps(report)


def test_desk_research_check_reads_every_turn_of_the_chat_run(harness):
    """#2724: desk-research の照合は本物の session RunLog（名前・会話の鍵の行）から全ターンを拾う。"""
    project, script, wire = harness
    key = state.new_chat_key()
    urls = iter(("https://example.com/a", "https://example.com/b"))

    def research() -> None:
        # 実 backend（``claude.py``）と同じ形で WebFetch の成功と WebSearch を残す。
        runlog = current_runlog()
        assert runlog is not None
        url = next(urls)
        runlog.event_sync("tool_use", stage="chat", tool="WebFetch", tool_use_id=url, input={"url": url})
        runlog.event_sync("tool_result", stage="chat", tool_use_id=url, is_error=False, content_preview="")
        runlog.event_sync("tool_use", stage="chat", tool="WebSearch", tool_use_id=f"s-{url}", input={"query": url})

    script.on_turn = research
    _run(
        project,
        key,
        _commands(
            wire.seen("ready"),
            {"type": "prompt", "text": "調べて"},
            wire.seen("turn_completed", 1),
            {"type": "prompt", "text": "続き"},
            wire.seen("turn_completed", 2),
            {"type": "close"},
        ),
    )

    check = load_script("check")
    runs = check.chat_runs(project)
    assert len(runs) == 1
    matched, fetched, searched = check.collect_runlog(runs, key)
    assert matched == runs
    assert sorted(fetched.values()) == ["https://example.com/a", "https://example.com/b"]
    assert searched == {check.normalize_query(u) for u in ("https://example.com/a", "https://example.com/b")}


def test_doctor_names_a_chat_killed_before_close(tmp_path):
    from doggies.services.runlog import RunLog

    with RunLog(cwd=tmp_path, dog="husky", run_kind="chat") as log:
        log.event_sync("chat_opened", stage="chat-host", chat_key="sk1-" + "0" * 32, resumed=True)
        log.event_sync("turn_started", stage="chat-host", turn_key="tk1-" + "1" * 32, resumed=True)
        run = log.dir
        summary = json.loads((run / "summary.json").read_text(encoding="utf-8"))
    (run / "summary.json").write_text(json.dumps({**summary, "status": "running"}))

    report = doctor.inspect_run(tmp_path, run)
    assert report["error"] == "chat_run_incomplete"
    assert report["chat"][-1] == {"event": "turn_started", "turn_key": "tk1-" + "1" * 32, "resumed": True}


class TestRecord:
    def test_roundtrip_and_validation(self, tmp_path):
        key = state.new_chat_key()
        assert read_chat_record(tmp_path, key) is None
        path = write_chat_record(tmp_path, chat_key=key, session_id=None, title=None)
        assert path == tmp_path / SESSIONS_RELDIR / f"{key}.json"
        write_chat_record(tmp_path, chat_key=key, session_id="s", title="t")
        record = read_chat_record(tmp_path, key)
        assert record is not None and (record["session_id"], record["title"]) == ("s", "t")
        path.write_text(json.dumps({"session_key": "other"}))
        with pytest.raises(ValueError):
            read_chat_record(tmp_path, key)

    def test_record_keys_are_validated(self, tmp_path):
        from doggies.commands.husky.chat_lock import SessionLockError

        with pytest.raises(SessionLockError):
            write_chat_record(tmp_path, chat_key="../escape", session_id=None, title=None)


class TestEntry:
    def test_cli_passes_through_to_run_chat(self, tmp_path, monkeypatch):
        captured: dict = {}
        monkeypatch.setattr(chat_module, "run_chat", lambda dir, **kw: captured.update(dir=dir, **kw))
        key = state.new_chat_key()
        result = CliRunner().invoke(
            cli, ["husky", "chat", str(tmp_path), "--chat-key", key, "--backend", "claude", "--json"]
        )
        assert result.exit_code == 0, result.output
        assert captured == {
            "dir": str(tmp_path),
            "chat_key": key,
            "backend_name": "claude",
            "owner_pid": None,
            "json_output": True,
            "plugin_delivery": None,
            "bind_resolution": None,
            "conversation_folder": None,
            "client_id": None,
            "require_existing": False,
        }

    def test_confined_argv_carries_the_key_and_host_decisions(self):
        key = state.new_chat_key()
        argv = chat_module._confined_chat_argv(
            key, backend_name="claude", json_output=True, plugin_delivery="{}", bind_resolution="{}", owner_pid=123
        )
        assert argv[:5] == ["husky", "chat", confinement.PROJECT_PLACEHOLDER, "--chat-key", key]
        assert argv[-1] == "--json" and "--plugin-delivery" in argv and "--bind-resolution" in argv

    def test_invalid_key_is_a_click_error(self, tmp_path, monkeypatch):
        import click

        with pytest.raises(click.ClickException):
            chat_module.run_chat(str(tmp_path), chat_key="nope", backend_name="claude", json_output=True)

    def test_host_reexecs_into_confinement_with_a_conversation_scoped_id(self, tmp_path, monkeypatch):
        for name in ("install_user_skills", "sweep_project_skills", "ensure_office_shims"):
            monkeypatch.setattr(chat_module, name, lambda *_a, **_k: None)
        monkeypatch.setattr(chat_module, "resolve_project_type", lambda *_a: "default")
        monkeypatch.setattr(chat_module, "chat_tool_roots", lambda: ())
        monkeypatch.setattr(
            chat_module, "withdraw_legacy_office_shims", lambda: {"withdrawn": [], "kept": [], "failed": []}
        )
        monkeypatch.setattr(chat_module.plugin_skills, "deliver", lambda: chat_module.plugin_skills.decode(None))
        monkeypatch.setattr(
            chat_module.bind_consent,
            "resolve",
            lambda _p: chat_module.bind_consent.decode(None, project_dir=tmp_path),
        )
        monkeypatch.setattr(chat_module, "host_relay", lambda *_a, **_k: contextlib.nullcontext())
        monkeypatch.delenv(confinement.IN_CONTAINER_ENV, raising=False)
        captured: dict = {}

        def fake_reexec(argv, **kwargs):
            captured.update(argv=argv, **kwargs)
            return 0

        monkeypatch.setattr(chat_module.confinement, "reexec_confined", fake_reexec)
        monkeypatch.setattr(chat_module.shutdown, "isolate_process", lambda _pid: 123)
        key = state.new_chat_key()
        with pytest.raises(SystemExit) as excinfo:
            chat_module.run_chat(str(tmp_path), chat_key=key, backend_name="claude", json_output=True)
        assert excinfo.value.code == 0
        assert captured["conversation_id"] == f"husky-session::{tmp_path.resolve()}::{key}"
        assert captured["argv"][:5] == ["husky", "chat", confinement.PROJECT_PLACEHOLDER, "--chat-key", key]
        assert captured["project_dir"] == tmp_path.resolve()


def test_journal_module_keeps_turns_untouched(harness):
    """保存したターンは一覧と表示用の読み取りでそのまま読める。"""
    project, _script, wire = harness
    key = state.new_chat_key()
    _run(
        project,
        key,
        _commands(
            wire.seen("ready"), {"type": "prompt", "text": "記録"}, wire.seen("turn_completed"), {"type": "close"}
        ),
    )
    turns = journal_module.chat_turns_for(project, key)
    assert len(turns) == 1
    assert journal_module.list_chats(project)[0]["chat_key"] == key


def test_driver_death_closes_the_wire_but_the_chat_still_ends_cleanly(harness, monkeypatch):
    """host を kill -9 すると stdout の読み手が消える（2026-10-23 実測）。wire は捨て、RunLog に終了理由を残す。"""
    project, _script, wire = harness
    key = state.new_chat_key()
    broken: dict[str, str | None] = {"after": "turn_completed"}

    def write(out: object, record: dict) -> None:
        if record["event"] == broken["after"]:
            broken["after"] = None
            raise BrokenPipeError(32, "Broken pipe")
        wire.write(out, record)

    monkeypatch.setattr(chat_module, "write_jsonl_line", write)
    _run(project, key, _commands(wire.seen("ready"), {"type": "prompt", "text": "一言"}))

    assert wire.events("turn_completed") == [] and wire.events("chat_ended") == []
    events = _chat_events(project)
    assert [e["payload"]["last_event"] for e in events if e["event"] == "wire_closed"] == ["turn_completed"]
    assert [e["payload"]["reason"] for e in events if e["event"] == "chat_ended"] == ["stdin_closed"]
    summary = json.loads(
        next((project / ".doggies/logs/husky").glob("*-chat/summary.json")).read_text(encoding="utf-8")
    )
    assert summary["status"] == "completed" and summary["ended_reason"] == "stdin_closed"


def test_driver_death_on_windows_oserror_ends_the_chat_and_releases_the_lock(harness, monkeypatch):
    """#3464 AC-1/AC-2: Windows では読み手の消えた stdout への書き込みが ``BrokenPipeError`` ではなく
    ``OSError(22)`` になる。desktop が消えて stdin が EOF になっても、会話を閉じて鍵を放す。"""
    project, _script, wire = harness
    key = state.new_chat_key()
    gone = {"value": False}

    def write(out: object, record: dict) -> None:
        if gone["value"]:
            raise OSError(22, "Invalid argument")
        wire.write(out, record)
        if record["event"] == "ready":
            gone["value"] = True

    monkeypatch.setattr(chat_module, "write_jsonl_line", write)
    asyncio.run(
        asyncio.wait_for(
            chat_module._chat(
                project,
                key,
                backend_name="claude",
                json_output=True,
                plugin_report=None,
                binds=None,
                commands=_commands(wire.seen("ready")),
            ),
            timeout=10,
        )
    )

    events = _chat_events(project)
    closed = [e["payload"] for e in events if e["event"] == "wire_closed"]
    assert [(p["last_event"], p["kind"], p["errno"]) for p in closed] == [("close_requested", "OSError", 22)]
    assert [e["payload"]["reason"] for e in events if e["event"] == "chat_ended"] == ["stdin_closed"]
    summary = json.loads(
        next((project / ".doggies/logs/husky").glob("*-chat/summary.json")).read_text(encoding="utf-8")
    )
    assert summary["status"] == "completed" and summary["ended_reason"] == "stdin_closed"
    with acquire_chat_lock(project, key):
        pass
    step = next(s for s in _chat_steps(project) if s["event"] == "wire_closed")
    assert step["kind"] == "OSError" and step["errno"] == 22


def test_stdin_eof_runs_the_accepted_prompt_and_rejects_a_second_sent_meanwhile(harness):
    """``printf '{prompt}\\n' | doggies husky chat`` の one-shot 利用: EOF は受理済みの依頼をこなしてから終わる。

    同じ会話の依頼は一度に 1 件（Issue #386）。受理済みの依頼があるうちに届いた 2 件目は予約せずに断る。
    """
    project, script, wire = harness
    key = state.new_chat_key()
    _run(project, key, _commands({"type": "prompt", "text": "一つ目"}, {"type": "prompt", "text": "二つ目"}))

    assert [c["text"] for c in wire.events("turn_completed")] == ["答え 1"]
    assert [c["reason"] for c in wire.events("command_rejected")] == ["turn_in_progress"]
    assert len(script.turns) == 1
    assert wire.events("turn_stopped") == [] and script.interrupts == 0
    assert wire.events("chat_ended") == [{"chat_key": key, "reason": "stdin_closed", "turns": 1}]


@pytest.mark.parametrize("failure", ["missing", "broken", "duplicate_fields", "deleting"])
def test_existing_record_failure_never_starts_a_fresh_backend(harness, failure):
    import click

    project, script, wire = harness
    key = state.new_chat_key()
    if failure != "missing":
        path = chat_module.write_chat_record(project, chat_key=key, session_id="token", title=None)
        if failure == "broken":
            path.write_text("{")
        elif failure == "duplicate_fields":
            path.write_text('{"session_key":"one","session_key":"two"}')
        else:
            value = json.loads(path.read_text(encoding="utf-8"))
            value["deleting"] = True
            path.write_text(json.dumps(value))
    with pytest.raises(click.ClickException, match="会話の記録を読めません"):
        asyncio.run(
            chat_module._chat(
                project,
                key,
                backend_name="claude",
                json_output=True,
                plugin_report=None,
                binds=None,
                commands=_commands({"type": "prompt", "text": "never replay"}),
                require_existing=True,
            )
        )
    assert script.opened == 0
    assert wire.events("prompt_sent") == []


def test_delayed_interrupt_cannot_reach_the_following_turn(harness, monkeypatch):
    """Complete a turn while its stop is still in flight, then submit another."""
    project, script, wire = harness
    observed = []

    async def scenario():
        started, finish, interrupt_started, release_interrupt = (asyncio.Event() for _ in range(4))

        class Backend(_FakeChatBackend):
            async def turn(self, prompt):
                script.turns.append(prompt)
                if len(script.turns) == 1:
                    started.set()
                    await finish.wait()
                return TurnResult(text="normal completion", session_id="sess-1")

            async def interrupt(self):
                interrupt_started.set()
                await release_interrupt.wait()
                observed.append(("interrupt_target", len(script.turns)))

        monkeypatch.setattr(chat_module, "resolve_backend", lambda spec, *, ctx, backend_name: Backend(script, ctx))

        async def commands():
            yield {"type": "prompt", "text": "first"}
            await started.wait()
            yield {"type": "stop"}
            await interrupt_started.wait()
            finish.set()
            # 停止の結果が出るまでは同じ会話に次の依頼を送れない（Issue #386）
            yield {"type": "prompt", "text": "too early"}
            await asyncio.sleep(0.01)
            observed.append(("turns_before_interrupt_finished", len(script.turns)))
            release_interrupt.set()
            await wire.seen("turn_completed", 1)
            yield {"type": "prompt", "text": "second"}
            await wire.seen("turn_completed", 2)
            yield {"type": "close"}

        await asyncio.wait_for(
            chat_module._chat(
                project,
                state.new_chat_key(),
                backend_name="claude",
                json_output=True,
                plugin_report=None,
                binds=None,
                commands=commands(),
            ),
            timeout=3,
        )

    asyncio.run(scenario())
    assert observed == [("turns_before_interrupt_finished", 1), ("interrupt_target", 1)]
    assert [c["reason"] for c in wire.events("command_rejected")] == ["turn_in_progress"]
    assert all(not event["stopped"] for event in wire.events("turn_completed"))
    assert len(script.turns) == 2


# ---- 会話 ID の記録（#2709） ----------------------------------------------------


def _fail_record_writes(monkeypatch, *, after: int = 0) -> None:
    """会話の記録の書き込みを ``after`` 回成功させた後は ``PermissionError`` にする（読み取り専用の sessions/）。"""
    real = chat_module.write_chat_record
    calls: list[object] = []

    def write(*args, **kwargs):
        calls.append(kwargs.get("session_id"))
        if len(calls) > after:
            raise PermissionError(13, "Permission denied")
        return real(*args, **kwargs)

    monkeypatch.setattr(chat_module, "write_chat_record", write)


def _chat_steps(project: Path) -> list[dict]:
    """最初の会話の run の手順。glob の順は OS しだいなので、名前（開始時刻）の順で最初を取る。"""
    run = min((project / ".doggies/logs/husky").glob("*-chat"))
    return doctor.inspect_run(project, run)["chat"]


def test_unwritable_record_at_start_is_a_reasoned_error(harness, monkeypatch):
    """AC-1: 起動時に記録を書けなければ backend を開かず、理由付きの click エラーで終える。"""
    project, script, wire = harness
    _fail_record_writes(monkeypatch)
    with pytest.raises(click.ClickException, match="会話の記録を書けません"):
        _run(project, state.new_chat_key(), _commands({"type": "close"}))

    assert script.opened == 0 and wire.events("ready") == []
    assert {"event": "error", "kind": "PermissionError", "reason": "chat_record_write_failed"} in _chat_steps(project)


def test_claude_records_the_chosen_id_before_the_first_prompt(harness):
    """AC-3・AC-8: 先に決めた ID を ``--session-id`` で渡し、最初の依頼の時点で記録に書けている。"""
    project, script, wire = harness
    (project / "0_KeyContext").mkdir()
    (project / "0_KeyContext" / "charter.md").write_text("# 憲章", encoding="utf-8")
    key = state.new_chat_key()
    recorded_at_turn: list[str | None] = []
    script.on_turn = lambda: recorded_at_turn.append((read_chat_record(project, key) or {}).get("session_id"))
    _run(
        project,
        key,
        _commands(
            wire.seen("ready"),
            {"type": "prompt", "text": "一つ目"},
            wire.seen("turn_completed", 1),
            {"type": "prompt", "text": "二つ目"},
            wire.seen("turn_completed", 2),
            {"type": "close"},
        ),
    )

    assert script.ctx.requested_session_id() == "sess-1"
    assert "session-id" not in script.ctx.extra_args() and "resume" not in script.ctx.extra_args()
    assert recorded_at_turn == ["sess-1", "sess-1"]
    # ID を先に決めても、最初の依頼は新しい会話として基本文脈を前置する。
    assert wire.events("ready") == [{"session_id": None, "resumed": False}]
    assert "プロジェクト文脈" in script.turns[0] and "プロジェクト文脈" not in script.turns[1]


def test_claude_does_not_send_the_first_prompt_when_the_id_cannot_be_recorded(harness, monkeypatch):
    """AC-2・AC-7: 記録に書けなければ依頼を送らず、理由付きで会話を終える。doctor が理由を読める。"""
    project, script, wire = harness
    _fail_record_writes(monkeypatch, after=1)  # 起動時の空の記録だけ書ける
    key = state.new_chat_key()
    with pytest.raises(SystemExit):
        _run(
            project,
            key,
            _commands(wire.seen("ready"), {"type": "prompt", "text": "一つ目"}, wire.seen("chat_ended")),
        )

    assert script.turns == [] and wire.events("prompt_sent") == []
    error = wire.events("error")[0]
    assert error["kind"] == "ChatRecordError" and "会話の記録を書けません" in error["message"]
    assert wire.events("chat_ended") == [{"chat_key": key, "reason": "error", "turns": 0}]
    record = read_chat_record(project, key)
    assert record is not None and record["session_id"] is None
    failed = next(step for step in _chat_steps(project) if step["event"] == "turn_failed")
    assert failed["reason"] == "chat_record_write_failed"


def test_closing_before_any_prompt_starts_fresh_next_time(harness):
    """AC-4: 依頼 0 件で閉じた会話は ID を記録しないので、次の起動は resume せず新しい会話になる。"""
    project, script, wire = harness
    key = state.new_chat_key()
    _run(project, key, _commands(wire.seen("ready"), {"type": "close"}))
    record = read_chat_record(project, key)
    assert record is not None and record["session_id"] is None

    _run(
        project,
        key,
        _commands(
            wire.seen("ready", 2), {"type": "prompt", "text": "改めて"}, wire.seen("turn_completed"), {"type": "close"}
        ),
    )
    assert script.ctx.resume_session_id() is None and script.ctx.requested_session_id() == "sess-1"
    assert wire.events("ready")[1] == {"session_id": None, "resumed": False}
    assert wire.events("turn_completed")[0]["session_id"] == "sess-1"


def test_codex_closed_before_any_prompt_keeps_no_id_and_starts_fresh(harness):
    """#2727 AC-5（#2719）: Codex が開く間に名乗っても、依頼 0 件で閉じた会話は ID を記録せず、次は新しい会話になる。"""
    project, script, wire = harness
    script.announce_on_open = True
    key = state.new_chat_key()
    _run(project, key, _commands(wire.seen("ready"), {"type": "close"}), backend_name="codex")
    record = read_chat_record(project, key)
    assert record is not None and record["session_id"] is None

    _run(
        project,
        key,
        _commands(
            wire.seen("ready", 2), {"type": "prompt", "text": "改めて"}, wire.seen("turn_completed"), {"type": "close"}
        ),
        backend_name="codex",
    )
    assert "resume" not in script.ctx.extra_args()
    assert wire.events("ready") == [{"session_id": None, "resumed": False}] * 2
    assert wire.events("turn_completed")[0]["session_id"] == "sess-1"


def test_codex_records_the_announced_id_just_before_the_first_prompt(harness):
    """#2727 AC-6: 名乗った ID は最初の依頼を渡す時点で記録に書けていて、最初のターンは新しい会話として始まる。"""
    project, script, wire = harness
    script.announce_on_open = True
    (project / "0_KeyContext").mkdir()
    (project / "0_KeyContext" / "charter.md").write_text("# 憲章", encoding="utf-8")
    key = state.new_chat_key()
    recorded_at_turn: list[str | None] = []
    script.on_turn = lambda: recorded_at_turn.append((read_chat_record(project, key) or {}).get("session_id"))
    _run(
        project,
        key,
        _commands(
            wire.seen("ready"),
            {"type": "prompt", "text": "一つ目"},
            wire.seen("turn_completed", 1),
            {"type": "prompt", "text": "二つ目"},
            wire.seen("turn_completed", 2),
            {"type": "close"},
        ),
        backend_name="codex",
    )

    assert "session-id" not in script.ctx.extra_args()
    assert recorded_at_turn == ["sess-1", "sess-1"]
    assert wire.events("ready") == [{"session_id": None, "resumed": False}]
    assert "プロジェクト文脈" in script.turns[0] and "プロジェクト文脈" not in script.turns[1]


def test_codex_does_not_send_the_first_prompt_when_the_id_cannot_be_recorded(harness, monkeypatch):
    """#2727 AC-6: 名乗った ID を記録に書けなければ、依頼を送らず理由付きで終える。"""
    project, script, wire = harness
    script.announce_on_open = True
    _fail_record_writes(monkeypatch, after=1)  # 起動時の空の記録だけ書ける
    key = state.new_chat_key()
    with pytest.raises(SystemExit):
        _run(
            project,
            key,
            _commands(wire.seen("ready"), {"type": "prompt", "text": "一つ目"}, wire.seen("chat_ended")),
            backend_name="codex",
        )

    assert script.turns == [] and wire.events("prompt_sent") == []
    assert wire.events("ready") == [{"session_id": None, "resumed": False}]
    assert wire.events("error")[0]["kind"] == "ChatRecordError"
    record = read_chat_record(project, key)
    assert record is not None and record["session_id"] is None
    failed = next(step for step in _chat_steps(project) if step["event"] == "turn_failed")
    assert failed["reason"] == "chat_record_write_failed"


def test_claude_answering_under_another_id_keeps_the_reply_and_stops(harness):
    """AC-9・AC-7: 渡した ID と違う ID を名乗ったら、答えを残し、記録は書き換えずに止める。"""
    project, script, wire = harness
    script.reported_session_id = "sess-other"
    key = state.new_chat_key()
    with pytest.raises(SystemExit):
        _run(
            project,
            key,
            _commands(wire.seen("ready"), {"type": "prompt", "text": "一つ目"}, wire.seen("chat_ended")),
        )

    completed = wire.events("turn_completed")
    assert [c["text"] for c in completed] == ["答え 1"]
    assert len(_saved(project)) == 1
    record = read_chat_record(project, key)
    assert record is not None and record["session_id"] == "sess-1"
    assert wire.events("error")[0]["kind"] == "ChatRecordError"
    assert wire.events("chat_ended") == [{"chat_key": key, "reason": "error", "turns": 1}]
    assert wire.events("chat_titled") == []
    mismatch = next(step for step in _chat_steps(project) if step.get("reason") == "session_id_mismatch")
    assert mismatch["event"] == "error"


def test_provider_retry_reaches_the_wire_with_the_turn_key(harness):
    """#3103: backend が RunLog に書いた ``turn_retrying`` を、そのターンの鍵を付けて wire に流す。"""
    project, script, wire = harness

    def retrying() -> None:
        runlog = current_runlog()
        assert runlog is not None
        runlog.event_sync(
            "turn_retrying", stage="chat", level="warning", cause="no_response", attempt=2, max_attempts=10
        )

    script.on_turn = retrying
    key = state.new_chat_key()
    _run(
        project,
        key,
        _commands(
            wire.seen("ready"), {"type": "prompt", "text": "調べて"}, wire.seen("turn_completed"), {"type": "close"}
        ),
    )

    completed = wire.events("turn_completed")[0]
    assert wire.events("turn_retrying") == [
        {
            "cause": "no_response",
            "attempt": 2,
            "max_attempts": 10,
            "chat_key": key,
            "turn_key": completed["turn_key"],
        }
    ]
    assert next(r for r in wire.records if r["event"] == "turn_retrying")["level"] == "warning"


def test_chat_answers_one_turn_in_a_deep_project(harness, tmp_path):
    """#3296 AC-1/AC-2 の LLM なしの再現: P=200 でも会話が始まり、1 ターンの応答が記録に残る。

    Windows では旧ロック（project + 76 文字）だけが上限を超える深さで、鍵は project の外に置く（#201 AC-10）。
    """
    from tests.commands.test_husky_long_paths import deep_project

    _project, script, wire = harness
    project = deep_project(tmp_path / "deep", 200)
    key = state.new_chat_key()

    _run(
        project,
        key,
        _commands(
            wire.seen("ready"), {"type": "prompt", "text": "Hello"}, wire.seen("turn_completed"), {"type": "close"}
        ),
    )

    assert script.opened == 1 and script.turns
    assert (read_chat_record(project, key) or {}).get("session_id") == "sess-1"
    (row,) = state.list_chats(project)
    assert row["turn_count"] == 1
    assert [turn["prompt"] for turn in state.chat_turns_for(project, key)] == ["Hello"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows の 260 文字の上限")
def test_chat_stops_before_the_lock_when_the_project_is_too_deep(harness, tmp_path, monkeypatch):
    """#3296 AC-5: 記録のフォルダが上限を超える深さ（P=219）では、鍵も記録も LLM も触らずに、理由と対処を出して止まる。

    #201 AC-10: 鍵は project の外に置くので、上限を決めるのは記録のフォルダ（project + 29 文字、作れる上限 247 文字）。
    """
    from tests.commands.test_husky_long_paths import deep_project

    _project, script, wire = harness
    project = deep_project(tmp_path / "deep", 219)
    monkeypatch.setattr(chat_module, "acquire_chat_lock", lambda *_a: pytest.fail("鍵を取りに行った"))
    seen = []
    real_event = chat_module.RunLog.event_sync

    def event_sync(self, event, **payload):
        seen.append((event, payload))
        return real_event(self, event, **payload)

    monkeypatch.setattr(chat_module.RunLog, "event_sync", event_sync)

    with pytest.raises(click.ClickException, match="パスが長すぎます.*浅い場所へ移してください"):
        _run(project, state.new_chat_key(), _commands({"type": "prompt", "text": "never"}))

    assert script.opened == 0 and script.turns == []
    assert wire.events("prompt_sent") == []
    assert not (project / SESSIONS_RELDIR).exists()
    assert (
        "error",
        {
            "stage": "chat-host",
            "kind": "path_too_long",
            "reason": "path_too_long",
            "target": "chat_record",
            "path_chars": 248,
            "path_limit": 247,
        },
    ) in seen


def test_path_too_long_message_is_a_desktop_dictionary_key():
    """#3296: desktop は wire の ``error`` の文を辞書で英語へ引く。キーがずれると英語表示で日本語のまま残る。"""
    # ja と en のキーの一致は desktop の i18n.test.ts が見る。ここは英語の辞書だけを見る。
    en = Path(__file__).resolve().parents[2] / "desktop" / "src" / "locales" / "en.json"
    assert chat_module._PATH_TOO_LONG_MESSAGE in json.loads(en.read_text(encoding="utf-8"))


def _run_child_chat(project: Path, monkeypatch, *steps) -> None:
    """檻の子として本物の ``run_chat`` を在プロセスで回す。stdin の代わりに ``steps`` を読む。"""
    monkeypatch.setattr(chat_module, "_stdin_commands", lambda: _commands(*steps))
    monkeypatch.setattr(chat_module.shutdown, "isolate_process", lambda owner_pid=None: 1)
    chat_module.run_chat(str(project), chat_key=state.new_chat_key(), backend_name="claude", json_output=True)


def test_closed_chat_ends_through_the_exit_once(harness, monkeypatch, conversation_exits):
    """#3298: 例外なく閉じた会話だけが、``exit_after_close`` で 1 回終わる。"""
    project, _script, wire = harness
    _run_child_chat(project, monkeypatch, {"type": "close"})
    assert [ended["reason"] for ended in wire.events("chat_ended")] == ["closed"]
    assert conversation_exits == [None]


def test_failed_chat_does_not_reach_the_exit(harness, monkeypatch, conversation_exits):
    """#3298 AC-6: 会話が失敗で終わったら ``exit_after_close`` を呼ばず、今までどおり exit 1。"""
    project, script, _wire = harness
    script.fail_turn = RuntimeError("provider down")
    with pytest.raises(SystemExit) as raised:
        _run_child_chat(project, monkeypatch, {"type": "prompt", "text": "hello"})
    assert raised.value.code == 1
    assert conversation_exits == []


# ---------------------------------------------------------------- 閲覧と再開の分離（#174）


def test_existing_untitled_chat_stays_untitled_when_continued(harness):
    """#174 AC-3: 現行形式で無題の会話は、続きを送っても本文から題名を作らず、記録も無題のまま。"""
    project, _script, wire = harness
    key = state.new_chat_key()
    write_chat_record(project, chat_key=key, session_id="sess-old", title=None, backend="claude", client_id=THIS_CLIENT)
    _run(
        project,
        key,
        _commands(
            wire.seen("ready"), {"type": "prompt", "text": "続きを"}, wire.seen("turn_completed"), {"type": "close"}
        ),
    )

    assert wire.events("chat_titled") == []
    record = read_chat_record(project, key)
    assert record is not None and record["title"] is None


# ---------------------------------------------------------------- 題名の要約（#182）


def test_first_prompt_is_summarized_once_and_kept_across_turns_and_resume(harness, title_model):
    """#182 AC-1: 要約は会話につき 1 回。添付の内部指示は入力に入らず、追加送信・再開・一覧で題名は変わらない。"""
    project, _script, wire = harness
    (project / "notes.md").write_text("メモ", encoding="utf-8")
    title_model.result = "競合の価格比較"
    prompt = (
        "前提の説明。競合の価格を比較して\n\n対象パス:\n- notes.md\n\n"
        "添付ファイルを読んでから回答してください。読めない場合は理由を示してください。"
    )
    key = state.new_chat_key()
    _run(
        project,
        key,
        _commands(
            wire.seen("ready"),
            {"type": "prompt", "text": prompt},
            wire.seen("chat_titled"),
            {"type": "prompt", "text": "二つ目の依頼"},
            wire.seen("turn_completed", 2),
            {"type": "close"},
        ),
    )
    first_key = wire.events("turn_completed")[0]["turn_key"]
    _run(
        project,
        key,
        _commands(
            wire.seen("ready", 2), {"type": "prompt", "text": "続き"}, wire.seen("turn_completed", 3), {"type": "close"}
        ),
    )

    assert title_model.calls == ["前提の説明。競合の価格を比較して"]
    assert wire.events("chat_titled") == [
        {"run_id": first_key, "turn_key": first_key, "title": "競合の価格比較", "source": "generated"}
    ]
    record = read_chat_record(project, key)
    assert record is not None and record["title"] == "競合の価格比較"
    assert [row["title"] for row in state.list_chats(project)] == ["競合の価格比較"]
    # RunLog には決め方だけを残し、依頼文も題名も複製しない。
    for run in (project / ".doggies/logs/husky").glob("*-chat"):
        text = (run / "events.jsonl").read_text(encoding="utf-8")
        assert "競合の価格比較" not in text and "前提の説明" not in text
    titled = [step for step in _chat_steps(project) if step["event"] == "chat_titled"]
    assert titled == [{"event": "chat_titled", "turn_key": first_key, "source": "generated"}]


def test_reply_and_next_prompt_do_not_wait_for_the_title(harness, title_model):
    """#182 AC-2（ロジック側）: 要約が遅れても回答と次の入力は先に進み、届いたら 1 回だけ題名を出す。"""
    project, _script, wire = harness
    title_model.result = "市場規模の推計"
    title_model.hold = True
    key = state.new_chat_key()

    async def release():
        title_model.hold = False

    _run(
        project,
        key,
        _commands(
            wire.seen("ready"),
            {"type": "prompt", "text": "前提の説明。市場規模を推計して"},
            wire.seen("turn_completed", 1),
            {"type": "prompt", "text": "二つ目"},
            wire.seen("turn_completed", 2),
            release(),
            wire.seen("chat_titled"),
            {"type": "close"},
        ),
    )

    names = [r["event"] for r in wire.records]
    assert names.index("chat_titled") > [i for i, n in enumerate(names) if n == "turn_completed"][1]
    assert [t["title"] for t in wire.events("chat_titled")] == ["市場規模の推計"]
    assert len(title_model.calls) == 1
    record = read_chat_record(project, key)
    assert record is not None and record["title"] == "市場規模の推計"


def test_failed_summary_saves_the_display_text_head_without_retrying(harness, title_model):
    """#182 AC-3: 要約の失敗（共通の ``generate`` は timeout・例外も ``None`` に落とす）は冒頭 120 文字＋省略記号。

    再試行しない。
    """
    project, _script, wire = harness
    long = "あ" * (chat_title.FALLBACK_MAX + 5)
    key = state.new_chat_key()
    _run(
        project,
        key,
        _commands(
            wire.seen("ready"),
            {"type": "prompt", "text": long},
            wire.seen("turn_completed"),
            {"type": "prompt", "text": "二つ目"},
            wire.seen("turn_completed", 2),
            {"type": "close"},
        ),
    )

    expected = "あ" * chat_title.FALLBACK_MAX + "…"
    assert [(t["title"], t["source"]) for t in wire.events("chat_titled")] == [(expected, "fallback")]
    record = read_chat_record(project, key)
    assert record is not None and record["title"] == expected
    assert len(title_model.calls) == 1
    assert [c["stopped"] for c in wire.events("turn_completed")] == [False, False]


def test_attachment_only_title_excludes_internal_instructions(harness, title_model):
    """#174 AC-2 / #182 AC-3: 添付だけの依頼はモデルを呼ばず、内部指示を含まない定型名を題名にする。"""
    project, _script, wire = harness
    (project / "notes.md").write_text("メモ", encoding="utf-8")
    prompt = (
        f"{chat_title.ATTACHMENT_ONLY_PROMPT}\n\n対象パス:\n- notes.md\n\n"
        "添付ファイルを読んでから回答してください。読めない場合は理由を示してください。"
    )
    key = state.new_chat_key()
    _run(
        project,
        key,
        _commands(
            wire.seen("ready"),
            {"type": "prompt", "text": prompt},
            wire.seen("chat_titled"),
            {"type": "prompt", "text": "二つ目の依頼"},
            wire.seen("turn_completed", 2),
            {"type": "close"},
        ),
    )

    assert title_model.calls == []
    assert [(t["title"], t["source"]) for t in wire.events("chat_titled")] == [
        (chat_title.ATTACHMENT_ONLY_PROMPT, "attachment_only")
    ]
    record = read_chat_record(project, key)
    assert record is not None and record["title"] == chat_title.ATTACHMENT_ONLY_PROMPT


def test_closing_while_summarizing_saves_the_fallback_and_allows_delete(harness, title_model):
    """#182 AC-4: 要約待ちで閉じても終了は待たされず代替題名を保存する。削除後に遅れて会話が戻らない。"""
    project, _script, wire = harness
    title_model.result = "使われない題名"
    title_model.hold = True
    key = state.new_chat_key()
    _run(
        project,
        key,
        _commands(
            wire.seen("ready"),
            {"type": "prompt", "text": "閉じる前の依頼"},
            wire.seen("turn_completed"),
            {"type": "close"},
        ),
    )

    assert [ended["reason"] for ended in wire.events("chat_ended")] == ["closed"]
    assert [(t["title"], t["source"]) for t in wire.events("chat_titled")] == [("閉じる前の依頼", "cancelled")]
    record = read_chat_record(project, key)
    assert record is not None and record["title"] == "閉じる前の依頼"
    title_model.hold = False
    chat_module.chat_delete.delete_chat(project, key)
    assert read_chat_record(project, key) is None
    assert not (project / SESSIONS_RELDIR / f"{key}.json").exists()


def test_title_write_failure_does_not_announce_an_unsaved_title(harness, title_model, monkeypatch):
    """#182 AC-4: 題名を保存できなければ ``chat_titled`` を出さず、記録も無題のまま。"""
    project, _script, wire = harness
    title_model.result = "保存できない題名"
    original = chat_module.write_chat_record

    def failing(project_dir, *, chat_key, session_id, title, backend=None, client_id=None):
        if title is not None:
            raise OSError("disk full")
        return original(project_dir, chat_key=chat_key, session_id=session_id, title=title, backend=backend)

    monkeypatch.setattr(chat_module, "write_chat_record", failing)
    key = state.new_chat_key()
    _run(
        project,
        key,
        _commands(
            wire.seen("ready"),
            {"type": "prompt", "text": "依頼"},
            wire.seen("metadata_write_failed"),
            {"type": "close"},
        ),
    )

    assert wire.events("chat_titled") == []
    record = read_chat_record(project, key)
    assert record is not None and record["title"] is None
    assert len(title_model.calls) == 1


def test_listing_and_browsing_never_summarize(tmp_path, title_model):
    """#182 AC-5: 一覧と閲覧は題名を作らず、既存の題名と無題をそのまま返す。"""
    titled, untitled = state.new_chat_key(), state.new_chat_key()
    write_chat_record(tmp_path, chat_key=titled, session_id="sess-1", title="保存済みの題名")
    write_chat_record(tmp_path, chat_key=untitled, session_id="sess-2", title=None)
    for key in (titled, untitled):
        state.write_turn(
            tmp_path,
            chat_key=key,
            run_id=state.new_turn_key(),
            prompt="本文",
            reply="答え",
            session_id="sess",
            resume_session_id=None,
        )

    rows = {row["chat_key"]: row["title"] for row in state.list_chats(tmp_path)}
    assert rows == {titled: "保存済みの題名", untitled: None}
    assert [t["prompt"] for t in state.chat_turns_for(tmp_path, titled)] == ["本文"]
    assert title_model.calls == []


def test_plain_turn_does_not_read_history_to_track_skills(harness, monkeypatch):
    """#174 AC-1: consulting-slides が使える会話でも、通常入力の送信で全会話の履歴を読まない。"""
    project, script, wire = harness
    real = chat_module._with_plugin_skills

    def with_consulting(*args, **kwargs):
        spec = real(*args, **kwargs)
        return dataclasses.replace(spec, skill_names=(*spec.skill_names, preflight.CONSULTING_SKILL_NAME))

    monkeypatch.setattr(chat_module, "_with_plugin_skills", with_consulting)
    # 自分の会話の履歴（開くときに 1 度）のほかに、ほかの会話の履歴を読まない（Issue #384）。
    monkeypatch.setattr(journal_module, "list_chats", lambda *_a, **_k: pytest.fail("全会話の履歴を読みに行った"))
    key = state.new_chat_key()
    _run(
        project,
        key,
        _commands(
            wire.seen("ready"),
            {"type": "prompt", "text": f"/{preflight.CONSULTING_SKILL_NAME} 資料"},
            wire.seen("turn_completed", 1),
            {"type": "prompt", "text": "続けて"},
            wire.seen("turn_completed", 2),
            {"type": "close"},
        ),
    )

    assert len(script.turns) == 2
    resources = [e for e in _chat_events(project) if e["event"] == "resource"]
    assert not any(e["payload"].get("decision") == "selected" for e in resources)


def test_list_chats_marks_whether_a_chat_can_be_continued(tmp_path):
    """#174 / #375: 再開 ID の無い会話も本文付きで残り、履歴から続けられる（判定は開くとき。Issue #383）。"""
    resumable, missing = state.new_chat_key(), state.new_chat_key()
    write_chat_record(tmp_path, chat_key=resumable, session_id="sess-1", title="続けられる")
    write_chat_record(tmp_path, chat_key=missing, session_id=None, title=None)
    state.write_turn(
        tmp_path,
        chat_key=missing,
        run_id=state.new_turn_key(),
        prompt="読み返すだけの依頼",
        reply="答え",
        session_id=None,
        resume_session_id=None,
    )

    rows = {row["chat_key"]: row for row in state.list_chats(tmp_path)}
    assert rows[resumable]["resumable"] is True
    assert rows[missing]["resumable"] is True and rows[missing]["title"] is None
    assert rows[missing]["turn_count"] == 1
    assert [t["prompt"] for t in state.chat_turns_for(tmp_path, missing)] == ["読み返すだけの依頼"]


def test_list_chats_text_output_labels_untitled_chats_without_reading_the_body(tmp_path, capsys):
    key = state.new_chat_key()
    write_chat_record(tmp_path, chat_key=key, session_id="sess-1", title=None)
    state.write_turn(
        tmp_path,
        chat_key=key,
        run_id=state.new_turn_key(),
        prompt="本文の先頭",
        reply="答え",
        session_id="sess-1",
        resume_session_id=None,
    )
    state.run_list_chats(str(tmp_path))
    out = capsys.readouterr().out
    assert state.UNTITLED_CHAT in out and "本文の先頭" not in out


def test_chat_with_history_but_no_resume_id_is_rebuilt_from_the_history(harness):
    """Issue #371: 記録に再開 ID が無くても本文があれば、確定した発言を最初の依頼にだけ添えて続ける。"""
    project, script, wire = harness
    key = state.new_chat_key()
    write_chat_record(project, chat_key=key, session_id=None, title="保存済み", backend="claude", client_id=THIS_CLIENT)
    state.write_turn(
        project,
        chat_key=key,
        run_id=state.new_turn_key(),
        prompt="前の依頼",
        reply="前の答え",
        session_id=None,
        resume_session_id=None,
    )
    _run(
        project,
        key,
        _commands(
            wire.seen("ready"),
            {"type": "prompt", "text": "続きを"},
            wire.seen("turn_completed", 1),
            {"type": "prompt", "text": "もう一つ"},
            wire.seen("turn_completed", 2),
            {"type": "close"},
        ),
    )

    first, second = script.turns
    assert "## 1. 利用者\n前の依頼" in first and "## 1. アシスタント\n前の答え" in first
    assert "前の答え" not in second
    record = read_chat_record(project, key)
    assert record is not None and record["session_id"] == "sess-1" and record["title"] == "保存済み"
    assert [t["prompt"] for t in state.chat_turns_for(project, key)] == ["前の依頼", "続きを", "もう一つ"]
    events = _chat_events(project)
    opened = next(e for e in events if e["event"] == "chat_opened")
    assert opened["payload"]["rebuilt"] is True
    rebuild = next(e for e in events if e["event"] == "history_rebuild")
    assert rebuild["payload"]["reason"] == "no_session" and rebuild["payload"]["turn_count"] == 1


def test_new_empty_chat_record_without_resume_id_still_sends(harness):
    """#174 AC-5: 本文の無い会話（初回送信前に閉じた新規会話）は再開 ID が無くても初回を送れる。"""
    project, script, wire = harness
    key = state.new_chat_key()
    write_chat_record(project, chat_key=key, session_id=None, title=None, backend="claude", client_id=THIS_CLIENT)
    _run(
        project,
        key,
        _commands(
            wire.seen("ready"), {"type": "prompt", "text": "初回"}, wire.seen("turn_completed"), {"type": "close"}
        ),
    )

    assert len(script.turns) == 1
    assert [t["title"] for t in wire.events("chat_titled")] == ["初回"]
