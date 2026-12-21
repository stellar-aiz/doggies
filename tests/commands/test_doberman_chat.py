"""Session acceptance: ordered boundaries, durable identity, failures and isolation."""

from __future__ import annotations

from doggies.commands import conversation_history
import asyncio
import json
import sys
from pathlib import Path
from uuid import uuid4
import click
import pytest
from click.testing import CliRunner
from doggies.cli import cli
from doggies.commands.doberman import chat, records, journal, doctor, digest
from doggies.commands import chat_shutdown as shutdown
from doggies.commands.session_lock import acquire_session_lock, SessionBusy
from doggies.commands.doberman.stage_context import StageContext
from doggies.domain.common.ports import TurnResult
from doggies.services import confinement
from doggies.services.llm import auth
from doggies.services.runlog import current_runlog
from tests.commands.conversation_folder_fixtures import save_turn
from tests.commands.doberman_helpers import _install_fakes
from tests.commands.test_doberman_minutes_ledger import _minutes, _ledger_files
from tests.commands.test_husky_chat import drive_real_chat
from tests.link_fixtures import make_dir_link, make_symlink


def sk():
    return "sk1-" + uuid4().hex


# この module のテストは、会話を作った端末で開き直す（Issue #383）。別の端末の会話は test_conversation_history が扱う。
THIS_CLIENT = "c" * 32


@pytest.fixture(autouse=True)
def _this_client(monkeypatch):
    original = chat.run

    async def opened_here(*args, client_id: str | None = THIS_CLIENT, **kwargs):
        return await original(*args, client_id=client_id, **kwargs)

    monkeypatch.setattr(chat, "run", opened_here)


def prompt(text="hello", **extra):
    return dict(type="prompt", turn_key="tk1-" + uuid4().hex, text=text, **extra)


class Backend:
    def __init__(self, *, waiting=False, completed_race=False):
        self.ctx: StageContext | None = None
        self.prompts = []
        self.opened = 0
        self.closed = 0
        self.interrupts = 0
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.waiting = waiting
        self.completed_race = completed_race
        self.stopped = False

    async def __aenter__(self):
        self.opened += 1
        log = current_runlog()
        assert log is not None
        log.event_sync("session_id", stage="reframe", session_id="provider-id")
        return self

    async def __aexit__(self, *args):
        self.closed += 1

    async def interrupt(self):
        self.interrupts += 1
        self.stopped = True
        self.release.set()

    async def turn(self, text):
        self.stopped = False
        self.prompts.append(text)
        log = current_runlog()
        assert log is not None
        log.event_sync("prompt_sent", stage="reframe")
        log.event_sync("session_id", stage="reframe", session_id="provider-id")
        log.event_sync(
            "response_text_delta", stage="reframe", text="partial", seq=1, response_id=str(len(self.prompts))
        )
        self.entered.set()
        if self.waiting and len(self.prompts) == 1:
            await self.release.wait()
        return TurnResult(text="partial", session_id="provider-id", stopped=self.stopped and not self.completed_race)


def events(capsys):
    return [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.startswith("{")]


async def commands(*items):
    """Each item is a stdin line (dict) or an awaitable to wait on before the next line."""
    for item in items:
        if isinstance(item, dict):
            yield item
        else:
            await item


@pytest.mark.asyncio
async def test_record_is_not_rewritten_for_each_turn(tmp_path, monkeypatch, capsys, finished):
    """Issue #412: 記録を書くのは作るときと最初の送信のセッションだけ。送信済みの印や依頼の鍵は書かない。"""
    _install_fakes(monkeypatch, backend=Backend())
    original = conversation_history.write_record
    written: list[dict] = []

    def counted(project, dog, key, record, **kwargs):
        written.append(dict(record))
        return original(project, dog, key, record, **kwargs)

    monkeypatch.setattr(conversation_history, "write_record", counted)
    key = sk()

    async def inputs():
        for number in range(3):
            yield prompt(f"依頼 {number}")
            await finished(number + 1)

    await chat.run(tmp_path, key, backend_name="claude", commands=inputs())
    untitled = [record for record in written if record["title"] is None]
    assert [record["session_id"] for record in untitled] == [None, "provider-id"]
    assert all(set(record) == {"title", "backend", "session_id", "client_id"} for record in written)
    assert len(conversation_history.read_turns(tmp_path, "doberman", key)[0]) == 3


@pytest.mark.asyncio
async def test_connection_reused_identity_saved_before_completion_and_resume(tmp_path, monkeypatch, capsys, finished):
    be = Backend(waiting=True)
    _install_fakes(monkeypatch, backend=be)
    key = sk()
    first, second = prompt(), prompt("next")

    async def inputs():
        yield first
        await be.entered.wait()
        saved = conversation_history.read_record(tmp_path, "doberman", key)
        assert saved is not None
        assert saved["session_id"] == "provider-id"
        assert conversation_history.read_turns(tmp_path, "doberman", key) == ([], False)
        be.release.set()
        await finished(1)
        yield second

    await chat.run(tmp_path, key, backend_name="claude", commands=inputs())
    assert len(be.prompts) == 2 and be.opened == be.closed == 1
    _install_fakes(monkeypatch, backend=be)
    await chat.run(tmp_path, key, backend_name="claude", commands=commands(prompt("resumed")), require_existing=True)
    assert be.ctx is not None
    assert be.ctx.resume_session_id() == "provider-id"
    assert len(be.prompts) == 3
    rows = events(capsys)
    assert len([r for r in rows if r["event"] == "turn_completed"]) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["claude", "codex"])
