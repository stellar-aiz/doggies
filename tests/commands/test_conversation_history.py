"""発言履歴から会話を続ける（Issue #371）。

会話の正本は案件内の発言履歴で、Provider のセッションはこの端末のキャッシュ。会話用フォルダの目印が記録と
保存済みのターンの集合に合えばそのセッションで続け、合わなければ（無い・古い）確定した発言を最初の依頼にだけ添えて
新しいセッションを始める。読めない履歴・長すぎる履歴では送らない。実 LLM は fake backend に置き換える。
"""

from __future__ import annotations

import asyncio
import itertools
import json
import uuid
from datetime import datetime
from pathlib import Path

import click
import pytest

from doggies.commands import conversation_history as history
from doggies.commands.doberman import chat as doberman_chat
from doggies.commands.doberman import conversations
from doggies.commands.doberman.chat_lock import acquire_chat_lock as doberman_acquire_chat_lock
from doggies.commands.doberman import doctor as doberman_doctor
from doggies.commands.doberman import journal as doberman_journal
from doggies.commands.husky import chat as husky_chat
from doggies.commands.husky import chat_delete
from doggies.commands.husky import doctor as husky_doctor
from doggies.commands.husky import journal as husky_journal
from doggies.commands.husky.chat_lock import acquire_chat_lock
from tests.commands.doberman_helpers import _install_fakes
from doggies.services.llm.backend import ResumeStateMissing
from tests.commands.test_doberman_chat import Backend, commands, prompt, sk
from tests.commands.test_husky_chat import _commands, harness, title_model  # noqa: F401 — pytest fixtures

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


