"""skill 未解決の判定ロジック（#1568）。

判定は backend をまたぐ単一実装なので、文言の前提はここで固定する。前提にしている
実文言は claude CLI 2.1.220 のバイナリから抽出した実物（``runlog_bridge`` の
コメント参照）。CLI 側の文言が変われば本ファイルが落ちる ＝ 何を前提にしていたかが
差分で分かる、という置き方をしている。
"""

from __future__ import annotations

from typing import Any

import pytest

from doggies.services.llm.runlog_bridge import (
    record_context_compacted,
    record_skill_invoked,
    record_skill_unresolved,
    starts_with_skill_failure,
    unresolved_skill_name,
)


class _TextBlockStub:
    """content が block のリストで来る場合の代役（``.text`` だけ読まれる）。"""

    def __init__(self, text: str) -> None:
        self.text = text


class _FakeRunLog:
    def __init__(self) -> None:
        self.events: list[dict] = []
        self.noted: list[dict] = []

    def event_sync(self, name: str, **fields) -> None:
        self.events.append({"name": name, **fields})

    def mark_failed(self, reason: str, **fields) -> None:
        self.noted.append({"reason": reason, **fields})


class TestUnresolvedSkillName:
    """CLI 2.1.220 が返す失敗 3 形すべてから名前が取れること。"""

    @pytest.mark.parametrize(
        ("content", "expected"),
        [
            # errorCode 2 / skill_invoke_not_found の 3 バリアント
            ("Unknown skill: meeting-minutes", "meeting-minutes"),
            ("Unknown skill: meeting-minutes. Did you mean meeting-notes?", "meeting-minutes"),
            (
                "Unknown skill: load-context. Directory-scoped variants exist: a, b "
                "— invoke the variant whose directory contains the files you are working on.",
                "load-context",
            ),
            # plugin 由来の名前（AGENT_EXTERNAL_SKILLS、#1528）はコロンを含む
            ("Unknown skill: document-skills:pptx", "document-skills:pptx"),
        ],
    )
    def test_extracts_name(self, content: str, expected: str) -> None:
        assert unresolved_skill_name(content) == expected

    @pytest.mark.parametrize(
        "content",
        [
            # 成功時のメッセージ（#1568 AC-5）
            "Launching skill: meeting-minutes",
            # 同じ Skill tool の別の失敗形（本 Issue のスコープ外。誤検知しないこと）
            "Skill meeting-minutes could not be downloaded (network). Proceed without it.",
            "Invalid skill format: /",
            # 通常の tool 出力
            "",
            "total 24\ndrwxr-xr-x  5 tester staff  160 Aug  2 10:00 .",
        ],
    )
    def test_no_match(self, content: str) -> None:
        assert unresolved_skill_name(content) is None

    def test_degenerate_empty_name_yields_none(self) -> None:
        """名前が取れないならイベントを出さない（名前無しでは AC-2 を満たせない）。"""
        assert unresolved_skill_name("Unknown skill: ") is None

    def test_reads_block_list_content(self) -> None:
        blocks = [_TextBlockStub("Unknown skill: meeting-minutes")]
        assert unresolved_skill_name(blocks) == "meeting-minutes"

    def test_name_survives_the_120_char_preview_boundary(self) -> None:
        """判定は切り詰め前の生 content で行う（#1568 AC-8）。"""
        long_name = "a" * 130
        content = f"Unknown skill: {long_name}"
        assert len(content) > 120  # 120 字プレビューでは名前が切れる長さ
        assert unresolved_skill_name(content) == long_name

    def test_signature_beyond_the_preview_boundary_still_matches(self) -> None:
        content = "x" * 200 + " Unknown skill: meeting-minutes"
        assert unresolved_skill_name(content) == "meeting-minutes"


