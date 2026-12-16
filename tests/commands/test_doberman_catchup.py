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
#: 番号は charter.md・stakeholders.md・議事録 2 件の順。
CURRENT = {"source": 1, "start_line": 2, "end_line": 2}
PROPOSAL = {
    "field": "scope",
    "current": CURRENT,
    "text": "- 対象は関東の店舗",
    "evidence": [
        {"source": 3, "start_line": 1, "end_line": 1},
        {"source": 4, "start_line": 1, "end_line": 1},
    ],
}
QUESTION = {
    "kind": "missing_information",
    "field": "period",
    "current": None,
    "text": "終了の時期はいつですか。",
    "evidence": [],
}
FIRST = {"source": 3, "start_line": 1, "end_line": 1}
SECOND = {"source": 4, "start_line": 1, "end_line": 1}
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


def test_cited_lines_are_returned_with_their_date_and_path(tmp_path, monkeypatch):
    """番号と行から、引用・日付・パスを戻す。"""
    result = _generate(tmp_path, monkeypatch, _Backend(_output(PROPOSAL, questions=(QUESTION,))))
    assert result.proposals[0].evidence == (
        Evidence(SOURCES[0].path, "2026-04-01T10:00", "対象は全国の店舗とする。"),
        Evidence(SOURCES[1].path, "2026-06-01", SOURCES[1].text),
    )
    assert result.proposals[0].current == "- 対象は全国の店舗"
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
        ({"evidence": [FIRST | {"source": 5}]}, "unknown_source"),
        ({"evidence": [FIRST | {"source": 0}]}, "unknown_source"),
        ({"evidence": [FIRST | {"source": -1}]}, "unknown_source"),
        ({"evidence": [FIRST | {"start_line": 0}]}, "line_out_of_range"),
        ({"evidence": [FIRST | {"start_line": -1}]}, "line_out_of_range"),
        ({"evidence": [SECOND | {"end_line": 2}]}, "line_out_of_range"),  # 別の資料には在る行
        ({"evidence": [FIRST | {"start_line": 2}]}, "reversed_lines"),
        ({"evidence": [FIRST | {"quote": "対象は全国の店舗とする。"}]}, "invalid_output"),
        ({"evidence": []}, "missing_evidence"),
        ({"evidence": [CURRENT]}, "wrong_source"),  # 基本文脈は根拠にならない
        ({"current": FIRST}, "wrong_source"),  # 議事録は今の記述にならない
        ({"current": CURRENT | {"source": 2}}, "wrong_source"),  # ほかの項目のファイル
        ({"current": CURRENT | {"source": 9}}, "unknown_source"),
        ({"current": CURRENT | {"end_line": 3}}, "line_out_of_range"),
        ({"current": CURRENT | {"end_line": 1}}, "reversed_lines"),
        ({"current": "- 対象は全国の店舗"}, "invalid_output"),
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


def test_a_broken_citation_in_a_question_is_rejected_with_its_numbers(tmp_path, monkeypatch):
    """Issue #279 AC-3: 確認事項の根拠は任意だが、付けたものは同じ規則で確かめ、指定された番号と行を残す。"""
    broken = QUESTION | {"evidence": [FIRST, FIRST | {"end_line": 9}]}
    with pytest.raises(tagging.Failed) as failed:
        _generate(tmp_path, monkeypatch, _Backend(_output(PROPOSAL, questions=(broken,))))
    assert failed.value.reason == "line_out_of_range"
    assert failed.value.fields == {
        "place": "questions[0].evidence[1]", "source": 3, "start_line": 1, "end_line": 9, "line_count": 2,
        "path": SOURCES[0].path,
    }  # fmt: skip


