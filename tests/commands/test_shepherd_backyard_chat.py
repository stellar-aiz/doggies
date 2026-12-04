"""Desktop control -> live worker -> private wire, with no audio/LLM/egress."""

import asyncio
from typing import cast
from doggies.domain.shepherd.ports import ShepherdRuntime
from doggies.tui.shepherd.listen import ListenTUI
import io
import json
import os
from pathlib import Path
import click
import pytest
from click.testing import CliRunner
from doggies.cli import cli
from doggies.commands.shepherd import listen
from doggies.commands.shepherd.event_handlers import emit_wire_event
from doggies.commands.shepherd.listen_ipc import (
    CHAT_READY_FILENAME,
    HOST_STOP_SENTINEL_FILENAME,
    LineAppender,
    OffsetTailReader,
    request_listen_chat,
    event_to_json_line,
)
from doggies.domain.shepherd.events import ChatMessage, ChatReply
from doggies.domain.shepherd.session import _handle_chat
from doggies.domain.common.ports import TurnResult

from tests.link_fixtures import make_symlink


def channel(project: Path):
    session = project / ".doggies/sessions/meeting"
    session.mkdir(parents=True)
    (session / CHAT_READY_FILENAME).write_text(str(os.getpid()))
    (session / "chat.jsonl").touch()
    return session


def test_cli_accepts_stdin_without_question_in_argv_and_rejects_stopped(tmp_path):
    session = channel(tmp_path)
    result = CliRunner().invoke(
        cli,
        ["shepherd", "chat", "--session-ts", "meeting", "--", str(tmp_path)],
        input=json.dumps({"question": "私的な質問\n二行目"}) + "\n",
    )
    assert result.exit_code == 0, result.output
    assert json.loads((session / "chat.jsonl").read_text(encoding="utf-8"))["question"] == "私的な質問\n二行目"
    (session / HOST_STOP_SENTINEL_FILENAME).touch()
    before = (session / "chat.jsonl").read_bytes()
    with pytest.raises(click.ClickException):
        request_listen_chat(str(tmp_path), "meeting", "next")
    assert (session / "chat.jsonl").read_bytes() == before
    listen._cleanup_chat_files(session)
    with pytest.raises(click.ClickException):
        request_listen_chat(str(tmp_path), "meeting", "next")
    assert not (session / "chat.jsonl").exists()
    assert not (session / "chat-reply.jsonl").exists()
    assert not (session / CHAT_READY_FILENAME).exists()


def test_cli_reads_stdin_as_utf8_even_when_the_console_encoding_is_not(tmp_path):
    """desktop は質問を生の UTF-8 の JSON 行で標準入力へ渡す（#2493）。

    Windows の標準入力の既定は cp932 なので、文字コードを決めずに読むと日本語が化けていた
    （「今何時ですか」→「莉贋ｽ墓凾縺ｧ縺吶°」）。標準入力の既定が UTF-8 でない端末を
    ``charset="cp932"`` で再現し、それでも質問がそのまま届くことを確かめる。
    """
    session = channel(tmp_path)
    question = "今何時ですか"
    line = json.dumps({"question": question}, ensure_ascii=False) + "\n"
    result = CliRunner(charset="cp932").invoke(
        cli,
        ["shepherd", "chat", "--session-ts", "meeting", "--", str(tmp_path)],
        input=line.encode("utf-8"),
    )
    assert result.exit_code == 0, result.output
    assert json.loads((session / "chat.jsonl").read_text(encoding="utf-8"))["question"] == question


_MAC_STDIN_LINES = [
    json.dumps({"question": "今何時ですか"}, ensure_ascii=False) + "\n",
    json.dumps({"question": "絵文字 🐕 と記号 ①㈱～"}, ensure_ascii=False) + "\n",
    json.dumps({"question": "私的な質問\n二行目"}, ensure_ascii=False) + "\n",
    json.dumps({"question": "私的な質問"}) + "\n",  # 日本語を \\uXXXX にした ASCII の行
    json.dumps({"question": "CRLF で終わる行"}, ensure_ascii=False) + "\r\n",
    json.dumps({"question": "改行なしの最終行"}, ensure_ascii=False),
]


@pytest.mark.parametrize("line", _MAC_STDIN_LINES)
def test_utf8_stdin_reads_the_same_question_as_before(line):
    """標準入力の既定が UTF-8 の端末（macOS）では、修正前と同じ質問を読む（#2493）。

    修正前は ``sys.stdin.readline()``（既定の文字コードのテキストとして読む）、修正後は
    ``sys.stdin.buffer.readline().decode("utf-8")``（バイト列を UTF-8 として読む）。macOS の
    標準入力の既定は UTF-8 なので、desktop が送る UTF-8 の行では両者が同じ値になることを、
    修正前の読み方と並べて固定する。
    """
    raw = line.encode("utf-8")
    before = io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8").readline()
    after = io.BytesIO(raw).readline().decode("utf-8")
    assert json.loads(after) == json.loads(before)