class TestStartsWithSkillFailure:
    """Codex 側の gate（先頭一致）。"""

    def test_true_for_the_message_itself(self) -> None:
        assert starts_with_skill_failure("  Unknown skill: load-context\n") is True

    def test_false_when_merely_quoted_inside_captured_output(self) -> None:
        # events.jsonl を読ませる犬（doggies doctor shepherd）が運ぶ形
        assert starts_with_skill_failure('{"content_preview": "Unknown skill: load-context"}') is False


class TestRecordSkillInvoked:
    def test_emits_the_skill_and_the_notation_handed_over(self) -> None:
        """#2770: 「渡した」記録。記法は backend が依頼の先頭に書いた文字列そのもの。"""
        runlog: Any = _FakeRunLog()
        record_skill_invoked(runlog, stage="post-meeting", skill="meeting-minutes", notation="$meeting-minutes")
        assert runlog.events == [
            {
                "name": "skill_invoked",
                "stage": "post-meeting",
                "skill": "meeting-minutes",
                "notation": "$meeting-minutes",
            }
        ]
        assert runlog.noted == []

    def test_silent_without_a_runlog(self) -> None:
        record_skill_invoked(None, stage="post-meeting", skill="meeting-minutes", notation="/meeting-minutes")


class TestRecordSkillUnresolved:
    def _record(self, content: str, skill_names: tuple[str, ...]) -> _FakeRunLog:
        runlog = _FakeRunLog()
        record_skill_unresolved(
            runlog,
            stage="post-meeting",
            content=content,
            skill_names=skill_names,
            tool_use_id="toolu_1",
        )
        return runlog

    def test_emits_one_error_event_with_the_name(self) -> None:
        runlog = self._record("Unknown skill: meeting-minutes", ("meeting-minutes",))
        assert len(runlog.events) == 1
        event = runlog.events[0]
        assert event["name"] == "skill_unresolved"
        assert event["level"] == "error"
        assert event["stage"] == "post-meeting"
        assert event["skill"] == "meeting-minutes"
        assert event["tool_use_id"] == "toolu_1"

    def test_core_flag_distinguishes_declared_from_hand_placed(self) -> None:
        """その犬の core skill か、ユーザー手置きの呼び損ねか（#1568 AC-3）。"""
        core = self._record("Unknown skill: meeting-minutes", ("meeting-minutes",))
        assert core.events[0]["core"] is True
        assert core.noted == [{"reason": "skill_unresolved", "skill": "meeting-minutes", "stage": "post-meeting"}]

        hand_placed = self._record("Unknown skill: my-own-skill", ("meeting-minutes",))
        assert hand_placed.events[0]["core"] is False
        # 手置き skill はイベントだけ残し run は failed にしない（#1483 の設計どおりの挙動）。
        assert hand_placed.noted == []

    def test_no_normalisation_of_plugin_prefixed_names(self) -> None:
        runlog = self._record("Unknown skill: document-skills:pptx", ("document-skills:pptx",))
        assert runlog.events[0]["core"] is True

    def test_silent_when_content_is_not_a_skill_failure(self) -> None:
        runlog = self._record("Launching skill: meeting-minutes", ("meeting-minutes",))
        assert runlog.events == []
        assert runlog.noted == []


def test_context_compacted_names_missing_and_dropped_fields_without_their_values():
    """#168: 値が無い項目は ``missing_fields``、型違いと知らない項目は値を残さず ``dropped_fields`` に名前だけ。"""
    runlog: Any = _FakeRunLog()

    record_context_compacted(
        runlog,
        stage="chat",
        fields={
            "trigger": "auto",
            "pre_tokens": 355000,
            "post_tokens": None,
            "duration_ms": "118000",
            "user_context": "秘密の要約",
        },
    )

    assert runlog.events == [
        {
            "name": "context_compacted",
            "stage": "chat",
            "trigger": "auto",
            "pre_tokens": 355000,
            "dropped_fields": ["duration_ms", "user_context"],
            "missing_fields": ["post_tokens"],
        }
    ]


def test_context_compacted_without_runlog_writes_nothing():
    record_context_compacted(None, stage="chat", fields={"trigger": "auto"})