def _mark(folder: Path, session_id: str, turn_keys: set[str]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    history.remember(folder, backend="claude", session_id=session_id, turn_keys=turn_keys)


def test_reason_follows_the_marker(tmp_path):
    folder = tmp_path / "folder"
    keys = {"tk1-a", "tk1-b", "tk1-c"}
    args = {"backend": "claude", "session_id": "s1", "turn_keys": keys}
    assert history.rebuild_reason(folder, backend="claude", session_id=None, turn_keys=set()) is None
    assert history.rebuild_reason(folder, backend="claude", session_id=None, turn_keys=keys) == "no_session"
    assert history.rebuild_reason(None, **args) is None  # 檻の外は記録のセッションで続ける
    assert history.rebuild_reason(folder, **args) == history.LOCAL_SESSION_MISSING
    _mark(folder, "s1", {"tk1-a", "tk1-b"})
    assert history.rebuild_reason(folder, **args) == history.LOCAL_SESSION_STALE  # 別の端末で 1 ターン進んだ
    _mark(folder, "s1", {"tk1-a", "tk1-d", "tk1-c"})
    # 件数も最後のターンも同じでも、途中が入れ替わった（A→B→C と A→D→C）なら続けない
    assert history.rebuild_reason(folder, **args) == history.LOCAL_SESSION_STALE
    _mark(folder, "s2", keys)
    assert history.rebuild_reason(folder, **args) == history.LOCAL_SESSION_STALE  # 別の端末のセッション
    _mark(folder, "s1", keys)
    assert history.rebuild_reason(folder, **args) is None
    assert [p.name for p in folder.iterdir()] == [history.MARKER]
    assert history.forget(folder) is True and history.forget(folder) is False
    assert history.rebuild_reason(folder, **args) == history.LOCAL_SESSION_MISSING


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


def _husky_saved(project: Path, key: str) -> list[dict]:
    return husky_journal.read_history(project, key)[0]


def _husky_files(project: Path) -> set[str]:
    return {path.name for path in (project / husky_journal.HISTORY_RELDIR).glob("*")}


def _break(path: Path) -> None:
    """会話の履歴の先頭に改行済みの壊れた行を入れる（途中の破損。Issue #384）。"""
    path.write_bytes(b"{\n" + path.read_bytes())


def _husky_conversation(project: Path, client_id: str | None = CLIENT) -> tuple[str, list[str]]:
    """完了・失敗（応答が空）・停止の 3 ターンを持つ、セッション sess-old の会話。``client_id`` は作成元。"""
    key = husky_journal.new_chat_key()
    husky_journal.write_chat_record(
        project, chat_key=key, session_id="sess-old", title="元", backend="claude", client_id=client_id
    )
    turns = []
    for minute, (text, reply, stopped) in enumerate(
        [("売上は？", "120 億円です", False), ("失敗した依頼", "", False), ("内訳を", "途中まで", True)]
    ):
        turn = husky_journal.new_turn_key()
        husky_journal.write_turn(
            project,
            run_id=turn,
            prompt=text,
            reply=reply,
            session_id="sess-old",
            resume_session_id="sess-old",
            chat_key=key,
            stopped=stopped,
            now=datetime(2026, 12, 1, 10, minute),
        )
        turns.append(turn)
    return key, turns


def _husky_run(project: Path, key: str, commands, folder: Path) -> None:
    asyncio.run(
        husky_chat._chat(
            project,
            key,
            backend_name="claude",
            json_output=True,
            plugin_report=None,
            binds=None,
            commands=commands,
            conversation_folder=folder,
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
    run = max((project / ".doggies/logs/husky").glob("*-chat*"), key=lambda p: (p.stat().st_mtime_ns, p.name))
    return husky_doctor.inspect_run(project, run)


@pytest.mark.parametrize("marker", ["missing", "stale"])
def test_husky_rebuilds_from_the_history_once_when_this_machine_has_no_session(harness, tmp_path, marker):  # noqa: F811
    project, script, wire = harness
    key, turns = _husky_conversation(project)
    folder = tmp_path / "folder"
    folder.mkdir()  # 会話用フォルダは檻が用意する
    if marker == "stale":  # 別の端末で会話が進んだ
        _mark(folder, "sess-old", {turns[0]})
    _husky_run(project, key, _two_prompts(wire), folder)

    assert script.ctx.resume_session_id() is None  # 記録のセッションでは再開しない
    first, second = script.turns
    assert "# この会話のこれまでの履歴" in first and "120 億円です" in first and "途中で停止した" in first
    assert "失敗した依頼" not in first and first.index("途中まで") < first.index("# 依頼\n続きを")
    assert "120 億円です" not in second
    record = husky_journal.read_chat_record(project, key)
    assert record is not None and record["session_id"] == "sess-1" and record["title"] == "元"
    saved = [t["prompt"] for t in _husky_saved(project, key)]
    # 保存するのは入力だけ（同じ秒のターンは記録の並びが決まらないので集合で比べる）
    assert set(saved) == {"売上は？", "失敗した依頼", "内訳を", "続きを", "もう一つ"}
    written = json.loads((folder / history.MARKER).read_text("utf-8"))
    assert {k: written[k] for k in ("backend", "session_id", "turn_count")} == {
        "backend": "claude",
        "session_id": "sess-1",
        "turn_count": 5,
    }
    known = set(husky_journal.history(project, key)[0])
    assert history.rebuild_reason(folder, backend="claude", session_id="sess-1", turn_keys=known) is None
    steps = _husky_report(project)["chat"]
    rebuild = next(step for step in steps if step["event"] == "history_rebuild")
    assert rebuild["reason"] == f"local_session_{marker}"
    assert [step["event"] for step in steps].count("history_prepared") == 1
    assert "120 億円" not in json.dumps(steps, ensure_ascii=False)


def test_husky_keeps_the_session_this_machine_knows(harness, tmp_path):  # noqa: F811
    project, script, wire = harness
    key, turns = _husky_conversation(project)
    folder = tmp_path / "folder"
    _mark(folder, "sess-old", set(turns))
    _husky_run(project, key, _two_prompts(wire), folder)

    assert script.ctx.resume_session_id() == "sess-old"
    assert not any("120 億円です" in turn for turn in script.turns)
    assert "history_rebuild" not in [step["event"] for step in _husky_report(project)["chat"]]


def test_husky_refuses_an_unreadable_history_before_opening_the_backend(harness, tmp_path):  # noqa: F811
    project, script, wire = harness
    key, _ = _husky_conversation(project)
    _break(project / husky_journal.HISTORY_RELDIR / f"{key}.jsonl")
    with pytest.raises(click.ClickException, match="読めない"):
        _husky_run(project, key, _commands({"type": "close"}), tmp_path / "folder")
    assert script.opened == 0 and script.turns == []
    record = husky_journal.read_chat_record(project, key)
    assert record is not None and record["session_id"] == "sess-old"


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
        _husky_run(project, key, _commands({"type": "prompt", "text": "続きを"}, {"type": "close"}), tmp_path / "f")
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
    with pytest.raises(SystemExit):
        _husky_run(
            project,
            key,
            _commands(wire.seen("ready"), {"type": "prompt", "text": "続きを"}, wire.seen("turn_stopped")),
            tmp_path / "folder",
        )
    assert script.turns == []
    stopped = wire.events("turn_stopped")[0]
    assert stopped["outcome"] == "not_sent" and stopped["reason"] == history.HISTORY_TOO_LONG
    record = husky_journal.read_chat_record(project, key)
    assert record is not None and record["session_id"] == "sess-old"  # 記録は変えない


# --- Doberman ---------------------------------------------------------------------------------------


def _last_run(project: Path) -> Path:
    """同じ秒に開いた会話の RunLog は ``-chat-2`` のように番号が付く。最後に開いた会話のものを返す。"""
    return max((project / ".doggies/logs/doberman").glob("*-chat*"), key=lambda p: (p.stat().st_mtime_ns, p.name))


@pytest.mark.asyncio
async def test_doberman_reuses_the_local_session_and_rebuilds_without_it(tmp_path, monkeypatch, finished):
    project, folder = tmp_path / "project", tmp_path / "folder"
    project.mkdir()
    folder.mkdir()
    key = sk()
    be = _install_fakes(monkeypatch, backend=Backend())
    await doberman_chat.run(
        project, key, backend_name="claude", commands=commands(prompt("売上は？")), conversation_folder=folder
    )
    marker = json.loads((folder / history.MARKER).read_text("utf-8"))
    assert marker["session_id"] == "provider-id"

    # 同じ端末: 目印が合うのでセッションで続け、履歴は添えない
    be = _install_fakes(monkeypatch, backend=Backend())
    await doberman_chat.run(
        project, key, backend_name="claude", commands=commands(prompt("次は？")), conversation_folder=folder
    )
    assert be.ctx is not None and be.ctx.resume_session_id() == "provider-id"
    assert "これまでの履歴" not in be.prompts[0]

    # 片付け・別の端末: 目印が無いので履歴から再構築する
    (folder / history.MARKER).unlink()
    be = _install_fakes(monkeypatch, backend=Backend())
    await doberman_chat.run(
        project,
        key,
        backend_name="claude",
        commands=commands(prompt("続きを"), finished(3), prompt("もう一つ")),
        conversation_folder=folder,
    )
    assert be.ctx is not None and be.ctx.resume_session_id() is None
    first, second = be.prompts
    # 同じ秒のターンは記録の並びが決まらないので、2 件とも 1 回ずつ入っていることだけを見る
    assert "利用者\n売上は？" in first and "利用者\n次は？" in first and "## 3." not in first
    assert "これまでの履歴" not in second
    assert {t["prompt"] for t in doberman_journal.turns_of(project, key)} == {
        "売上は？",
        "次は？",
        "続きを",
        "もう一つ",
    }
    events = {e["event"]: e for e in doberman_doctor.inspect_run(project, _last_run(project))["events"]}
    assert events["history_rebuild"]["reason"] == history.LOCAL_SESSION_MISSING
    assert events["history_rebuild"]["turn_count"] == 2
    assert "history_prepared" in events


@pytest.mark.asyncio
async def test_doberman_refuses_an_unreadable_history(tmp_path, monkeypatch):
    project, folder = tmp_path / "project", tmp_path / "folder"
    project.mkdir()
    folder.mkdir()
    key = sk()
    _install_fakes(monkeypatch, backend=Backend())
    await doberman_chat.run(project, key, backend_name="claude", commands=commands(prompt("売上は？")))
    _break(project / doberman_journal.HISTORY_RELDIR / f"{key}.jsonl")
    be = _install_fakes(monkeypatch, backend=Backend())
    with pytest.raises(click.ClickException, match="読めない"):
        await doberman_chat.run(project, key, backend_name="claude", commands=commands(), conversation_folder=folder)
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
    path = project / doberman_journal.HISTORY_RELDIR / f"{key}.jsonl"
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
    assert [t["prompt"] for t in doberman_journal.turns_of(project, new)] == ["売上は？"]
    assert path.read_bytes() == torn


def test_husky_rebuilt_untitled_conversation_stays_untitled(harness, tmp_path, title_model):  # noqa: F811
    """再構築した既存の会話は新規ではないので、最初の依頼から題名を付けない（#174）。"""
    project, script, wire = harness
    key, _ = _husky_conversation(project)
    husky_journal.write_chat_record(
        project, chat_key=key, session_id="sess-old", title=None, backend="claude", client_id=CLIENT
    )
    folder = tmp_path / "folder"
    folder.mkdir()
    _husky_run(project, key, _two_prompts(wire), folder)

    assert "120 億円です" in script.turns[0]
    assert title_model.calls == []
    record = husky_journal.read_chat_record(project, key)
    assert record is not None and record["title"] is None


class _MissingSession(Backend):
    """Provider がセッションを見つけられない（置き場の掃除など）。依頼は会話に入らない。"""

    async def turn(self, text):
        self.prompts.append(text)
        raise ResumeStateMissing(session_id="provider-id")


@pytest.mark.asyncio
async def test_doberman_forgets_a_session_the_provider_lost_and_rebuilds_next_time(tmp_path, monkeypatch):
    """目印が合っていても Provider がセッションを見つけられなければ、送り直さずに止め、目印を消す。

    次に開くと履歴から一度だけ再構築する。目印を書き直さないので、同じ失敗を繰り返さない。
    """
    project, folder = tmp_path / "project", tmp_path / "folder"
    project.mkdir()
    folder.mkdir()
    key = sk()
    _install_fakes(monkeypatch, backend=Backend())
    await doberman_chat.run(
        project, key, backend_name="claude", commands=commands(prompt("売上は？")), conversation_folder=folder
    )
    assert (folder / history.MARKER).exists()

    lost = _install_fakes(monkeypatch, backend=_MissingSession())
    with pytest.raises(click.ClickException, match="これまでの発言から続き"):
        await doberman_chat.run(
            project, key, backend_name="claude", commands=commands(prompt("次は？")), conversation_folder=folder
        )
    assert len(lost.prompts) == 1  # 1 回だけ渡し、送り直さない
    assert not (folder / history.MARKER).exists()
    forgotten = next(
        e
        for e in doberman_doctor.inspect_run(project, _last_run(project))["events"]
        if e["event"] == "local_session_forgotten"
    )
    assert forgotten["reason"] == "resume_state_missing"

    be = _install_fakes(monkeypatch, backend=Backend())
    await doberman_chat.run(
        project, key, backend_name="claude", commands=commands(prompt("続きを")), conversation_folder=folder
    )
    assert be.ctx is not None and be.ctx.resume_session_id() is None
    assert "利用者\n売上は？" in be.prompts[0]
    assert (folder / history.MARKER).exists()


class _MissingOnOpen(Backend):
    """Claude は開くときに ``No conversation found`` で止まる（実機で確認）。"""

    async def __aenter__(self):
        self.opened += 1
        raise ResumeStateMissing(session_id="provider-id")


@pytest.mark.asyncio
async def test_doberman_forgets_a_session_lost_before_the_first_turn(tmp_path, monkeypatch):
    project, folder = tmp_path / "project", tmp_path / "folder"
    project.mkdir()
    folder.mkdir()
    key = sk()
    _install_fakes(monkeypatch, backend=Backend())
    await doberman_chat.run(
        project, key, backend_name="claude", commands=commands(prompt("売上は？")), conversation_folder=folder
    )
    lost = _install_fakes(monkeypatch, backend=_MissingOnOpen())
    with pytest.raises(click.ClickException, match="これまでの発言から続き"):
        await doberman_chat.run(
            project, key, backend_name="claude", commands=commands(prompt("次は？")), conversation_folder=folder
        )
    assert lost.prompts == [] and not (folder / history.MARKER).exists()
    events = [e["event"] for e in doberman_doctor.inspect_run(project, _last_run(project))["events"]]
    assert events.count("local_session_forgotten") == 1

    be = _install_fakes(monkeypatch, backend=Backend())
    await doberman_chat.run(
        project, key, backend_name="claude", commands=commands(prompt("続きを")), conversation_folder=folder
    )
    assert be.ctx is not None and be.ctx.resume_session_id() is None
    assert "利用者\n売上は？" in be.prompts[0] and "次は？" not in be.prompts[0]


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
            conversation_folder=tmp_path / "folder",
            client_id=CLIENT,
        )
    )
    record = husky_journal.read_chat_record(project, key)
    # 送信・題名の保存で記録を書き直しても作成元は消えない
    assert record is not None and record["client_id"] == CLIENT and record["session_id"] == "sess-1"
    origin = _origin(_husky_report(project)["chat"])
    assert (origin["client_id"], origin["origin_client"]) == ("available", "recorded")
    assert CLIENT not in json.dumps(_husky_report(project), ensure_ascii=False)

    # 作成元の無い旧会話には、開いた端末の ID を付けない。元のまま続けず、分岐を案内して止める
    old, _ = _husky_conversation(project, client_id=None)
    before = husky_journal.read_chat_record(project, old)
    with pytest.raises(click.ClickException, match=f"fork-chat --from {old}"):
        _husky_run(project, old, _commands({"type": "close"}), tmp_path / "old")
    assert husky_journal.read_chat_record(project, old) == before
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
    record = doberman_chat.records.read(project, key)
    assert record is not None and record["client_id"] == CLIENT and record["sent"] is True
    events = doberman_doctor.inspect_run(project, _last_run(project))["events"]
    origin = next(e for e in events if e["event"] == "chat_origin")
    assert (origin["client_id"], origin["origin_client"]) == ("available", "recorded")

    # ID を受け取れなかった端末でも新しい会話はできる。作成元の無い会話は開いても付かず、元のまま続けずに止める
    old = sk()
    _install_fakes(monkeypatch, backend=Backend())
    await doberman_chat.run(project, old, backend_name="claude", commands=commands(prompt("売上は？")), client_id=None)
    before = doberman_chat.records.read(project, old)
    assert before is not None and "client_id" not in before
    be = _install_fakes(monkeypatch, backend=Backend())
    with pytest.raises(click.ClickException, match=f"doberman fork-chat --from {old}"):
        await doberman_chat.run(project, old, backend_name="claude", commands=commands(prompt("次は？")))
    assert not be.prompts and doberman_chat.records.read(project, old) == before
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


def _husky_open(project: Path, key: str, wire, folder: Path, text: str, done: int) -> None:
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
            conversation_folder=folder,
            client_id=CLIENT,
        )
    )


