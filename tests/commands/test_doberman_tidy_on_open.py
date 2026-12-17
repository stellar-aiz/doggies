"""開いたときの整理の提案（#3735）。

文字数上限を超えた版ごとに 1 回、整理の会話を割り当てる。最初のターンは無人で、利用者が返事をするまで書き込みを拒む。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from doggies.commands.doberman import chat, context_proposals, doctor, procedures
from doggies.commands.doberman.context_mcp import DobermanTools
from doggies.commands.doberman.minutes_ledger import MINUTES_RELDIR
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


def _assigned(result: dict) -> str:
    key = _tidy_key(result)
    assert key is not None
    return key


def test_assigned_once_per_version(tmp_path: Path):
    """AC-1・AC-2: 文字数上限を超えた版で 1 回だけ割り当て、書き換えてなお超えれば作り直す。上限以下なら作らない。"""
    _context(tmp_path, 4001, 1000)
    first = context_proposals.start(tmp_path)
    assert first["status"] == "baseline"  # AC-3: 台帳を作る初回でも割り当てる
    key = _assigned(first)
    assert first["tidy_start"]["text"] == context_proposals.TIDY_PROMPT
    context_proposals.tidy_turn(tmp_path, key)
    context_proposals.tidy_proposed(tmp_path, key)
    again = context_proposals.start(tmp_path)
    assert _tidy_key(again) is None and waiting_key(again, "tidy") == key
    assert waiting_key(context_proposals.sniff_status(tmp_path), "tidy") == key

    _context(tmp_path, 4002, 1000)
    rewritten = context_proposals.start(tmp_path)
    assert _tidy_key(rewritten) not in (None, key)
    assert waiting_key(rewritten, "tidy") is None  # 新しい版にはまだ出し終えていない

    _context(tmp_path, 3000, 1000)
    within = context_proposals.start(tmp_path)
    assert _tidy_key(within) is None and waiting_key(within, "tidy") is None


def test_start_returns_key_context_in_sniff_shape(tmp_path: Path):
    """#224 AC-3: 開いたときの判定は、sniff の ``key_context`` と同じ形・同じ数の字数を返す。

    全件を数え直さずに出すため。台帳を作る初回・更新案の起動のどちらでも載る。
    """
    from doggies.commands.doberman.context_files import key_context_size

    _context(tmp_path, 4001, 1000)
    first = context_proposals.start(tmp_path)
    assert first["status"] == "baseline" and _tidy_key(first)
    assert first["key_context"] == key_context_size(tmp_path)
    assert first["key_context"]["total"] == 5001 and first["key_context"]["over"] is True

    _context(tmp_path, 3000)
    _minutes(tmp_path, "20261201_1000_定例.md")
    checking = context_proposals.start(tmp_path)
    assert checking["status"] == "checking"
    assert checking["key_context"] == key_context_size(tmp_path)
    assert checking["key_context"]["total"] == 3000 and checking["key_context"]["over"] is False


def test_unfinished_assignment_is_retried_without_a_cap(tmp_path: Path):
    """#249 AC-7: 出し終えなかった割り当ては、判定のたびに割り当て直す（回数の上限なし）。

    最初のターンが始まる前の判定には同じ会話を答え直す（Issue #315 AC-4。起動の途中に判定が重なっても失わない）。
    始まったのに出し終えなかった会話は、新しい会話に替える。
    """
    _context(tmp_path, 6000)
    keys = [_tidy_key(context_proposals.start(tmp_path)) for _ in range(3)]
    assert all(keys) and len(set(keys)) == 1
    context_proposals.tidy_turn(tmp_path, keys[0])  # 始まったが、出し終えなかった
    assert _tidy_key(context_proposals.start(tmp_path)) not in (None, keys[0])


def test_315_ac4_unlaunched_proposal_keeps_its_chat_across_checks(tmp_path: Path):
    """Issue #315 AC-4: 更新案の会話が始まる前に判定が重なっても、同じ会話を答え、先の割り当てを失わない。"""
    _minutes(tmp_path, "20261201_old.md")
    assert context_proposals.start(tmp_path)["status"] == "baseline"
    _minutes(tmp_path, "20261202_new.md", "体制の変更\n")
    first = context_proposals.start(tmp_path)
    again = context_proposals.start(tmp_path)  # 起動の途中の到達・回答の後の判定
    assert first["status"] == again["status"] == "checking" and again["chat_key"] == first["chat_key"]
    assert context_proposals.unlaunched(tmp_path) == ["proposal"]
    assert context_proposals.begin_generation(tmp_path, first["chat_key"])  # 先に起動した会話が始められる
    assert context_proposals.unlaunched(tmp_path) == []
    # 始まった後（生成に失敗した入力）は、次の判定で新しい会話に割り当て直す（#249）
    retried = context_proposals.start(tmp_path)
    assert retried["status"] == "checking" and retried["chat_key"] != first["chat_key"]
    # 提案が要らなくなったら、始まっていない割り当てを残さない（#249）
    (tmp_path / "1_Communication" / "Minutes" / "20261202_new.md").unlink()
    assert context_proposals.start(tmp_path)["status"] == "no_proposal"
    assert context_proposals.unlaunched(tmp_path) == []
    assert retried["chat_key"] not in context_proposals._load(tmp_path)["chats"]


