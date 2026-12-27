"""会話の履歴と再開（Issue #371・#383・#387）。

既存の会話は記録のセッションIDで Provider に再開させ、過去の発言を添えない。履歴を最初の依頼に添えるのは、
記録にセッションが無いのに発言がある会話（分岐した直後）だけ。Provider が再開先を見つけられなければ、元の会話には
送らずに分岐を案内し、開き直しても自動では作り直さない。読めない履歴・長すぎる履歴では送らない。
実 LLM は fake backend に置き換える。
"""

from __future__ import annotations

import asyncio
import itertools
import json
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import cast

import click
import pytest

from doggies.services.runlog_paths import project_logs
from doggies.commands import saved_conversations
from doggies.commands import conversation_history as history
from doggies.commands.doberman import chat as doberman_chat
from doggies.commands.doberman import conversations
from doggies.commands.doberman import doctor as doberman_doctor
from doggies.commands.husky import chat as husky_chat
from doggies.commands.husky import chat_fork
from doggies.commands.husky import doctor as husky_doctor
from doggies.commands.husky import journal as husky_journal
from doggies.commands.session_lock import acquire_session_lock
from tests.commands.doberman_helpers import _install_fakes
from doggies.services.llm.backend import ResumeStateMissing
from doggies.services.runlog import RunLog
from tests.commands.test_doberman_chat import Backend, commands, prompt, sk
from tests.commands.test_husky_chat import _commands, harness, title_model  # noqa: F401 — pytest fixtures
from tests.commands.conversation_folder_fixtures import RECORD, save_turn

# この端末の ID。会話を作った端末で開き直す既定（別の端末は OTHER で明示する）。
CLIENT = "0123456789abcdef0123456789abcdef"


@pytest.fixture(autouse=True)
def _this_client(monkeypatch):
    husky_open, doberman_open = husky_chat._chat, doberman_chat.run

    async def husky_here(*args, client_id: str | None = CLIENT, **kwargs):
        return await husky_open(*args, client_id=client_id, **kwargs)

    async def doberman_here(*args, client_id: str | None = CLIENT, **kwargs):
        return await doberman_open(*args, client_id=client_id, **kwargs)

    monkeypatch.setattr(husky_chat, "_chat", husky_here)
    monkeypatch.setattr(doberman_chat, "run", doberman_here)


# --- 共通の判定と組み立て ---------------------------------------------------------------------------


class _Log:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    def event_sync(self, name: str, **payload) -> None:
        self.events.append((name, payload))


def test_history_is_added_only_when_the_record_has_no_session(tmp_path):
    key, new = "sk1-" + "a" * 32, "sk1-" + "b" * 32
    at = datetime(2026, 12, 1, 10, 0)
    done = save_turn(tmp_path, "husky", key, prompt="売上は？", reply="120 億円です", at=at)
    failed = save_turn(tmp_path, "husky", key, prompt="失敗", reply="途中", outcome="failed", at=at)
    log = _Log()

    def opened(session_id, chat=key):
        if chat == key:
            record = {"title": None, "backend": "codex", "session_id": session_id, "client_id": CLIENT}
            history.write_record(tmp_path, "husky", chat, record)
        _, opening = history.open_conversation(
            cast(RunLog, log),
            tmp_path,
            dog="husky",
            key=chat,
            backend="codex",
            client=CLIENT,
            require_existing=False,
        )
        return opening

    def rebuilds():
        return [event for event in log.events if event[0] == "history_rebuild"]

    assert opened(None, new) == history.Opening(None, frozenset())  # 新しい会話
    resumed = opened("s1")  # 既存の会話は Provider の再開に任せる
    assert (resumed.history, resumed.turn_keys) == (None, frozenset({done, failed}))
    assert rebuilds() == []
    forked = opened(None)  # 分岐した直後の会話。失敗したターンは添えない
    assert forked.history == (history.SourceTurn(done, "売上は？", "120 億円です", False, at.astimezone().isoformat()),)
    assert forked.turn_keys == frozenset({done, failed})  # 失敗したターンの依頼も二重には受けない
    assert rebuilds() == [
        ("history_rebuild", {"stage": "chat-host", "chat_key": key, "reason": "no_session", "turn_count": 1})
    ]


@pytest.mark.parametrize("dog", ["husky", "doberman"])
def test_opening_a_new_conversation_records_its_origin_and_prepares_a_claude_session(tmp_path, dog):
    """両犬は同じ手順で会話を開く（Issue #412）。

    新しい会話はこの端末を作成元に記録を作り、Claude なら ID を先に用意する。
    """
    key = "sk1-" + "c" * 32
    log = _Log()
    record, opening = history.open_conversation(
        cast(RunLog, log),
        tmp_path,
        dog=dog,
        key=key,
        backend="claude",
        client=CLIENT,
        require_existing=False,
    )
    assert record == {"title": None, "backend": "claude", "session_id": None, "client_id": CLIENT}
    assert history.read_record(tmp_path, dog, key) == record
    assert opening.history is None and uuid.UUID(opening.new_session_id or "")
    # 記録にセッションがあれば ID は用意しない（Provider の再開に任せる）
    history.write_record(tmp_path, dog, key, {**record, "session_id": "s1"})
    _, resumed = history.open_conversation(
        cast(RunLog, log),
        tmp_path,
        dog=dog,
        key=key,
        backend="claude",
        client=CLIENT,
        require_existing=True,
    )
    assert resumed.new_session_id is None


@pytest.mark.parametrize("dog", ["husky", "doberman"])
def test_opening_refuses_a_missing_or_unreadable_record_before_the_provider(tmp_path, dog):
    key = "sk1-" + "d" * 32
    log = _Log()

    def opened():
        history.open_conversation(
            cast(RunLog, log),
            tmp_path,
            dog=dog,
            key=key,
            backend="claude",
            client=CLIENT,
            require_existing=True,
        )

    with pytest.raises(click.ClickException, match="chat_record_missing"):
        opened()
    path = tmp_path / history.record_reldir(dog) / f"{key}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{broken", encoding="utf-8")
    with pytest.raises(click.ClickException, match="会話の記録を読めません"):
        opened()
    assert [event[1]["reason"] for event in log.events if event[0] == "error"] == [
        "chat_record_missing",
        "chat_record_unreadable",
    ]
    assert not (tmp_path / history.history_reldir(dog)).exists()


def test_history_keeps_speakers_order_and_marks_stopped_replies():
    turns = (
        history.SourceTurn("tk1-1", "売上は？", "120 億円です"),
        history.SourceTurn("tk1-2", "内訳を", "途中", True),
    )
    text = history.prepend(turns, "# 依頼\n続けて")
    assert text.index("120 億円") < text.index("途中") < text.index("# 依頼\n続けて")
    assert "## 1. 利用者\n売上は？" in text and "## 2. アシスタント\n途中" in text
    assert "途中で停止した" in text and "繰り返さない" in text


