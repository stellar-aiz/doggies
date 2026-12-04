"""shepherd lead の構造化出力 parse + 決定論的描画のテスト (#770)。"""

from __future__ import annotations

import json

from doggies.domain.shepherd.lead import (
    LeadData,
    LeadResult,
    parse_lead,
    render_leader_md,
    render_slack_text,
)


def _data() -> LeadData:
    return LeadData(
        client="○○株式会社",
        last_client_meeting="1_Communication/Minutes/20260601_client.md",
        internal_meetings=[
            "1_Communication/Minutes/20260605_社内PS.md",
            "1_Communication/Minutes/20260610_社内PS.md",
        ],
        previous_discussion=["KPI 設計を議論した", "資料化の宿題をいただいた"],
        next_topics=["ロードマップを共有したい", "優先度を決定したい"],
    )


def _valid_json() -> str:
    return json.dumps(
        {
            "client": "○○株式会社",
            "last_client_meeting": "1_Communication/Minutes/20260601_client.md",
            "internal_meetings": ["1_Communication/Minutes/20260605_社内PS.md"],
            "previous_discussion": ["KPI 設計を議論した"],
            "next_topics": ["優先度を決定したい"],
        },
        ensure_ascii=False,
    )


def _turn(text: str, structured: object | None = None) -> LeadResult:
    return LeadResult(session_id="sid", result=text, structured_output=structured)


class TestParseLead:
    def test_valid_json_returns_leaddata(self):
        data = parse_lead(_turn(_valid_json()))
        assert data is not None
        assert data.client == "○○株式会社"
        assert data.internal_meetings == ["1_Communication/Minutes/20260605_社内PS.md"]
        assert data.next_topics == ["優先度を決定したい"]

    def test_json_in_code_fence_is_extracted(self):
        fenced = f"これが結果です:\n```json\n{_valid_json()}\n```\n"
        assert parse_lead(_turn(fenced)) is not None

    def test_malformed_json_soft_fails_to_none(self):
        assert parse_lead(_turn("これは JSON ではありません")) is None

    def test_schema_violation_soft_fails_to_none(self):
        # next_topics が空 → schema 違反 → soft-fail。
        bad = json.dumps(
            {
                "client": "x",
                "last_client_meeting": "p.md",
                "internal_meetings": [],
                "previous_discussion": ["a"],
                "next_topics": [],
            }
        )
        assert parse_lead(_turn(bad)) is None

    def test_structured_output_is_first_input(self):
        """#1347: structured output が乗った turn は最終テキストを読まない。"""
        import json as _json

        turn = _turn("これは JSON ではありません", structured=_json.loads(_valid_json()))
        data = parse_lead(turn)
        assert data is not None
        assert data.client == "○○株式会社"


class TestRenderLeaderMd:
    def test_frontmatter_and_sections(self):
        md = render_leader_md(_data(), updated_at="2026-06-15 10:00")
        assert "更新日時: 2026-06-15 10:00 (shepherd lead)" in md
        assert "直近クライアントミーティング: 1_Communication/Minutes/20260601_client.md" in md
        assert "    - 1_Communication/Minutes/20260605_社内PS.md" in md
        assert "# 前回打ち合わせの内容" in md
        assert "- KPI 設計を議論した" in md
        assert "# 今回打ち合わせで議論したいこと" in md
        assert "- 優先度を決定したい" in md

    def test_empty_internal_meetings_renders_bare_label(self):
        d = _data()
        d.internal_meetings = []
        md = render_leader_md(d, updated_at="2026-06-15 10:00")
        assert "関連インターナルミーティング:\n---" in md


class TestRenderSlackText:
    def test_contains_client_and_both_sections(self):
        text = render_slack_text(_data())
        assert "○○株式会社" in text
        assert "*前回打ち合わせの内容*" in text
        assert "• KPI 設計を議論した" in text
        assert "*今回打ち合わせで議論したいこと*" in text
        assert "• 優先度を決定したい" in text