def test_new_minutes_proposal_comes_first(tmp_path: Path):
    """AC-3: 新しい議事録の更新案を起動する開き方では作らない。返事待ちの更新案があっても作らない（#258 AC-1）。"""
    _minutes(tmp_path, "20261201_old.md")
    _context(tmp_path, 6000)
    assert _tidy_key(context_proposals.start(tmp_path))  # baseline
    state = json.loads((tmp_path / context_proposals.DIRECTORY / context_proposals.NAME).read_text(encoding="utf-8"))
    state["arrivals"].pop("tidy")
    (tmp_path / context_proposals.DIRECTORY / context_proposals.NAME).write_text(json.dumps(state), encoding="utf-8")

    _minutes(tmp_path, "20261202_new.md", "新しい議事\n")
    started = context_proposals.start(tmp_path)
    assert started["status"] == "checking" and _tidy_key(started) is None

    pending = {
        "chat_key": started["chat_key"],
        "minutes": [],
        "changes": {"charter.md": {"expected": "x", "text": "y"}},
    }
    state = json.loads((tmp_path / context_proposals.DIRECTORY / context_proposals.NAME).read_text(encoding="utf-8"))
    state["pending"] = pending
    state["considered"] |= {item.sha256: {"path": item.path} for item in context_proposals.unconsidered(tmp_path)}
    (tmp_path / context_proposals.DIRECTORY / context_proposals.NAME).write_text(json.dumps(state), encoding="utf-8")
    waiting = context_proposals.start(tmp_path)
    assert waiting["status"] == "waiting" and waiting_key(waiting, "proposal") == started["chat_key"]
    assert _tidy_key(waiting) is None


def test_write_denied_until_the_first_answer(tmp_path: Path):
    """AC-11: 返事の前は書く命令を拒み、RunLog に残す。返事のターンの後は書ける。"""
    _context(tmp_path, 6000)
    key = _assigned(context_proposals.start(tmp_path))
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

    assert context_proposals.tidy_turn(tmp_path, key) == "first_answer"
    assert tools.call("context_file", write)["ok"]
    assert context_proposals.restriction(tmp_path, key) is None


def test_deleted_chat_is_not_recreated(tmp_path: Path):
    """AC-12: 整理の会話を消したら、同じ版では作り直さず、提案も表示しない。"""
    _context(tmp_path, 6000)
    key = _assigned(context_proposals.start(tmp_path))
    context_proposals.tidy_turn(tmp_path, key)
    context_proposals.tidy_proposed(tmp_path, key)
    context_proposals.forget_chat(tmp_path, key)  # 会話を消すと conversations が呼ぶ
    again = context_proposals.start(tmp_path)
    assert _tidy_key(again) is None and waiting_key(again, "tidy") is None