def test_prepend_refuses_over_the_limit(monkeypatch):
    monkeypatch.setattr(history, "LIMIT_BYTES", 50)
    with pytest.raises(history.HistoryError) as caught:
        history.prepend((history.SourceTurn("tk1-1", "q", "a" * 60),), "依頼")
    assert caught.value.reason == history.HISTORY_TOO_LONG


# --- Husky ------------------------------------------------------------------------------------------


def _saved(project: Path, dog: str, key: str) -> list[dict]:
    return history.read_turns(project, dog, key)[0]


def _husky_saved(project: Path, key: str) -> list[dict]:
    return _saved(project, "husky", key)


def _husky_files(project: Path) -> set[str]:
    return {path.name for path in (project / husky_journal.HISTORY_RELDIR).glob("*")}


def _break(path: Path) -> None:
    """会話の履歴の先頭に改行済みの壊れた行を入れる（途中の破損。Issue #384）。"""
    path.write_bytes(b"{\n" + path.read_bytes())


def _husky_conversation(project: Path, client_id: str | None = CLIENT) -> tuple[str, list[str]]:
    """完了・失敗（途中の応答つき）・停止の 3 ターンを持つ、セッション sess-old の会話。``client_id`` は作成元。"""
    key = husky_journal.new_chat_key()
    history.write_record(
        project, "husky", key, {"title": "元", "backend": "claude", "session_id": "sess-old", "client_id": client_id}
    )
    turns = [
        save_turn(
            project, "husky", key, prompt=text, reply=reply, outcome=outcome, at=datetime(2026, 12, 1, 10, minute)
        )
        for minute, (text, reply, outcome) in enumerate(
            [
                ("売上は？", "120 億円です", "completed"),
                ("失敗した依頼", "失敗前の応答", "failed"),
                ("内訳を", "途中まで", "stopped"),
            ]
        )
    ]
    return key, turns


def _husky_run(project: Path, key: str, commands) -> None:
    asyncio.run(
        husky_chat._chat(
            project,
            key,
            backend_name="claude",
            json_output=True,
            plugin_report=None,
            binds=None,
            commands=commands,
        )
    )


def _two_prompts(wire):
    return _commands(
        wire.seen("ready"),
        {"type": "prompt", "text": "続きを"},
        wire.seen("turn_completed", 1),
        {"type": "prompt", "text": "もう一つ"},
        wire.seen("turn_completed", 2),
        {"type": "close"},
    )


def _husky_report(project: Path) -> dict:
    run = max((project_logs(project) / "husky").glob("*-chat*"), key=lambda p: (p.stat().st_mtime_ns, p.name))
    return husky_doctor.inspect_run(project, run)


def test_husky_resumes_the_recorded_session_without_adding_the_history(harness):  # noqa: F811
    """AC-1: 端末内の目印が無くても、記録のセッションで再開し、過去の発言を添えない（Issue #387）。"""
    project, script, wire = harness
    key, _ = _husky_conversation(project)
    _husky_run(project, key, _two_prompts(wire))

    assert script.ctx.resume_session_id() == "sess-old"
    assert not any("120 億円です" in turn or "これまでの履歴" in turn for turn in script.turns)
    saved = [t["prompt"] for t in _husky_saved(project, key)]
    assert set(saved) == {"売上は？", "失敗した依頼", "内訳を", "続きを", "もう一つ"}
    steps = [step["event"] for step in _husky_report(project)["chat"]]
    assert "history_rebuild" not in steps and "history_prepared" not in steps
    assert not list(project.rglob("doggies-session.json"))


def test_husky_refuses_an_unreadable_history_before_opening_the_backend(harness, tmp_path):  # noqa: F811
    project, script, wire = harness
    key, _ = _husky_conversation(project)
    _break(project / husky_journal.HISTORY_RELDIR / f"{key}.jsonl")
    with pytest.raises(click.ClickException, match="読めない"):
        _husky_run(project, key, _commands({"type": "close"}))
    assert script.opened == 0 and script.turns == []
    record = history.read_record(project, "husky", key)
    assert record is not None and record["session_id"] == "sess-old"


@pytest.mark.parametrize("dog", ["husky", "doberman"])
def test_a_record_without_the_session_field_is_refused_instead_of_replaying_the_history(tmp_path, dog):
    """session_id が null の記録は分岐の直後、項目ごと無い記録は壊れている（履歴を貼り直さない。Issue #412）。"""
    key = husky_journal.new_chat_key()
    path = tmp_path / history.record_reldir(dog) / f"{key}.json"
    record = {"title": None, "backend": "claude", "session_id": None, "client_id": None}
    history.write_record(tmp_path, dog, key, record)
    assert history.read_record(tmp_path, dog, key)["session_id"] is None  # type: ignore[index]
    path.write_text(json.dumps({"title": "元", "backend": "claude", "client_id": None}))
    with pytest.raises(RuntimeError, match="invalid_chat_record"):
        history.read_record(tmp_path, dog, key)


def _tear(path: Path) -> bytes:
    """会話の履歴の末尾に改行の無い断片を足す（書き込みの中断。Issue #384）。足した後の中身を返す。"""
    path.write_bytes(path.read_bytes() + b'{"run_id": "tk1-')
    return path.read_bytes()


def test_husky_refuses_a_torn_history_before_the_provider_and_it_can_still_be_forked(harness, tmp_path, monkeypatch):  # noqa: F811,E501
    """PR #403: 末尾に断片がある会話へは送らない。Provider を呼ばず、元は変えず、確定した発言から分岐できる。"""
    project, script, wire = harness
    key, _ = _husky_conversation(project)
    path = project / husky_journal.HISTORY_RELDIR / f"{key}.jsonl"
    torn = _tear(path)
    with pytest.raises(click.ClickException, match="途中で切れている"):
        _husky_run(project, key, _commands({"type": "prompt", "text": "続きを"}, {"type": "close"}))
    assert script.opened == 0 and script.turns == [] and path.read_bytes() == torn
    refused = next(step for step in _husky_report(project)["chat"] if step["event"] == "history_rebuild_refused")
    assert refused["reason"] == history.HISTORY_TAIL_INCOMPLETE

    new = _husky_fork(project, monkeypatch, key)
    assert [t["reply"] for t in _husky_saved(project, new)] == ["120 億円です", "途中まで"]
    assert path.read_bytes() == torn