def test_cli_on_utf8_console_still_delivers_the_question(tmp_path):
    """標準入力の既定が UTF-8 の端末（macOS）でも、CLI がそのまま質問を届ける（#2493）。"""
    session = channel(tmp_path)
    question = "今何時ですか"
    line = json.dumps({"question": question}, ensure_ascii=False) + "\n"
    result = CliRunner(charset="utf-8").invoke(
        cli,
        ["shepherd", "chat", "--session-ts", "meeting", "--", str(tmp_path)],
        input=line.encode("utf-8"),
    )
    assert result.exit_code == 0, result.output
    assert json.loads((session / "chat.jsonl").read_text(encoding="utf-8"))["question"] == question


@pytest.mark.parametrize("ts,question", [("../escape", "q"), ("meeting", " "), ("meeting", "x" * 10001)])
def test_control_rejects_bad_input(tmp_path, ts, question):
    channel(tmp_path)
    with pytest.raises(click.ClickException):
        request_listen_chat(str(tmp_path), ts, question)


def test_control_rejects_dead_host_and_symlink(tmp_path, monkeypatch):
    session = channel(tmp_path)
    monkeypatch.setattr("doggies.services.scope_lock.process_alive", lambda _pid: False)
    with pytest.raises(click.ClickException):
        request_listen_chat(str(tmp_path), "meeting", "q")
    monkeypatch.setattr("doggies.services.scope_lock.process_alive", lambda _pid: True)
    (session / "chat.jsonl").unlink()
    target = tmp_path / "target"
    target.write_text("private")
    make_symlink(session / "chat.jsonl", target)
    with pytest.raises(click.ClickException):
        request_listen_chat(str(tmp_path), "meeting", "q")
    assert target.read_text() == "private"


@pytest.mark.asyncio
async def test_control_roundtrip_private_wire_never_enters_advice_seam(tmp_path):
    session = channel(tmp_path)
    events = asyncio.Queue()
    inbound = asyncio.Queue()
    stop = asyncio.Event()
    out = io.StringIO()
    tails = [
        asyncio.create_task(
            listen._tail_chat_questions_into_queue(OffsetTailReader(session / "chat.jsonl"), inbound, stop, poll_s=0.01)
        ),
        asyncio.create_task(listen._tail_chat_questions_to_wire(OffsetTailReader(session / "chat.jsonl"), out, stop)),
    ]

    class Runtime:
        async def chat(self, question):
            assert question == "今の論点は？"
            return TurnResult(text="会議文脈への回答", session_id="chat-session")

    request_listen_chat(str(tmp_path), "meeting", "今の論点は？")
    question = await asyncio.wait_for(inbound.get(), 1)
    await _handle_chat(cast(ShepherdRuntime, Runtime()), question, events)
    replies = LineAppender(session / "chat-reply.jsonl")
    while not events.empty():
        event = events.get_nowait()
        if isinstance(event, (ChatMessage, ChatReply)):
            assert event_to_json_line(event) is None  # 観測 event の seam excludes private chat
        listen._sink_one_event(event, LineAppender(session / "worker-events.jsonl"), replies)

    class Tui:
        def add_chat_reply(self, text):
            assert text == "会議文脈への回答"

    stop.set()
    await asyncio.gather(*tails)
    await listen._tail_chat_replies_to_tui(
        OffsetTailReader(session / "chat-reply.jsonl"), cast(ListenTUI, Tui()), stop, wire_out=out
    )
    records = [json.loads(line) for line in out.getvalue().splitlines()]
    assert [r["event"] for r in records] == ["chat_message", "chat_reply"]
    assert "論点" not in (session / "worker-events.jsonl").read_text()
    assert "回答" not in (session / "worker-events.jsonl").read_text()


@pytest.mark.asyncio
async def test_private_event_wire_does_not_register_broadcast_handlers():
    from doggies.commands.shepherd.broadcast import ShepherdBroadcast
    from unittest.mock import AsyncMock

    broadcast = ShepherdBroadcast.__new__(ShepherdBroadcast)
    broadcast._announce = AsyncMock()
    broadcast._say = AsyncMock()
    await broadcast.handle(ChatMessage(text="secret question"))
    await broadcast.handle(ChatReply(text="secret reply"))
    broadcast._announce.assert_not_called()
    broadcast._say.assert_not_called()
    out = io.StringIO()
    emit_wire_event(ChatReply(text="answer"), out)
    assert json.loads(out.getvalue())["event"] == "chat_reply"


@pytest.mark.asyncio
async def test_reply_tail_echoes_question_first_even_when_question_poller_has_not_run(tmp_path):
    session = channel(tmp_path)
    request_listen_chat(str(tmp_path), "meeting", "q")
    LineAppender(session / "chat-reply.jsonl").append_line('{"reply":"answer"}')
    stop = asyncio.Event()
    stop.set()
    out = io.StringIO()

    class Tui:
        def add_chat_reply(self, _text):
            pass

    await listen._tail_chat_replies_to_tui(
        OffsetTailReader(session / "chat-reply.jsonl"),
        cast(ListenTUI, Tui()),
        stop,
        wire_out=out,
        question_reader=OffsetTailReader(session / "chat.jsonl"),
    )
    assert [json.loads(line)["event"] for line in out.getvalue().splitlines()] == ["chat_message", "chat_reply"]
