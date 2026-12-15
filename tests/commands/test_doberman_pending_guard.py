"""返事待ちの案を守る（Issue #258）。

返事待ちの案（更新案・いまの版の整理案）があれば、割り当て・生成の開始・公開のどこでも新しい案を作らず、遅れて
終わった生成で返事待ちの案や未処理の議事録を変えない。回答の後は同じ判定（:func:`context_proposals.start`）が
次の案を決める。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from doggies.commands.doberman import chat, context_proposals
from doggies.commands.doberman.context_mcp import DobermanTools
from doggies.commands.doberman.minutes_ledger import MINUTES_RELDIR
from tests.commands.doberman_helpers import _install_fakes, waiting_key
from tests.commands.test_doberman_chat import Backend, commands, events, prompt


def _minutes(project: Path, name: str, text: str = "議事\n") -> None:
    folder = project / MINUTES_RELDIR
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(text, encoding="utf-8")


def _charter(project: Path, text: str) -> None:
    context = project / "0_KeyContext"
    context.mkdir(parents=True, exist_ok=True)
    (context / "charter.md").write_text(text, encoding="utf-8")


def _names(items) -> list[str]:
    return [item.name for item in items]


def _state(project: Path) -> dict:
    return json.loads((project / context_proposals.DIRECTORY / context_proposals.NAME).read_text(encoding="utf-8"))


def _propose(project: Path, key: str, text: str, turn: str):
    tools = DobermanTools(project, key)
    expected = tools.call("context_file", {"command": "read", "path": "charter.md"})["version"]
    assert tools.call("context_file", {"command": "propose", "path": "charter.md", "expected": expected, "text": text})[
        "ok"
    ]
    return context_proposals.revision(project, key, turn)


def _pending_proposal(project: Path) -> tuple[str, list]:
    """議事録 A の更新案を返事待ちにする。"""
    _charter(project, "前\n")
    assert context_proposals.start(project)["status"] == "baseline"
    _minutes(project, "20261201_A.md", "A の議事\n")
    key = context_proposals.start(project)["chat_key"]
    targets = context_proposals.begin_generation(project, key)
    assert context_proposals.publish(project, key, targets, _propose(project, key, "A 後\n", "tk-a1")) == "published"
    return key, targets


def test_ac1_pending_proposal_blocks_both_kinds_for_new_minutes_and_size(tmp_path: Path):
    """AC-1: 更新案 A の返事待ちに B が届き文字数も超えても、どちらの案も作らない。A の会話・版・内容は変えない。"""
    key, _ = _pending_proposal(tmp_path)
    before = _state(tmp_path)["pending"]
    _minutes(tmp_path, "20261202_B.md", "B の議事\n")
    _charter(tmp_path, "あ" * 6000)
    started = context_proposals.start(tmp_path)
    assert started["status"] == "waiting" and "chat_key" not in started and "tidy_start" not in started
    assert waiting_key(started, "proposal") == key
    after = _state(tmp_path)
    assert after["pending"] == before and set(after["chats"]) == {key}
    assert _names(context_proposals.unconsidered(tmp_path)) == ["20261201_A.md", "20261202_B.md"]


def test_ac2_same_chat_revision_and_late_generation_keep_the_pending_proposal(tmp_path: Path):
    """AC-2: 同じ会話の修正後は古い版の反映を拒む。

    遅れて始まる・終わる別の生成は返事待ちを上書きせず、B を処理済みにしない。
    """
    _minutes(tmp_path, "20261130_old.md")
    _charter(tmp_path, "前\n")
    context_proposals.start(tmp_path)
    _minutes(tmp_path, "20261201_A.md", "A の議事\n")
    a_key = context_proposals.start(tmp_path)["chat_key"]
    a_targets = context_proposals.begin_generation(tmp_path, a_key)
    # A の生成の間に、もう一方の判定が B に割り当てていた（判定の時点では返事待ちが無い）
    _minutes(tmp_path, "20261202_B.md", "B の議事\n")
    b_key = context_proposals.start(tmp_path)["chat_key"]
    b_targets = context_proposals.begin_generation(tmp_path, b_key)
    assert context_proposals.publish(tmp_path, a_key, a_targets, _propose(tmp_path, a_key, "A 後\n", "tk-a1")) == (
        "published"
    )
    pending = _state(tmp_path)["pending"]

    # 遅れて終わった B の生成（差分あり・更新不要のどちらでも）
    with pytest.raises(ValueError, match="context_proposal_waiting"):
        context_proposals.publish(tmp_path, b_key, b_targets, _propose(tmp_path, b_key, "B 後\n", "tk-b1"))
    assert DobermanTools(tmp_path, b_key).call("context_file", {"command": "no_change"})["ok"]
    with pytest.raises(ValueError, match="context_proposal_waiting"):
        context_proposals.publish(tmp_path, b_key, b_targets, context_proposals.revision(tmp_path, b_key, "tk-b2"))
    # 遅れて始まる生成
    c_key = f"sk1-{'c' * 32}"
    state = _state(tmp_path)
    state["chats"][c_key] = {}
    (tmp_path / context_proposals.DIRECTORY / context_proposals.NAME).write_text(json.dumps(state), encoding="utf-8")
    with pytest.raises(ValueError, match="context_proposal_waiting"):
        context_proposals.begin_generation(tmp_path, c_key)
    assert _state(tmp_path)["pending"] == pending
    assert "20261202_B.md" in _names(context_proposals.unconsidered(tmp_path))

    # 同じ会話の修正は続けられ、古い版での反映を拒む
    context_proposals.begin_revision(tmp_path, a_key)
    revised = _propose(tmp_path, a_key, "A 修正\n", "tk-a2")
    assert context_proposals.publish(tmp_path, a_key, [], revised) == "published"
    assert context_proposals.answer(tmp_path, a_key, "反映して", expected_revision="tk-a1") == (
        context_proposals._REVISION_CHANGED
    )
    assert context_proposals.answer(tmp_path, a_key, "反映して", expected_revision="tk-a2") == context_proposals.APPLIED
    assert (tmp_path / "0_KeyContext/charter.md").read_text(encoding="utf-8") == "A 修正\n"
    assert _names(context_proposals.unconsidered(tmp_path)) == ["20261202_B.md"]


@pytest.mark.parametrize("how", ["apply", "dismiss", "card"])
def test_ac3_after_resolution_the_next_check_takes_the_new_minutes_once(tmp_path: Path, how: str):
    """AC-3: 反映・見送り（返事・カード）が成功したら、次の判定が未処理の B を 1 回割り当てる。

    版が合わない見送りは返事待ちを残す。
    """
    key, _ = _pending_proposal(tmp_path)
    _minutes(tmp_path, "20261202_B.md", "B の議事\n")
    assert context_proposals.dismiss(tmp_path, key, "other")["outcome"] == "revision_mismatch"
    assert context_proposals.start(tmp_path)["status"] == "waiting"
    if how == "card":
        assert context_proposals.dismiss(tmp_path, key, "tk-a1")["outcome"] == "dismissed"
    else:
        reply = "反映して" if how == "apply" else "見送る"
        assert context_proposals.answer(tmp_path, key, reply, expected_revision="tk-a1") in context_proposals.RESOLVED
    started = context_proposals.start(tmp_path)
    assert started["status"] == "checking"
    assert _names(context_proposals.begin_generation(tmp_path, started["chat_key"])) == ["20261202_B.md"]


def test_ac3_no_new_minutes_after_resolution_makes_no_proposal(tmp_path: Path):
    """AC-3: 新着が無ければ、回答の後の判定は更新案を作り直さない。"""
    key, _ = _pending_proposal(tmp_path)
    assert context_proposals.answer(tmp_path, key, "見送る") == context_proposals.DISMISSED
    assert context_proposals.start(tmp_path)["status"] == "no_proposal"


def test_ac5_waiting_tidy_blocks_new_proposals_until_first_answer(tmp_path: Path):
    """AC-5: いまの版の整理案の返事待ちに B が届いても作らない。

    最初の返事の後に B を 1 回割り当て、同じ版の整理は作らない。
    """
    _charter(tmp_path, "あ" * 6000)
    tidy = context_proposals.start(tmp_path)["tidy_start"]["chat_key"]
    assert context_proposals.tidy_turn(tmp_path, tidy) == "opening"
    context_proposals.tidy_proposed(tmp_path, tidy)
    _minutes(tmp_path, "20261202_B.md", "B の議事\n")
    blocked = context_proposals.start(tmp_path)
    assert blocked["status"] == "waiting" and "tidy_start" not in blocked and waiting_key(blocked, "tidy") == tidy
    # 遅れて終わる更新案の生成も、整理案を差し置いて公開しない
    late = f"sk1-{'d' * 32}"
    state = _state(tmp_path)
    state["chats"][late] = {}
    (tmp_path / context_proposals.DIRECTORY / context_proposals.NAME).write_text(json.dumps(state), encoding="utf-8")
    with pytest.raises(ValueError, match="context_proposal_waiting"):
        context_proposals.begin_generation(tmp_path, late)

    assert context_proposals.tidy_turn(tmp_path, tidy) == "first_answer"
    started = context_proposals.start(tmp_path)
    assert started["status"] == "checking" and "tidy_start" not in started
    assert _names(context_proposals.begin_generation(tmp_path, started["chat_key"])) == ["20261202_B.md"]


def test_ac5_tidy_is_not_marked_waiting_when_a_proposal_became_pending(tmp_path: Path):
    """返事待ちの案は 1 つ。整理の最初のターンの間に更新案が返事待ちになれば、整理案は返事待ちにしない。"""
    key, _ = _pending_proposal(tmp_path)
    state = _state(tmp_path)
    tidy = f"sk1-{'e' * 32}"
    state["arrivals"]["tidy"] = {"key": "v", "chat_key": tidy, "turns": 1, "proposed": False}
    (tmp_path / context_proposals.DIRECTORY / context_proposals.NAME).write_text(json.dumps(state), encoding="utf-8")
    context_proposals.tidy_proposed(tmp_path, tidy)
    assert _state(tmp_path)["arrivals"]["tidy"]["proposed"] is False
    assert [row["kind"] for row in context_proposals.sniff_status(tmp_path)["waiting"]] == ["proposal"]
    assert waiting_key(context_proposals.sniff_status(tmp_path), "proposal") == key


def test_ac6_new_minutes_come_before_tidy_and_tidy_follows_the_answer(tmp_path: Path):
    """AC-6: 新着と超過が重なれば更新案だけ。回答後も超過し新着が無ければ、その版の整理案を出す。"""
    key, _ = _pending_proposal(tmp_path)
    assert context_proposals.answer(tmp_path, key, "見送る") == context_proposals.DISMISSED
    _minutes(tmp_path, "20261202_B.md", "B の議事\n")
    _charter(tmp_path, "あ" * 6000)
    first = context_proposals.start(tmp_path)
    assert first["status"] == "checking" and "tidy_start" not in first
    b_key = first["chat_key"]
    targets = context_proposals.begin_generation(tmp_path, b_key)
    assert context_proposals.publish(tmp_path, b_key, targets, _propose(tmp_path, b_key, "い" * 6000, "tk-b1")) == (
        "published"
    )
    assert context_proposals.answer(tmp_path, b_key, "反映して") == context_proposals.APPLIED
    after = context_proposals.start(tmp_path)
    assert after["status"] == "no_proposal" and after["tidy_start"]


def test_ac6_no_change_lets_the_next_check_offer_tidy_without_rereading(tmp_path: Path):
    """AC-6: 更新不要なら、回答なしでも次の判定で整理案を出し、同じ議事録を処理し直さない。"""
    _charter(tmp_path, "あ" * 6000)
    baseline = context_proposals.start(tmp_path)
    state = _state(tmp_path)
    state["arrivals"].pop("tidy")  # baseline の整理の割り当ては使わなかった
    (tmp_path / context_proposals.DIRECTORY / context_proposals.NAME).write_text(json.dumps(state), encoding="utf-8")
    assert baseline["status"] == "baseline"
    _minutes(tmp_path, "20261202_B.md", "B の議事\n")
    started = context_proposals.start(tmp_path)
    assert started["status"] == "checking" and "tidy_start" not in started
    targets = context_proposals.begin_generation(tmp_path, started["chat_key"])
    assert DobermanTools(tmp_path, started["chat_key"]).call("context_file", {"command": "no_change"})["ok"]
    revision = context_proposals.revision(tmp_path, started["chat_key"], "tk-nc")
    assert context_proposals.publish(tmp_path, started["chat_key"], targets, revision) == "no_change"
    nxt = context_proposals.start(tmp_path)
    assert nxt["status"] == "no_proposal" and nxt["tidy_start"]


@pytest.mark.asyncio
async def test_ac5_only_the_first_tidy_answer_asks_for_a_new_check(tmp_path, monkeypatch, capsys):
    """AC-5: 整理案への最初の返事が正常に終わったターンだけが ``proposal_outcome: tidy_answered`` を持つ。

    初回生成・その後の雑談は持たない。
    """
    _charter(tmp_path, "あ" * 6000)
    key = context_proposals.start(tmp_path)["tidy_start"]["chat_key"]
    _install_fakes(monkeypatch, backend=Backend())
    results = []
    for text, existing in ((context_proposals.TIDY_PROMPT, False), ("それで進めて", True), ("ありがとう", True)):
        await chat.run(tmp_path, key, backend_name="claude", commands=commands(prompt(text)), require_existing=existing)
        results.append(next(row["payload"] for row in events(capsys) if row["event"] == "turn_completed"))
    assert [result.get("proposal_outcome") for result in results] == [None, "tidy_answered", None]