def test_husky_over_the_limit_is_not_sent(harness, tmp_path, monkeypatch):  # noqa: F811
    project, script, wire = harness
    monkeypatch.setattr(history, "LIMIT_BYTES", 100)
    key, _ = _husky_conversation(project)
    # 履歴を添えるのは、記録にセッションの無い会話（分岐した直後）だけ
    history.write_record(
        project, "husky", key, {"title": "元", "backend": "claude", "session_id": None, "client_id": CLIENT}
    )
    with pytest.raises(SystemExit):
        _husky_run(
            project,
            key,
            _commands(wire.seen("ready"), {"type": "prompt", "text": "続きを"}, wire.seen("turn_stopped")),
        )
    assert script.turns == []
    stopped = wire.events("turn_stopped")[0]
    assert stopped["outcome"] == "not_sent" and stopped["reason"] == history.HISTORY_TOO_LONG
    record = history.read_record(project, "husky", key)
    assert record is not None and record["session_id"] is None  # 記録は変えない


@pytest.mark.parametrize("when", ["turn", "open"])
def test_husky_points_to_a_fork_when_the_provider_lost_the_session(harness, when):  # noqa: F811
    """AC-2: 接続時・初回送信時に消失が判明したら、元の会話に残さず、wire の error で分岐を案内する（Issue #387）。"""
    project, script, wire = harness
    key, _ = _husky_conversation(project)
    saved = _husky_saved(project, key)
    lost = ResumeStateMissing(session_id="sess-old")
    if when == "turn":
        script.fail_turn = lost
    else:
        script.fail_open = lost
    for attempt in range(2):  # 開き直しても自動では作り直さない
        with pytest.raises(SystemExit):
            _husky_run(
                project, key, _commands({"type": "prompt", "text": "続きを"}, wire.seen("chat_ended", attempt + 1))
            )
        error = wire.events("error")[-1]
        assert error["fork_reason"] == "resume_state_missing" and f"fork-chat --from {key}" in error["message"]
        assert script.ctx.resume_session_id() == "sess-old"
        assert not any("これまでの履歴" in turn for turn in script.turns)
        assert _husky_saved(project, key) == saved  # 依頼は元の会話に残さない
        steps = _husky_report(project)["chat"]
        assert next(s for s in steps if s["event"] == "chat_fork_required")["fork_reason"] == "resume_state_missing"
    ended = wire.events("turn_stopped" if when == "turn" else "turn_rejected")
    assert ended and all((e.get("outcome") or e.get("stop_result")) == "not_sent" for e in ended)
    assert len(script.turns) == (2 if when == "turn" else 0)


def test_husky_does_not_treat_other_failures_as_a_lost_session(harness):  # noqa: F811
    """AC-2: 通信・認証・上限などの失敗は消失扱いせず、分岐を案内しない。"""
    project, script, wire = harness
    key, _ = _husky_conversation(project)
    script.fail_turn = RuntimeError("provider down")
    with pytest.raises(SystemExit):
        _husky_run(
            project,
            key,
            _commands(wire.seen("ready"), {"type": "prompt", "text": "続きを"}, wire.seen("chat_ended")),
        )
    assert "fork_reason" not in wire.events("error")[-1]
    assert "chat_fork_required" not in [s["event"] for s in _husky_report(project)["chat"]]


# --- Doberman ---------------------------------------------------------------------------------------


def _last_run(project: Path) -> Path:
    """同じ秒に開いた会話の RunLog は ``-chat-2`` のように番号が付く。最後に開いた会話のものを返す。"""
    return max((project_logs(project) / "doberman").glob("*-chat*"), key=lambda p: (p.stat().st_mtime_ns, p.name))


@pytest.mark.asyncio
async def test_doberman_resumes_the_recorded_session_without_adding_the_history(tmp_path, monkeypatch):
    """AC-1: 開き直しても記録のセッションで再開し、過去の発言を添えない。端末内の目印は作らない（Issue #387）。"""
    project = tmp_path / "project"
    project.mkdir()
    key = sk()
    _install_fakes(monkeypatch, backend=Backend())
    await doberman_chat.run(project, key, backend_name="claude", commands=commands(prompt("売上は？")))

    be = _install_fakes(monkeypatch, backend=Backend())
    await doberman_chat.run(project, key, backend_name="claude", commands=commands(prompt("次は？")))
    assert be.ctx is not None and be.ctx.resume_session_id() == "provider-id"
    assert "これまでの履歴" not in be.prompts[0] and "売上は？" not in be.prompts[0]
    assert {t["prompt"] for t in _saved(project, "doberman", key)} == {"売上は？", "次は？"}
    events = {e["event"] for e in doberman_doctor.inspect_run(project, _last_run(project))["events"]}
    assert "history_rebuild" not in events and "history_prepared" not in events
    assert not list(tmp_path.rglob("doggies-session.json"))