def _husky_fork(project: Path, monkeypatch, source: str, key: str | None = None) -> str:
    """``husky fork-chat`` の本体を呼ぶ。この端末の ID は CLIENT。"""
    monkeypatch.setattr(history, "host_client_id", lambda warn: CLIENT)
    key = key or husky_journal.new_chat_key()
    chat_delete.run_fork_chat(str(project), source=source, chat_key=key, backend_name="claude", json_output=True)
    return key


def _husky_fork_refused(project: Path, monkeypatch, capsys, source: str, key: str) -> str:
    """分岐が止まったときの、利用者に返した文言。"""
    capsys.readouterr()
    with pytest.raises(SystemExit):
        _husky_fork(project, monkeypatch, source, key)
    return json.loads(capsys.readouterr().out.splitlines()[-1])["payload"]["message"]


def _fork_run(project: Path, dog: str) -> Path:
    return max((project / f".doggies/logs/{dog}").glob("*-fork-chat*"), key=lambda p: (p.stat().st_mtime_ns, p.name))


def _husky_fork_failure(project: Path) -> dict:
    """``fork-chat`` が分岐の手順の前で止まった理由（RunLog の ``error``）。"""
    steps = husky_doctor.inspect_run(project, _fork_run(project, "husky"))["chat_records"]
    return next(step for step in steps if "kind" in step)


