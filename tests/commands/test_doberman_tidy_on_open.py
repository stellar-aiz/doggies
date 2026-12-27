"""開いたときの整理の提案（#3735）。

文字数上限を超えた版ごとに 1 回、整理の会話を割り当てる。最初のターンは無人で、利用者が返事をするまで書き込みを拒む。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from doggies.services.runlog_paths import project_logs
from doggies.commands.doberman import chat, context_proposals, doctor, procedures
from doggies.commands.doberman.context_mcp import DobermanTools
from doggies.commands.doberman.minutes_ledger import MINUTES_RELDIR
from doggies.commands.session_lock import acquire_session_lock
from doggies.services.runlog import RunLog
from tests.commands.doberman_helpers import waiting_key, _install_fakes
from tests.commands.test_doberman_chat import Backend, commands, prompt

_TIDY = procedures.TIDY_KEY_CONTEXT.splitlines()[0]


def _context(project: Path, charter: int, stakeholders: int = 0) -> Path:
    context = project / "0_KeyContext"
    context.mkdir(parents=True, exist_ok=True)
    (context / "charter.md").write_text("あ" * charter, encoding="utf-8")
    (context / "stakeholders.md").write_text("い" * stakeholders, encoding="utf-8")
    return project


def _minutes(project: Path, name: str, text: str = "議事\n") -> None:
    folder = project / MINUTES_RELDIR
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(text, encoding="utf-8")


def _tidy_key(result: dict) -> str | None:
    return (result.get("tidy_start") or {}).get("chat_key")


# 整理の会話を作った端末で返事をする（Issue #383。別の端末の会話は分岐になる）
_HERE = "c" * 32


def _assigned(result: dict) -> str:
    key = _tidy_key(result)
    assert key is not None
    return key


def test_assigned_once_per_version(tmp_path: Path):
    """AC-1・AC-2: 文字数上限を超えた版で 1 回だけ割り当て、書き換えてなお超えれば作り直す。上限以下なら作らない。"""
    _context(tmp_path, 4001, 1000)
    first = context_proposals.plan(tmp_path)
    assert first["status"] == "none"  # AC-3: 台帳を作る初回でも割り当てる
    key = _assigned(first)
    assert first["tidy_start"]["text"] == context_proposals.TIDY_PROMPT
    context_proposals.tidy_turn(tmp_path, key)
    context_proposals.tidy_proposed(tmp_path, key)
    again = context_proposals.plan(tmp_path)
    assert _tidy_key(again) is None and waiting_key(again, "tidy") == key
    assert waiting_key(context_proposals.sniff_status(tmp_path), "tidy") == key

    _context(tmp_path, 4002, 1000)
    rewritten = context_proposals.plan(tmp_path)
    assert _tidy_key(rewritten) not in (None, key)
    assert waiting_key(rewritten, "tidy") is None  # 新しい版にはまだ出し終えていない

    _context(tmp_path, 3000, 1000)
    within = context_proposals.plan(tmp_path)
    assert _tidy_key(within) is None and waiting_key(within, "tidy") is None


def test_start_returns_key_context_in_sniff_shape(tmp_path: Path):
    """#224 AC-3: 開いたときの判定は、sniff の ``key_context`` と同じ形・同じ数の字数を返す。

    全件を数え直さずに出すため。台帳を作る初回・自動反映が要るときのどちらでも載る。
    """
    from doggies.commands.doberman.context_files import key_context_size

    _context(tmp_path, 4001, 1000)
    first = context_proposals.plan(tmp_path)
    assert first["status"] == "none" and _tidy_key(first)
    assert first["key_context"] == key_context_size(tmp_path)
    assert first["key_context"]["total"] == 5001 and first["key_context"]["over"] is True

    _context(tmp_path, 3000)
    _minutes(tmp_path, "20261201_1000_定例.md")
    checking = context_proposals.plan(tmp_path)
    assert checking["status"] == "due"
    assert checking["key_context"] == key_context_size(tmp_path)
    assert checking["key_context"]["total"] == 3000 and checking["key_context"]["over"] is False


def test_unfinished_assignment_is_retried_without_a_cap(tmp_path: Path):
    """#249 AC-7: 出し終えなかった割り当ては、判定のたびに割り当て直す（回数の上限なし）。

    最初のターンが始まる前の判定には同じ会話を答え直す（Issue #315 AC-4。起動の途中に判定が重なっても失わない）。
    始まったのに出し終えなかった会話は、新しい会話に替える。
    """
    _context(tmp_path, 6000)
    keys = [_assigned(context_proposals.plan(tmp_path)) for _ in range(3)]
    assert len(set(keys)) == 1
    context_proposals.tidy_turn(tmp_path, keys[0])  # 始まったが、出し終えなかった
    assert _assigned(context_proposals.plan(tmp_path)) != keys[0]


def test_automatic_reflection_comes_first(tmp_path: Path):
    """AC-3、Issue #312: 新しい議事録の自動反映が要る間は作らない（反映した後の版で決める）。理由を RunLog に残す。"""
    _minutes(tmp_path, "20261201_old.md")
    _context(tmp_path, 6000, 10)
    assert _tidy_key(context_proposals.plan(tmp_path))  # 基準の登録だけ。反映は要らない
    path = tmp_path / context_proposals.DIRECTORY / context_proposals.NAME
    state = json.loads(path.read_text(encoding="utf-8"))
    state["arrivals"].pop("tidy")
    path.write_text(json.dumps(state), encoding="utf-8")

    _minutes(tmp_path, "20261202_new.md", "新しい議事\n")
    with RunLog(cwd=tmp_path, dog="doberman", run_kind="patrol-due") as log:
        started = context_proposals.plan(tmp_path)
    assert started["status"] == "due" and _tidy_key(started) is None
    checks = [e for e in doctor.inspect_run(tmp_path, log.dir)["events"] if e["event"] == "context_tidy_check"]
    assert [e["outcome"] for e in checks] == ["reflect_due"]