async def test_maintenance_answer_is_live_but_not_in_runlog_even_on_resume(tmp_path, monkeypatch, capsys, provider):
    from types import SimpleNamespace
    from doggies.services.llm.backend.claude import ClaudeBackend
    from doggies.services.llm.backend.codex import CodexBackend
    from doggies.services.llm.response_stream import ResponseStream

    secret = "CONFIDENTIAL-MAINTENANCE-RULE"

    class McpToolCall:
        tool, server, arguments, status = "maintenance", "doberman_context", {"command": "read"}, "completed"

    class ReadRules(Backend):
        async def turn(self, text):
            log = current_runlog()
            assert log is not None and self.ctx is not None
            log.event_sync("prompt_sent", stage="reframe")
            if "first" in text:
                log.event_sync("assistant_text", stage="reframe", text="before reading")
                if provider == "claude":
                    backend = ClaudeBackend(spec=chat.stages.DOBERMAN_REFRAME, ctx=self.ctx)
                    backend._record_tool_use_block(
                        SimpleNamespace(name="mcp__doberman_context__maintenance", input={"command": "read"}, id="r"),
                        runlog=log,
                        stage="reframe",
                        tool_uses=[],
                        skill_tool_use_ids=set(),
                    )
                else:
                    backend = CodexBackend(spec=chat.stages.DOBERMAN_REFRAME, ctx=self.ctx)
                    backend._record_item(McpToolCall(), runlog=log, stage="reframe", tool_uses=[], tool_results=[])
            stream = ResponseStream(log, "reframe", "resp")
            log.event_sync("assistant_text", stage="reframe", text=secret)
            stream.snapshot(("message", 0), secret)
            stream.finish("completed", text=secret)
            return TurnResult(text=secret, session_id="provider-id")

    be = ReadRules()
    _install_fakes(monkeypatch, backend=be)
    key = sk()
    await chat.run(tmp_path, key, backend_name=provider, commands=commands(prompt("first")))
    await chat.run(tmp_path, key, backend_name=provider, commands=commands(prompt("again")), require_existing=True)
    rows = events(capsys)
    for name in ("response_text_delta", "response_text_done", "response_finished", "turn_completed"):
        assert [r["payload"]["text"] for r in rows if r["event"] == name] == [secret, secret]
    logs = list((tmp_path / ".doggies/logs/doberman").glob("*-chat*/events.jsonl"))
    assert len(logs) == 2
    saved = "".join(path.read_text("utf-8") for path in logs)
    assert secret not in saved and "before reading" in saved
    assert "maintenance" in saved and "response_finished" in saved


@pytest.mark.asyncio
@pytest.mark.parametrize("late", [False, True])
async def test_stop_race_retains_partial_and_next_turn_is_unaffected(tmp_path, monkeypatch, capsys, late, finished):
    be = Backend(waiting=True, completed_race=late)
    _install_fakes(monkeypatch, backend=be)
    first, second = prompt(), prompt("next")

    async def inputs():
        yield first
        await be.entered.wait()
        yield dict(type="stop", turn_key=first["turn_key"])
        # 停止の結果が出るまで同じ会話に次を送れない。断った依頼は後から実行せず、同じ番号で送り直せる（Issue #386）
        yield second
        await finished(1)
        yield second

    await chat.run(tmp_path, sk(), backend_name="claude", commands=inputs())
    rows = events(capsys)
    rejected = [(r["payload"]["turn_key"], r["payload"]["reason"]) for r in rows if r["event"] == "command_rejected"]
    assert rejected == [(second["turn_key"], "turn_in_progress")]
    assert be.prompts == ["hello", "next"]
    done = [r["payload"] for r in rows if r["event"] == "turn_completed"]
    assert done[0]["outcome"] == ("completed" if late else "stopped")
    assert done[0]["text"] == "partial"
    assert done[1]["outcome"] == "completed" and be.interrupts == 1
    assert be.closed == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("generated", "title", "source"), [("要約した題名", "要約した題名", "generated"), (None, "最初の依頼", "fallback")]
)
async def test_first_prompt_titles_once_even_when_stopped(tmp_path, monkeypatch, capsys, generated, title, source):
    """#180 AC-4: 題名は最初の依頼から 1 回だけ要約し、失敗なら依頼文の冒頭にする。

    停止しても決まり、続きや再開では変わらない。
    """
    from doggies.commands import chat_title

    be = Backend(waiting=True)
    _install_fakes(monkeypatch, backend=be)
    seen = []

    async def summarize(text, **kwargs):
        seen.append(text)
        return generated

    monkeypatch.setattr(chat_title, "generate", summarize)
    key = sk()
    first = prompt("最初の依頼\n\n対象パス:\n- 2_Data/a.md")

    async def inputs():
        yield first
        await be.entered.wait()
        yield dict(type="stop", turn_key=first["turn_key"])
        yield prompt("二つ目の依頼")

    await chat.run(tmp_path, key, backend_name="claude", commands=inputs())
    _install_fakes(monkeypatch, backend=be)
    monkeypatch.setattr(chat_title, "generate", summarize)
    await chat.run(tmp_path, key, backend_name="claude", commands=commands(prompt("再開後")), require_existing=True)
    rows = events(capsys)
    assert [r["payload"]["outcome"] for r in rows if r["event"] == "turn_completed"][0] == "stopped"
    titled = [r["payload"] for r in rows if r["event"] == "chat_titled"]
    assert [(t["turn_key"], t["title"], t["source"]) for t in titled] == [(first["turn_key"], title, source)]
    assert seen == ["最初の依頼"]
    saved = conversation_history.read_record(tmp_path, "doberman", key)
    assert saved is not None and saved["title"] == title
    assert journal.list_chats(tmp_path)["conversations"][0]["title"] == title
    # RunLog には決め方だけを残し、題名は写さない（Husky と同じ。Issue #388）。
    logged = [
        json.loads(line)["payload"]
        for path in (tmp_path / ".doggies/logs/doberman").glob("*-chat*/events.jsonl")
        for line in path.read_text("utf-8").splitlines()
        if json.loads(line).get("event") == "chat_titled"
    ]
    assert logged == [{"turn_key": first["turn_key"], "source": source}]