def test_check_outcomes_are_logged_for_doctor(tmp_path: Path):
    """AC-9: 作った・作らなかった理由が RunLog に残り、doctor doberman が写す。"""
    _context(tmp_path, 6000)
    with RunLog(cwd=tmp_path, dog="doberman", run_kind="context-proposal-check") as log:
        key = _assigned(context_proposals.start(tmp_path))
        context_proposals.tidy_turn(tmp_path, key)
        context_proposals.tidy_proposed(tmp_path, key)
        context_proposals.start(tmp_path)
    entries = doctor.inspect_run(tmp_path, log.dir)["events"]
    checks = [e for e in entries if e["event"] == "context_tidy_check"]
    assert [e["outcome"] for e in checks] == ["assigned", "waiting"]  # 返事待ちの整理案がある（#258）
    assert checks[0]["chat_key"] == key and checks[0]["total"] == 6000 and checks[0]["limit"] == 5000
    assert [e["role"] for e in entries if e["event"] == "context_tidy_turn"] == ["opening"]
    proposed = [(e["outcome"], e["chat_key"]) for e in entries if e["event"] == "context_tidy_proposed"]
    assert proposed == [("proposed", key)]


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["claude", "codex"])
async def test_opening_turn_is_read_only_and_marks_the_proposal(tmp_path, monkeypatch, provider):
    """AC-4: 最初のターンは整理の手順つきで、実行環境を渡さない。終えたら「整理の提案があります」になる。"""
    _context(tmp_path, 6000)
    key = _assigned(context_proposals.start(tmp_path))
    backend = Backend()
    _install_fakes(monkeypatch, backend=backend)
    await chat.run(tmp_path, key, backend_name=provider, commands=commands(prompt(context_proposals.TIDY_PROMPT)))
    assert backend.ctx is not None and backend.ctx.without_execution_environment()
    assert _TIDY in backend.prompts[0]
    assert waiting_key(context_proposals.sniff_status(tmp_path), "tidy") == key
    run = next((tmp_path / ".doggies/logs/doberman").glob("*-chat"))
    sizes = [e for e in doctor.inspect_run(tmp_path, run)["events"] if e["event"] == "key_context_size"]
    assert sizes[0]["procedure"] == "tidy"

    await chat.run(
        tmp_path, key, backend_name=provider, commands=commands(prompt("それで進めて")), require_existing=True
    )
    assert waiting_key(context_proposals.sniff_status(tmp_path), "tidy") is None  # 返事をしたら取り下げる
    assert context_proposals.restriction(tmp_path, key) is None


def test_waiting_lists_each_kind_with_its_consent(tmp_path: Path):
    """返事待ちの一覧は、更新案（apply）と整理（reply）を同じ形で並べる。記録は arrivals の 1 か所にある。"""
    _context(tmp_path, 6000)
    key = _assigned(context_proposals.start(tmp_path))
    context_proposals.tidy_turn(tmp_path, key)
    context_proposals.tidy_proposed(tmp_path, key)
    status = context_proposals.sniff_status(tmp_path)
    assert status["waiting"] == [{"kind": "tidy", "chat_key": key, "consent": "reply"}]
    state = json.loads((tmp_path / context_proposals.DIRECTORY / context_proposals.NAME).read_text(encoding="utf-8"))
    assert set(state["arrivals"]) == {"tidy"} and "tidy" not in state and "attempts" not in state


@pytest.mark.parametrize("legacy", ["top_level", "arrival_record"])
def test_legacy_attempts_are_ignored(tmp_path: Path, legacy: str):
    """#249 AC-7: 以前の試行回数（直下の attempts・記録の attempts）が 2 回でも無視して割り当てる。"""
    _minutes(tmp_path, "20261201_old.md")
    context_proposals.start(tmp_path)
    _minutes(tmp_path, "20261202_new.md", "新しい議事\n")
    path = tmp_path / context_proposals.DIRECTORY / context_proposals.NAME
    state = json.loads(path.read_text(encoding="utf-8"))
    signature = ",".join(sorted(item.sha256 for item in context_proposals.unconsidered(tmp_path)))
    state.pop("arrivals", None)
    if legacy == "top_level":
        state["attempts"] = {"signature": signature, "count": 2}
    else:
        state["arrivals"] = {"proposal": {"key": signature, "attempts": 2}}
    path.write_text(json.dumps(state), encoding="utf-8")
    started = context_proposals.start(tmp_path)
    assert started["status"] == "checking"
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert "attempts" not in saved
    assert saved["arrivals"]["proposal"] == {"chat_key": started["chat_key"], "launched": False}


def test_over_limit_proposal_says_tidy_follows_applying():
    """B: 反映すると文字数上限を超える更新案は、反映すると続けて整理を提案すると伝える。"""
    assert "反映すると続けて整理を提案する" in context_proposals.INSTRUCTIONS
    assert context_proposals.RESOLVED == {
        context_proposals.APPLIED: "applied",
        context_proposals.DISMISSED: "dismissed",
    }