def test_waiting_tidy_does_not_hold_back_the_reflection(tmp_path: Path):
    """Issue #312 AC-8: 返事待ちの整理案があっても、新しい議事録の自動反映は要ると判定する。"""
    _context(tmp_path, 6000, 10)
    key = _assigned(context_proposals.plan(tmp_path))
    context_proposals.tidy_turn(tmp_path, key)
    context_proposals.tidy_proposed(tmp_path, key)
    _minutes(tmp_path, "20261202_new.md", "新しい議事\n")
    planned = context_proposals.plan(tmp_path)
    assert planned["status"] == "due" and waiting_key(planned, "tidy") == key
    assert context_proposals.reflect_due(tmp_path) is True


def test_write_denied_until_the_first_answer(tmp_path: Path):
    """AC-11: 返事の前は書く命令を拒み、RunLog に残す。返事のターンの後は書ける。"""
    _context(tmp_path, 6000)
    key = _assigned(context_proposals.plan(tmp_path))
    assert context_proposals.tidy_turn(tmp_path, key) == "opening"
    tools = DobermanTools(tmp_path, key)
    current = tools.call("context_file", {"command": "read", "path": "charter.md"})
    assert current["ok"]
    with RunLog(cwd=tmp_path, dog="doberman", run_kind="chat") as log:
        write = {"command": "write", "path": "charter.md", "expected": current["version"], "text": "短く\n"}
        assert tools.call("context_file", write)["reason"] == "tidy_read_only"
        memory = {"command": "write", "name": "progress", "description": "進捗", "body": "記録"}
        assert tools.call("memory", memory)["reason"] == "tidy_read_only"
    assert (tmp_path / "0_KeyContext/charter.md").read_text(encoding="utf-8") == "あ" * 6000
    raw = (log.dir / "events.jsonl").read_text(encoding="utf-8").splitlines()
    denied = [json.loads(line)["payload"]["tool"] for line in raw if '"context_tidy_write_denied"' in line]
    assert denied == ["context_file", "memory"]
    assert {e["event"] for e in doctor.inspect_run(tmp_path, log.dir)["events"]} >= {"context_tidy_write_denied"}

    assert context_proposals.tidy_turn(tmp_path, key) == "answer"
    assert tools.call("context_file", write)["ok"]
    assert context_proposals.restriction(tmp_path, key) is None


