"""``doberman chat`` を端末で開いたときの会話の画面（#3424）。

画面と、画面が子を動かす部分は Husky と共通の部品（``commands/conversation_screen.py``・``tui/chat.py``）。
ここでは Doberman に固有のこと（入口の分岐、子の argv、送った依頼を会話が受け取ること、
Doberman の wire の差の吸収）を確かめる。
子は偽のプロセスに差し替え、Doberman の wire と同じ形の出来事を流す。
"""

from __future__ import annotations

import asyncio
import json
import shlex
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies import cli as cli_module
from doggies.cli import cli
from doggies.commands import conversation_screen as screen
from doggies.commands.conversation_host import TURN_KEY
from doggies.commands.conversation_screen import InteractiveHost, spawn_child
from doggies.commands.doberman import chat
from doggies.services.runlog import RunLog
from doggies.tui.chat import ChatTUI

CHAT_KEY = "sk1-" + "b" * 32

# Doberman の wire と同じ形（``ready`` に ``resumed`` が無い、``turn_completed`` に ``stopped`` が無く ``outcome`` を
# 載せる、ターンの失敗は ``turn_failed`` → ``chat_ended`` → 終了理由の名前だけの ``error``）。
_FAKE_DOBERMAN = r"""
import json, sys
from pathlib import Path
root = Path(sys.argv[1])
config = json.loads((root / "config.json").read_text(encoding="utf-8"))
def emit(event, **payload):
    print(json.dumps(dict(ts="t", level="info", stage=None, event=event, payload=payload)), flush=True)
emit("stream_started", runlog_dir=str(root / "20261122-120000-chat"))
emit("chat_started", chat_key="sk1-" + "b" * 32, project_dir=str(root),
     resume_session_id=config.get("resume_session_id"))
emit("ready", chat_key="sk1-" + "b" * 32, elapsed_ms=5)
# ``--opening`` の子（#3550）は入力を待たずに最初のターンを始める。release が置かれるまで返さない。
if config.get("opening") == "crash":
    sys.exit(1)
if config.get("opening"):
    import time
    while not (root / "release").exists():
        time.sleep(0.01)
    emit("turn_completed", turn_key="tk1-" + "c" * 32, outcome="completed", text="何を探したいですか",
         key_context_changed=False, memory_changed=False)
# 画面は UTF-8 のバイトで書く。既定の文字コード（Windows では cp932）で読まないよう、バイトで受ける。
for raw in sys.stdin.buffer:
    line = raw.decode("utf-8")
    record = json.loads(line)
    with (root / "input.jsonl").open("a", encoding="utf-8") as f:
        f.write(line)
    kind = record["type"]
    if kind == "prompt":
        if config.get("fail"):
            emit("turn_failed", turn_key=record.get("turn_key"), outcome="failed", text="", reason="provider_failed")
            emit("chat_ended", reason="turn_failed", turns=0)
            if config.get("fail") == "with_error":
                emit("error", message="turn_failed")
            sys.exit(1)
        outcome = config.get("outcome", "completed")
        emit("turn_completed", turn_key=record.get("turn_key"), outcome=outcome, text="更新案です",
             key_context_changed=False, memory_changed=False)
    elif kind == "close":
        emit("chat_ended", reason="closed", turns=1)
        break
"""


async def until(predicate):
    async with asyncio.timeout(5):
        while not predicate():
            await asyncio.sleep(0.01)


def events(log):
    return [json.loads(line) for line in (log.dir / "events.jsonl").read_text(encoding="utf-8").splitlines()]


def inputs(root: Path) -> list[dict]:
    path = root / "input.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


@asynccontextmanager
async def harness(
    tmp_path: Path, *, config: dict | None = None, chat_key: str | None = None, opening: str | None = None
):
    (tmp_path / "config.json").write_text(json.dumps(config or {}), encoding="utf-8")
    script = tmp_path / "child.py"
    script.write_text(_FAKE_DOBERMAN, encoding="utf-8")
    calls: list[list[str]] = []

    async def spawn(argv):
        calls.append(argv)
        return await spawn_child([sys.executable, str(script), str(tmp_path)])

    dog = chat.screen_dog(opening)
    tui = ChatTUI("project", assistant_name=dog.assistant_name, title=dog.title)
    with RunLog(cwd=tmp_path, dog=dog.name, run_kind=screen.STAGE) as log:
        host = InteractiveHost(
            tmp_path,
            tui,
            log,
            dog=dog,
            backend_name="claude",
            spawn=spawn,
            doggies_bin=lambda: "doggies",
            close_timeout=2,
            chat_key=chat_key,
        )
        task = asyncio.create_task(host.run())
        try:
            yield host, tui, log, calls
        finally:
            await host.shutdown("test")
            await task


