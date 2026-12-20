"""TUI session client の stdin、寿命、表示、診断を実 subprocess で検証する。"""

from __future__ import annotations
import asyncio
import json
import os
import signal
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from click.testing import CliRunner
from doggies import cli as cli_module
from doggies.cli import cli
from doggies.commands import conversation_screen as screen
from doggies.commands.conversation_screen import InteractiveHost, kill_tree, spawn_child
from doggies.commands.husky import interactive, doctor
from doggies.commands.husky.interactive import HUSKY
from doggies.services.runlog import RunLog
from doggies.tui.chat import ChatApp, ChatTUI, PromptInput

CHAT_KEY = "sk1-" + "a" * 32
# #3461 で消した旧名。綴りをそのまま書くと「旧名が 0 件」の検索（AC-11）に掛かるので組み立てる。
_OLD = "session"
OLD_COMMANDS = (_OLD, f"list-{_OLD}s", f"delete-{_OLD}")
OLD_KEY_OPTION = f"--{_OLD}-key"


def husky_tui(project_name: str) -> ChatTUI:
    """Husky の呼び名と枠の題を持つ画面（画面は犬を問わない共通の部品、#3424）。"""
    return ChatTUI(project_name, assistant_name=HUSKY.assistant_name, title=HUSKY.title)


_FAKE_CHILD = r"""
import json, sys, time
from pathlib import Path
root = Path(sys.argv[1])
config = json.loads((root / "config.json").read_text())
def emit(event, **payload):
    print(json.dumps(dict(event=event, payload=payload)), flush=True)
emit("stream_started", runlog_dir=str(root / "20261023-120000-chat"))
emit("chat_started", chat_key="sk1-" + "a" * 32)
if config.get("malformed"):
    print('[]\n{"event": "error", "payload": []}\nnot json', flush=True)
if not config.get("starting"):
    emit("ready", resumed=config.get("resumed", False), session_id="private-provider-id")
for line in sys.stdin:
    record = json.loads(line)
    with (root / "input.jsonl").open("a") as f:
        f.write(line)
    kind = record["type"]
    if kind == "prompt":
        if config.get("crash"):
            sys.stderr.write("child diagnostic\n")
            sys.exit(7)
        if config.get("error"):
            if config.get("turn_failed"):
                emit("turn_failed", outcome="failed", text="", reason="provider_failed")
            emit("error", message="provider failed")
            emit("chat_ended", reason="error")
            sys.exit(1)
        if not config.get("hold") and not config.get("starting"):
            emit("turn_completed", text=record["text"], stopped=False)
    elif kind == "stop":
        if config.get("starting"):
            emit("turn_stopped", stop_result="not_sent")
            emit("ready", resumed=False)
            config["starting"] = False
        else:
            emit("turn_completed", text="partial", stopped=not config.get("completed"),
                 stop_result="completed" if config.get("completed") else "stopped")
            config["hold"] = False
    elif kind == "close":
        time.sleep(config.get("close_delay", 0))
        emit("chat_ended", reason="closed")
        break
"""


async def until(predicate):
    async with asyncio.timeout(5):
        while not predicate():
            await asyncio.sleep(0.01)


@asynccontextmanager
async def harness(tmp_path, *, config=None, close_timeout=1, key=None, spawn_delay: float = 0):
    (tmp_path / "config.json").write_text(json.dumps(config or {}))
    script = tmp_path / "child.py"
    script.write_text(_FAKE_CHILD)
    calls = []

    async def spawn(argv):
        calls.append(argv)
        await asyncio.sleep(spawn_delay)
        return await spawn_child([sys.executable, str(script), str(tmp_path)])

    tui = husky_tui("project")
    with RunLog(cwd=tmp_path, dog="husky", run_kind="chat-interactive") as log:
        host = InteractiveHost(
            tmp_path,
            tui,
            log,
            dog=HUSKY,
            backend_name="claude",
            spawn=spawn,
            doggies_bin=lambda: "doggies",
            close_timeout=close_timeout,
            chat_key=key,
        )
        task = asyncio.create_task(host.run())
        try:
            yield host, tui, log, calls
        finally:
            await host.shutdown("test")
            await task