def test_deleted_chat_is_not_recreated(tmp_path: Path):
    """AC-12: 整理の会話を消したら、同じ版では作り直さず、提案も表示しない。"""
    _context(tmp_path, 6000)
    key = _assigned(context_proposals.plan(tmp_path))
    context_proposals.tidy_turn(tmp_path, key)
    context_proposals.tidy_proposed(tmp_path, key)
    context_proposals.forget_chat(tmp_path, key)  # 会話を消すと conversations が呼ぶ
    again = context_proposals.plan(tmp_path)
    assert _tidy_key(again) is None and waiting_key(again, "tidy") is None


def test_check_outcomes_are_logged_for_doctor(tmp_path: Path):
    """AC-9: 作った・作らなかった理由が RunLog に残り、doctor doberman が写す。"""
    _context(tmp_path, 6000)
    with RunLog(cwd=tmp_path, dog="doberman", run_kind="context-proposal-check") as log:
        key = _assigned(context_proposals.plan(tmp_path))
        context_proposals.tidy_turn(tmp_path, key)
        context_proposals.tidy_proposed(tmp_path, key)
        context_proposals.plan(tmp_path)
    entries = doctor.inspect_run(tmp_path, log.dir)["events"]
    checks = [e for e in entries if e["event"] == "context_tidy_check"]
    assert [e["outcome"] for e in checks] == ["assigned", "already_proposed"]  # 同じ版に出し終えた
    assert checks[0]["chat_key"] == key and checks[0]["total"] == 6000 and checks[0]["limit"] == 5000
    assert [e["role"] for e in entries if e["event"] == "context_tidy_turn"] == ["opening"]
    proposed = [(e["outcome"], e["chat_key"]) for e in entries if e["event"] == "context_tidy_proposed"]
    assert proposed == [("proposed", key)]


@pytest.mark.asyncio
async def test_usage_counts_only_the_reply_to_an_automatic_proposal(tmp_path, monkeypatch):
    from doggies.commands.usage import iter_events

    _context(tmp_path, 6000)
    key = _assigned(context_proposals.plan(tmp_path))
    _install_fakes(monkeypatch, backend=Backend())
    for question in (context_proposals.TIDY_PROMPT, "それで進めて"):
        await chat.run(
            tmp_path,
            key,
            backend_name="claude",
            commands=commands(prompt(question)),
            client_id=_HERE,
            usage_alias="試験",
        )
    (row,) = iter_events(tmp_path)
    assert (row["feature"], row["mode"]) == ("chat", "manual")


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["claude", "codex"])
async def test_opening_turn_is_read_only_and_marks_the_proposal(tmp_path, monkeypatch, provider):
    """AC-4: 最初のターンは整理の手順つきで、実行環境を渡さない。終えたら「整理の提案があります」になる。"""
    _context(tmp_path, 6000)
    key = _assigned(context_proposals.plan(tmp_path))
    backend = Backend()
    _install_fakes(monkeypatch, backend=backend)
    await chat.run(
        tmp_path, key, backend_name=provider, commands=commands(prompt(context_proposals.TIDY_PROMPT)), client_id=_HERE
    )
    assert backend.ctx is not None and backend.ctx.without_execution_environment()
    assert _TIDY in backend.prompts[0]
    assert waiting_key(context_proposals.sniff_status(tmp_path), "tidy") == key
    run = next((project_logs(tmp_path) / "doberman").glob("*-chat"))
    sizes = [e for e in doctor.inspect_run(tmp_path, run)["events"] if e["event"] == "key_context_size"]
    assert sizes[0]["procedure"] == "tidy"

    await chat.run(
        tmp_path,
        key,
        backend_name=provider,
        commands=commands(prompt("それで進めて")),
        require_existing=True,
        client_id=_HERE,
    )
    assert waiting_key(context_proposals.sniff_status(tmp_path), "tidy") is None  # 返事をしたら取り下げる
    assert context_proposals.restriction(tmp_path, key) is None