TAGGED = "---\nid: x\n---\n\n 対象は「全国」\u2028の店舗。 \n以上\n"


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize("ending", [True, False])
@pytest.mark.parametrize(
    ("start", "end", "quote"),
    [
        (1, 1, "---"),
        (5, 5, " 対象は「全国」\u2028の店舗。 "),
        (3, 5, "---\n\n 対象は「全国」\u2028の店舗。 "),
        (6, 6, "以上"),
        (1, 6, TAGGED.removesuffix("\n")),
    ],
)
def test_quote_is_cut_from_the_original_lines(tmp_path, monkeypatch, newline, ending, start, end, quote):
    """Issue #279 AC-1・AC-2: 見せた行番号のとおりに原文を取り出し、最後の行の改行だけを除く。"""
    text = (TAGGED if ending else TAGGED.removesuffix("\n")).replace("\n", newline)
    sources = (SOURCES[0], Source("m/2.md", "2026-06-02", text, "v"))
    backend = _Backend(_output(PROPOSAL | {"evidence": [{"source": 4, "start_line": start, "end_line": end}]}))
    result = _generate(tmp_path, monkeypatch, backend, sources)
    assert result.proposals[0].evidence == (Evidence("m/2.md", "2026-06-02", quote.replace("\n", newline)),)
    assert f">>>\n1: ---{newline}2: id: x{newline}3: ---{newline}4: {newline}5:  対象は" in backend.prompts[0]
    assert f"{newline}6: 以上\n<<</" in backend.prompts[0]


@pytest.mark.parametrize(("start", "end"), [(2, 2), (2, 3)])
def test_blank_lines_are_not_evidence(tmp_path, monkeypatch, start, end):
    """Issue #279 AC-3"""
    sources = (Source("m/1.md", "2026-06-01", "決定\n\n \u3000\n", "v"),)
    evidence = [{"source": 3, "start_line": start, "end_line": end}]
    with pytest.raises(tagging.Failed) as failed:
        _generate(tmp_path, monkeypatch, _Backend(_output(PROPOSAL | {"evidence": evidence})), sources)
    assert failed.value.reason == "blank_quote"


def test_the_same_sentence_on_two_lines_is_one_side_of_a_conflict(tmp_path, monkeypatch):
    """Issue #279 AC-4: 行が違っても、同じ資料の同じ引用は 1 件と数える。"""
    sources = (Source("m/1.md", "2026-06-01", "対象は全国\n対象は全国\n", "v"),)
    evidence = [{"source": 3, "start_line": line, "end_line": line} for line in (1, 2)]
    with pytest.raises(tagging.Failed) as failed:
        _generate(tmp_path, monkeypatch, _Backend(_output(questions=(CONFLICT | {"evidence": evidence},))), sources)
    assert failed.value.reason == "missing_evidence"