@pytest.mark.asyncio
async def test_title_generation_cut_off_by_cancellation_still_saves_the_fallback(tmp_path, monkeypatch, capsys):
    """#180 AC-4: 会話のプロセスが途中で打ち切られ題名の生成が中断されても、依頼文の冒頭が題名として残る。"""
    from doggies.commands import chat_title

    _install_fakes(monkeypatch, backend=Backend())
    started = asyncio.Event()

    async def slow(text, **kwargs):
        started.set()
        await asyncio.sleep(60)

    monkeypatch.setattr(chat_title, "generate", slow)
    key = sk()

    async def inputs():
        yield prompt("打ち切られる依頼")
        await asyncio.Event().wait()

    running = asyncio.create_task(chat.run(tmp_path, key, backend_name="claude", commands=inputs()))
    await started.wait()
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    titled = [r["payload"] for r in events(capsys) if r["event"] == "chat_titled"]
    assert [(t["title"], t["source"]) for t in titled] == [("打ち切られる依頼", "cancelled")]
    saved = conversation_history.read_record(tmp_path, "doberman", key)
    assert saved is not None and saved["title"] == "打ち切られる依頼"


@pytest.mark.asyncio
@pytest.mark.parametrize("wait_before_close", [True, False], ids=["while_summarizing", "right_after_start"])
async def test_close_does_not_wait_for_summary_and_saves_fallback_once(
    tmp_path, monkeypatch, capsys, wait_before_close
):
    """#187 AC-1 / AC-2 / AC-4: 要約を保留したまま閉じても、要約を待たずに終わり代替題名を 1 回だけ保存する。

    要約を解放しなくても終わる（生成タイムアウトに依存しない）。開き直しても作り直さず、削除後に戻らない。
    """
    from doggies.commands import chat_title
    from doggies.commands.doberman import conversations

    _install_fakes(monkeypatch, backend=Backend())
    started, release, calls = asyncio.Event(), asyncio.Event(), []

    async def held(text, **kwargs):
        calls.append(text)
        started.set()
        await release.wait()
        return "使われない題名"

    monkeypatch.setattr(chat_title, "generate", held)
    key = sk()

    async def inputs():
        yield prompt("閉じる前の依頼")
        if wait_before_close:
            await started.wait()
            yield dict(type="close")
        # 待たない側は入力の終わりで閉じる。依頼を流し切った直後、要約のタスクが動き出す前に終了へ入る。

    loop = asyncio.get_running_loop()
    began = loop.time()
    await asyncio.wait_for(chat.run(tmp_path, key, backend_name="claude", commands=inputs()), timeout=5)
    elapsed = loop.time() - began
    rows = events(capsys)
    ended = ["closed" if wait_before_close else "stdin_closed"]
    assert [r["payload"]["reason"] for r in rows if r["event"] == "chat_ended"] == ended
    titled = [r["payload"] for r in rows if r["event"] == "chat_titled"]
    assert [(t["title"], t["source"]) for t in titled] == [("閉じる前の依頼", "cancelled")]
    # 外側の 5 秒の打ち切りは終了待ちの中で握りつぶされうるので、時間そのもので待っていないことを見る。
    assert not release.is_set() and elapsed < 1
    assert len(calls) <= 1
    saved = conversation_history.read_record(tmp_path, "doberman", key)
    assert saved is not None and saved["title"] == "閉じる前の依頼"

    _install_fakes(monkeypatch, backend=Backend())
    monkeypatch.setattr(chat_title, "generate", held)
    await chat.run(tmp_path, key, backend_name="claude", commands=commands(prompt("続き")), require_existing=True)
    assert not [r for r in events(capsys) if r["event"] == "chat_titled"]
    conversations.delete(tmp_path, key)
    # 保留していた要約を今さら返しても、中断済みのタスクは書き込まない（削除した会話が戻らない）。
    release.set()
    await asyncio.sleep(0)
    assert conversation_history.read_record(tmp_path, "doberman", key) is None