def test_waiting_lists_each_kind_with_its_consent(tmp_path: Path):
    """返事待ちの一覧に並ぶのは整理（reply）だけ（Issue #312）。記録は arrivals の 1 か所にある。"""
    _context(tmp_path, 6000)
    key = _assigned(context_proposals.plan(tmp_path))
    context_proposals.tidy_turn(tmp_path, key)
    context_proposals.tidy_proposed(tmp_path, key)
    status = context_proposals.sniff_status(tmp_path)
    assert status["waiting"] == [{"kind": "tidy", "chat_key": key, "consent": "reply"}]
    state = json.loads((tmp_path / context_proposals.DIRECTORY / context_proposals.NAME).read_text(encoding="utf-8"))
    assert set(state["arrivals"]) == {"tidy"} and "tidy" not in state and "attempts" not in state


def test_reflection_during_the_opening_turn_leaves_the_conversation_restricted(tmp_path: Path):
    """Issue #506 AC-8: 最初の案を作っている会話は差し替えない。動いていない残りは割り当て直す。"""
    _context(tmp_path, 6000, 10)
    key = _assigned(context_proposals.plan(tmp_path))
    ledger = tmp_path / context_proposals.DIRECTORY / context_proposals.NAME
    with acquire_session_lock(tmp_path, key, dog="doberman"):
        context_proposals.tidy_turn(tmp_path, key)
        _context(tmp_path, 7000, 10)  # 自動反映が書いた
        before = ledger.read_bytes()
        with RunLog(cwd=tmp_path, dog="doberman", run_kind="patrol-all") as log:
            assert context_proposals.tidy_after_reflect(tmp_path, failed=False) is None
        assert ledger.read_bytes() == before
        denied = DobermanTools(tmp_path, key).call(
            "context_file", {"command": "write", "path": "charter.md", "expected": "0" * 64, "text": "x"}
        )
        assert denied["reason"] == "tidy_read_only"
        [check] = [e for e in doctor.inspect_run(tmp_path, log.dir)["events"] if e["event"] == "context_tidy_check"]
        assert (check["outcome"], check["trigger"]) == ("opening", "reflected")
        context_proposals.tidy_proposed(tmp_path, key)
    # 終わった後の着いたときの判定が、最新の版に割り当てる
    assert _assigned(context_proposals.plan(tmp_path)) != key


def test_reflection_within_the_limit_keeps_a_conversation_that_is_starting(tmp_path: Path):
    """Issue #506: 起動している途中（最初のターンの前）に上限以下になっても、割り当てを外さない（外すと書ける）。"""
    _context(tmp_path, 6000, 10)
    key = _assigned(context_proposals.plan(tmp_path))
    _context(tmp_path, 100, 10)
    assert context_proposals.tidy_after_reflect(tmp_path, failed=False) is None
    assert context_proposals.restriction(tmp_path, key) == "tidy"


def test_reflection_replaces_a_stopped_or_waiting_conversation(tmp_path: Path):
    """Issue #506: 出し終えずに終わった会話と、古い版の返事待ちは、反映した後の版の会話に替える。"""
    _context(tmp_path, 6000, 10)
    stopped = _assigned(context_proposals.plan(tmp_path))
    context_proposals.tidy_turn(tmp_path, stopped)
    replaced = context_proposals.tidy_after_reflect(tmp_path, failed=False)
    assert replaced and replaced["chat_key"] != stopped
    context_proposals.tidy_turn(tmp_path, replaced["chat_key"])
    context_proposals.tidy_proposed(tmp_path, replaced["chat_key"])
    assert context_proposals.tidy_after_reflect(tmp_path, failed=False) is None  # AC-3: 同じ版には出し直さない
    _context(tmp_path, 7000, 10)
    latest = context_proposals.tidy_after_reflect(tmp_path, failed=False)
    assert latest and latest["chat_key"] != replaced["chat_key"]


def test_unreadable_document_holds_the_tidy_after_reflection(tmp_path: Path):
    """Issue #506 AC-7: 読めない文書があれば見送り、理由を残す。"""
    _context(tmp_path, 6000, 10)
    context_proposals.plan(tmp_path)
    (tmp_path / "0_KeyContext" / "stakeholders.md").write_bytes(b"\xff\xfe broken")
    with RunLog(cwd=tmp_path, dog="doberman", run_kind="patrol-all") as log:
        assert context_proposals.tidy_after_reflect(tmp_path, failed=False) is None
    [check] = [e for e in doctor.inspect_run(tmp_path, log.dir)["events"] if e["event"] == "context_tidy_check"]
    assert check["outcome"] == "unreadable"


