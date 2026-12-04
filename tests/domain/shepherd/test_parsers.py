"""Tests for domain/shepherd/parsers.py — schema validation + soft fail。

parser は ``TurnResult`` を受け、``structured_output`` を第一入力にして無ければ最終テキストから
JSON を切り出す（#1347）。本ファイルの ``_pre`` は「text しか無い turn」を作る
ショートハンドで、text fallback 経路をそのまま踏む。structured output 経路は
``TestStructuredOutputIsFirstInput`` が受け持つ。
"""

from __future__ import annotations

from doggies.domain.common.ports import TurnResult
from doggies.domain.shepherd.parsers import (
    SOURCE_STRUCTURED,
    SOURCE_TEXT_FALLBACK,
    parse_pre_meeting_context,
    structured_source,
)
from doggies.domain.shepherd.types import AgendaPosition, PreMeetingContext


def _turn(text: str = "", structured: object | None = None) -> TurnResult:
    return TurnResult(text=text, session_id="sid", structured_output=structured)


def _pre(raw: str):
    """text しか持たない turn として ``parse_pre_meeting_context`` を呼ぶ。"""
    return parse_pre_meeting_context(_turn(raw))


_MIN_VALID_PRE_MEETING_DICT = {
    "root_question": "Q?",
    "day_one_hypothesis": ["H1"],
    "recent_decisions": ["d1"],
    "suggested_agenda": ["A?"],
    "position_to_agenda": [{"position": "P1", "reasons": ["r1"]}],
}


def _pre_meeting_json(**overrides) -> str:
    """schema-valid pre-meeting JSON を最小例から overrides で部分更新して返す。"""
    import json as _json

    data = {**_MIN_VALID_PRE_MEETING_DICT, **overrides}
    return _json.dumps(data)


class TestParsePreMeetingContextValid:
    def test_full_context_returns_typed(self):
        raw = _pre_meeting_json(
            day_one_hypothesis=["H1", "H2"],
            recent_decisions=["d1", "d2"],
            suggested_agenda=["A1?", "A2?"],
            position_to_agenda=[
                {"position": "P1", "reasons": ["r1a", "r1b"]},
                {"position": "P2", "reasons": ["r2"]},
            ],
        )
        result = _pre(raw)
        assert result.invalid_response is None
        assert isinstance(result.context, PreMeetingContext)
        assert result.context.root_question == "Q?"
        assert result.context.day_one_hypothesis == ["H1", "H2"]
        assert result.context.recent_decisions == ["d1", "d2"]
        assert result.context.suggested_agenda == ["A1?", "A2?"]
        assert result.context.position_to_agenda == [
            AgendaPosition(position="P1", reasons=["r1a", "r1b"]),
            AgendaPosition(position="P2", reasons=["r2"]),
        ]

    def test_minimal_valid_payload(self):
        result = _pre(_pre_meeting_json())
        assert result.context is not None
        assert result.context.day_one_hypothesis == ["H1"]
        assert result.context.position_to_agenda == [AgendaPosition(position="P1", reasons=["r1"])]


class TestParsePreMeetingContextSoftFail:
    """Parse / schema validate に失敗したら invalid_response を合成して返す。"""

    def test_invalid_json_returns_invalid_response(self):
        raw = "this is not json"
        result = _pre(raw)
        assert result.context is None
        assert result.invalid_response == raw

    def test_missing_required_field_invalid_response(self):
        # position_to_agenda 欠落 → schema violation
        raw = (
            '{"root_question": "Q?", '
            '"day_one_hypothesis": ["H"], '
            '"recent_decisions": ["d"], '
            '"suggested_agenda": ["A?"]}'
        )
        result = _pre(raw)
        assert result.context is None
        assert result.invalid_response == raw

    def test_old_hypothesis_field_name_invalid_response(self):
        # 旧フィールド名 "hypothesis" は新 schema では unknown
        raw = (
            '{"root_question": "Q?", '
            '"hypothesis": ["H"], '
            '"recent_decisions": ["d"], '
            '"suggested_agenda": ["A?"], '
            '"position_to_agenda": [{"position": "P", "reasons": ["r"]}]}'
        )
        result = _pre(raw)
        assert result.context is None

    def test_empty_arrays_invalid_response(self):
        # minItems: 1 全フィールドに適用、空配列は禁止
        raw = _pre_meeting_json(day_one_hypothesis=[])
        result = _pre(raw)
        assert result.context is None

    def test_position_with_no_reasons_invalid_response(self):
        # reasons 空配列 → minItems: 1 違反
        raw = _pre_meeting_json(position_to_agenda=[{"position": "P", "reasons": []}])
        result = _pre(raw)
        assert result.context is None

    def test_extra_field_invalid_response(self):
        # additionalProperties: false に違反
        raw = _pre_meeting_json(current_step="Step 1")
        result = _pre(raw)
        assert result.context is None