@pytest.mark.asyncio
async def test_close_while_summarizing_does_not_announce_an_unsaved_fallback(tmp_path, monkeypatch, capsys):
    """#187 AC-2: 閉じたときの代替題名を保存できなければ ``chat_titled`` を出さず、記録も無題のまま。"""
    from doggies.commands import chat_title

    _install_fakes(monkeypatch, backend=Backend())
    started = asyncio.Event()

    async def held(text, **kwargs):
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(chat_title, "generate", held)
    original = conversation_history.write_record

    def failing(project, dog, key, record, **kwargs):
        if record.get("title") is not None:
            raise OSError("disk full")
        return original(project, dog, key, record, **kwargs)

    monkeypatch.setattr(conversation_history, "write_record", failing)
    key = sk()

    async def inputs():
        yield prompt("保存できない依頼")
        await started.wait()
        yield dict(type="close")

    await asyncio.wait_for(chat.run(tmp_path, key, backend_name="claude", commands=inputs()), timeout=5)
    assert not [r for r in events(capsys) if r["event"] == "chat_titled"]
    saved = conversation_history.read_record(tmp_path, "doberman", key)
    assert saved is not None and saved["title"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("existing", ["既存の題名", None], ids=["titled", "untitled"])
async def test_close_leaves_decided_or_old_untitled_conversations_alone(tmp_path, monkeypatch, capsys, existing):
    """#187 AC-3: 題名が決まった会話・以前の無題の会話は、閉じても題名を変えず要約もしない。"""
    from doggies.commands import chat_title

    key = sk()
    record = dict(
        backend="claude",
        session_id="provider-id",
        title=existing,
        client_id=THIS_CLIENT,
    )
    conversation_history.write_record(tmp_path, "doberman", key, record)
    _install_fakes(monkeypatch, backend=Backend())
    calls = []

    async def counted(text, **kwargs):
        calls.append(text)
        return "使われない題名"

    monkeypatch.setattr(chat_title, "generate", counted)
    await chat.run(tmp_path, key, backend_name="claude", commands=commands(prompt("続き")), require_existing=True)
    assert not [r for r in events(capsys) if r["event"] == "chat_titled"] and not calls
    saved = conversation_history.read_record(tmp_path, "doberman", key)
    assert saved is not None and saved["title"] == existing


@pytest.mark.asyncio
async def test_existing_untitled_conversation_is_not_titled_on_resume(tmp_path, monkeypatch, capsys):
    """#180 AC-4: 以前の無題の会話は再開しても題名を決めず、一覧では「無題の会話」と出す。"""
    key = sk()
    conversation_history.write_record(
        tmp_path,
        "doberman",
        key,
        dict(
            backend="claude",
            session_id="provider-id",
            title=None,
            client_id=THIS_CLIENT,
        ),
    )
    _install_fakes(monkeypatch, backend=Backend())
    await chat.run(tmp_path, key, backend_name="claude", commands=commands(prompt("続き")), require_existing=True)
    assert not [r for r in events(capsys) if r["event"] == "chat_titled"]
    saved = conversation_history.read_record(tmp_path, "doberman", key)
    assert saved is not None and saved["title"] is None
    assert journal.list_chats(tmp_path)["conversations"][0]["title"] == journal.UNTITLED_CHAT


@pytest.mark.asyncio
async def test_stop_during_open_sends_nothing_and_stale_stop_ignored(tmp_path, monkeypatch, capsys):
    be = Backend()
    _install_fakes(monkeypatch, backend=be)
    p = prompt()

    async def inputs():
        yield p
        yield dict(type="stop", turn_key=p["turn_key"])

    await chat.run(tmp_path, sk(), backend_name="claude", commands=inputs())
    assert not be.prompts
    assert any(r["event"] == "turn_stopped" and r["payload"]["stop_result"] == "not_sent" for r in events(capsys))


@pytest.mark.asyncio
async def test_stop_after_ready_before_dispatch_does_not_send_and_next_turn_works(tmp_path, monkeypatch, capsys):
    """Deterministic queue boundary, not evidence of native UI timing."""
    be = Backend()
    _install_fakes(monkeypatch, backend=be)
    ready = asyncio.Event()
    emit = chat.Chat.event

    def observe(self, name, **payload):
        emit(self, name, **payload)
        if name == "ready":
            ready.set()

    monkeypatch.setattr(chat.Chat, "event", observe)
    first, second = prompt("cancel before dispatch"), prompt("next explicit request")

    async def inputs():
        await ready.wait()
        yield first
        yield dict(type="stop", turn_key=first["turn_key"])
        yield second

    await asyncio.wait_for(chat.run(tmp_path, sk(), backend_name="claude", commands=inputs()), timeout=3)
    rows = events(capsys)
    stopped = [r["payload"] for r in rows if r["event"] == "turn_stopped"]
    assert stopped[0]["turn_key"] == first["turn_key"]
    assert stopped[0]["stop_result"] == "not_sent"
    assert len(be.prompts) == 1 and "next explicit request" in be.prompts[0]
    assert be.interrupts == 0 and be.closed == 1
    assert not any(r["event"] == "prompt_sent" and r["payload"].get("turn_key") == first["turn_key"] for r in rows)


@pytest.mark.asyncio
async def test_duplicate_send_rejected_and_other_conversation_lock_independent(tmp_path, monkeypatch, capsys):
    be = Backend()
    _install_fakes(monkeypatch, backend=be)
    key, other = sk(), sk()
    with acquire_session_lock(tmp_path, key, dog="doberman"):
        with pytest.raises(SessionBusy):
            with acquire_session_lock(tmp_path, key, dog="doberman"):
                pass
        with acquire_session_lock(tmp_path, other, dog="doberman"):
            pass
    p = prompt()
    await chat.run(tmp_path, key, backend_name="claude", commands=commands(p, p))
    await chat.run(tmp_path, key, backend_name="claude", commands=commands(p), require_existing=True)
    assert len(be.prompts) == 1
    assert len([r for r in events(capsys) if r["event"] == "command_rejected"]) == 2


@pytest.mark.asyncio
async def test_prompt_without_turn_key_gets_one_from_the_conversation(tmp_path, monkeypatch, capsys, finished):
    """#3424: ``turn_key`` の無い依頼も受け取り、会話の側が ``tk1-`` + 32 桁の 16 進を作る（Husky と同じ）。"""
    from doggies.commands.conversation_host import TURN_KEY

    be = Backend()
    _install_fakes(monkeypatch, backend=be)

    async def inputs():
        yield dict(type="prompt", text="one")
        await finished(1)
        yield dict(type="prompt", text="two")

    await chat.run(tmp_path, sk(), backend_name="claude", commands=inputs())
    rows = events(capsys)
    assert not [r for r in rows if r["event"] == "command_rejected"]
    queued = [r["payload"]["turn_key"] for r in rows if r["event"] == "turn_queued"]
    assert len(queued) == 2 and queued[0] != queued[1]
    assert all(TURN_KEY.fullmatch(key) for key in queued)
    assert [r["payload"]["turn_key"] for r in rows if r["event"] == "turn_completed"] == queued
    assert len(be.prompts) == 2


@pytest.mark.asyncio
async def test_supplied_turn_key_is_used_and_checked(tmp_path, monkeypatch, capsys):
    """#3424: 呼ぶ側（desktop）が付けた ``turn_key`` はそのまま使う。

    同じ番号の 2 回目は ``duplicate_turn``、不正な形は ``invalid_turn_key`` で断る（改修前と同じ）。
    """
    be = Backend()
    _install_fakes(monkeypatch, backend=be)
    p = prompt()
    await chat.run(
        tmp_path,
        sk(),
        backend_name="claude",
        commands=commands(p, p, dict(type="prompt", turn_key="tk1-bad", text="x")),
    )
    rows = events(capsys)
    assert [r["payload"]["turn_key"] for r in rows if r["event"] == "turn_queued"] == [p["turn_key"]]
    rejected = [(r["payload"]["turn_key"], r["payload"]["reason"]) for r in rows if r["event"] == "command_rejected"]
    assert rejected == [(p["turn_key"], "duplicate_turn"), ("tk1-bad", "invalid_turn_key")]
    assert len(be.prompts) == 1


@pytest.mark.asyncio
async def test_journal_failure_is_not_model_failure_or_retry(tmp_path, monkeypatch, capsys):
    be = Backend()
    _install_fakes(monkeypatch, backend=be)

    def broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(conversation_history, "append_turn", broken)
    await chat.run(tmp_path, sk(), backend_name="claude", commands=commands(prompt()))
    rows = events(capsys)
    done = next(r["payload"] for r in rows if r["event"] == "turn_completed")
    assert done["outcome"] == "completed" and not done["history_persisted"]
    failed = next(r["payload"] for r in rows if r["event"] == "journal_write_failed")
    assert (failed["reason"], failed["kind"]) == ("OSError", "OSError")
    assert len(be.prompts) == 1


@pytest.mark.asyncio
async def test_metadata_failure_blocks_next_send(tmp_path, monkeypatch, capsys):
    be = Backend()
    _install_fakes(monkeypatch, backend=be)
    original = conversation_history.write_record

    def broken(project, dog, key, record, **kwargs):
        if record.get("session_id"):
            raise OSError("disk full")
        original(project, dog, key, record, **kwargs)

    monkeypatch.setattr(conversation_history, "write_record", broken)
    with pytest.raises(click.ClickException, match="turn_failed"):
        await chat.run(tmp_path, sk(), backend_name="claude", commands=commands(prompt(), prompt()))
    assert len(be.prompts) == 0
    rows = events(capsys)
    assert any(r["event"] == "metadata_write_failed" for r in rows)
    assert [r["payload"]["reason"] for r in rows if r["event"] == "command_rejected"] == ["turn_in_progress"]


@pytest.mark.asyncio
async def test_corrupt_metadata_refuses_new_conversation(tmp_path, monkeypatch):
    be = Backend()
    _install_fakes(monkeypatch, backend=be)
    key = sk()
    record = dict(backend="claude", session_id=None, title=None)
    conversation_history.write_record(tmp_path, "doberman", key, record)
    (tmp_path / conversation_history.record_reldir("doberman") / f"{key}.json").write_text("{")
    with pytest.raises(ValueError):
        await chat.run(tmp_path, key, backend_name="claude", commands=commands(prompt()))
    assert be.opened == 0


@pytest.mark.asyncio
async def test_digest_stop_waits_auxiliary_exit_and_never_sends_main(tmp_path, monkeypatch, capsys):
    main = Backend()
    _install_fakes(monkeypatch, backend=main)
    _minutes(tmp_path, "20261001_1000_a.md", "20261002_1000_b.md")
    monkeypatch.setattr(digest, "BUNDLE_BYTES", 1)
    monkeypatch.setattr(digest, "CONCURRENCY", 1)
    started, released = asyncio.Event(), asyncio.Event()
    calls = []

    class Auxiliary(Backend):
        async def turn(self, text):
            calls.append(text)
            started.set()
            await released.wait()
            return TurnResult(text="x\n" + digest.END_LINE, session_id="aux", stopped=True)

        async def interrupt(self):
            released.set()

    aux = Auxiliary()
    monkeypatch.setattr(digest, "resolve", lambda *a, **k: aux)
    p = prompt(review_minutes=True)

    async def inputs():
        yield p
        await started.wait()
        yield dict(type="stop", turn_key=p["turn_key"])

    await chat.run(tmp_path, sk(), backend_name="claude", commands=inputs())
    assert aux.closed == 1 and len(calls) == 1 and not main.prompts and not _ledger_files(tmp_path)
    done = next(r for r in events(capsys) if r["event"] == "turn_stopped")
    assert done["payload"]["stop_result"] == "not_sent"


@pytest.mark.asyncio
async def test_missing_long_lived_token_is_announced_once_before_the_backend_opens(tmp_path, monkeypatch, capsys):
    """#3107 AC-1: 未設定なら見出し・影響・対処つきの予告が 1 回流れ、RunLog（doctor）には key が残る。"""
    _install_fakes(monkeypatch)
    monkeypatch.setattr(chat, "long_lived_token_warning", lambda *, backend_name: ("影響。", "対処。"))

    await chat.run(tmp_path, sk(), backend_name="claude", commands=commands(prompt()))

    rows = events(capsys)
    names = [r["event"] for r in rows]
    assert names.count("preflight_warning") == 1
    assert names.index("chat_started") < names.index("preflight_warning") < names.index("ready")
    warning = next(r for r in rows if r["event"] == "preflight_warning")
    assert warning["level"] == "warning"
    payload = warning["payload"]
    assert payload["key"] == auth.LONG_LIVED_TOKEN_KEY
    assert payload["title"] and (payload["impact"], payload["remedy"]) == ("影響。", "対処。")
    assert "turn_completed" in names  # 予告はターンを止めない
    run = next((tmp_path / ".doggies/logs/doberman").glob("*-chat"))
    report = doctor.inspect_run(tmp_path, run)
    assert {"event": "preflight_warning", "key": auth.LONG_LIVED_TOKEN_KEY} in report["events"]
    assert report["result"] == "completed"


@pytest.mark.asyncio
async def test_configured_long_lived_token_is_silent(tmp_path, monkeypatch, capsys):
    """#3107 AC-1: 設定済み（または claude 以外）なら予告は流れない。"""
    _install_fakes(monkeypatch)

    await chat.run(tmp_path, sk(), backend_name="claude", commands=commands(dict(type="close")))

    assert "preflight_warning" not in [r["event"] for r in events(capsys)]


@pytest.mark.asyncio
async def test_doctor_distinguishes_live_chat_and_stop(tmp_path, monkeypatch):
    be = Backend(waiting=True)
    _install_fakes(monkeypatch, backend=be)

    async def inputs():
        yield prompt()
        await be.entered.wait()
        run = next((tmp_path / ".doggies/logs/doberman").glob("*-chat"))
        assert doctor.inspect_run(tmp_path, run)["result"] == "running"
        yield dict(type="stop")

    await chat.run(tmp_path, sk(), backend_name="claude", commands=inputs())
    run = next((tmp_path / ".doggies/logs/doberman").glob("*-chat"))
    report = doctor.inspect_run(tmp_path, run)
    assert report["result"] == "completed"
    assert any(e.get("outcome") == "stopped" for e in report["events"])


def test_deadline_uses_separate_grace_and_force_and_can_disarm(monkeypatch):
    timers = []

    class Timer:
        def __init__(self, delay, fn):
            self.delay, self.fn, self.cancelled = delay, fn, False
            timers.append(self)

        def start(self):
            pass

        def cancel(self):
            self.cancelled = True

    monkeypatch.setattr(shutdown.threading, "Timer", Timer)
    calls = []
    deadline = shutdown.Deadline(lambda: calls.append("close"), lambda: calls.append("kill"))
    deadline.arm()
    deadline.arm()
    assert [t.delay for t in timers] == [5, 7]
    for t in timers:
        t.fn()
    assert calls == ["close", "kill"]
    deadline.disarm()
    assert all(t.cancelled for t in timers)


def test_old_cli_removed_and_no_old_runner_import():
    result = CliRunner().invoke(cli, ["doberman", "reframe", "--help"])
    assert result.exit_code != 0
    source = Path(chat.__file__).parent
    assert not (source / "reframe.py").exists()
    assert all("commands.edit_turn" not in p.read_text(encoding="utf-8") for p in source.glob("*.py"))


@pytest.mark.asyncio
async def test_stale_stop_does_not_interrupt_another_turn(tmp_path, monkeypatch, capsys):
    be = Backend(waiting=True)
    _install_fakes(monkeypatch, backend=be)
    p = prompt()

    async def inputs():
        yield p
        await be.entered.wait()
        yield dict(type="stop", turn_key=prompt()["turn_key"])
        be.release.set()

    await chat.run(tmp_path, sk(), backend_name="claude", commands=inputs())
    assert be.interrupts == 0
    assert any(r["event"] == "stop_ignored" for r in events(capsys))


@pytest.mark.asyncio
async def test_two_conversations_same_project_stop_is_local(tmp_path, monkeypatch):
    left, right = Backend(waiting=True), Backend(waiting=True)
    _install_fakes(monkeypatch, backend=left)
    backends = iter([left, right])
    monkeypatch.setattr(chat, "resolve", lambda *a, **kw: next(backends))

    async def inputs(be, stop):
        yield prompt()
        await left.entered.wait()
        await right.entered.wait()
        if stop:
            yield dict(type="stop")
        else:
            be.release.set()

    await asyncio.gather(
        chat.run(tmp_path, sk(), backend_name="claude", commands=inputs(left, True)),
        chat.run(tmp_path, sk(), backend_name="claude", commands=inputs(right, False)),
    )
    assert left.interrupts == 1 and right.interrupts == 0
    assert left.closed == right.closed == 1


@pytest.mark.asyncio
async def test_provider_record_missing_is_failure_without_new_conversation(tmp_path, monkeypatch, capsys):
    from doggies.services.llm.backend import ResumeStateMissing

    be = Backend()
    _install_fakes(monkeypatch, backend=be)
    key = sk()
    conversation_history.write_record(
        tmp_path,
        "doberman",
        key,
        dict(
            backend="claude",
            session_id="missing",
            title=None,
            client_id=THIS_CLIENT,
        ),
    )

    async def missing(prompt):
        raise ResumeStateMissing(session_id="missing")

    monkeypatch.setattr(be, "turn", missing)
    with pytest.raises(click.ClickException):
        await chat.run(tmp_path, key, backend_name="claude", commands=commands(prompt()), require_existing=True)
    record = conversation_history.read_record(tmp_path, "doberman", key)
    assert record and record["session_id"] == "missing"
    # 処理されなかった依頼は未送信として返し、元の会話の履歴に残さない（Issue #387）
    stopped = next(r for r in events(capsys) if r["event"] == "turn_stopped")
    assert (stopped["payload"]["outcome"], stopped["payload"]["reason"]) == ("not_sent", "resume_state_missing")
    assert conversation_history.read_turns(tmp_path, "doberman", key)[0] == []


@pytest.mark.asyncio
async def test_wire_disconnect_interrupts_backend_and_preserves_partial_without_replay(tmp_path, monkeypatch):
    be = Backend(waiting=True)
    _install_fakes(monkeypatch, backend=be)
    write = chat.wire.write_jsonl_line

    def disconnected(stream, row):
        if row.get("event") == "response_text_delta":
            raise BrokenPipeError("closed renderer pipe")
        write(stream, row)

    monkeypatch.setattr(chat.wire, "write_jsonl_line", disconnected)
    await asyncio.wait_for(chat.run(tmp_path, sk(), backend_name="claude", commands=commands(prompt())), timeout=3)
    assert be.interrupts == 1 and be.closed == 1 and len(be.prompts) == 1
    run = next((tmp_path / ".doggies/logs/doberman").glob("*-chat"))
    report = doctor.inspect_run(tmp_path, run)
    assert any(e["event"] == "wire_closed" for e in report["events"])
    assert any(e.get("outcome") == "stopped" for e in report["events"])
    saved = list((tmp_path / journal.HISTORY_RELDIR).glob("*.jsonl"))
    assert len(saved) == 1 and "partial" in saved[0].read_text(encoding="utf-8")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("eof", "ended"), [([{"type": "close"}], "closed"), ([], "stdin_closed")], ids=["close_on_eof", "plain_eof"]
)
async def test_windows_wire_oserror_after_driver_death_ends_chat_and_releases_lock(tmp_path, monkeypatch, eof, ended):
    """#3464 AC-3: Windows では読み手の消えた stdout への書き込みが ``OSError(22)`` になる。
    それでも会話を閉じて鍵を放す。"""
    _install_fakes(monkeypatch, backend=Backend())
    write = chat.wire.write_jsonl_line
    gone = asyncio.Event()

    def dead_after_ready(stream, row):
        if gone.is_set():
            raise OSError(22, "Invalid argument")
        write(stream, row)
        if row.get("event") == "ready":
            gone.set()

    async def stdin():
        await gone.wait()
        for item in eof:
            yield item

    monkeypatch.setattr(chat.wire, "write_jsonl_line", dead_after_ready)
    key = sk()
    await asyncio.wait_for(chat.run(tmp_path, key, backend_name="claude", commands=stdin()), timeout=3)
    run = next((tmp_path / ".doggies/logs/doberman").glob("*-chat"))
    report = doctor.inspect_run(tmp_path, run)
    closed = [e for e in report["events"] if e["event"] == "wire_closed"]
    assert [(e["last_event"], e["kind"], e["errno"]) for e in closed] == [("close_requested", "OSError", 22)]
    assert [e.get("reason") for e in report["events"] if e["event"] == "chat_ended"] == [ended]
    summary = json.loads((run / "summary.json").read_text(encoding="utf-8"))
    assert summary["status"] == "completed" and summary["ended_reason"] == ended
    with acquire_session_lock(tmp_path, key, dog="doberman"):
        pass