@pytest.mark.parametrize(("started", "after"), [(True, 7000), (True, 100), (False, 100)])
def test_reopening_never_lifts_the_restriction_before_the_answer(tmp_path: Path, started: bool, after: int):
    """Issue #506: 案件を開いたときの判定が提案を差し替えても外しても、その会話は返事の前には書けない。"""
    _context(tmp_path, 6000)
    key = _assigned(context_proposals.plan(tmp_path))
    if started:
        assert context_proposals.tidy_turn(tmp_path, key) == "opening"
    _context(tmp_path, after)
    context_proposals.plan(tmp_path)
    assert context_proposals.restriction(tmp_path, key) == "tidy"
    if not started:  # 起動の途中だった会話の最初のターンも、無人のターンとして扱う
        assert context_proposals.tidy_turn(tmp_path, key) == "opening"
    write = {"command": "write", "path": "charter.md", "expected": "0" * 64, "text": "x"}
    assert DobermanTools(tmp_path, key).call("context_file", write)["reason"] == "tidy_read_only"
    assert context_proposals.tidy_turn(tmp_path, key) == "answer"
    assert context_proposals.restriction(tmp_path, key) is None


def test_superseded_conversation_becomes_an_ordinary_one_when_the_draft_ends(tmp_path: Path):
    """Issue #506: 作っている間に差し替わった会話は、作り終えたら通常の会話に戻り、最新の提案には触らない。"""
    _context(tmp_path, 6000)
    old = _assigned(context_proposals.plan(tmp_path))
    context_proposals.tidy_turn(tmp_path, old)
    _context(tmp_path, 7000)
    new = _assigned(context_proposals.plan(tmp_path))
    assert new != old and context_proposals.restriction(tmp_path, old) == "tidy"
    with RunLog(cwd=tmp_path, dog="doberman", run_kind="chat") as log:
        context_proposals.tidy_proposed(tmp_path, old)
    [event] = [e for e in doctor.inspect_run(tmp_path, log.dir)["events"] if e["event"] == "context_tidy_proposed"]
    assert event["outcome"] == "superseded"
    assert context_proposals.restriction(tmp_path, old) is None
    assert context_proposals.restriction(tmp_path, new) == "tidy"
    assert waiting_key(context_proposals.sniff_status(tmp_path), "tidy") is None


def test_ledger_with_turns_in_the_proposal_keeps_its_meaning(tmp_path: Path):
    """会話ごとの記録に分ける前の台帳（``turns`` が提案の側）でも、制限・返事待ち・返事の数え方は変わらない。"""
    _context(tmp_path, 6000)
    key = _assigned(context_proposals.plan(tmp_path))
    context_proposals.tidy_turn(tmp_path, key)
    context_proposals.tidy_proposed(tmp_path, key)
    ledger = tmp_path / context_proposals.DIRECTORY / context_proposals.NAME
    state = json.loads(ledger.read_text(encoding="utf-8"))
    state["arrivals"]["tidy"]["turns"] = state.pop("tidy_chats")[key]
    ledger.write_text(json.dumps(state), encoding="utf-8")

    assert context_proposals.restriction(tmp_path, key) == "tidy"
    assert waiting_key(context_proposals.sniff_status(tmp_path), "tidy") == key
    assert context_proposals.tidy_turn(tmp_path, key) == "answer"
    assert context_proposals.restriction(tmp_path, key) is None
    state = json.loads(ledger.read_text(encoding="utf-8"))
    assert state["tidy_chats"] == {key: 2} and "turns" not in state["arrivals"]["tidy"]


def test_forgotten_chat_leaves_no_record(tmp_path: Path):
    """差し替えられた後に消した会話も、台帳に残さない。"""
    _context(tmp_path, 6000)
    old = _assigned(context_proposals.plan(tmp_path))
    context_proposals.tidy_turn(tmp_path, old)
    _context(tmp_path, 7000)
    new = _assigned(context_proposals.plan(tmp_path))
    context_proposals.forget_chat(tmp_path, old)
    state = json.loads((tmp_path / context_proposals.DIRECTORY / context_proposals.NAME).read_text(encoding="utf-8"))
    assert state["tidy_chats"] == {new: 0} and state["arrivals"]["tidy"]["chat_key"] == new