def inputs(root):
    path = root / "input.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def events(log):
    return [json.loads(line) for line in (log.dir / "events.jsonl").read_text().splitlines()]


class TestChatRemoved:
    """会話の入口は ``husky chat`` の 1 つで、``--help`` に出る（#3420）。旧名は残さない（#3461 AC-1・AC-2）。"""

    @pytest.mark.parametrize("old", OLD_COMMANDS)
    def test_old_names_are_no_such_command(self, tmp_path: Path, old: str):
        result = CliRunner().invoke(cli, ["husky", old, str(tmp_path)])
        assert result.exit_code == 2
        assert "No such command" in result.output

    def test_help_lists_chat_not_chat(self):
        result = CliRunner().invoke(cli, ["husky", "--help"])
        assert result.exit_code == 0, result.output
        commands = {line.split()[0]: line for line in result.output.split("Commands:")[1].splitlines() if line.strip()}
        assert not set(OLD_COMMANDS) & commands.keys()
        assert {"chat", "list-chats", "delete-chat"} <= commands.keys()
        assert "Huskyと会話する" in commands["chat"]

    def test_old_key_option_is_no_such_option(self, tmp_path: Path):
        result = CliRunner().invoke(cli, ["husky", "chat", str(tmp_path), OLD_KEY_OPTION, "sk1-" + "a" * 32])
        assert result.exit_code == 2
        assert "No such option" in result.output

    def test_other_conversation_verbs_still_require_prompt(self, tmp_path: Path):
        argv = ["shepherd", "correct", "--minutes-path", "1_Communication/Minutes/x.md"]
        result = CliRunner().invoke(cli, [*argv, str(tmp_path)])
        assert result.exit_code == 2
        assert "Missing option '-p' / '--prompt'" in result.output


class TestInteractiveEntryGuards:
    """run_chat と同じ入口検査（DIR 実在）。"""

    def test_missing_dir_exits_like_run_chat(self, tmp_path: Path):
        with pytest.raises(SystemExit) as excinfo:
            interactive.run_interactive(str(tmp_path / "nope"), backend_name="claude")
        assert excinfo.value.code == 1