def _texts(tui: ChatTUI, kind: str) -> list[str]:
    return [e.text for e in tui._entries if e.kind == kind]


class TestEntry:
    """AC-1 / AC-2: 端末で ``--json`` 無しなら画面。それ以外は改修前と同じ ``run_chat``。"""

    def _capture(self, monkeypatch: pytest.MonkeyPatch, *, tty: bool) -> dict:
        captured: dict = {}
        monkeypatch.setattr(chat, "run_interactive", lambda d, **kw: captured.update(screen=True, dir=d, **kw))
        monkeypatch.setattr(chat, "run_chat", lambda d, **kw: captured.update(screen=False, dir=d, **kw))
        monkeypatch.setattr(cli_module, "_stdio_is_tty", lambda: tty)
        return captured

    def test_terminal_without_json_opens_screen(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """AC-1"""
        captured = self._capture(monkeypatch, tty=True)
        argv = ["doberman", "chat", str(tmp_path), "--chat-key", CHAT_KEY, "--require-existing"]
        result = CliRunner().invoke(cli, argv)
        assert result.exit_code == 0, result.output
        assert captured == {
            "screen": True,
            "dir": str(tmp_path),
            "backend_name": "claude",
            "chat_key": CHAT_KEY,
            "require_existing": True,
            "opening": None,
        }

    @pytest.mark.parametrize(
        ("tty", "extra"),
        [
            (True, ["--json"]),
            (True, ["--json", "--close-on-eof"]),
            (False, []),
            (False, ["--json", "--close-on-eof"]),
            (True, ["--owner-pid", "123"]),
        ],
    )
    def test_other_calls_keep_running_the_chat(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tty: bool, extra: list[str]
    ):
        """AC-2: desktop（``--json --close-on-eof``）・パイプ・confined 子は、改修前と同じ ``run_chat``。"""
        captured = self._capture(monkeypatch, tty=tty)
        result = CliRunner().invoke(cli, ["doberman", "chat", str(tmp_path), "--chat-key", CHAT_KEY, *extra])
        assert result.exit_code == 0, result.output
        assert captured == {
            "screen": False,
            "dir": str(tmp_path),
            "chat_key": CHAT_KEY,
            "require_existing": False,
            "backend_name": "claude",
            "json_output": "--json" in extra,
            "owner_pid": 123 if "--owner-pid" in extra else None,
            "close_on_eof": "--close-on-eof" in extra,
            "opening": None,
        }

    def test_terminal_marking_opens_screen_with_the_opening(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """#3550 AC-2（入口）: ターミナルの ``marking`` は、chat と同じ画面を ``opening="marking"`` で開く。"""
        captured = self._capture(monkeypatch, tty=True)
        result = CliRunner().invoke(cli, ["doberman", "marking", str(tmp_path), "--chat-key", CHAT_KEY])
        assert result.exit_code == 0, result.output
        assert captured == {
            "screen": True,
            "dir": str(tmp_path),
            "backend_name": "claude",
            "chat_key": CHAT_KEY,
            "require_existing": False,
            "opening": "marking",
        }

    @pytest.mark.parametrize(("tty", "extra"), [(True, ["--json"]), (False, [])])
    def test_marking_json_runs_the_chat_with_the_marking_opening(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tty: bool, extra: list[str]
    ):
        """#3550 AC-1（入口）: ``marking --json``・パイプは ``run_chat`` を ``opening="marking"`` で呼ぶ。"""
        captured = self._capture(monkeypatch, tty=tty)
        result = CliRunner().invoke(cli, ["doberman", "marking", str(tmp_path), *extra])
        assert result.exit_code == 0, result.output
        assert captured["screen"] is False and captured["opening"] == "marking"
        assert captured["json_output"] is ("--json" in extra)

    def test_chat_opening_is_hidden_and_limited_to_marking(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """#3550: ``chat --opening`` は子へ渡す内部の印。--help に出さず、``marking`` 以外は拒む。"""
        self._capture(monkeypatch, tty=False)
        help_text = CliRunner().invoke(cli, ["doberman", "chat", "--help"]).output
        assert "--opening" not in help_text
        result = CliRunner().invoke(cli, ["doberman", "chat", str(tmp_path), "--opening", "other"])
        assert result.exit_code == 2

    def test_json_path_does_not_load_the_screen(self):
        """``--json`` の経路（session の module）は画面の部品も textual も読み込まない。"""
        script = (
            "import sys\nimport doggies.cli\nimport doggies.commands.doberman.chat\n"
            "loaded = sorted(m for m in sys.modules if m == 'textual' or m.startswith('textual.')"
            " or m in ('doggies.commands.conversation_screen', 'doggies.tui.chat'))\n"
            "assert not loaded, loaded\n"
        )
        result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=60)
        assert result.returncode == 0, result.stderr

    def test_missing_project_is_refused_like_run_chat(self, tmp_path: Path):
        with pytest.raises(Exception) as excinfo:
            chat.run_interactive(str(tmp_path / "missing"), backend_name="claude")
        assert "project_directory_missing" in str(excinfo.value)


def test_marking_passes_the_opening_to_the_confined_child(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """#3550 AC-1: confined な子として起動し直す argv に ``--opening marking`` が載る。"""
    from doggies.services import confinement

    started: list[list[str]] = []
    monkeypatch.setattr(chat.shutdown, "isolate_process", lambda owner_pid: 1)
    monkeypatch.setattr(confinement, "reexec_confined", lambda argv, **kw: started.append(argv) or 0)
    with pytest.raises(SystemExit):
        chat.run_chat(str(tmp_path), chat_key=CHAT_KEY, backend_name="claude", json_output=True, opening="marking")
    assert started[0][:2] == ["doberman", "chat"]
    assert started[0][-2:] == ["--opening", "marking"]


def test_marking_screen_child_gets_the_opening():
    """#3550 AC-2: ターミナルの画面が起動する子（``doberman chat --json``）にも ``--opening marking`` を渡す。"""
    assert chat.screen_dog("marking").child_args == ("--close-on-eof", "--opening", "marking")
    assert chat.screen_dog("marking").opening == chat.MARKING_PROMPT and chat.screen_dog().opening is None
    assert chat.screen_dog().child_args == ("--close-on-eof",)


class TestChild:
    async def test_marking_screen_shows_the_opening_and_waits_for_the_child(self, tmp_path):
        """#3550 AC-2: marking の画面は、子が始める最初のターンを利用者の行として出し、返答まで返答待ちにする。
        画面は依頼を stdin へ書かない（子が自分で入れる）。"""
        async with harness(tmp_path, config={"opening": True}, opening="marking") as (host, tui, log, calls):
            await until(lambda: not tui.starting)
            assert "--opening" in calls[0] and calls[0][calls[0].index("--opening") + 1] == "marking"
            assert _texts(tui, "user") == [chat.MARKING_PROMPT]
            assert tui.busy and host.turn_index == 1
            (tmp_path / "release").touch()
            await until(lambda: not tui.busy)
            assert _texts(tui, "assistant") == ["何を探したいですか"]
        assert not [record for record in inputs(tmp_path) if record["type"] == "prompt"]

    async def test_marking_screen_does_not_hang_when_the_child_dies_before_the_turn(self, tmp_path):
        """#3550: 子が最初のターンの前に落ちても、画面は返答待ちのまま固まらず、終了を知らせる。"""
        async with harness(tmp_path, config={"opening": "crash"}, opening="marking") as (host, tui, log, calls):
            await until(lambda: host._done.is_set())
            assert not tui.busy
            assert any("会話プロセスが終了しました" in text for text in _texts(tui, "notice"))

    async def test_child_argv_is_doberman_chat_json_with_close_on_eof(self, tmp_path, monkeypatch):
        """子は ``doberman chat --json``。desktop と同じく ``--close-on-eof`` を付ける。"""
        monkeypatch.setattr(screen, "effort_cli_args", lambda: ["--effort", "high"])
        async with harness(tmp_path, chat_key=CHAT_KEY) as (host, tui, log, calls):
            await until(lambda: not tui.starting)
        assert calls[0] == [
            "doggies",
            "doberman",
            "chat",
            str(tmp_path),
            "--backend",
            "claude",
            "--effort",
            "high",
            "--json",
            "--close-on-eof",
            "--chat-key",
            CHAT_KEY,
        ]

    async def test_resume_command_names_doberman(self, tmp_path):
        """AC-4 の案内の形: 閉じると ``doggies doberman chat … --chat-key …`` を出す。"""
        async with harness(tmp_path) as (host, tui, log, calls):
            await until(lambda: host.chat_key == CHAT_KEY)
        assert host.resume_command == shlex.join(["doggies", "doberman", "chat", str(tmp_path), "--chat-key", CHAT_KEY])

    async def test_prompt_is_accepted_by_the_conversation(self, tmp_path):
        """AC-3（#3424 で ``turn_key`` を 2 匹でそろえた後の形）: 画面は Husky と同じ行を送り、本物の Doberman の会話が
        断らずに受け取る。番号は会話の側が作る。"""
        async with harness(tmp_path) as (host, tui, log, calls):
            await host.send("直近の議事録から更新案を提案して")
            await until(lambda: not tui.busy)
            await host.send("もう一つ")
            await until(lambda: not tui.busy)
        sent = [record for record in inputs(tmp_path) if record["type"] == "prompt"]
        assert sent == [
            {"type": "prompt", "text": "直近の議事録から更新案を提案して"},
            {"type": "prompt", "text": "もう一つ"},
        ]

        project = tmp_path / "project"
        project.mkdir()
        with RunLog(cwd=project, dog="doberman", run_kind="chat") as conversation_log:
            conversation = chat.Chat(project, {"session_key": CHAT_KEY}, conversation_log, json_output=False)
            for record in sent:
                conversation.accept(record)
        rows = events(conversation_log)
        names = [e["event"] for e in rows]
        assert "command_rejected" not in names and "stdin_rejected" not in names
        keys = [e["payload"]["turn_key"] for e in rows if e["event"] == "turn_queued"]
        assert len(keys) == 2 and keys[0] != keys[1]
        assert all(TURN_KEY.fullmatch(key) for key in keys)

    async def test_runlog_records_child_start_and_exit_under_doberman(self, tmp_path):
        """AC-8（テストの分）: 画面の側の記録は Doberman の RunLog に、子の起動と終了の出来事が残る。"""
        async with harness(tmp_path) as (host, tui, log, calls):
            await until(lambda: not tui.starting)
        assert log.dir.parent == tmp_path / ".doggies" / "logs" / "doberman"
        assert log.dir.name.endswith("-chat-interactive")
        names = [e["event"] for e in events(log)]
        assert {"chat_spawned", "chat_ready", "chat_exited"} <= set(names)


class TestDobermanWire:
    """Doberman の wire の差を画面の側で吸収する（#3424）。"""

    async def test_resume_is_announced_from_chat_started(self, tmp_path):
        """``ready`` に ``resumed`` が無くても、``chat_started`` の再開先で再開と分かる。"""
        async with harness(tmp_path, config={"resume_session_id": "provider-id"}) as (host, tui, log, calls):
            await until(lambda: not tui.starting)
            assert "同じ会話の続きとして再開しました" in _texts(tui, "notice")
        ready = next(e["payload"] for e in events(log) if e["event"] == "chat_ready")
        assert ready["resumed"] is True

    async def test_new_conversation_is_not_announced_as_resumed(self, tmp_path):
        async with harness(tmp_path) as (host, tui, log, calls):
            await until(lambda: not tui.starting)
            assert "同じ会話の続きとして再開しました" not in _texts(tui, "notice")

    @pytest.mark.parametrize("outcome", ["completed", "stopped"])
    async def test_stopped_reply_is_announced_from_outcome(self, tmp_path, outcome):
        """``turn_completed`` に ``stopped`` が無くても、``outcome`` で停止の案内を出す。"""
        async with harness(tmp_path, config={"outcome": outcome}) as (host, tui, log, calls):
            await host.send("依頼")
            await until(lambda: not tui.busy)
            assert _texts(tui, "assistant") == ["更新案です"]
            assert (screen.NOTICE_STOPPED in _texts(tui, "notice")) is (outcome == "stopped")

    @pytest.mark.parametrize("fail", ["with_error", "without_error"])
    async def test_turn_failure_shows_the_reason(self, tmp_path, fail):
        """ターンの失敗は ``turn_failed`` の理由を添えて 1 回だけ出す（終了理由の名前だけの ``error`` を並べない）。"""
        async with harness(tmp_path, config={"fail": fail}) as (host, tui, log, calls):
            await host.send("依頼")
            await until(lambda: tui.finished)
        assert _texts(tui, "error") == ["依頼を完了できませんでした（provider_failed）"]


async def test_closing_the_screen_records_a_clean_child_exit(tmp_path):
    """#3298 AC-8: 画面から本物の会話のプロセスを閉じると、``chat_exited`` は 0 で、Fatal の文が無い。"""
    from tests.commands.test_doberman_chat import _real_chat

    argv, _project, _key = _real_chat(tmp_path)

    async def spawn(_argv):
        return await spawn_child(argv)

    dog = chat.screen_dog()
    tui = ChatTUI("project", assistant_name=dog.assistant_name, title=dog.title)
    with RunLog(cwd=tmp_path, dog=dog.name, run_kind=screen.STAGE) as log:
        host = InteractiveHost(tmp_path, tui, log, dog=dog, backend_name="claude", spawn=spawn, close_timeout=30)
        running = asyncio.create_task(host.run())
        await until(lambda: not tui.starting)
        await host.shutdown("test")
        await running
        exited = next(e["payload"] for e in events(log) if e["event"] == "chat_exited")
    assert exited["exit_code"] == 0, exited["stderr_tail"]
    assert "Fatal Python error" not in (exited["stderr_tail"] or "")
    assert exited["ended_reason"] == "closed"