def test_husky_fork_chain_reopens_without_its_ancestors(harness, tmp_path, monkeypatch):  # noqa: F811
    """AC-5: A→B→C と分岐し、A・B と端末のフォルダを消しても C は欠けも重複もなく再構築できる。"""
    project, script, wire = harness
    a, _ = _husky_conversation(project)
    a_before = (husky_journal.read_chat_record(project, a), _husky_saved(project, a))

    b = _husky_fork(project, monkeypatch, a)
    record = husky_journal.read_chat_record(project, b)
    assert record is not None and record["client_id"] == CLIENT and record["title"] == "元"
    assert record["session_id"] is None and record["backend"] == "claude"
    forked = next(s for s in husky_doctor.inspect_run(project, _fork_run(project, "husky"))["chat"])
    assert (forked["event"], forked["source_key"], forked["turn_count"]) == ("chat_forked", a, 2)
    assert script.opened == 0  # 分岐は LLM を開かない

    # 開くのは今の chat --chat-key。確定した発言を話者・順序つきで最初の依頼に 1 度だけ添える。失敗したターンは除く
    _husky_open(project, b, wire, tmp_path / "b", "B の依頼", 1)
    first = script.turns[-1]
    assert first.count("120 億円です") == 1 and "途中で停止した" in first and "失敗した依頼" not in first
    assert script.ctx.resume_session_id() is None
    steps = _husky_report(project)["chat"]
    assert next(s for s in steps if s["event"] == "history_rebuild")["reason"] == history.NO_SESSION
    assert _origin(steps)["continuation"] == "resume"
    # 元の会話は変えない
    assert (husky_journal.read_chat_record(project, a), _husky_saved(project, a)) == a_before

    c = _husky_fork(project, monkeypatch, b)
    _husky_open(project, c, wire, tmp_path / "c", "C の依頼", 2)
    assert script.turns[-1].count("120 億円です") == 1 and script.turns[-1].count("B の依頼") == 1

    chat_delete.delete_chat(project, a)
    chat_delete.delete_chat(project, b)
    folder = tmp_path / "c-again"  # 端末のフォルダも無い
    folder.mkdir()
    _husky_open(project, c, wire, folder, "D の依頼", 3)
    rebuilt = script.turns[-1]
    for text in ("120 億円です", "途中まで", "B の依頼", "C の依頼"):
        assert rebuilt.count(text) == 1, text
    # A の発言 → B・C の依頼 → 今の依頼の順。B と C の依頼は同じ秒に保存されうるので、その 2 つの間の順は問わない
    a_end = rebuilt.index("内訳を")
    b_c = [rebuilt.index("B の依頼"), rebuilt.index("C の依頼")]
    assert rebuilt.index("売上は？") < a_end < min(b_c) and max(b_c) < rebuilt.index("# 依頼\nD の依頼")
    steps = _husky_report(project)["chat"]
    origin = _origin(steps)
    assert origin["continuation"] == "resume" and "fork_reason" not in origin
    assert next(s for s in steps if s["event"] == "history_rebuild")["reason"] == history.LOCAL_SESSION_MISSING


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
    before = husky_journal.read_chat_record(project, a)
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
    assert not script.turns and husky_journal.read_chat_record(project, a) == before
    assert husky_journal.history(project, a)[0] == set(turns)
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
    husky_journal.write_chat_record(
        project, chat_key=key, session_id=None, title=None, backend="claude", client_id=OTHER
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
    assert husky_journal.read_chat_record(project, b) is None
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

    monkeypatch.setattr(husky_journal, "write_chat_record", failing)
    b = husky_journal.new_chat_key()
    assert "新しい会話を作れませんでした" in _husky_fork_refused(project, monkeypatch, capsys, a, b)
    assert _husky_files(project) == names
    assert husky_journal.read_chat_record(project, b) is None
    refused = husky_doctor.inspect_run(project, _fork_run(project, "husky"))["chat"][0]
    assert refused["reason"] == history.FORK_WRITE_FAILED


def test_husky_fork_refuses_a_missing_or_deleting_source(harness, monkeypatch, capsys):  # noqa: F811
    project, script, _ = harness
    a, _ = _husky_conversation(project)
    record = husky_journal.read_chat_record(project, a)
    assert record is not None
    husky_journal.publish_document(project, husky_journal.SESSIONS_RELDIR, f"{a}.json", {**record, "deleting": True})
    for source in (a, husky_journal.new_chat_key()):
        b = husky_journal.new_chat_key()
        assert "分岐元" in _husky_fork_refused(project, monkeypatch, capsys, source, b)
        assert husky_journal.read_chat_record(project, b) is None
    assert script.opened == 0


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
    with acquire_chat_lock(project, a):
        _husky_fork_refused(project, monkeypatch, capsys, a, c)
    assert husky_journal.read_chat_record(project, c) is None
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
    a_turns = doberman_journal.turns_of(project, a)
    a_record = doberman_chat.records.read(project, a)

    monkeypatch.setattr(history, "host_client_id", lambda warn: OTHER)
    b, c = sk(), sk()
    conversations.run_fork(str(project), a, b, backend_name="claude", json_output=True)
    events = {e["event"]: e for e in doberman_doctor.inspect_run(project, _fork_run(project, "doberman"))["events"]}
    assert events["chat_forked"]["source_key"] == a and events["chat_forked"]["turn_count"] == 2
    record = doberman_chat.records.read(project, b)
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
    assert doberman_journal.turns_of(project, a) == a_turns and doberman_chat.records.read(project, a) == a_record

    conversations.run_fork(str(project), b, c, backend_name="claude", json_output=True)
    _install_fakes(monkeypatch, backend=Backend())
    await doberman_chat.run(project, c, backend_name="claude", commands=commands(prompt("C の依頼")), client_id=OTHER)
    conversations.delete(project, a)
    conversations.delete(project, b)
    folder = tmp_path / "c-again"
    folder.mkdir()
    be = _install_fakes(monkeypatch, backend=Backend())
    await doberman_chat.run(
        project,
        c,
        backend_name="claude",
        commands=commands(prompt("D の依頼")),
        client_id=OTHER,
        conversation_folder=folder,
    )
    rebuilt = be.prompts[0]
    for text in ("利用者\n売上は？", "利用者\n次は？", "利用者\nB の依頼", "利用者\nC の依頼"):
        assert rebuilt.count(text) == 1, text
    assert "D の依頼" in rebuilt
    events = {e["event"]: e for e in doberman_doctor.inspect_run(project, _last_run(project))["events"]}
    assert events["chat_origin"]["continuation"] == "resume"
    assert events["history_rebuild"]["reason"] == history.LOCAL_SESSION_MISSING


def test_doberman_fork_refuses_a_busy_source_and_names_why(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    a, b = sk(), sk()
    doberman_chat.records.write(
        project, {"version": 1, "session_key": a, "backend": "claude", "session_id": None, "sent": False}
    )
    monkeypatch.setattr(history, "host_client_id", lambda warn: CLIENT)
    with doberman_acquire_chat_lock(project, a), pytest.raises(RuntimeError):
        conversations.run_fork(str(project), a, b, backend_name="claude", json_output=True)
    assert doberman_chat.records.read(project, b) is None
    report = doberman_doctor.inspect_run(project, _fork_run(project, "doberman"))
    failed = next(e for e in report["events"] if e["event"] == "conversation_fork_failed")
    assert failed["kind"] == "SessionBusy" and report["failures"]


def _descending_uuid4():
    """新しく払い出す鍵が、払い出すたびに小さくなる（ランダムな鍵の偶然に頼らない）。"""
    counter = itertools.count(2**127, -1)
    return lambda: uuid.UUID(int=next(counter))


_SAME_SECOND = (
    history.SourceTurn(key="tk1-a", prompt="訂正前", reply="r1", at="2026-12-20T10:00:00"),
    history.SourceTurn(key="tk1-b", prompt="訂正後", reply="r2", at="2026-12-20T10:00:00"),
)


def test_husky_fork_keeps_the_order_of_turns_saved_in_the_same_second(harness, monkeypatch):  # noqa: F811
    project, _, _ = harness
    monkeypatch.setattr(husky_journal, "uuid4", _descending_uuid4())
    key = husky_journal.new_chat_key()
    husky_journal.copy_turns(project, key, _SAME_SECOND, [])
    assert [t.prompt for t in husky_journal.history(project, key)[1]] == ["訂正前", "訂正後"]
    assert [t["prompt"] for t in _husky_saved(project, key)] == ["訂正前", "訂正後"]


def test_doberman_fork_keeps_the_order_of_turns_saved_in_the_same_second(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setattr(doberman_journal, "uuid4", _descending_uuid4())
    key = sk()
    doberman_journal.copy_turns(project, key, _SAME_SECOND, [])
    assert [t.prompt for t in doberman_journal.history(project, key)[1]] == ["訂正前", "訂正後"]


def test_husky_fork_refuses_a_target_that_already_has_turns(harness, monkeypatch, capsys):  # noqa: F811
    """記録が無くても分岐先の鍵にターンが残っていれば（中断した分岐の再試行など）、混ぜずに止める。消さない。"""
    project, _, _ = harness
    a, _ = _husky_conversation(project)
    b = husky_journal.new_chat_key()
    husky_journal.copy_turns(project, b, _SAME_SECOND, [])
    before = (_husky_saved(project, a), _husky_saved(project, b))
    assert "fork_target_has_turns" in _husky_fork_refused(project, monkeypatch, capsys, a, b)
    assert (_husky_saved(project, a), _husky_saved(project, b)) == before
    assert husky_journal.read_chat_record(project, b) is None
    assert _husky_fork_failure(project)["reason"] == "fork_target_has_turns"


def test_doberman_fork_refuses_a_target_that_already_has_turns(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    a, b = sk(), sk()
    doberman_chat.records.write(
        project, {"version": 1, "session_key": a, "backend": "claude", "session_id": None, "sent": False}
    )
    doberman_journal.copy_turns(project, a, _SAME_SECOND[:1], [])
    doberman_journal.copy_turns(project, b, _SAME_SECOND, [])
    before = (doberman_journal.turns_of(project, a), doberman_journal.turns_of(project, b))
    monkeypatch.setattr(history, "host_client_id", lambda warn: CLIENT)
    with pytest.raises(ValueError, match="fork_target_has_turns"):
        conversations.run_fork(str(project), a, b, backend_name="claude", json_output=True)
    assert (doberman_journal.turns_of(project, a), doberman_journal.turns_of(project, b)) == before
    assert doberman_chat.records.read(project, b) is None
    report = doberman_doctor.inspect_run(project, _fork_run(project, "doberman"))
    failed = next(e for e in report["events"] if e["event"] == "conversation_fork_failed")
    assert failed["reason"] == "fork_target_has_turns"


def test_fork_chat_tells_the_provider_to_open_with(harness, tmp_path, monkeypatch, capsys):  # noqa: F811
    """既定と違う Provider で分岐したら、案内のコマンドにもその Provider を付ける（そのまま打てば開ける）。"""
    project, _, _ = harness
    a, _ = _husky_conversation(project)
    monkeypatch.setattr(history, "host_client_id", lambda warn: CLIENT)
    b = husky_journal.new_chat_key()
    chat_delete.run_fork_chat(str(project), source=a, chat_key=b, backend_name="codex")
    assert f"doggies husky chat --chat-key {b} --backend codex" in capsys.readouterr().out

    dproject = tmp_path / "dproject"
    dproject.mkdir()
    c, d = sk(), sk()
    doberman_chat.records.write(
        dproject, {"version": 1, "session_key": c, "backend": "claude", "session_id": None, "sent": False}
    )
    conversations.run_fork(str(dproject), c, d, backend_name="codex", json_output=False)
    assert f"doggies doberman chat --chat-key {d} --backend codex" in capsys.readouterr().out
    record = doberman_chat.records.read(dproject, d)
    assert record is not None and record["backend"] == "codex"
