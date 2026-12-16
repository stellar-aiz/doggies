"""議事録からの案件理解: 根拠の検証と、全件を 1 回で渡すこと（Issue #273）。"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from doggies.commands.doberman import catchup, catchup_minutes, digest, tagging
from doggies.domain.common.ports import TurnResult
from doggies.domain.doberman.catchup import Catchup, Evidence, Source
from doggies.services.confinement import IN_CONTAINER_ENV
from doggies.services.runlog import RunLog

SOURCES = (
    Source(
        "1_Communication/Minutes/20260401_1000_kickoff.md", "2026-04-01T10:00", "対象は全国の店舗とする。\n以上", "v1"
    ),
    Source(
        "1_Communication/Minutes/20260601_scope.md",
        "2026-06-01",
        "全国展開は撤回し、関東の店舗に絞ると決定した。",
        "v2",
    ),
)
CONTEXT = {"charter.md": "# 範囲\n- 対象は全国の店舗\n", "stakeholders.md": ""}
PROPOSAL = {
    "field": "scope",
    "current": "- 対象は全国の店舗",
    "text": "- 対象は関東の店舗",
    "evidence": [
        {"source": 1, "quote": "対象は全国の店舗とする。"},
        {"source": 2, "quote": "関東の店舗に絞ると決定した"},
    ],
}
QUESTION = {
    "kind": "missing_information",
    "field": "period",
    "current": None,
    "text": "終了の時期はいつですか。",
    "evidence": [],
}
FIRST = {"source": 1, "quote": "対象は全国の店舗とする。"}
SECOND = {"source": 2, "quote": "関東の店舗に絞ると決定した"}
CONFLICT = QUESTION | {"kind": "conflict", "field": "scope", "text": "対象は全国と関東のどちらですか。"}


class _Backend:
    def __init__(self, reply: object = None, error: Exception | None = None) -> None:
        self.prompts: list[str] = []
        self._reply = reply
        self._error = error

    async def __aenter__(self) -> _Backend:
        return self

    async def __aexit__(self, *args: object) -> bool:
        return False

    async def turn(self, prompt: str) -> TurnResult:
        self.prompts.append(prompt)
        if self._error is not None:
            raise self._error
        return TurnResult(text="", session_id="catchup", structured_output=self._reply)


def _output(*proposals: dict, questions: tuple[dict, ...] = ()) -> dict:
    return {"proposals": list(proposals), "questions": list(questions)}


def _generate(project: Path, monkeypatch, backend: _Backend, sources=SOURCES, context=CONTEXT) -> Catchup:
    monkeypatch.setenv(IN_CONTAINER_ENV, "1")
    monkeypatch.setattr(catchup, "resolve", lambda spec, *, ctx, backend_name: backend)
    with RunLog(cwd=project, dog="doberman", run_kind="catchup") as log:
        return asyncio.run(catchup.generate(project, sources, context, backend_name="claude", log=log))


def test_valid_quotes_are_returned_with_their_date_and_path(tmp_path, monkeypatch):
    """AC-3: 番号から日付とパスを戻す。"""
    result = _generate(tmp_path, monkeypatch, _Backend(_output(PROPOSAL, questions=(QUESTION,))))
    assert result.proposals[0].evidence == (
        Evidence(SOURCES[0].path, "2026-04-01T10:00", "対象は全国の店舗とする。"),
        Evidence(SOURCES[1].path, "2026-06-01", "関東の店舗に絞ると決定した"),
    )
    assert result.questions[0].evidence == ()
    assert result.status == "proposed"


def test_selected_minutes_are_passed_as_they_are(tmp_path, monkeypatch):
    """``select`` の結果を、読み直さずに渡せる。"""
    folder = tmp_path / "1_Communication/Minutes"
    folder.mkdir(parents=True)
    for source in SOURCES:
        (folder / Path(source.path).name).write_text(source.text, encoding="utf-8")
    selected = catchup_minutes.select(tmp_path, days=30, limit=10).selected
    result = _generate(tmp_path, monkeypatch, _Backend(_output(PROPOSAL)), sources=selected)
    assert [(e.path, e.date) for e in result.proposals[0].evidence] == [(s.path, s.date) for s in SOURCES]


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"evidence": [{"source": 3, "quote": "対象は全国の店舗とする。"}]}, "unknown_source"),
        ({"evidence": [{"source": 0, "quote": "対象は全国の店舗とする。"}]}, "unknown_source"),
        ({"evidence": [{"source": 2, "quote": "対象は全国の店舗とする。"}]}, "quote_mismatch"),  # 別の資料の文
        ({"evidence": [{"source": 1, "quote": "対象は全国の全店舗とする。"}]}, "quote_mismatch"),
        ({"evidence": [{"source": 2, "quote": "全国展開は撤回…関東の店舗に絞る"}]}, "quote_mismatch"),
        ({"evidence": [{"source": 1, "quote": "\n"}]}, "blank_quote"),  # 原文に在る空白でも認めない
        ({"evidence": [{"source": 1, "quote": ""}]}, "blank_quote"),
        ({"evidence": []}, "missing_evidence"),
        ({"current": "- 対象は全店舗"}, "current_mismatch"),
        ({"text": " "}, "blank_text"),
        ({"field": "budget"}, "invalid_output"),
    ],
)
def test_one_broken_item_rejects_the_whole_output(tmp_path, monkeypatch, change, reason):
    """AC-3: 正しい提案が混在しても全体を生成失敗にし、理由と場所を残す。"""
    with pytest.raises(tagging.Failed) as failed:
        _generate(tmp_path, monkeypatch, _Backend(_output(PROPOSAL, PROPOSAL | change)))
    assert failed.value.reason == reason
    assert "proposals[1]" in str(failed.value.fields["place"])


def test_a_broken_quote_in_a_question_is_rejected_too(tmp_path, monkeypatch):
    """AC-3: 確認事項の根拠は任意だが、付けたものは同じ規則で照合する。"""
    broken = QUESTION | {"evidence": [{"source": 1, "quote": "来年まで"}]}
    with pytest.raises(tagging.Failed) as failed:
        _generate(tmp_path, monkeypatch, _Backend(_output(PROPOSAL, questions=(broken,))))
    assert failed.value.reason == "quote_mismatch"


@pytest.mark.parametrize(
    ("change", "accepted"),
    [
        ({}, False),
        ({"evidence": [FIRST]}, False),
        ({"evidence": [FIRST, FIRST]}, False),  # 同じ引用の繰り返しは対比にならない
        ({"current": "- 対象は全国の店舗"}, False),  # 議事録の引用が無い
        ({"evidence": [FIRST, SECOND]}, True),
        ({"current": "- 対象は全国の店舗", "evidence": [SECOND]}, True),
    ],
)
def test_a_conflict_question_needs_both_sides(tmp_path, monkeypatch, change, accepted):
    """AC-3・AC-5: 食い違いを示す問いは、議事録の引用を含む 2 つの記述が要る。"""
    backend = _Backend(_output(PROPOSAL, questions=(CONFLICT | change,)))
    if accepted:
        assert _generate(tmp_path, monkeypatch, backend).questions[0].kind == "conflict"
        return
    with pytest.raises(tagging.Failed) as failed:
        _generate(tmp_path, monkeypatch, backend)
    assert failed.value.reason == "missing_evidence"
    assert failed.value.fields["place"] == "questions[0]"


@pytest.mark.parametrize(
    ("field", "current", "accepted"),
    [
        ("scope", "Alice", False),
        ("stakeholders", "全国の店舗", False),
        ("scope", "全国の店舗", True),
        ("stakeholders", "Alice", True),
    ],
)
def test_current_is_looked_up_in_the_file_of_its_field(tmp_path, monkeypatch, field, current, accepted):
    """今の記述は、その項目のファイルにだけ照合する（前置と同じ名前の揺れを含む）。"""
    context = {"Charter.md": "全国の店舗", "Stakeholders.md": "Alice"}
    backend = _Backend(_output(PROPOSAL | {"field": field, "current": current}))
    if accepted:
        assert _generate(tmp_path, monkeypatch, backend, context=context).proposals[0].current == current
        return
    with pytest.raises(tagging.Failed) as failed:
        _generate(tmp_path, monkeypatch, backend, context=context)
    assert failed.value.reason == "current_mismatch"


def test_a_whole_number_written_as_a_float_is_a_source_number(tmp_path, monkeypatch):
    """JSON Schema は 1.0 も整数として通す。"""
    output = _output(PROPOSAL | {"evidence": [FIRST | {"source": 1.0}]})
    assert _generate(tmp_path, monkeypatch, _Backend(output)).proposals[0].evidence[0].path == SOURCES[0].path


@pytest.mark.parametrize(("questions", "status"), [((QUESTION,), "needs_review"), ((), "no_change")])
def test_status_without_proposals(tmp_path, monkeypatch, questions, status):
    """AC-4・AC-5: 問いだけなら要確認、何も無ければ変更不要。"""
    assert _generate(tmp_path, monkeypatch, _Backend(_output(questions=questions))).status == status


def test_twenty_minutes_are_sent_whole_in_one_call(tmp_path, monkeypatch):
    """AC-6: 20 件の原文を、省かず古い順のまま 1 回で渡す。"""
    sources = [
        Source(f"m/{i}.md", f"2026-04-{i:02d}", f"議題 {i}\n" + f"発言{i}。" * 5_000, f"v{i}") for i in range(1, 21)
    ]
    backend = _Backend(_output())
    _generate(tmp_path, monkeypatch, backend, sources)
    (prompt,) = backend.prompts
    places = [prompt.index(source.text) for source in sources]
    assert places == sorted(places)
    assert all(text in prompt for text in CONTEXT.values())


def test_input_over_the_limit_fails_without_a_call(tmp_path, monkeypatch):
    """AC-6: 上限を超えたら、減らして呼ばずに失敗する。"""
    monkeypatch.setattr(digest, "INPUT_LIMIT_BYTES", 10)
    backend = _Backend(_output(PROPOSAL))
    with pytest.raises(tagging.Failed) as failed:
        _generate(tmp_path, monkeypatch, backend)
    assert failed.value.reason == "input_too_large"
    assert backend.prompts == []


@pytest.mark.parametrize(
    ("backend", "reason"),
    [(_Backend(error=RuntimeError("context window exceeded")), "call_failed"), (_Backend(None), "invalid_output")],
)
def test_provider_failure_and_missing_output_are_failures(tmp_path, monkeypatch, backend, reason):
    """AC-6: 提供元が拒んだときも、応答が読めないときも、提案を作らない。"""
    with pytest.raises(tagging.Failed) as failed:
        _generate(tmp_path, monkeypatch, backend)
    assert failed.value.reason == reason


def test_no_llm_call_outside_the_confined_child(tmp_path, monkeypatch):
    monkeypatch.delenv(IN_CONTAINER_ENV, raising=False)
    with RunLog(cwd=tmp_path, dog="doberman", run_kind="catchup") as log, pytest.raises(RuntimeError):
        asyncio.run(catchup.generate(tmp_path, SOURCES, CONTEXT, backend_name="claude", log=log))