@pytest.mark.parametrize(
    ("change", "accepted"),
    [
        ({}, False),
        ({"evidence": [FIRST]}, False),
        ({"evidence": [FIRST, FIRST]}, False),  # 同じ引用の繰り返しは対比にならない
        ({"current": CURRENT}, False),  # 議事録の引用が無い
        ({"evidence": [FIRST, SECOND]}, True),
        ({"current": CURRENT, "evidence": [SECOND]}, True),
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
    ("field", "source", "quote"),
    [
        ("scope", 1, "対象:  「全国」\r\nの店舗 "),
        ("stakeholders", 2, "Alice"),
        ("scope", 2, None),
        ("stakeholders", 1, None),
    ],
)
def test_current_is_cut_from_the_file_of_its_field(tmp_path, monkeypatch, field, source, quote):
    """今の記述も原文から取り出す。指せるのはその項目のファイルだけ（前置と同じ名前の揺れを含む）。"""
    context = {"Charter.md": "# 範囲\r\n対象:  「全国」\r\nの店舗 \r\n", "Stakeholders.md": "# 関係者\nAlice"}
    current = {"source": source, "start_line": 2, "end_line": 3 if source == 1 else 2}
    backend = _Backend(_output(PROPOSAL | {"field": field, "current": current}))
    if quote is not None:
        assert _generate(tmp_path, monkeypatch, backend, context=context).proposals[0].current == quote
        return
    with pytest.raises(tagging.Failed) as failed:
        _generate(tmp_path, monkeypatch, backend, context=context)
    assert (failed.value.reason, failed.value.fields["place"]) == ("wrong_source", "proposals[0].current")
    assert failed.value.fields["path"] == f"0_KeyContext/{list(context)[source - 1]}"


def test_without_context_files_the_minutes_start_at_one(tmp_path, monkeypatch):
    """基本文脈が無い案件では、議事録が 1 から始まる。"""
    proposal = PROPOSAL | {"current": None, "evidence": [FIRST | {"source": 1}]}
    result = _generate(tmp_path, monkeypatch, _Backend(_output(proposal)), context={})
    assert result.proposals[0].evidence[0].path == SOURCES[0].path


def test_a_whole_number_written_as_a_float_is_a_source_number(tmp_path, monkeypatch):
    """JSON Schema は 1.0 も整数として通す。"""
    output = _output(PROPOSAL | {"evidence": [{"source": 3.0, "start_line": 1.0, "end_line": 1.0}]})
    assert _generate(tmp_path, monkeypatch, _Backend(output)).proposals[0].evidence[0].path == SOURCES[0].path


@pytest.mark.parametrize(("questions", "status"), [((QUESTION,), "needs_review"), ((), "no_change")])
def test_status_without_proposals(tmp_path, monkeypatch, questions, status):
    """AC-4・AC-5: 問いだけなら要確認、何も無ければ変更不要。"""
    assert _generate(tmp_path, monkeypatch, _Backend(_output(questions=questions))).status == status


def test_twenty_minutes_are_sent_whole_in_one_call(tmp_path, monkeypatch):
    """AC-6: 20 件の原文を、省かず古い順のまま 1 回で渡す。"""
    sources = [Source(f"m/{i}.md", f"2026-04-{i:02d}", f"発言{i}。" * 5_000, f"v{i}") for i in range(1, 21)]
    backend = _Backend(_output())
    _generate(tmp_path, monkeypatch, backend, sources)
    (prompt,) = backend.prompts
    places = [prompt.index(source.text) for source in sources]
    assert places == sorted(places)
    assert "\n1: # 範囲\n2: - 対象は全国の店舗\n<<</基本文脈 1 " in prompt


def test_input_over_the_limit_fails_without_a_call(tmp_path, monkeypatch):
    """AC-6: 上限を超えたら、減らして呼ばずに失敗する。"""
    monkeypatch.setattr(digest, "INPUT_LIMIT_BYTES", 10)
    backend = _Backend(_output(PROPOSAL))
    with pytest.raises(tagging.Failed) as failed:
        _generate(tmp_path, monkeypatch, backend)
    assert failed.value.reason == "input_too_large"
    assert backend.prompts == []


def test_line_numbers_count_toward_the_input_limit(tmp_path, monkeypatch):
    """Issue #279 AC-5: 行番号を足して上限を超えたら、切り詰めず、呼ばずに失敗する。"""
    sources = (Source("m/1.md", "2026-06-01", "あ\n" * 1_000, "v"),)
    accepted = _Backend(_output())
    _generate(tmp_path, monkeypatch, accepted, sources)
    system = catchup.stages.DOBERMAN_CATCHUP.system_prompt
    size = len((accepted.prompts[0] + system).encode("utf-8"))
    numbers = sum(len(f"{line}: ") for line in range(1, 1_001))
    monkeypatch.setattr(digest, "INPUT_LIMIT_BYTES", size - numbers)  # 番号が無ければ収まる大きさ
    backend = _Backend(_output())
    with pytest.raises(tagging.Failed) as failed:
        _generate(tmp_path, monkeypatch, backend, sources)
    assert (failed.value.reason, failed.value.fields["input_bytes"]) == ("input_too_large", size)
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


@pytest.mark.parametrize("margin", [0, -1])
def test_fits_counts_the_same_bytes_as_generation(monkeypatch, margin):
    """行番号と指示文を含めて数える。"""
    source = Source("a.md", "2026-05-01", "一行目\n二行目\n", "0")
    prompt = catchup.rules.build_prompt([source], {})
    size = len((prompt + catchup.stages.DOBERMAN_CATCHUP.system_prompt).encode("utf-8"))
    monkeypatch.setattr(digest, "INPUT_LIMIT_BYTES", size + margin)
    assert catchup.fits([source], {}) is (margin == 0)