@pytest.mark.asyncio
async def test_doberman_refuses_an_unreadable_history(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    key = sk()
    _install_fakes(monkeypatch, backend=Backend())
    await doberman_chat.run(project, key, backend_name="claude", commands=commands(prompt("売上は？")))
    _break(project / history.history_reldir("doberman") / f"{key}.jsonl")
    be = _install_fakes(monkeypatch, backend=Backend())
    with pytest.raises(click.ClickException, match="読めない"):
        await doberman_chat.run(project, key, backend_name="claude", commands=commands())
    assert be.prompts == []
    refused = next(
        e
        for e in doberman_doctor.inspect_run(project, _last_run(project))["events"]
        if e["event"] == "history_rebuild_refused"
    )
    assert refused["reason"] == history.HISTORY_UNREADABLE


@pytest.mark.asyncio
async def test_doberman_refuses_a_torn_history_before_the_provider_and_it_can_still_be_forked(tmp_path, monkeypatch):
    """PR #403: 末尾に断片がある会話へは送らない。Provider を呼ばず、元は変えず、確定した発言から分岐できる。"""
    project = tmp_path / "project"
    project.mkdir()
    key = sk()
    _install_fakes(monkeypatch, backend=Backend())
    await doberman_chat.run(project, key, backend_name="claude", commands=commands(prompt("売上は？")))
    path = project / history.history_reldir("doberman") / f"{key}.jsonl"
    torn = _tear(path)
    be = _install_fakes(monkeypatch, backend=Backend())
    with pytest.raises(click.ClickException, match="途中で切れている"):
        await doberman_chat.run(project, key, backend_name="claude", commands=commands(prompt("続きを")))
    assert be.prompts == [] and be.ctx is None and path.read_bytes() == torn
    refused = next(
        e
        for e in doberman_doctor.inspect_run(project, _last_run(project))["events"]
        if e["event"] == "history_rebuild_refused"
    )
    assert refused["reason"] == history.HISTORY_TAIL_INCOMPLETE

    monkeypatch.setattr(history, "host_client_id", lambda warn: CLIENT)
    new = sk()
    conversations.run_fork(str(project), key, new, backend_name="claude", json_output=True)
    assert [t["prompt"] for t in _saved(project, "doberman", new)] == ["売上は？"]
    assert path.read_bytes() == torn


def test_husky_rebuilt_untitled_conversation_stays_untitled(harness, tmp_path, title_model):  # noqa: F811
    """履歴を添えて始めた既存の会話（分岐した直後）は新規ではないので、最初の依頼から題名を付けない（#174）。"""
    project, script, wire = harness
    key, _ = _husky_conversation(project)
    history.write_record(
        project, "husky", key, {"title": None, "backend": "claude", "session_id": None, "client_id": CLIENT}
    )
    _husky_run(project, key, _two_prompts(wire))

    assert "120 億円です" in script.turns[0]
    assert title_model.calls == []
    record = history.read_record(project, "husky", key)
    assert record is not None and record["title"] is None


class _MissingSession(Backend):
    """Provider がセッションを見つけられない（置き場の掃除など）。依頼は会話に入らない。"""

    async def turn(self, text):
        self.prompts.append(text)
        raise ResumeStateMissing(session_id="provider-id")


def _fork_required(project: Path) -> dict:
    events = doberman_doctor.inspect_run(project, _last_run(project))["events"]
    return next(e for e in events if e["event"] == "chat_fork_required")


@pytest.mark.asyncio
async def test_doberman_points_to_a_fork_when_the_provider_lost_the_session(tmp_path, monkeypatch):
    """AC-2: Provider がセッションを見つけられなければ、送り直さずに止めて分岐を案内する（Issue #387）。

    消失が判明した依頼は元の会話に残さない。開き直しても記録のセッションで再開を試し、自動では作り直さない。
    """
    project = tmp_path / "project"
    project.mkdir()
    key = sk()
    _install_fakes(monkeypatch, backend=Backend())
    await doberman_chat.run(project, key, backend_name="claude", commands=commands(prompt("売上は？")))
    saved = _saved(project, "doberman", key)

    for attempt in range(2):
        lost = _install_fakes(monkeypatch, backend=_MissingSession())
        with pytest.raises(history.ForkRequired, match=f"doberman fork-chat --from {key}") as caught:
            await doberman_chat.run(project, key, backend_name="claude", commands=commands(prompt("次は？")))
        assert caught.value.wire_payload == {"fork_reason": "resume_state_missing"}
        assert lost.ctx is not None and lost.ctx.resume_session_id() == "provider-id"
        assert len(lost.prompts) == 1 and "これまでの履歴" not in lost.prompts[0]  # 履歴は添えず、送り直さない
        assert _saved(project, "doberman", key) == saved, attempt  # 依頼は元の会話に残さない
        assert _fork_required(project)["fork_reason"] == "resume_state_missing"


class _MissingOnOpen(Backend):
    """Claude は開くときに ``No conversation found`` で止まる（実機で確認）。"""

    async def __aenter__(self):
        self.opened += 1
        raise ResumeStateMissing(session_id="provider-id")


@pytest.mark.asyncio
async def test_doberman_points_to_a_fork_when_the_session_is_lost_on_open(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    key = sk()
    _install_fakes(monkeypatch, backend=Backend())
    await doberman_chat.run(project, key, backend_name="claude", commands=commands(prompt("売上は？")))
    lost = _install_fakes(monkeypatch, backend=_MissingOnOpen())
    with pytest.raises(history.ForkRequired, match="続きが見つからなかった") as caught:
        await doberman_chat.run(project, key, backend_name="claude", commands=commands(prompt("次は？")))
    assert caught.value.fork_reason == "resume_state_missing"
    assert lost.prompts == [] and [t["prompt"] for t in _saved(project, "doberman", key)] == ["売上は？"]
    assert _fork_required(project).get("turn_key") is None  # 依頼を受ける前に判明した


# --- 会話の作成元（Issue #383） ----------------------------------------------------------------------


def test_client_id_is_made_once_and_kept(tmp_path):
    config = tmp_path / "config"
    first = history.client_id(config)
    assert history.CLIENT_ID.fullmatch(first)
    assert history.client_id(config) == first  # 再起動しても同じ
    assert [p.name for p in config.iterdir()] == [history.CLIENT_ID_FILE]  # 一時ファイルを残さない


def test_client_id_converges_when_started_together(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    config = tmp_path / "config"
    with ThreadPoolExecutor(8) as pool:
        ids = set(pool.map(lambda _: history.client_id(config), range(16)))
    assert len(ids) == 1
    assert [p.name for p in config.iterdir()] == [history.CLIENT_ID_FILE]


def test_broken_client_id_is_not_remade(tmp_path):
    config = tmp_path / "config"
    config.mkdir()
    (config / history.CLIENT_ID_FILE).write_text("", "ascii")  # 書き込み途中で止まった旧い形など
    with pytest.raises(ValueError, match="client_id_invalid"):
        history.client_id(config)
    assert (config / history.CLIENT_ID_FILE).read_text("ascii") == ""
    warnings: list[str] = []
    import doggies.paths

    original = doggies.paths.user_config_dir
    try:
        doggies.paths.user_config_dir = lambda home=None: config  # type: ignore[assignment]
        assert history.host_client_id(warnings.append) is None
    finally:
        doggies.paths.user_config_dir = original  # type: ignore[assignment]
    assert warnings and "client_id_invalid" in warnings[0]


def test_child_refuses_a_malformed_client_id():
    assert history.checked_client_id(None) is None and history.checked_client_id(CLIENT) == CLIENT
    with pytest.raises(click.ClickException):
        history.checked_client_id("../x")


def _origin(steps: list[dict]) -> dict:
    return next(step for step in steps if step["event"] == "chat_origin")


def test_husky_records_the_origin_only_on_new_conversations(harness, tmp_path):  # noqa: F811
    project, script, wire = harness
    key = husky_journal.new_chat_key()
    asyncio.run(
        husky_chat._chat(
            project,
            key,
            backend_name="claude",
            json_output=True,
            plugin_report=None,
            binds=None,
            commands=_two_prompts(wire),
            client_id=CLIENT,
        )
    )
    record = history.read_record(project, "husky", key)
    # 送信・題名の保存で記録を書き直しても作成元は消えない
    assert record is not None and record["client_id"] == CLIENT and record["session_id"] == "sess-1"
    origin = _origin(_husky_report(project)["chat"])
    assert (origin["client_id"], origin["origin_client"]) == ("available", "recorded")
    assert CLIENT not in json.dumps(_husky_report(project), ensure_ascii=False)

    # 作成元の無い旧会話には、開いた端末の ID を付けない。元のまま続けず、分岐を案内して止める
    old, _ = _husky_conversation(project, client_id=None)
    before = history.read_record(project, "husky", old)
    with pytest.raises(click.ClickException, match=f"fork-chat --from {old}"):
        _husky_run(project, old, _commands({"type": "close"}))
    assert history.read_record(project, "husky", old) == before
    steps = _husky_report(project)["chat"]
    origin = _origin(steps)
    assert (origin["client_id"], origin["origin_client"], origin["fork_reason"]) == (
        "available",
        "absent",
        history.ORIGIN_ABSENT,
    )


@pytest.mark.asyncio
async def test_doberman_records_the_origin_only_on_new_conversations(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    key = sk()
    _install_fakes(monkeypatch, backend=Backend())
    await doberman_chat.run(
        project, key, backend_name="claude", commands=commands(prompt("売上は？")), client_id=CLIENT
    )
    record = history.read_record(project, "doberman", key)
    assert record is not None and record["client_id"] == CLIENT and record["session_id"] is not None
    events = doberman_doctor.inspect_run(project, _last_run(project))["events"]
    origin = next(e for e in events if e["event"] == "chat_origin")
    assert (origin["client_id"], origin["origin_client"]) == ("available", "recorded")

    # ID を受け取れなかった端末でも新しい会話はできる。作成元の無い会話は開いても付かず、元のまま続けずに止める
    old = sk()
    _install_fakes(monkeypatch, backend=Backend())
    await doberman_chat.run(project, old, backend_name="claude", commands=commands(prompt("売上は？")), client_id=None)
    before = history.read_record(project, "doberman", old)
    assert before is not None and before["client_id"] is None
    be = _install_fakes(monkeypatch, backend=Backend())
    with pytest.raises(click.ClickException, match=f"doberman fork-chat --from {old}"):
        await doberman_chat.run(project, old, backend_name="claude", commands=commands(prompt("次は？")))
    assert not be.prompts and history.read_record(project, "doberman", old) == before
    events = doberman_doctor.inspect_run(project, _last_run(project))["events"]
    origin = next(e for e in events if e["event"] == "chat_origin")
    assert (origin["client_id"], origin["origin_client"]) == ("available", "absent")


# --- 続けるか分けるか・分岐（Issue #383） ------------------------------------------------------------

OTHER = "fedcba9876543210fedcba9876543210"


@pytest.mark.parametrize(
    ("record", "client", "backend", "expected"),
    [
        (None, CLIENT, "claude", None),  # 新しい会話
        ({}, None, "claude", None),
        ({"client_id": CLIENT, "backend": "claude"}, CLIENT, "claude", None),
        ({"backend": "claude"}, CLIENT, "claude", history.ORIGIN_ABSENT),  # 旧会話
        ({"backend": "claude"}, None, "claude", history.ORIGIN_ABSENT),  # 欠けた同士を一致と扱わない
        ({"client_id": CLIENT, "backend": "claude"}, None, "claude", history.CLIENT_UNAVAILABLE),
        ({"client_id": CLIENT, "backend": "claude"}, OTHER, "claude", history.OTHER_CLIENT),  # 別PC・別OSユーザー
        ({"client_id": CLIENT, "backend": "claude"}, CLIENT, "codex", history.OTHER_PROVIDER),
    ],
)
def test_fork_reason(record, client, backend, expected):
    assert history.fork_reason(record, client=client, backend=backend) == expected


def _husky_open(project: Path, key: str, wire, text: str, done: int) -> None:
    asyncio.run(
        husky_chat._chat(
            project,
            key,
            backend_name="claude",
            json_output=True,
            plugin_report=None,
            binds=None,
            commands=_commands(
                wire.seen("ready"),
                {"type": "prompt", "text": text},
                wire.seen("turn_completed", done),
                {"type": "close"},
            ),
            client_id=CLIENT,
        )
    )


def _husky_fork(project: Path, monkeypatch, source: str, key: str | None = None) -> str:
    """``husky fork-chat`` の本体を呼ぶ。この端末の ID は CLIENT。"""
    monkeypatch.setattr(history, "host_client_id", lambda warn: CLIENT)
    key = key or husky_journal.new_chat_key()
    chat_fork.run_fork_chat(str(project), source=source, chat_key=key, backend_name="claude", json_output=True)
    return key


def _husky_fork_refused(project: Path, monkeypatch, capsys, source: str, key: str) -> str:
    """分岐が止まったときの、利用者に返した文言。"""
    capsys.readouterr()
    with pytest.raises(SystemExit):
        _husky_fork(project, monkeypatch, source, key)
    return json.loads(capsys.readouterr().out.splitlines()[-1])["payload"]["message"]


def _fork_run(project: Path, dog: str) -> Path:
    return max((project_logs(project) / dog).glob("*-fork-chat*"), key=lambda p: (p.stat().st_mtime_ns, p.name))


def _husky_fork_failure(project: Path) -> dict:
    """``fork-chat`` が分岐の手順の前で止まった理由（RunLog の ``error``）。"""
    steps = husky_doctor.inspect_run(project, _fork_run(project, "husky"))["chat_records"]
    return next(step for step in steps if "kind" in step)


def test_husky_fork_chain_reopens_without_its_ancestors(harness, tmp_path, monkeypatch):  # noqa: F811
    """AC-5: A→B→C と分岐し、各分岐の最初の依頼にだけ履歴を添える。A・B を消しても C は自分のセッションで続く。"""
    project, script, wire = harness
    a, _ = _husky_conversation(project)
    a_before = (history.read_record(project, "husky", a), _husky_saved(project, a))

    b = _husky_fork(project, monkeypatch, a)
    record = history.read_record(project, "husky", b)
    assert record is not None and record["client_id"] == CLIENT and record["title"] == "元"
    assert record["session_id"] is None and record["backend"] == "claude"
    forked = next(s for s in husky_doctor.inspect_run(project, _fork_run(project, "husky"))["chat"])
    assert (forked["event"], forked["source_key"], forked["turn_count"]) == ("chat_forked", a, 2)
    assert script.opened == 0  # 分岐は LLM を開かない

    # 開くのは今の chat --chat-key。確定した発言を話者・順序つきで最初の依頼に 1 度だけ添える。失敗したターンは除く
    _husky_open(project, b, wire, "B の依頼", 1)
    first = script.turns[-1]
    assert first.count("120 億円です") == 1 and "途中で停止した" in first
    assert "失敗した依頼" not in first and "失敗前の応答" not in first  # 失敗は成功として分岐に渡さない
    assert script.ctx.resume_session_id() is None
    steps = _husky_report(project)["chat"]
    assert next(s for s in steps if s["event"] == "history_rebuild")["reason"] == history.NO_SESSION
    assert _origin(steps)["continuation"] == "resume"
    # 元の会話は変えない
    assert (history.read_record(project, "husky", a), _husky_saved(project, a)) == a_before

    c = _husky_fork(project, monkeypatch, b)
    _husky_open(project, c, wire, "C の依頼", 2)
    assert script.turns[-1].count("120 億円です") == 1 and script.turns[-1].count("B の依頼") == 1

    c_first = script.turns[-1]
    # A の発言 → B の依頼 → 今の依頼の順
    assert c_first.index("売上は？") < c_first.index("内訳を") < c_first.index("B の依頼")
    assert c_first.index("B の依頼") < c_first.index("# 依頼\nC の依頼")

    saved_conversations.run_delete_chat(str(project), "husky", chat_key=a, json_output=False)
    saved_conversations.run_delete_chat(str(project), "husky", chat_key=b, json_output=False)
    c_session = history.read_record(project, "husky", c)["session_id"]  # type: ignore[index]
    _husky_open(project, c, wire, "D の依頼", 3)
    assert script.ctx.resume_session_id() == c_session  # 以後は通常の再開。履歴は添えない
    assert "これまでの履歴" not in script.turns[-1] and "120 億円です" not in script.turns[-1]
    steps = _husky_report(project)["chat"]
    origin = _origin(steps)
    assert origin["continuation"] == "resume" and "fork_reason" not in origin
    assert "history_rebuild" not in [s["event"] for s in steps]


@pytest.mark.parametrize(
    ("client", "backend", "reason"),
    [
        ("fedcba9876543210fedcba9876543210", "claude", history.OTHER_CLIENT),  # 本人の別PC・別OSユーザー
        (None, "claude", history.CLIENT_UNAVAILABLE),
        (CLIENT, "codex", history.OTHER_PROVIDER),  # 別の Provider で続けたいときも分岐
    ],
)
def test_husky_does_not_append_to_a_conversation_it_would_fork(harness, client, backend, reason):  # noqa: F811
    """元のまま続けられない会話には何も送らず、記録も変えず、理由と fork-chat を案内する（CLI でも同じ判定）。"""
    project, script, _wire = harness
    a, turns = _husky_conversation(project)
    before = history.read_record(project, "husky", a)
    with pytest.raises(
        history.ForkRequired, match=f"doggies husky fork-chat --from {a} --backend {backend}"
    ) as refused:
        asyncio.run(
            husky_chat._chat(
                project,
                a,
                backend_name=backend,
                json_output=True,
                plugin_report=None,
                binds=None,
                commands=_commands({"type": "close"}),
                client_id=client,
            )
        )
    assert not script.turns and history.read_record(project, "husky", a) == before
    assert [t["run_id"] for t in _husky_saved(project, a)] == turns
    assert refused.value.wire_payload == {"fork_reason": reason}  # Desktop はこの名前で分岐の操作を出す
    steps = _husky_report(project)["chat"]
    assert (_origin(steps)["continuation"], _origin(steps)["fork_reason"]) == ("fork", reason)


def test_the_wire_error_names_why_the_conversation_must_fork(tmp_path, monkeypatch, capsys):
    """CLI の --json は止めた理由の名前を error に載せる（Desktop が読む）。文には分岐のコマンドが入る。"""
    from click.testing import CliRunner

    from doggies.cli import cli

    project = tmp_path / "project"
    project.mkdir()
    key = husky_journal.new_chat_key()
    history.write_record(
        project, "husky", key, {"title": None, "backend": "claude", "session_id": None, "client_id": OTHER}
    )

    def refuse(*_args, **_kwargs):
        raise history.ForkRequired("別の端末の会話", history.OTHER_CLIENT)

    monkeypatch.setattr(husky_chat, "run_chat", refuse)
    result = CliRunner().invoke(
        cli, ["husky", "chat", str(project), "--chat-key", key, "--backend", "claude", "--json"]
    )
    error = next(json.loads(line) for line in result.output.splitlines() if '"event": "error"' in line)
    assert result.exit_code == 1
    assert error["payload"] == {"message": "別の端末の会話", "fork_reason": history.OTHER_CLIENT}


def test_husky_fork_refuses_a_broken_history_and_leaves_nothing(harness, monkeypatch, capsys):  # noqa: F811
    """AC-6: 元の履歴が読めなければ、新しい会話の記録もターンも作らない。"""
    project, script, _ = harness
    a, _ = _husky_conversation(project)
    _break(project / husky_journal.HISTORY_RELDIR / f"{a}.jsonl")
    names = _husky_files(project)
    b = husky_journal.new_chat_key()
    assert "読めない" in _husky_fork_refused(project, monkeypatch, capsys, a, b)
    assert history.read_record(project, "husky", b) is None
    assert _husky_files(project) == names and script.opened == 0
    refused = next(s for s in husky_doctor.inspect_run(project, _fork_run(project, "husky"))["chat"])
    assert (refused["event"], refused["reason"], refused["source_key"]) == (
        "chat_fork_refused",
        history.HISTORY_UNREADABLE,
        a,
    )


def test_husky_fork_discards_copied_turns_when_the_record_cannot_be_written(harness, monkeypatch, capsys):  # noqa: F811
    """AC-6: 分岐の作成途中で失敗したら、書いたターンを消して記録を作らない（欠けた会話を残さない）。"""
    project, _, _ = harness
    a, _ = _husky_conversation(project)
    names = _husky_files(project)

    def failing(*args, **kw):
        raise OSError("disk full")

    monkeypatch.setattr(history, "write_record", failing)
    b = husky_journal.new_chat_key()
    assert "新しい会話を作れませんでした" in _husky_fork_refused(project, monkeypatch, capsys, a, b)
    assert _husky_files(project) == names
    assert history.read_record(project, "husky", b) is None
    refused = husky_doctor.inspect_run(project, _fork_run(project, "husky"))["chat"][0]
    assert refused["reason"] == history.FORK_WRITE_FAILED


def test_husky_fork_refuses_a_missing_source(harness, monkeypatch, capsys):  # noqa: F811
    project, script, _ = harness
    b = husky_journal.new_chat_key()
    assert "分岐元" in _husky_fork_refused(project, monkeypatch, capsys, husky_journal.new_chat_key(), b)
    assert history.read_record(project, "husky", b) is None
    assert script.opened == 0


@pytest.mark.parametrize("dog", ["husky", "doberman"])
def test_fork_refuses_a_source_with_only_failed_turns(dog, tmp_path, monkeypatch):
    """Issue #412: 確定した発言が無い会話からは、一覧に出ない会話を作らずに止める。元の会話は変えない。"""
    project = tmp_path / "project"
    project.mkdir()
    source = f"sk1-{'a' * 32}"
    key = f"sk1-{'b' * 32}"
    record = {"title": None, "backend": "claude", "session_id": "s", "client_id": None}
    history.write_record(project, dog, source, record)
    row = {"run_id": f"tk1-{'c' * 32}", "at": "2026-01-01T00:00:00+09:00", "outcome": "failed", "prompt": "p"}
    row["reply"] = ""
    history.append_turn(project, dog, source, row)
    before = sorted(p.name for p in (project / history.history_reldir(dog)).iterdir())
    with RunLog(cwd=project, dog=dog, run_kind="fork-chat") as log:
        with pytest.raises(click.ClickException, match="引き継げる発言が無い"):
            history.fork(log, project, dog=dog, key=key, source=source, backend="claude", client=CLIENT)
    assert history.read_record(project, dog, key) is None
    assert sorted(p.name for p in (project / history.history_reldir(dog)).iterdir()) == before
    events = [json.loads(line) for line in (_fork_run(project, dog) / "events.jsonl").read_text().splitlines()]
    refused = next(e["payload"] for e in events if e["event"] == "chat_fork_refused")
    assert (refused["reason"], refused["discarded"]) == (history.FORK_SOURCE_EMPTY, 0)


def test_husky_fork_refuses_an_existing_target_the_source_itself_or_a_busy_source(harness, monkeypatch, capsys):  # noqa: F811
    """分岐先は新しい会話だけ。元の会話が使用中（実行中・削除中）なら、部分的なコピーを避けて止める。"""
    project, _, _ = harness
    a, _ = _husky_conversation(project)
    b, _ = _husky_conversation(project)
    b_turns = _husky_saved(project, b)
    assert "chat_record_exists" in _husky_fork_refused(project, monkeypatch, capsys, a, b)
    assert _husky_saved(project, b) == b_turns
    assert "fork_into_source" in _husky_fork_refused(project, monkeypatch, capsys, a, a)
    c = husky_journal.new_chat_key()
    with acquire_session_lock(project, a, dog="husky"):
        _husky_fork_refused(project, monkeypatch, capsys, a, c)
    assert history.read_record(project, "husky", c) is None
    assert _husky_fork_failure(project)["kind"] == "SessionBusy"


@pytest.mark.asyncio
async def test_doberman_judges_but_keeps_continuing_and_forks_a_chain(tmp_path, monkeypatch):
    """両犬で同じ判定。別の端末の会話へは追記せず、分岐して続ける。A→B→C は祖先なしで再開できる。"""
    project = tmp_path / "project"
    project.mkdir()
    a = sk()
    _install_fakes(monkeypatch, backend=Backend())
    await doberman_chat.run(project, a, backend_name="claude", commands=commands(prompt("売上は？")), client_id=CLIENT)

    _install_fakes(monkeypatch, backend=Backend())
    await doberman_chat.run(project, a, backend_name="claude", commands=commands(prompt("次は？")))
    # 別の端末では元の会話へ送らずに止め、分岐を案内する
    be = _install_fakes(monkeypatch, backend=Backend())
    with pytest.raises(click.ClickException, match=f"doberman fork-chat --from {a}"):
        await doberman_chat.run(project, a, backend_name="claude", commands=commands(prompt("別PC")), client_id=OTHER)
    assert not be.prompts
    events = doberman_doctor.inspect_run(project, _last_run(project))["events"]
    origin = next(e for e in events if e["event"] == "chat_origin")
    assert (origin["continuation"], origin["fork_reason"]) == ("fork", history.OTHER_CLIENT)
    assert OTHER not in json.dumps(events, ensure_ascii=False)
    a_turns = _saved(project, "doberman", a)
    a_record = history.read_record(project, "doberman", a)

    monkeypatch.setattr(history, "host_client_id", lambda warn: OTHER)
    b, c = sk(), sk()
    conversations.run_fork(str(project), a, b, backend_name="claude", json_output=True)
    events = {e["event"]: e for e in doberman_doctor.inspect_run(project, _fork_run(project, "doberman"))["events"]}
    assert events["chat_forked"]["source_key"] == a and events["chat_forked"]["turn_count"] == 2
    record = history.read_record(project, "doberman", b)
    assert record is not None and record["client_id"] == OTHER and record["session_id"] is None

    be = _install_fakes(monkeypatch, backend=Backend())
    await doberman_chat.run(
        project,
        b,
        backend_name="claude",
        commands=commands(prompt("B の依頼")),
        client_id=OTHER,
        require_existing=True,
    )
    assert be.ctx is not None and be.ctx.resume_session_id() is None
    assert be.prompts[0].count("利用者\n売上は？") == 1 and be.prompts[0].count("利用者\n次は？") == 1
    events = {e["event"]: e for e in doberman_doctor.inspect_run(project, _last_run(project))["events"]}
    assert events["history_rebuild"]["reason"] == history.NO_SESSION
    assert _saved(project, "doberman", a) == a_turns and history.read_record(project, "doberman", a) == a_record

    conversations.run_fork(str(project), b, c, backend_name="claude", json_output=True)
    _install_fakes(monkeypatch, backend=Backend())
    await doberman_chat.run(project, c, backend_name="claude", commands=commands(prompt("C の依頼")), client_id=OTHER)
    conversations.run_delete(str(project), a, json_output=False)
    conversations.run_delete(str(project), b, json_output=False)
    be = _install_fakes(monkeypatch, backend=Backend())
    await doberman_chat.run(project, c, backend_name="claude", commands=commands(prompt("D の依頼")), client_id=OTHER)
    # 分岐の最初の依頼の後は通常の再開。元の会話を消しても、履歴は添えない
    assert be.ctx is not None and be.ctx.resume_session_id() == "provider-id"
    assert "これまでの履歴" not in be.prompts[0]
    events = {e["event"]: e for e in doberman_doctor.inspect_run(project, _last_run(project))["events"]}
    assert events["chat_origin"]["continuation"] == "resume"
    assert "history_rebuild" not in events


def test_doberman_fork_refuses_a_busy_source_and_names_why(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    a, b = sk(), sk()
    history.write_record(
        project, "doberman", a, {"title": None, "backend": "claude", "session_id": None, "client_id": None}
    )
    monkeypatch.setattr(history, "host_client_id", lambda warn: CLIENT)
    with acquire_session_lock(project, a, dog="doberman"), pytest.raises(RuntimeError):
        conversations.run_fork(str(project), a, b, backend_name="claude", json_output=True)
    assert history.read_record(project, "doberman", b) is None
    report = doberman_doctor.inspect_run(project, _fork_run(project, "doberman"))
    failed = next(e for e in report["events"] if e["event"] == "conversation_fork_failed")
    assert failed["kind"] == "SessionBusy" and report["failures"]


def _descending_uuid4():
    """新しく払い出す鍵が、払い出すたびに小さくなる（ランダムな鍵の偶然に頼らない）。"""
    counter = itertools.count(2**127, -1)
    return lambda: uuid.UUID(int=next(counter))


def _same_second(project: Path, dog: str, key: str) -> None:
    """同じ秒に保存した 2 ターン（訂正前・訂正後）を持つ会話。"""
    history.write_record(project, dog, key, {"title": None, "backend": "claude", "session_id": "s", "client_id": None})
    at = datetime(2026, 12, 20, 10, 0)
    save_turn(project, dog, key, prompt="訂正前", reply="r1", at=at)
    save_turn(project, dog, key, prompt="訂正後", reply="r2", at=at)


@pytest.mark.parametrize("dog", ["husky", "doberman"])
def test_fork_keeps_the_order_of_turns_saved_in_the_same_second(tmp_path, monkeypatch, dog):
    """分岐のコピーは元の並びのまま。新しい鍵の大小や時刻で並べ替えない。"""
    a, b = "sk1-" + "a" * 32, "sk1-" + "b" * 32
    _same_second(tmp_path, dog, a)
    monkeypatch.setattr(history, "uuid4", _descending_uuid4())
    history.fork(_Log(), tmp_path, dog=dog, key=b, source=a, backend="claude", client=CLIENT)  # type: ignore[arg-type]
    copied = _saved(tmp_path, dog, b)
    assert [t["prompt"] for t in copied] == ["訂正前", "訂正後"]
    # 共通の項目だけを、新しい鍵で写す（犬の項目・セッションは持ち込まない、Issue #412）
    assert all(set(t) == set(history.TURN_FIELDS) for t in copied)
    assert {t["run_id"] for t in copied}.isdisjoint(t["run_id"] for t in _saved(tmp_path, dog, a))


def test_husky_fork_refuses_a_target_that_already_has_turns(harness, monkeypatch, capsys):  # noqa: F811
    """記録が無くても分岐先の鍵にターンが残っていれば（中断した分岐の再試行など）、混ぜずに止める。消さない。"""
    project, _, _ = harness
    a, _ = _husky_conversation(project)
    b = husky_journal.new_chat_key()
    save_turn(project, "husky", b, prompt="訂正前")
    before = (_husky_saved(project, a), _husky_saved(project, b))
    assert "fork_target_has_turns" in _husky_fork_refused(project, monkeypatch, capsys, a, b)
    assert (_husky_saved(project, a), _husky_saved(project, b)) == before
    assert history.read_record(project, "husky", b) is None
    assert _husky_fork_failure(project)["reason"] == "fork_target_has_turns"


def test_doberman_fork_refuses_a_target_that_already_has_turns(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    a, b = sk(), sk()
    _same_second(project, "doberman", a)
    save_turn(project, "doberman", b, prompt="訂正前")
    before = (_saved(project, "doberman", a), _saved(project, "doberman", b))
    monkeypatch.setattr(history, "host_client_id", lambda warn: CLIENT)
    with pytest.raises(ValueError, match="fork_target_has_turns"):
        conversations.run_fork(str(project), a, b, backend_name="claude", json_output=True)
    assert (_saved(project, "doberman", a), _saved(project, "doberman", b)) == before
    assert history.read_record(project, "doberman", b) is None
    report = doberman_doctor.inspect_run(project, _fork_run(project, "doberman"))
    failed = next(e for e in report["events"] if e["event"] == "conversation_fork_failed")
    assert failed["reason"] == "fork_target_has_turns"


def test_fork_chat_tells_the_provider_to_open_with(harness, tmp_path, monkeypatch, capsys):  # noqa: F811
    """既定と違う Provider で分岐したら、案内のコマンドにもその Provider を付ける（そのまま打てば開ける）。"""
    project, _, _ = harness
    a, _ = _husky_conversation(project)
    monkeypatch.setattr(history, "host_client_id", lambda warn: CLIENT)
    b = husky_journal.new_chat_key()
    chat_fork.run_fork_chat(str(project), source=a, chat_key=b, backend_name="codex")
    assert f"doggies husky chat --chat-key {b} --backend codex" in capsys.readouterr().out

    dproject = tmp_path / "dproject"
    dproject.mkdir()
    c, d = sk(), sk()
    history.write_record(
        dproject, "doberman", c, {"title": None, "backend": "claude", "session_id": None, "client_id": None}
    )
    turn = {"run_id": f"tk1-{'d' * 32}", "at": "2026-01-01T00:00:00+09:00", "outcome": "completed", "prompt": "p"}
    history.append_turn(dproject, "doberman", c, turn | {"reply": "r"})
    conversations.run_fork(str(dproject), c, d, backend_name="codex", json_output=False)
    assert f"doggies doberman chat --chat-key {d} --backend codex" in capsys.readouterr().out
    record = history.read_record(dproject, "doberman", d)
    assert record is not None and record["backend"] == "codex"


def test_period_turns_deduplicates_forks_with_new_keys(tmp_path):
    project, other = tmp_path / "project", tmp_path / "other"
    project.mkdir()
    other.mkdir()
    source, fork = (f"sk1-{n:032x}" for n in (1, 2))
    first = datetime(2026, 12, 1, 0, 0)
    last = datetime(2026, 12, 2, 23, 59, 59)
    history.write_record(project, "husky", source, RECORD)
    save_turn(other, "husky", source, at=first, prompt="他案件")
    save_turn(project, "husky", source, at=first - timedelta(seconds=1))
    save_turn(project, "husky", source, at=first, prompt="開始")
    save_turn(project, "husky", source, at=last, prompt="終了", outcome="stopped")
    with RunLog(project, dog="husky", run_kind="fork-chat") as log:
        history.fork(log, project, dog="husky", source=source, key=fork, backend="claude", client=CLIENT)
    save_turn(project, "husky", fork, at=last, prompt="分岐後", outcome="failed")
    save_turn(project, "husky", fork, at=last + timedelta(seconds=1))
    save_turn(project, "doberman", source, at=first, prompt="開始")
    rows = list(history.period_turns(project, first.date(), last.date()))
    assert [(dog, key, row["prompt"]) for dog, key, row in rows] == [
        ("husky", source, "開始"),
        ("husky", source, "終了"),
        ("husky", fork, "分岐後"),
        ("doberman", source, "開始"),
    ]
    with pytest.raises(ValueError, match="invalid_period"):
        list(history.period_turns(project, last.date(), first.date()))
    tail = project / history.history_reldir("husky") / history.history_name(fork)
    with tail.open("ab") as stream:
        stream.write(b"{")
    with pytest.raises(history.HistoryError) as error:
        list(history.period_turns(project, first.date(), last.date()))
    assert error.value.reason == history.HISTORY_TAIL_INCOMPLETE