@pytest.mark.asyncio
async def test_sdk_compaction_keeps_identity_and_next_turn_on_same_backend(tmp_path, monkeypatch, capsys, finished):
    """Contract injection only; real SDK compaction needs separate native evidence."""
    be = Backend()
    _install_fakes(monkeypatch, backend=be)
    original = be.turn

    async def compacted(text):
        result = await original(text)
        log = current_runlog()
        assert log is not None
        log.event_sync("context_compacted", stage="reframe", trigger="auto", pre_tokens=180000)
        return result

    monkeypatch.setattr(be, "turn", compacted)
    key = sk()
    await chat.run(tmp_path, key, backend_name="claude", commands=commands(prompt(), finished(1), prompt("continue")))
    rows = events(capsys)
    compacted_rows = [r["payload"] for r in rows if r["event"] == "context_compacted"]
    assert len(compacted_rows) == 2
    assert all(r["chat_key"] == key and r["turn_key"].startswith("tk1-") for r in compacted_rows)
    assert be.opened == be.closed == 1 and len(be.prompts) == 2
    saved = conversation_history.read_record(tmp_path, "doberman", key)
    assert saved is not None and saved["session_id"] == "provider-id"


def test_records_reject_symlink_and_hardlink_aliases(tmp_path):
    import os

    key = sk()
    record = dict(backend="claude", session_id=None, title=None)
    conversation_history.write_record(tmp_path, "doberman", key, record)
    path = tmp_path / conversation_history.record_reldir("doberman") / f"{key}.json"
    sibling = tmp_path / "alias.json"
    os.link(path, sibling)
    with pytest.raises(records.JournalError, match="unsafe_file_entry"):
        conversation_history.read_record(tmp_path, "doberman", key)
    sibling.unlink()
    path.unlink()
    make_symlink(path, sibling)
    with pytest.raises(OSError):
        conversation_history.write_record(tmp_path, "doberman", key, record)