class TestGuidanceNotEnforced:
    """#1347: 文字数 / 件数は description の目安であって不変則ではない。

    Anthropic の Structured Outputs は ``maxLength`` / ``maxItems`` / ``minimum`` を
    非対応と明示しており、schema に書いてもモデルには効かない。2026-09-17 の英語会議では
    ``maxLength`` 超過だけを理由に 6 件の助言が全部棄却され、会議中 1 件も届かなかった（助言は #3185 で
    無くなった）。以後、目安の超過は棄却の理由にしない。
    """

    def test_pre_meeting_over_length_and_count_is_accepted(self):
        result = _pre(
            _pre_meeting_json(
                root_question="Q" * 200,
                day_one_hypothesis=["H1", "H2", "H3", "H4"],
                recent_decisions=["d1", "d2", "d3", "d4", "d5"],
                suggested_agenda=["A1?", "A2?", "A3?", "A4?"],
                position_to_agenda=[{"position": "P" * 200, "reasons": ["r1", "r2", "r3"]}],
            )
        )
        assert result.context is not None
        assert len(result.context.recent_decisions) == 5


class TestStructuredOutputIsFirstInput:
    """#1347: backend が形を保証した ``structured_output`` を先に読み、無い turn だけ text へ落ちる。"""

    def test_structured_output_wins_over_text(self):
        turn = _turn(
            text=_pre_meeting_json(root_question="FromText?"),
            structured=dict(_MIN_VALID_PRE_MEETING_DICT),
        )
        result = parse_pre_meeting_context(turn)
        assert result.context is not None
        assert result.context.root_question == "Q?"
        assert structured_source(turn) == SOURCE_STRUCTURED

    def test_malformed_structured_output_does_not_fall_back_to_text(self):
        """schema 違反の structured_output は soft-fail。text の別 JSON で取り繕わない。"""
        turn = _turn(text=_pre_meeting_json(), structured={"root_question": "Q?"})
        result = parse_pre_meeting_context(turn)
        assert result.context is None

    def test_pre_meeting_reads_structured_output(self):
        turn = _turn(text="not json", structured=dict(_MIN_VALID_PRE_MEETING_DICT))
        result = parse_pre_meeting_context(turn)
        assert result.context is not None
        assert result.context.root_question == "Q?"
        assert structured_source(turn) == SOURCE_STRUCTURED

    def test_non_dict_structured_output_falls_back_to_text(self):
        """一部 backend は list / str を載せうる。dict でなければ text 経路に落とす。"""
        turn = _turn(text=_pre_meeting_json(), structured=["not", "a", "dict"])
        result = parse_pre_meeting_context(turn)
        assert result.context is not None
        assert structured_source(turn) == SOURCE_TEXT_FALLBACK


class TestParseMinutesSummary:
    """#2196 AC-16: 議論サマリの型付き 4 欄。揃わなければ None（呼び出し側が生テキストで配信する）。"""

    _FULL = (
        "背景: 来期予算の前提確認\n"
        "トピック: 販促費の配分\n"
        "議論の流れ: 前年比の妥当性を確認した\n"
        "結論: 次回までに再試算する"
    )

    def test_four_labels_fill_all_fields(self):
        from doggies.domain.shepherd.parsers import parse_minutes_summary
        from doggies.domain.shepherd.types import MinutesSummary

        assert parse_minutes_summary(self._FULL) == MinutesSummary(
            background="来期予算の前提確認",
            topic="販促費の配分",
            discussion="前年比の妥当性を確認した",
            conclusion="次回までに再試算する",
        )

    def test_tolerates_minor_formatting_drift(self):
        from doggies.domain.shepherd.parsers import parse_minutes_summary

        text = "- **背景**：前提確認\n* トピック: 配分\n議論の流れ: 確認した\n  続きの行\n\n**結論**: 再試算"
        summary = parse_minutes_summary(text)
        assert summary is not None
        assert summary.background == "前提確認"
        assert summary.discussion == "確認した 続きの行"
        assert summary.conclusion == "再試算"

    def test_missing_field_is_none(self):
        from doggies.domain.shepherd.parsers import parse_minutes_summary

        assert parse_minutes_summary("\n".join(self._FULL.splitlines()[:3])) is None
        assert parse_minutes_summary(self._FULL.replace("結論: 次回までに再試算する", "結論: ")) is None

    def test_legacy_numbered_list_is_none(self):
        from doggies.domain.shepherd.parsers import parse_minutes_summary

        assert parse_minutes_summary("1. 予算の前提を確認\n2. 販促費を議論\n3. 再試算で合意") is None

    def test_empty_and_duplicated_label_are_none(self):
        from doggies.domain.shepherd.parsers import parse_minutes_summary

        assert parse_minutes_summary("") is None
        assert parse_minutes_summary(self._FULL + "\n結論: もう一つ") is None