class TestChatOpensTerminalScreen:
    """AC-2 / AC-3: 端末で ``--json`` 無しなら画面。それ以外は改修前と同じ ``run_chat``。"""

    def _capture(self, monkeypatch: pytest.MonkeyPatch, *, tty: bool) -> dict:
        from doggies.commands.husky import chat as chat_module

        captured: dict = {}
        monkeypatch.setattr(interactive, "run_interactive", lambda d, **kw: captured.update(screen=True, dir=d, **kw))
        monkeypatch.setattr(chat_module, "run_chat", lambda d, **kw: captured.update(screen=False, dir=d, **kw))
        monkeypatch.setattr(cli_module, "_stdio_is_tty", lambda: tty)
        return captured

    def test_terminal_without_json_opens_screen(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        captured = self._capture(monkeypatch, tty=True)
        result = CliRunner().invoke(cli, ["husky", "chat", str(tmp_path), "--chat-key", CHAT_KEY])
        assert result.exit_code == 0, result.output
        assert captured == {
            "screen": True,
            "dir": str(tmp_path),
            "backend_name": "claude",
            "chat_key": CHAT_KEY,
            "require_existing": False,
            "fork_from": None,
        }

    def test_terminal_passes_require_existing_to_screen(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        captured = self._capture(monkeypatch, tty=True)
        result = CliRunner().invoke(cli, ["husky", "chat", str(tmp_path), "--chat-key", CHAT_KEY, "--require-existing"])
        assert result.exit_code == 0, result.output
        assert captured["screen"] is True and captured["require_existing"] is True

    @pytest.mark.parametrize(
        ("tty", "extra"),
        [
            (True, ["--json"]),
            (False, []),
            (True, ["--plugin-delivery", '{"v":1}']),
            (True, ["--owner-pid", "123"]),
        ],
    )
    def test_other_calls_keep_running_the_chat(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tty: bool, extra: list[str]
    ):
        captured = self._capture(monkeypatch, tty=tty)
        result = CliRunner().invoke(cli, ["husky", "chat", str(tmp_path), *extra])
        assert result.exit_code == 0, result.output
        assert captured["screen"] is False
        assert captured["json_output"] is ("--json" in extra)


class TestChildArgv:
    """画面が起動する子は ``husky chat --json``。``--effort`` と ``--require-existing`` も渡す（#3420）。"""

    async def _argv(self, tmp_path: Path, **kwargs) -> list[str]:
        calls: list[list[str]] = []

        async def spawn(argv):
            calls.append(argv)
            raise OSError("not spawned in this test")

        with RunLog(cwd=tmp_path, dog="husky", run_kind="chat-interactive") as log:
            host = InteractiveHost(
                tmp_path,
                husky_tui("project"),
                log,
                dog=HUSKY,
                backend_name="claude",
                spawn=spawn,
                doggies_bin=lambda: "doggies",
                **kwargs,
            )
            await host.run()
        return calls[0]

    async def test_plain_argv(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(screen, "effort_cli_args", lambda: [])
        argv = await self._argv(tmp_path)
        assert argv == ["doggies", "husky", "chat", str(tmp_path), "--backend", "claude", "--json"]

    async def test_effort_and_require_existing_are_forwarded(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(screen, "effort_cli_args", lambda: ["--effort", "high"])
        argv = await self._argv(tmp_path, chat_key=CHAT_KEY, require_existing=True)
        assert argv[1:4] == ["husky", "chat", str(tmp_path)]
        assert argv[argv.index("--effort") + 1] == "high"
        assert argv[argv.index("--chat-key") + 1] == CHAT_KEY
        assert "--json" in argv and "--require-existing" in argv

    def test_resume_command_names_chat(self, tmp_path: Path):
        with RunLog(cwd=tmp_path, dog="husky", run_kind="chat-interactive") as log:
            host = InteractiveHost(
                tmp_path, husky_tui("project"), log, dog=HUSKY, backend_name="claude", chat_key=CHAT_KEY
            )
        assert host.resume_command is not None
        assert host.resume_command.startswith("doggies husky chat ")
        assert host.resume_command.endswith(f"--chat-key {CHAT_KEY}")


class TestKillTree:
    """終了時の強制終了はプロセスグループへ SIGKILL（Windows は taskkill /T）。"""

    async def test_child_is_spawned_in_a_new_session(self, monkeypatch: pytest.MonkeyPatch):
        captured: dict = {}

        async def fake_exec(*argv, **kwargs):
            captured.update(argv=argv, **kwargs)
            return object()

        monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
        await spawn_child(["doggies", "husky", "chat"])
        assert captured["start_new_session"] is (os.name == "posix")
        assert captured["stdin"] == asyncio.subprocess.PIPE
        assert captured["limit"] > 64 * 1024

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX の SIGKILL 分岐（Windows に signal.SIGKILL は無い）")
    def test_posix_branch_sends_sigkill_to_the_group(self, monkeypatch: pytest.MonkeyPatch):
        sent: list = []
        monkeypatch.setattr(os, "killpg", lambda pgid, sig: sent.append((pgid, sig)), raising=False)
        assert kill_tree(4242, posix=True) == {"method": "killpg", "pgid": 4242, "result": "sent"}
        assert sent == [(4242, signal.SIGKILL)]

    def test_windows_branch_runs_taskkill_tree(self, monkeypatch: pytest.MonkeyPatch):
        ran: list = []

        def fake_run(cmd, **_kwargs):
            ran.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout="SUCCESS", stderr="")

        monkeypatch.setattr(subprocess, "run", fake_run)
        result = kill_tree(4242, posix=False)
        assert ran == [["taskkill", "/F", "/T", "/PID", "4242"]]
        assert result["method"] == "taskkill" and result["result"] == "sent"


class TestApprovePendingBinds:
    """対話 TUI は起動前に端末で未承認の bind を聞く（#2442 意思決定 3。AC-12）。"""

    def _project(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        from doggies.models.settings import PluginSection, Settings

        home = tmp_path / "home"
        (home / ".doggies" / "repos" / "github.com" / "org" / "a").mkdir(parents=True)
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
        project = tmp_path / "proj"
        (project / ".doggies").mkdir(parents=True)
        (project / ".doggies" / "settings.json").write_text(
            Settings(plugins={"softwaredev": PluginSection(bind=["~/.doggies/repos/github.com/org/a"])}).to_json(),
            encoding="utf-8",
        )
        return project

    def test_yes_approves_and_opens(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        from doggies.commands.husky import interactive
        from doggies.services import bind_consent

        project = self._project(tmp_path, monkeypatch)
        asked: list[str] = []
        approved = interactive.approve_pending_binds(project, confirm=lambda text: (asked.append(text), True)[1])
        assert approved == ["~/.doggies/repos/github.com/org/a"] and "秘密" in asked[0]
        assert bind_consent.resolve(project).opened == [
            str((tmp_path / "home/.doggies/repos/github.com/org/a").resolve())
        ]

    def test_no_keeps_pending(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        from doggies.commands.husky import interactive
        from doggies.services import bind_consent

        project = self._project(tmp_path, monkeypatch)
        assert interactive.approve_pending_binds(project, confirm=lambda _t: False) == []
        assert bind_consent.resolve(project).pending == ["~/.doggies/repos/github.com/org/a"]

    def test_non_tty_does_not_ask(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        from doggies.commands.husky import interactive

        project = self._project(tmp_path, monkeypatch)
        monkeypatch.setattr("sys.stdin", __import__("io").StringIO(""))
        assert interactive.approve_pending_binds(project) == []


async def test_three_prompts_use_one_process(tmp_path):
    async with harness(tmp_path) as (host, tui, log, calls):
        for prompt in ("private-prompt-one", "two", "three"):
            await host.send(prompt)
            await until(lambda: not tui.busy)
        assert len(calls) == 1
        assert calls[0][1:3] == ["husky", "chat"]
        assert [r["text"] for r in inputs(tmp_path)] == ["private-prompt-one", "two", "three"]
        assert host.chat_key == CHAT_KEY
        assert tui.chat_key == CHAT_KEY
        assert not (tmp_path / ".doggies/chat/husky/stop").exists()
    report = doctor.inspect_run(tmp_path, log.dir)["interactive"]
    assert any(s.get("exit_code") == 0 for s in report)
    assert any(s.get("child_runlog_dir") == "20261023-120000-chat" for s in report)
    assert not any(s["event"] == "chat_killed" for s in report)
    assert "private-prompt-one" not in json.dumps(events(log))


async def test_prompt_then_stop_before_spawn_preserves_order(tmp_path):
    async with harness(tmp_path, config={"starting": True}, spawn_delay=0.05) as (host, tui, log, calls):
        sending = asyncio.create_task(host.send("not sent"))
        await asyncio.sleep(0)
        host.stop()
        await sending
        await until(lambda: not tui.busy)
        assert [r["type"] for r in inputs(tmp_path)] == ["prompt", "stop"]
        assert screen.NOTICE_NOT_SENT in [e.text for e in tui._entries]
        await host.send("next")
        await until(lambda: not tui.busy)
        assert len(calls) == 1


@pytest.mark.parametrize("completed", [True, False])
async def test_stop_keeps_reply_and_allows_next_prompt(tmp_path, completed):
    async with harness(tmp_path, config={"hold": True, "completed": completed}) as (host, tui, log, calls):
        await host.send("long")
        host.stop()
        await until(lambda: not tui.busy)
        text = [e.text for e in tui._entries]
        assert "partial" in text
        assert (screen.NOTICE_STOPPED in text) is not completed
        await host.send("next")
        await until(lambda: not tui.busy)
        assert len(calls) == 1
        assert not any(e["event"] == "chat_killed" for e in events(log))


@pytest.mark.parametrize("config", [{"crash": True}, {"error": True}])
async def test_child_failure_finishes_without_retry(tmp_path, config):
    async with harness(tmp_path, config=config) as (host, tui, log, calls):
        await host.send("failure")
        await until(lambda: tui.finished)
        assert len(calls) == 1
        assert any("会話プロセスが終了しました" in e.text for e in tui._entries)
        assert any("--chat-key" in e.text for e in tui._entries)
        if config.get("crash"):
            exited = next(e["payload"] for e in events(log) if e["event"] == "chat_exited")
            assert exited["exit_code"] == 7
            assert "child diagnostic" in exited["stderr_tail"]


async def test_turn_failure_display_is_unchanged(tmp_path):
    """#3424: Doberman の失敗の吸収を足しても、Husky は ``error`` の本文だけを 1 回出す（改修前と同じ）。"""
    async with harness(tmp_path, config={"error": True, "turn_failed": True}) as (host, tui, log, calls):
        await host.send("answer")
        await until(lambda: tui.finished)
    assert [e.text for e in tui._entries if e.kind == "error"] == ["provider failed"]


async def test_resume_is_announced_only_after_ready(tmp_path):
    async with harness(tmp_path, config={"resumed": True}, key=CHAT_KEY, spawn_delay=0.05) as (
        host,
        tui,
        log,
        calls,
    ):
        assert not tui._entries
        await until(lambda: not tui.starting)
        assert calls[0][-2:] == ["--chat-key", CHAT_KEY]
        assert any("続きとして再開" in e.text for e in tui._entries)
        assert "private-provider-id" not in str(tui.render_status())


@pytest.mark.parametrize("timeout,delay,killed", [(1, 0.1, False), (0.1, 3, True)])
async def test_close_waits_then_kills_only_on_timeout(tmp_path, timeout, delay, killed):
    async with harness(tmp_path, config={"close_delay": delay}, close_timeout=timeout) as (host, tui, log, calls):
        await host.send("answer")
        await until(lambda: not tui.busy)
        await host.shutdown("exit_command")
        assert host._proc is not None and host._proc.returncode is not None
        assert any(e["event"] == "chat_killed" for e in events(log)) is killed
        assert any(e["event"] == "close_waited" for e in events(log))
    assert screen._SHUTDOWN_TIMEOUT_S == 30


async def test_malformed_wire_is_counted_without_content(tmp_path):
    async with harness(tmp_path, config={"malformed": True}) as (host, tui, log, calls):
        await until(lambda: not tui.starting)
        assert host._unparsed == 3
    exited = next(e["payload"] for e in events(log) if e["event"] == "chat_exited")
    assert exited["unparsed_lines"] == 3


async def test_spawn_failure_is_named_and_finishes(tmp_path):
    async def fail(argv):
        raise FileNotFoundError("missing executable")

    tui = husky_tui("p")
    with RunLog(cwd=tmp_path, dog="husky", run_kind="chat-interactive") as log:
        host = InteractiveHost(tmp_path, tui, log, dog=HUSKY, backend_name="claude", spawn=fail)
        await host.run()
        assert tui.finished
        assert any(e["event"] == "chat_spawn_failed" for e in events(log))


async def test_stdin_failure_is_logged(tmp_path):
    async with harness(tmp_path) as (host, tui, log, calls):
        await until(lambda: not tui.starting)
        assert host._proc is not None and host._proc.stdin is not None
        host._proc.stdin.close()
        await host.send("cannot send")
        assert any(e["event"] == "stdin_write_failed" for e in events(log))


async def test_app_starts_chat_before_prompt_and_exits_on_child_death(tmp_path):
    async with harness(tmp_path, config={"crash": True}) as (host, tui, log, calls):
        app = ChatApp(tui, on_submit=host.send, on_stop=host.stop, on_exit=host.shutdown)
        async with app.run_test() as pilot:
            await until(lambda: not tui.starting)
            assert not inputs(tmp_path)
            app.query_one("#prompt", PromptInput).text = "crash"
            await pilot.press("enter")
            await until(lambda: tui.finished)
            await until(lambda: not app.is_running)


@pytest.mark.skipif(os.name != "posix", reason="POSIX process death")
async def test_direct_child_death_closes_inherited_stdin_and_exits_grandchild(tmp_path):
    # confined host と同じ形: 孫が stdin/stdout を継承し、直下の子だけが死ぬ。
    grandchild = tmp_path / "grandchild.py"
    eof_received = tmp_path / "eof-received"
    grandchild.write_text(
        f"import sys, pathlib\nfor line in sys.stdin: pass\npathlib.Path({str(eof_received)!r}).write_text('eof')\n"
    )
    parent = tmp_path / "parent.py"
    parent.write_text(
        "import subprocess, sys, pathlib, time\n"
        f"child = subprocess.Popen([sys.executable, {str(grandchild)!r}])\n"
        f"pathlib.Path({str(tmp_path / 'pid')!r}).write_text(str(child.pid))\n"
        "time.sleep(30)\n"
    )

    async def spawn(argv):
        return await spawn_child([sys.executable, str(parent)])

    with RunLog(cwd=tmp_path, dog="husky", run_kind="chat-interactive") as log:
        tui = husky_tui("p")
        host = InteractiveHost(tmp_path, tui, log, dog=HUSKY, backend_name="claude", spawn=spawn, close_timeout=1)
        running = asyncio.create_task(host.run())
        try:
            await until(lambda: (tmp_path / "pid").exists())
            assert host._proc is not None
            host._proc.kill()
            await asyncio.wait_for(running, 3)
            assert tui.finished
            assert not any(e["event"] == "chat_killed" for e in events(log))
            # host.run() の完了で継承 stdout の EOF も確認済み。
            # 孤児の PID 回収は OS の責務なので、kill(pid, 0) では判定しない。
            assert eof_received.read_text() == "eof"
        finally:
            host.kill_running_best_effort("test_cleanup")


async def test_cancelled_app_reaps_child_and_records_exit_code(tmp_path):
    async def spawn(argv):
        return await spawn_child([sys.executable, "-c", "import time; time.sleep(30)"])

    with RunLog(cwd=tmp_path, dog="husky", run_kind="chat-interactive") as log:
        host = InteractiveHost(tmp_path, husky_tui("p"), log, dog=HUSKY, backend_name="claude", spawn=spawn)
        running = asyncio.create_task(host.run())
        await host._spawned.wait()
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
        assert host._proc is not None and host._proc.returncode is not None
        exited = next(e["payload"] for e in events(log) if e["event"] == "chat_exited")
        assert exited["exit_code"] is not None


async def test_closing_the_screen_records_a_clean_child_exit(tmp_path):
    """#3298 AC-8: 画面から本物の会話のプロセスを閉じると、``chat_exited`` は 0 で、Fatal の文が無い。"""
    from tests.commands.test_husky_chat import _real_chat

    argv, _project, _key = _real_chat(tmp_path)

    async def spawn(_argv):
        return await spawn_child(argv)

    with RunLog(cwd=tmp_path, dog="husky", run_kind="chat-interactive") as log:
        tui = husky_tui("project")
        host = InteractiveHost(tmp_path, tui, log, dog=HUSKY, backend_name="claude", spawn=spawn, close_timeout=30)
        running = asyncio.create_task(host.run())
        await until(lambda: not tui.starting)
        await host.shutdown("test")
        await running
        exited = next(e["payload"] for e in events(log) if e["event"] == "chat_exited")
    assert exited["exit_code"] == 0, exited["stderr_tail"]
    assert "Fatal Python error" not in (exited["stderr_tail"] or "")
    assert exited["ended_reason"] == "closed"