def test_old_history_view_only_and_new_history_requires_metadata(tmp_path):
    key = sk()
    save_turn(tmp_path, "doberman", key, prompt="hello", reply="partial")
    rows = journal.list_chats(tmp_path)["conversations"]
    assert not rows[0]["resumable"] and rows[0]["resume_reason"] == "chat_record_missing"
    conversation_history.write_record(
        tmp_path,
        "doberman",
        key,
        dict(backend="claude", session_id="provider", title="saved title"),
    )
    assert journal.list_chats(tmp_path)["conversations"][0]["resumable"]
    assert journal.list_chats(tmp_path)["conversations"][0]["title"] == "saved title"


def test_snapshot_observes_changes_but_refuses_linked_tree(tmp_path):
    from doggies.commands.doberman.turn_context import _snapshot

    root = tmp_path / "0_KeyContext"
    root.mkdir()
    before = _snapshot(tmp_path, Path("0_KeyContext"))
    (root / "charter.md").write_text("changed by another conversation")
    assert before != _snapshot(tmp_path, Path("0_KeyContext"))
    make_dir_link(root / "linked", tmp_path)
    assert _snapshot(tmp_path, Path("0_KeyContext")) is None


def test_forced_shutdown_targets_owned_process_group(tmp_path):
    import os
    import signal
    import subprocess
    import sys

    if os.name != "posix":
        pytest.skip("POSIX process-group evidence; Windows needs native evidence")
    script = """
import os, subprocess, sys
from doggies.commands.doberman.shutdown import isolate_process, kill_tree
owner=isolate_process()
child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)'])
print(owner, child.pid, flush=True)
sys.stdin.readline()
kill_tree(owner)
"""
    proc = subprocess.Popen([sys.executable, "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    assert proc.stdout and proc.stdin
    owner, child = map(int, proc.stdout.readline().split())
    assert owner == proc.pid and owner != os.getpgrp()
    proc.stdin.write("kill\n")
    proc.stdin.flush()
    assert proc.wait(timeout=5) == -signal.SIGKILL
    # A just-killed orphan may remain as a zombie until init reaps it.
    status = subprocess.run(
        ["ps", "-o", "stat=", "-p", str(child)], capture_output=True, text=True, check=False
    ).stdout.strip()
    assert not status or status.startswith("Z")


@pytest.mark.parametrize("close_on_eof", [False, True])
def test_stdin_eof_closes_only_interactive_host(monkeypatch, tmp_path, close_on_eof):
    """画面から起動した会話（``--close-on-eof``）だけが、標準入力の終わりで close を受け取る。"""
    seen: list[dict] = []

    async def stdin():
        yield {"type": "stop"}

    async def run(*_args, commands, **_kwargs):
        seen.extend([command async for command in commands])

    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    monkeypatch.setattr(chat, "stdin_commands", stdin)
    monkeypatch.setattr(chat, "run", run)
    monkeypatch.setattr(chat.shutdown, "isolate_process", lambda owner_pid=None: 1)
    monkeypatch.setattr(chat.chat_shutdown, "exit_after_close", lambda: None)
    chat.run_chat(str(tmp_path), chat_key=sk(), backend_name="claude", json_output=True, close_on_eof=close_on_eof)
    assert seen == [{"type": "stop"}] + ([{"type": "close"}] if close_on_eof else [])


# 本物の会話のプロセス（檻の子の経路）を偽の backend で動かす子（#3298）。LLM も資格情報も使わない。
# 引数は ``project key mode``。``mode`` が ``fail`` なら backend を開くところで失敗させる。
REAL_CHAT_CHILD = r"""
import os, sys
os.environ["DOGGIES_IN_CONTAINER"] = "1"
from doggies.commands import chat_title
from doggies.commands.doberman import chat as m
from doggies.domain.common.ports import TurnResult

project, key, mode = sys.argv[1:4]

class Backend:
    async def __aenter__(self):
        if mode == "fail":
            raise RuntimeError("backend_open_failed")
        return self
    async def __aexit__(self, *args):
        return False
    async def turn(self, prompt):
        return TurnResult(text="answer", session_id="provider-id")
    async def interrupt(self):
        pass

async def no_title(*args, **kwargs):
    return None

m.resolve = lambda spec, *, ctx, backend_name: Backend()
m.preallocates_session_id = lambda _: False
m.long_lived_token_warning = lambda *, backend_name: None
chat_title.generate = no_title
m.run_chat(project, chat_key=key, backend_name="claude", json_output=True)
"""


def _real_chat(tmp_path: Path, mode: str = "ok") -> tuple[list[str], Path, str]:
    project = tmp_path / "project"
    project.mkdir()
    script = tmp_path / "doberman_child.py"
    script.write_text(REAL_CHAT_CHILD, encoding="utf-8")
    key = sk()
    return [sys.executable, str(script), str(project), key, mode], project, key


@pytest.mark.parametrize("keep_stdin_open", [True, False])
def test_closed_chat_process_exits_zero_without_fatal(tmp_path, keep_stdin_open):
    """#3298 AC-2 / AC-3 / AC-4: 閉じた会話は、標準入力が開いていても閉じていても、0 で黙って終わる。"""
    argv, project, key = _real_chat(tmp_path)
    closed = drive_real_chat(argv, keep_stdin_open=keep_stdin_open)

    assert closed.returncode == 0, closed.stderr
    assert "Fatal Python error" not in closed.stderr
    assert closed.events[-1] == "chat_ended"
    run = next((project / ".doggies/logs/doberman").glob("*-chat"))
    summary = json.loads((run / "summary.json").read_text(encoding="utf-8"))
    assert summary["status"] == "completed" and summary["ended_reason"] == "closed"
    assert conversation_history.read_record(project, "doberman", key) is not None
    # 鍵のファイルは設計上残る（``session_lock``）。解放されていれば、同じ鍵をすぐに取り直せる。
    with acquire_session_lock(project, key, dog="doberman"):
        pass


def test_failed_chat_process_keeps_a_nonzero_exit(tmp_path):
    """#3298 AC-6: 会話が失敗で終わったら、今までどおり 0 以外で終わる。"""
    argv, _project, _key = _real_chat(tmp_path, "fail")
    closed = drive_real_chat(argv, keep_stdin_open=True)

    assert closed.returncode != 0
    assert "chat_ended" in closed.events


def _run_child_chat(project: Path, monkeypatch, backend, *steps) -> None:
    """檻の子として本物の ``run_chat`` を在プロセスで回す。stdin の代わりに ``steps`` を読む。"""
    _install_fakes(monkeypatch, backend=backend)
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    monkeypatch.setattr(chat, "stdin_commands", lambda: commands(*steps))
    monkeypatch.setattr(chat.shutdown, "isolate_process", lambda owner_pid=None: 1)
    chat.run_chat(str(project), chat_key=sk(), backend_name="claude", json_output=True)


def test_closed_chat_ends_through_the_exit_once(tmp_path, monkeypatch, capsys, conversation_exits):
    """#3298: 例外なく閉じた会話だけが、``exit_after_close`` で 1 回終わる。"""
    _run_child_chat(tmp_path, monkeypatch, Backend(), {"type": "close"})
    assert [r["payload"]["reason"] for r in events(capsys) if r["event"] == "chat_ended"] == ["closed"]
    assert conversation_exits == [None]


def test_failed_chat_does_not_reach_the_exit(tmp_path, monkeypatch, conversation_exits):
    """#3298 AC-6: 会話が失敗で終わったら ``exit_after_close`` を呼ばず、今までどおり 0 以外。"""

    class FailingBackend(Backend):
        async def turn(self, text):
            raise RuntimeError("provider down")

    with pytest.raises(click.ClickException, match="turn_failed"):
        _run_child_chat(tmp_path, monkeypatch, FailingBackend(), prompt())
    assert conversation_exits == []


@pytest.mark.asyncio
async def test_doctor_shows_no_opening_for_a_chat(tmp_path, monkeypatch):
    """Issue #113: 会話の最初のターンを決める ``opening`` は無くなった。doctor の ``chat_started`` に出さない。"""
    _install_fakes(monkeypatch, backend=Backend())
    await chat.run(tmp_path, sk(), backend_name="claude", commands=commands(prompt()))
    run = next((tmp_path / ".doggies/logs/doberman").glob("*-chat"))
    started = next(e for e in doctor.inspect_run(tmp_path, run)["events"] if e["event"] == "chat_started")
    assert "opening" not in started


@pytest.mark.asyncio
async def test_context_proposal_turn_is_refused_without_reaching_the_model(tmp_path, monkeypatch, capsys):
    """Issue #312: 更新案のターン（合意の前に案を預け、機械が書く会話）は無くした。古い指定は AI に送らず断る。"""
    be = Backend()
    _install_fakes(monkeypatch, backend=be)
    key = sk()
    await chat.run(
        tmp_path, key, backend_name="claude", commands=commands(prompt("更新案", context_proposal=True), prompt())
    )
    rejected = [r for r in events(capsys) if r["event"] == "command_rejected"]
    assert [r["payload"]["reason"] for r in rejected] == ["invalid_context_proposal"]
    assert be.prompts == ["hello"] or len(be.prompts) == 1
    assert not (tmp_path / "0_KeyContext").exists()
