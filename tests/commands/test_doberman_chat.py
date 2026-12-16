"""Session acceptance: ordered boundaries, durable identity, failures and isolation."""

from __future__ import annotations
import asyncio
import json
import sys
from dataclasses import replace
from pathlib import Path
from uuid import uuid4
import click
import pytest
from click.testing import CliRunner
from doggies.cli import cli
from doggies.commands.doberman import chat, records, journal, doctor, digest
from doggies.commands import chat_shutdown as shutdown
from doggies.commands.doberman.chat_lock import acquire_chat_lock, SessionBusy
from doggies.commands.doberman.stage_context import StageContext
from doggies.domain.common.ports import TurnResult
from doggies.services import confinement
from doggies.services.llm import auth
from doggies.services.runlog import current_runlog
from tests.commands.doberman_helpers import waiting_key, _install_fakes
from tests.commands.test_doberman_minutes_ledger import _minutes, _ledger_files
from tests.commands.test_husky_chat import drive_real_chat
from tests.link_fixtures import make_dir_link, make_symlink


def sk():
    return "sk1-" + uuid4().hex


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
    for item in items:
        yield item


@pytest.mark.asyncio
async def test_connection_reused_identity_saved_before_completion_and_resume(tmp_path, monkeypatch, capsys):
    be = Backend(waiting=True)
    _install_fakes(monkeypatch, backend=be)
    key = sk()
    first, second = prompt(), prompt("next")

    async def inputs():
        yield first
        await be.entered.wait()
        saved = records.read(tmp_path, key)
        assert saved is not None
        assert saved["session_id"] == "provider-id"
        assert not list((tmp_path / journal.TURNS_RELDIR).glob("*.md"))
        be.release.set()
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
async def test_stop_race_retains_partial_and_next_turn_is_unaffected(tmp_path, monkeypatch, capsys, late):
    be = Backend(waiting=True, completed_race=late)
    _install_fakes(monkeypatch, backend=be)
    first, second = prompt(), prompt("next")

    async def inputs():
        yield first
        await be.entered.wait()
        yield dict(type="stop", turn_key=first["turn_key"])
        yield second

    await chat.run(tmp_path, sk(), backend_name="claude", commands=inputs())
    done = [r["payload"] for r in events(capsys) if r["event"] == "turn_completed"]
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
    saved = records.read(tmp_path, key)
    assert saved is not None and saved["title"] == title
    assert journal.list_chats(tmp_path)["conversations"][0]["title"] == title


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
    saved = records.read(tmp_path, key)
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
    saved = records.read(tmp_path, key)
    assert saved is not None and saved["title"] == "閉じる前の依頼"

    _install_fakes(monkeypatch, backend=Backend())
    monkeypatch.setattr(chat_title, "generate", held)
    await chat.run(tmp_path, key, backend_name="claude", commands=commands(prompt("続き")), require_existing=True)
    assert not [r for r in events(capsys) if r["event"] == "chat_titled"]
    conversations.delete(tmp_path, key)
    # 保留していた要約を今さら返しても、中断済みのタスクは書き込まない（削除した会話が戻らない）。
    release.set()
    await asyncio.sleep(0)
    assert records.read(tmp_path, key) is None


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
    original = records.write

    def failing(project, record, **kwargs):
        if record.get("title") is not None:
            raise OSError("disk full")
        return original(project, record, **kwargs)

    monkeypatch.setattr(records, "write", failing)
    key = sk()

    async def inputs():
        yield prompt("保存できない依頼")
        await started.wait()
        yield dict(type="close")

    await asyncio.wait_for(chat.run(tmp_path, key, backend_name="claude", commands=inputs()), timeout=5)
    assert not [r for r in events(capsys) if r["event"] == "chat_titled"]
    saved = records.read(tmp_path, key)
    assert saved is not None and saved["title"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("existing", ["既存の題名", None], ids=["titled", "untitled"])
async def test_close_leaves_decided_or_old_untitled_conversations_alone(tmp_path, monkeypatch, capsys, existing):
    """#187 AC-3: 題名が決まった会話・以前の無題の会話は、閉じても題名を変えず要約もしない。"""
    from doggies.commands import chat_title

    key = sk()
    record = dict(version=1, session_key=key, backend="claude", session_id="provider-id", title=existing, sent=True)
    records.write(tmp_path, record)
    _install_fakes(monkeypatch, backend=Backend())
    calls = []

    async def counted(text, **kwargs):
        calls.append(text)
        return "使われない題名"

    monkeypatch.setattr(chat_title, "generate", counted)
    await chat.run(tmp_path, key, backend_name="claude", commands=commands(prompt("続き")), require_existing=True)
    assert not [r for r in events(capsys) if r["event"] == "chat_titled"] and not calls
    saved = records.read(tmp_path, key)
    assert saved is not None and saved["title"] == existing


@pytest.mark.asyncio
async def test_existing_untitled_conversation_is_not_titled_on_resume(tmp_path, monkeypatch, capsys):
    """#180 AC-4: 以前の無題の会話は再開しても題名を決めず、一覧では「無題の会話」と出す。"""
    key = sk()
    records.write(
        tmp_path, dict(version=1, session_key=key, backend="claude", session_id="provider-id", title=None, sent=True)
    )
    _install_fakes(monkeypatch, backend=Backend())
    await chat.run(tmp_path, key, backend_name="claude", commands=commands(prompt("続き")), require_existing=True)
    assert not [r for r in events(capsys) if r["event"] == "chat_titled"]
    saved = records.read(tmp_path, key)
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
    with acquire_chat_lock(tmp_path, key):
        with pytest.raises(SessionBusy):
            with acquire_chat_lock(tmp_path, key):
                pass
        with acquire_chat_lock(tmp_path, other):
            pass
    p = prompt()
    await chat.run(tmp_path, key, backend_name="claude", commands=commands(p, p))
    await chat.run(tmp_path, key, backend_name="claude", commands=commands(p), require_existing=True)
    assert len(be.prompts) == 1
    assert len([r for r in events(capsys) if r["event"] == "command_rejected"]) == 2


@pytest.mark.asyncio
async def test_prompt_without_turn_key_gets_one_from_the_conversation(tmp_path, monkeypatch, capsys):
    """#3424: ``turn_key`` の無い依頼も受け取り、会話の側が ``tk1-`` + 32 桁の 16 進を作る（Husky と同じ）。"""
    from doggies.commands.conversation_host import TURN_KEY

    be = Backend()
    _install_fakes(monkeypatch, backend=be)
    await chat.run(
        tmp_path,
        sk(),
        backend_name="claude",
        commands=commands(dict(type="prompt", text="one"), dict(type="prompt", text="two")),
    )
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

    monkeypatch.setattr(journal, "write_turn", broken)
    await chat.run(tmp_path, sk(), backend_name="claude", commands=commands(prompt()))
    done = next(r["payload"] for r in events(capsys) if r["event"] == "turn_completed")
    assert done["outcome"] == "completed" and not done["history_persisted"]
    assert len(be.prompts) == 1


@pytest.mark.asyncio
async def test_metadata_failure_blocks_next_send(tmp_path, monkeypatch, capsys):
    be = Backend()
    _install_fakes(monkeypatch, backend=be)
    original = records.write

    def broken(project, record, **kwargs):
        if record.get("session_id"):
            raise OSError("disk full")
        original(project, record, **kwargs)

    monkeypatch.setattr(records, "write", broken)
    with pytest.raises(click.ClickException, match="turn_failed"):
        await chat.run(tmp_path, sk(), backend_name="claude", commands=commands(prompt(), prompt()))
    assert len(be.prompts) == 0
    rows = events(capsys)
    assert any(r["event"] == "metadata_write_failed" for r in rows)
    assert any(r["event"] == "turn_rejected" for r in rows)


@pytest.mark.asyncio
async def test_corrupt_metadata_and_missing_provider_identity_refuse_new_conversation(tmp_path, monkeypatch):
    be = Backend()
    _install_fakes(monkeypatch, backend=be)
    key = sk()
    record = dict(version=1, session_key=key, backend="claude", session_id=None, title=None, sent=True)
    records.write(tmp_path, record)
    with pytest.raises(records.JournalError, match="provider_identity_missing"):
        await chat.run(tmp_path, key, backend_name="claude", commands=commands(prompt()))
    (tmp_path / records.SESSIONS_RELDIR / f"{key}.json").write_text("{")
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
    records.write(
        tmp_path, dict(version=1, session_key=key, backend="claude", session_id="missing", title=None, sent=True)
    )

    async def missing(prompt):
        raise ResumeStateMissing(session_id="missing")

    monkeypatch.setattr(be, "turn", missing)
    with pytest.raises(click.ClickException):
        await chat.run(tmp_path, key, backend_name="claude", commands=commands(prompt()), require_existing=True)
    record = records.read(tmp_path, key)
    assert record and record["session_id"] == "missing"
    assert any(r["event"] == "turn_failed" for r in events(capsys))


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
    saved = list((tmp_path / journal.TURNS_RELDIR).glob("*.md"))
    assert len(saved) == 1 and "partial" in saved[0].read_text()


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
    with acquire_chat_lock(tmp_path, key):
        pass


@pytest.mark.asyncio
async def test_sdk_compaction_keeps_identity_and_next_turn_on_same_backend(tmp_path, monkeypatch, capsys):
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
    await chat.run(tmp_path, key, backend_name="claude", commands=commands(prompt(), prompt("continue")))
    rows = events(capsys)
    compacted_rows = [r["payload"] for r in rows if r["event"] == "context_compacted"]
    assert len(compacted_rows) == 2
    assert all(r["chat_key"] == key and r["turn_key"].startswith("tk1-") for r in compacted_rows)
    assert be.opened == be.closed == 1 and len(be.prompts) == 2
    saved = records.read(tmp_path, key)
    assert saved is not None and saved["session_id"] == "provider-id"


def test_records_reject_symlink_and_hardlink_aliases(tmp_path):
    import os

    key = sk()
    record = dict(version=1, session_key=key, backend="claude", session_id=None, title=None, sent=False)
    records.write(tmp_path, record)
    path = tmp_path / records.SESSIONS_RELDIR / f"{key}.json"
    sibling = tmp_path / "alias.json"
    os.link(path, sibling)
    with pytest.raises(records.JournalError, match="unsafe_file_entry"):
        records.read(tmp_path, key)
    sibling.unlink()
    path.unlink()
    make_symlink(path, sibling)
    with pytest.raises(OSError):
        records.write(tmp_path, record)


def test_old_history_view_only_and_new_history_requires_metadata(tmp_path):
    key = sk()
    fields: dict[str, object] = dict(
        at=journal.now(), author="test", prompt="hello", session_id="provider", session_key=key
    )
    journal.write_turn(tmp_path, "tk1-" + uuid4().hex, fields, "partial")
    rows = journal.list_chats(tmp_path)["conversations"]
    assert not rows[0]["resumable"] and rows[0]["resume_reason"] == "chat_record_missing"
    records.write(
        tmp_path,
        dict(version=1, session_key=key, backend="claude", session_id="provider", title="saved title", sent=True),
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
def test_stdin_eof_closes_only_interactive_host(monkeypatch, close_on_eof):
    import io
    import types

    monkeypatch.setattr(chat.sys, "stdin", types.SimpleNamespace(buffer=io.BytesIO(b'{"type":"stop"}\n')))

    async def collect():
        return [command async for command in chat.stdin_commands(close_on_eof=close_on_eof)]

    assert asyncio.run(collect()) == [{"type": "stop"}] + ([{"type": "close"}] if close_on_eof else [])


# 本物の会話のプロセス（檻の子の経路）を偽の backend で動かす子（#3298）。LLM も資格情報も使わない。
# 引数は ``project key mode``。``mode`` が ``fail`` なら backend を開くところで失敗させる。
REAL_CHAT_CHILD = r"""
import os, sys
os.environ["DOGGIES_IN_CONTAINER"] = "1"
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
m.chat_title.generate = no_title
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
    assert records.read(project, key) is not None
    # 鍵のファイルは設計上残る（``session_lock``）。解放されていれば、同じ鍵をすぐに取り直せる。
    with acquire_chat_lock(project, key):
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
    monkeypatch.setattr(chat, "stdin_commands", lambda close_on_eof=False: commands(*steps))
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
@pytest.mark.parametrize("provider", ["claude", "codex"])
async def test_key_context_proposal_can_be_reopened_and_applied(tmp_path, monkeypatch, capsys, provider):
    from doggies.commands.doberman import context_files, context_proposals
    from doggies.commands.doberman.context_mcp import DobermanTools
    from doggies.commands.doberman.minutes_ledger import MINUTES_RELDIR

    assert context_proposals.start(tmp_path)["status"] == "baseline"
    minutes = tmp_path / MINUTES_RELDIR
    minutes.mkdir(parents=True)
    (minutes / "20261201_meeting.md").write_text("new direction\n")
    key = context_proposals.start(tmp_path)["chat_key"]

    async def write_digests(_project, targets, **_kwargs):
        return digest.Digests("new direction", targets, [])

    class ProposalBackend(Backend):
        async def turn(self, text):
            assert self.ctx is not None and self.ctx.without_execution_environment()
            if "propose" in text:
                current = context_files.operate(tmp_path, command="read", path="charter.md")
                assert DobermanTools(tmp_path, key).call(
                    "context_file",
                    {"command": "propose", "path": "charter.md", "expected": current["version"], "text": "approved\n"},
                )["ok"]
            return await super().turn(text)

    monkeypatch.setattr(digest, "write_digests", write_digests)
    backend = ProposalBackend()
    _install_fakes(monkeypatch, backend=backend)
    await chat.run(
        tmp_path,
        key,
        backend_name=provider,
        commands=commands(prompt("表示文言は起動条件ではない", context_proposal=True)),
    )
    assert waiting_key(context_proposals.sniff_status(tmp_path), "proposal") == key
    assert not (tmp_path / "0_KeyContext/charter.md").exists()
    turns = journal.turns_of(tmp_path, key)
    assert "+approved" in turns[0]["reply"]
    revision = turns[0]["proposal_revision"]
    assert revision == turns[0]["run_id"]
    assert "+approved" in next(row["payload"]["text"] for row in events(capsys) if row["event"] == "turn_completed")

    def cannot_connect(*_args, **_kwargs):
        raise AssertionError("Resolving a proposal must work with the provider offline")

    monkeypatch.setattr(chat, "resolve", cannot_connect)
    await chat.run(
        tmp_path,
        key,
        backend_name=provider,
        commands=commands(prompt("反映して", proposal_revision="older")),
        require_existing=True,
    )
    stale = next(row["payload"] for row in events(capsys) if row["event"] == "turn_completed")
    assert "最新の差分" in stale["text"]
    assert not (tmp_path / "0_KeyContext/charter.md").exists()

    def fail_write(*_args, **_kwargs):
        raise OSError("test write failure")

    with monkeypatch.context() as no_write:
        no_write.setattr(context_files, "write_with_lock_held", fail_write)
        await chat.run(
            tmp_path,
            key,
            backend_name=provider,
            commands=commands(prompt("反映して", proposal_revision=revision)),
            require_existing=True,
        )
        rejected = next(row["payload"] for row in events(capsys) if row["event"] == "turn_completed")
        assert rejected["text"] == "ファイルへの反映に失敗しました。提案は回答待ちです。"
        assert rejected["history_persisted"] and "proposal_outcome" not in rejected  # 失敗では判定し直さない
        assert waiting_key(context_proposals.sniff_status(tmp_path), "proposal") == key

    await chat.run(
        tmp_path,
        key,
        backend_name=provider,
        commands=commands(prompt("反映して", proposal_revision=revision)),
        require_existing=True,
    )
    assert (tmp_path / "0_KeyContext/charter.md").read_text() == "approved\n"
    assert waiting_key(context_proposals.sniff_status(tmp_path), "proposal") is None
    assert context_proposals.unconsidered(tmp_path) == []
    result = next(row["payload"] for row in events(capsys) if row["event"] == "turn_completed")
    assert result["text"] == "合意した変更を反映しました。"
    assert result["proposal_outcome"] == "applied"  # desktop はこれを受けて、すぐ提案の要否を判定し直す（#258）
    assert result["history_persisted"]
    assert result["key_context_changed"]
    assert context_proposals.start(tmp_path)["status"] == "no_proposal"


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["no_change", "empty", "stopped", "failed_stage", "failed_digest"])
async def test_automatic_check_completes_only_with_a_valid_result(tmp_path, monkeypatch, capsys, outcome):
    from doggies.commands.doberman import context_proposals
    from doggies.commands.doberman.context_mcp import DobermanTools
    from doggies.commands.doberman.minutes_ledger import MINUTES_RELDIR

    folder = tmp_path / MINUTES_RELDIR
    folder.mkdir(parents=True)
    (folder / "20261201_existing.md").write_text("old")
    assert context_proposals.start(tmp_path)["status"] == "baseline"
    assert context_proposals.start(tmp_path)["status"] == "no_proposal"

    new_minutes = folder / "20261202_new.md"
    new_minutes.write_text("new")
    key = context_proposals.start(tmp_path)["chat_key"]

    async def write_digests(_project, targets, **_kwargs):
        if outcome == "failed_digest":
            return digest.Digests("", [], targets)
        return digest.Digests("new", targets, [])

    class CheckBackend(Backend):
        async def turn(self, text):
            tools = DobermanTools(tmp_path, key)
            if outcome == "failed_stage":
                assert not tools.call(
                    "context_file",
                    {
                        "command": "propose",
                        "path": "charter.md",
                        "expected": "stale",
                        "text": "new",
                    },
                )["ok"]
            if outcome in {"no_change", "stopped", "failed_stage"}:
                assert tools.call("context_file", {"command": "no_change"})["ok"]
            result = await super().turn(text)
            return replace(result, stopped=True) if outcome == "stopped" else result

    monkeypatch.setattr(digest, "write_digests", write_digests)
    _install_fakes(monkeypatch, backend=CheckBackend())

    async def run_check():
        await chat.run(tmp_path, key, backend_name="claude", commands=commands(prompt("確認", context_proposal=True)))

    if outcome == "failed_digest":
        with pytest.raises(click.ClickException, match="turn_failed"):
            await run_check()
    else:
        await run_check()
    result = next(
        row["payload"] for row in events(capsys) if row["event"] in {"turn_completed", "turn_stopped", "turn_failed"}
    )
    status = context_proposals.sniff_status(tmp_path)
    assert waiting_key(status, "proposal") is None
    assert not (tmp_path / "0_KeyContext").exists()
    if outcome == "no_change":
        assert result["proposal_outcome"] == "no_change"
        assert journal.list_chats(tmp_path)["conversations"] == []
        assert context_proposals.unconsidered(tmp_path) == []
        assert context_proposals.start(tmp_path)["status"] == "no_proposal"
        new_minutes.write_text("edited")
        assert context_proposals.start(tmp_path)["status"] == "checking"
    else:
        assert result["proposal_outcome"] == "failed"
        assert "proposal_check_failed" not in status
        assert len(context_proposals.unconsidered(tmp_path)) == 1
        # #249 AC-7: 同じ入力で 2 回失敗しても、次の判定で 3 回目を割り当てる
        retry = context_proposals.start(tmp_path)
        context_proposals.begin_generation(tmp_path, retry["chat_key"])
        assert context_proposals.start(tmp_path)["status"] == "checking"


_HOLD_PROPOSAL_LOCK = """
import sys
from pathlib import Path
from doggies.commands.doberman.chat_lock import acquire_chat_lock
from doggies.commands.doberman.context_proposals import PROPOSAL_LOCK_KEY
with acquire_chat_lock(Path(sys.argv[1]), PROPOSAL_LOCK_KEY):
    print("held", flush=True)
    sys.stdin.read()
"""


class _HeldProposalLock:
    """別のプロセスが提案のロックを持つ（生成・修正・見送りの最中、#259）。"""

    def __init__(self, project: Path):
        import subprocess

        self.proc = subprocess.Popen(
            [sys.executable, "-c", _HOLD_PROPOSAL_LOCK, str(project)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )

    def __enter__(self):
        assert self.proc.stdout is not None and self.proc.stdout.readline().strip() == "held"
        return self

    def __exit__(self, *_args):
        assert self.proc.stdin is not None
        if not self.proc.stdin.closed:
            self.proc.stdin.close()
        assert self.proc.wait(timeout=30) == 0


def _proposal_events(capsys) -> list[dict]:
    return [row for row in events(capsys) if row["event"] in {"turn_completed", "turn_stopped", "turn_failed"}]


def _ledger_events(project: Path, name: str) -> list[dict]:
    rows = [
        json.loads(line)
        for run in (project / ".doggies/logs/doberman").glob("*-chat")
        if (run / "events.jsonl").exists()
        for line in (run / "events.jsonl").read_text().splitlines()
    ]
    return [row for row in rows if row.get("event") == name]


def _assert_not_started(project: Path, capsys, trigger: str) -> dict:
    """#259 AC-1: 提案のロックを取れなかったターンは busy で未開始。失敗にも成功にも数えず、会話は閉じない。"""
    rows = events(capsys)
    terminal = [row for row in rows if row["event"] in {"turn_completed", "turn_stopped", "turn_failed"}]
    assert [row["event"] for row in terminal] == ["turn_stopped"]
    result = terminal[0]["payload"]
    assert result["outcome"] == "not_sent" and result["reason"] == "proposal_busy"
    assert "proposal_outcome" not in result  # 実行していないので提案の結果は無い
    assert result["history_persisted"] is False and result["sent"] is False
    ended = next(row["payload"] for row in rows if row["event"] == "chat_ended")
    assert ended["reason"] != "turn_failed"
    busy = _ledger_events(project, "context_proposal_busy")
    assert [(row["payload"]["trigger"], row["payload"]["turn_key"]) for row in busy] == [(trigger, result["turn_key"])]
    run = next(
        run
        for run in (project / ".doggies/logs/doberman").glob("*-chat")
        if "context_proposal_busy" in (run / "events.jsonl").read_text()
    )
    report = doctor.inspect_run(project, run)
    names = [entry["event"] for entry in report["events"]]
    assert "context_proposal_busy" in names and "turn_failed" not in names
    stopped = next(entry for entry in report["events"] if entry["event"] == "turn_stopped")
    assert stopped["reason"] == "proposal_busy"
    return result


@pytest.mark.asyncio
async def test_generation_without_the_proposal_lock_does_not_start(tmp_path, monkeypatch, capsys):
    """#259 AC-1・AC-5: 整備からの生成は LLM も議事録の確認も始めず、案・台帳・履歴を変えない。"""
    from doggies.commands.doberman import context_proposals
    from doggies.commands.doberman.minutes_ledger import MINUTES_RELDIR

    folder = tmp_path / MINUTES_RELDIR
    folder.mkdir(parents=True)
    (folder / "20261201_existing.md").write_text("old")
    assert context_proposals.start(tmp_path)["status"] == "baseline"
    (folder / "20261202_new.md").write_text("new")
    key = context_proposals.start(tmp_path)["chat_key"]
    before = (tmp_path / context_proposals.DIRECTORY / context_proposals.NAME).read_bytes()

    async def no_digest(*_args, **_kwargs):
        raise AssertionError("busy generation must not read minutes")

    monkeypatch.setattr(digest, "write_digests", no_digest)
    backend = Backend()
    _install_fakes(monkeypatch, backend=backend)
    with _HeldProposalLock(tmp_path):
        await chat.run(tmp_path, key, backend_name="claude", commands=commands(prompt("確認", context_proposal=True)))
    _assert_not_started(tmp_path, capsys, "generation")
    assert backend.prompts == []
    assert (tmp_path / context_proposals.DIRECTORY / context_proposals.NAME).read_bytes() == before
    assert len(context_proposals.unconsidered(tmp_path)) == 1
    assert journal.turns_of(tmp_path, key) == []


@pytest.mark.asyncio
async def test_reply_without_the_proposal_lock_does_not_start_and_keeps_the_chat_open(tmp_path, monkeypatch, capsys):
    """#259 AC-1・AC-2: 返信は未開始で、案を反映せず、同じ会話で解除後の手動の再送が 1 回で通る。"""
    from doggies.commands.doberman import context_files, context_proposals
    from doggies.commands.doberman.context_mcp import DobermanTools
    from doggies.commands.doberman.minutes_ledger import MINUTES_RELDIR

    assert context_proposals.start(tmp_path)["status"] == "baseline"
    minutes = tmp_path / MINUTES_RELDIR
    minutes.mkdir(parents=True)
    (minutes / "20261201_meeting.md").write_text("new direction\n")
    key = context_proposals.start(tmp_path)["chat_key"]

    async def write_digests(_project, targets, **_kwargs):
        return digest.Digests("new direction", targets, [])

    class ProposalBackend(Backend):
        async def turn(self, text):
            if "propose" in text:
                current = context_files.operate(tmp_path, command="read", path="charter.md")
                assert DobermanTools(tmp_path, key).call(
                    "context_file",
                    {"command": "propose", "path": "charter.md", "expected": current["version"], "text": "approved\n"},
                )["ok"]
            return await super().turn(text)

    monkeypatch.setattr(digest, "write_digests", write_digests)
    backend = ProposalBackend()
    _install_fakes(monkeypatch, backend=backend)
    await chat.run(tmp_path, key, backend_name="claude", commands=commands(prompt("確認", context_proposal=True)))
    revision = journal.turns_of(tmp_path, key)[0]["proposal_revision"]
    events(capsys)
    asked = len(backend.prompts)

    busy, retry = prompt("反映して", proposal_revision=revision), prompt("反映して", proposal_revision=revision)
    held = _HeldProposalLock(tmp_path)

    async def inputs():
        yield busy
        # 未開始の結果が出てからロックを放し、同じ会話で手で送り直す。会話は閉じていない
        for _ in range(500):
            if _ledger_events(tmp_path, "context_proposal_busy"):
                break
            await asyncio.sleep(0.01)
        held.__exit__()
        yield retry

    with held:
        await chat.run(tmp_path, key, backend_name="claude", commands=inputs(), require_existing=True)
    rows = events(capsys)
    terminal = [row["payload"] for row in rows if row["event"] in {"turn_completed", "turn_stopped", "turn_failed"}]
    assert [(row["turn_key"], row["outcome"], row.get("reason"), row.get("proposal_outcome")) for row in terminal] == [
        (busy["turn_key"], "not_sent", "proposal_busy", None),
        (retry["turn_key"], "completed", None, "applied"),
    ]
    assert len(backend.prompts) == asked  # 返事は LLM を使わない
    assert [turn["run_id"] for turn in journal.turns_of(tmp_path, key)][1:] == [retry["turn_key"]]
    assert (tmp_path / "0_KeyContext/charter.md").read_text() == "approved\n"
    assert "turn_failed" not in [row["event"] for row in rows]


@pytest.mark.asyncio
async def test_lock_failures_other_than_busy_and_llm_failures_stay_failures(tmp_path, monkeypatch, capsys):
    """#259 AC-3: ロックの I/O 障害と LLM の障害は busy に読み替えず、理由で追える。"""
    from doggies.commands.doberman import context_proposals
    from doggies.commands.doberman.chat_lock import SessionLockError
    from doggies.commands.doberman.minutes_ledger import MINUTES_RELDIR

    folder = tmp_path / MINUTES_RELDIR
    folder.mkdir(parents=True)
    (folder / "20261201_existing.md").write_text("old")
    assert context_proposals.start(tmp_path)["status"] == "baseline"
    (folder / "20261202_new.md").write_text("new")
    key = context_proposals.start(tmp_path)["chat_key"]

    real_lock = chat.acquire_chat_lock

    def io_failure(project, lock_key):
        if lock_key != context_proposals.PROPOSAL_LOCK_KEY:
            return real_lock(project, lock_key)
        raise SessionLockError("lock_io_failed")

    with monkeypatch.context() as patched:
        patched.setattr(chat, "acquire_chat_lock", io_failure)
        _install_fakes(patched, backend=Backend())
        with pytest.raises(click.ClickException, match="turn_failed"):
            await chat.run(
                tmp_path, key, backend_name="claude", commands=commands(prompt("確認", context_proposal=True))
            )
    result = _proposal_events(capsys)[-1]["payload"]
    assert result["outcome"] == "not_sent" and result["reason"] == "SessionLockError"
    assert result["proposal_outcome"] == "failed"
    assert _ledger_events(tmp_path, "context_proposal_busy") == []

    async def write_digests(_project, targets, **_kwargs):
        return digest.Digests("new", targets, [])

    class FailingBackend(Backend):
        async def turn(self, text):
            raise RuntimeError("provider down")

    monkeypatch.setattr(digest, "write_digests", write_digests)
    _install_fakes(monkeypatch, backend=FailingBackend())
    with pytest.raises(click.ClickException, match="turn_failed"):
        await chat.run(tmp_path, key, backend_name="claude", commands=commands(prompt("確認", context_proposal=True)))
    result = _proposal_events(capsys)[-1]["payload"]
    assert result["outcome"] == "failed" and result["reason"] == "RuntimeError"
    assert result["proposal_outcome"] == "failed"
    assert _ledger_events(tmp_path, "context_proposal_busy") == []
