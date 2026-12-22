"""Tests for tui/shepherd/listen.py — ListenTUI layout (#1352) + state management."""

from __future__ import annotations

from doggies.commands.shepherd.event_handlers import _dispatch
from doggies.domain.shepherd import events as ev
from doggies.domain.shepherd.types import (
    AgendaPosition,
    PreMeetingContext,
    PreMeetingResult,
)
from rich.console import Console
from textual import constants
from textual._xterm_parser import XTermParser
from textual.containers import VerticalScroll
from textual.events import Key
from textual.widgets import Input, Static

from doggies.tui.shepherd.listen import ListenApp, ListenTUI


def _make_tui() -> ListenTUI:
    return ListenTUI(project_name="doggies", session_ts="20260417_1530")


def _screen_lines(app: ListenApp) -> list[str]:
    """実際に端末へ出る視覚行（compositor の合成結果）。"""
    return [strip.text for strip in app.screen._compositor.render_strips()]


def _activity_text(tui: ListenTUI) -> str:
    return " ".join(str(line) for line in tui._activity_lines)


def _parse_keys(sequence: str) -> list[Key]:
    parser = XTermParser()
    messages = [*parser.feed(sequence), *parser.feed("")]
    return [message for message in messages if isinstance(message, Key)]


class TestTerminalInput:
    """#1885: kitty protocol を要求せず、IME と既存 bindings を非 kitty 経路で解決する。"""

    def test_listen_app_disables_kitty_keyboard_protocol(self, monkeypatch):
        monkeypatch.setattr(constants, "DISABLE_KITTY_KEY", False)

        ListenApp(_make_tui())

        assert constants.DISABLE_KITTY_KEY is True

    def test_plain_utf8_cjk_is_emitted_unchanged(self):
        for text in ("触りやすく", "あ" * 30):
            keys = _parse_keys(text)
            resolved = "".join(key.character or "" for key in keys)
            assert resolved == text
            assert not resolved.startswith("^[")

    def test_existing_bindings_resolve_without_kitty_protocol(self):
        sequences = {
            "\x03": "ctrl+c",
            "\x1b[5~": "pageup",
            "\x1b[6~": "pagedown",
        }

        for sequence, expected in sequences.items():
            assert [key.key for key in _parse_keys(sequence)] == [expected]


class TestAppLayout:
    """#1353 AC-1: textual 移行後も 4 ペイン構成・比率が #1352 と等価（Pilot で機械検証）。"""

    async def test_panes_exist_and_no_legacy_header(self):
        app = ListenApp(_make_tui())
        async with app.run_test(size=(120, 40)):
            for widget_id in ("main", "left", "right", "context", "meta", "transcript", "shepherd", "chat", "footer"):
                assert app.query_one(f"#{widget_id}") is not None
            assert not app.query("#header")  # 旧 5 行ヘッダは廃止（#1352 決定 #4）

    async def test_left_right_width_ratio_is_1_to_2(self):
        app = ListenApp(_make_tui())
        async with app.run_test(size=(120, 40)):
            left = app.query_one("#left").size.width
            right = app.query_one("#right").size.width
            assert round(right / left) == 2  # 左 1/3 : 右 2/3（決定 #6）

    async def test_transcript_activity_height_ratio_is_1_to_2(self):
        app = ListenApp(_make_tui())
        async with app.run_test(size=(120, 40)):
            transcript = app.query_one("#transcript").size.height
            shepherd = app.query_one("#shepherd").size.height
            assert round(shepherd / transcript) == 2  # transcript = 右カラム上部 1/3（決定 #2）

    async def test_context_meta_height_ratio(self):
        app = ListenApp(_make_tui())
        async with app.run_test(size=(120, 40)):
            context = app.query_one("#context").size.height
            meta = app.query_one("#meta").size.height
            assert context > meta  # 3fr : 2fr（決定は比率 3:2。丸めがあるため大小のみ厳密比較）
            assert round(context / meta) in (1, 2)  # 3:2 → 1.5

    async def test_chat_input_is_docked_below_activity(self):
        app = ListenApp(_make_tui())
        async with app.run_test(size=(120, 40)):
            chat = app.query_one("#chat", Input)
            shepherd = app.query_one("#shepherd")
            assert chat.region.y > shepherd.region.y  # チャットは activity の下（決定 #7）

    async def test_footer_is_one_line(self):
        app = ListenApp(_make_tui())
        async with app.run_test(size=(120, 40)):
            assert app.query_one("#footer").size.height == 1

    async def test_pane_border_titles(self):
        """#1443: chat ペインは backyard chat（自分にしか見えない）だと title で明示する。"""
        app = ListenApp(_make_tui())
        async with app.run_test(size=(120, 40)):
            titles = {
                wid: str(app.query_one(f"#{wid}").border_title)
                for wid in ("chat", "context", "meta", "transcript", "shepherd")
            }
        assert titles["chat"] == "Backyard Chat (only visible to you)"
        assert titles["context"] == "Context"
        assert titles["meta"] == "Meta"
        assert titles["transcript"] == "Transcript"
        assert titles["shepherd"] == "Shepherd Activity"


class TestChatInput:
    """#1353 AC-4/AC-8: 入力 submit → inbound queue / 無効経路では案内行。"""

    async def test_submit_puts_question_on_inbound_queue(self):
        import asyncio

        tui = _make_tui()
        inbound: asyncio.Queue[str] = asyncio.Queue()
        app = ListenApp(tui, chat_inbound=inbound)
        async with app.run_test(size=(120, 40)) as pilot:
            chat = app.query_one("#chat", Input)
            chat.value = "今の論点を整理して"
            await pilot.press("enter")
            assert inbound.get_nowait() == "今の論点を整理して"
            assert chat.value == ""  # 送信後はクリア
            # echo は domain の ChatMessage event が担うため、submit 時点では履歴に積まない
            assert "今の論点" not in _activity_text(tui)

    async def test_submit_disabled_shows_notice(self):
        tui = _make_tui()
        app = ListenApp(tui, chat_inbound=None, chat_disabled_hint="チャットは join でのみ利用可能")
        async with app.run_test(size=(120, 40)) as pilot:
            chat = app.query_one("#chat", Input)
            assert "join でのみ利用可能" in (chat.placeholder or "")
            chat.value = "質問"
            await pilot.press("enter")
            assert "join でのみ利用可能" in _activity_text(tui)

    async def test_ctrl_c_raises_sigint_to_self(self, monkeypatch):
        """Ctrl+C キーは本物の SIGINT に変換され、既存の停止経路へ流れる（AC-3 の機械側検証）。"""
        import os
        import signal as signal_mod

        sent: list[tuple[int, int]] = []
        monkeypatch.setattr(os, "kill", lambda pid, sig: sent.append((pid, sig)))
        app = ListenApp(_make_tui())
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.press("ctrl+c")
        assert (os.getpid(), signal_mod.SIGINT) in sent


class TestChatState:
    """#1353 意思決定 #4: 会話ログは activity 履歴に ``[CHAT]`` 行で積まれる。"""

    def test_add_chat_you_is_single_line(self):
        tui = _make_tui()
        tui.add_chat_question("この数字の\n根拠は？")
        assert "[CHAT] >" in _activity_text(tui)
        assert "この数字の 根拠は？" in _activity_text(tui)  # 改行は畳んで 1 行

    def test_add_chat_reply_appends_and_clears_thinking(self):
        tui = _make_tui()
        tui.set_thinking()
        tui.add_chat_reply("根拠は 7/21 議事録の決定事項です")
        assert tui._thinking is False
        assert "[CHAT] <" in _activity_text(tui)
        assert "7/21 議事録" in _activity_text(tui)

    def test_add_chat_reply_truncates_long_reply(self):
        tui = _make_tui()
        tui.add_chat_reply("\n".join(f"row {i}" for i in range(30)))
        text = _activity_text(tui)
        assert "row 0" in text
        assert "row 29" not in text  # _CHAT_REPLY_MAX_LINES で打ち切り

    def test_chat_pairs_interleave_with_activity_history(self):
        tui = _make_tui()
        tui.add_chat_notice("会議を開始しました")
        tui.add_chat_question("Q1")
        tui.add_chat_reply("A1")
        text = _activity_text(tui)
        assert "会議を開始しました" in text and "Q1" in text and "A1" in text


class TestMeta:
    """AC-2: 実行メタデータの常設表示。pre-meeting 到着で消えない。"""

    def test_set_meta_stores_fields(self):
        tui = _make_tui()
        tui.set_meta({"cwd": "/path/to/project", "backend": "claude"})
        assert tui._meta_fields == {"cwd": "/path/to/project", "backend": "claude"}

    def test_meta_survives_pre_meeting(self):
        tui = _make_tui()
        tui.set_meta({"cwd": "/path/to/project"})
        tui.set_pre_meeting(PreMeetingResult(context=None, invalid_response="raw"))
        assert tui._meta_fields == {"cwd": "/path/to/project"}

    def test_append_status_accumulates(self):
        tui = _make_tui()
        tui.append_status("audio source: ready")
        tui.append_status("SDK: connected")
        assert len(tui._status_lines) == 2


class TestAddTranscript:
    def test_appends_line(self):
        tui = _make_tui()
        tui.add_transcript("こんにちは")
        assert len(tui._transcript_lines) == 1

    def test_remote_line_is_magenta(self):
        tui = _make_tui()
        tui.add_transcript("[remote] 相手の発言")
        rendered = tui._transcript_lines[-1]
        # The Text object has spans; the last span covers the [remote] portion
        spans_styles = [str(s.style) for s in rendered.spans]
        assert any("magenta" in s for s in spans_styles)

    def test_onsite_line_no_magenta(self):
        tui = _make_tui()
        tui.add_transcript("[onsite] 自分の発言")
        rendered = tui._transcript_lines[-1]
        spans_styles = [str(s.style) for s in rendered.spans]
        assert not any("magenta" in s for s in spans_styles)

    def test_caps_at_max(self):
        tui = _make_tui()
        for i in range(tui.MAX_TRANSCRIPT_LINES + 50):
            tui.add_transcript(f"line {i}")
        assert len(tui._transcript_lines) == tui.MAX_TRANSCRIPT_LINES

    def test_newlines_collapsed_to_spaces_for_display(self):
        tui = _make_tui()
        tui.add_transcript("line1\nline2\r\nline3")
        rendered = str(tui._transcript_lines[-1])
        assert "\n" not in rendered
        assert "line1 line2 line3" in rendered

    def test_internal_consecutive_spaces_collapsed(self):
        """Multiple consecutive spaces within a line should collapse to one."""
        tui = _make_tui()
        tui.add_transcript("やっぱり                           これって")
        rendered = str(tui._transcript_lines[-1])
        body = rendered.split("  ", 1)[1]  # strip "HH:MM:SS  " prefix
        assert body == "やっぱり これって"

    def test_leading_trailing_whitespace_trimmed(self):
        tui = _make_tui()
        tui.add_transcript("   hello world   ")
        rendered = str(tui._transcript_lines[-1])
        body = rendered.split("  ", 1)[1]
        assert body == "hello world"

    def test_tabs_collapsed_to_single_space(self):
        tui = _make_tui()
        tui.add_transcript("foo\t\tbar\t\t\tbaz")
        rendered = str(tui._transcript_lines[-1])
        assert "\t" not in rendered
        assert "foo bar baz" in rendered

    def test_mixed_whitespace_all_collapsed(self):
        """Mix of newlines, tabs, spaces, and full-width spaces."""
        tui = _make_tui()
        tui.add_transcript("a\n\n  b\t\tc    d\r\ne")
        rendered = str(tui._transcript_lines[-1])
        assert "a b c d e" in rendered

    def test_empty_input_produces_empty_display(self):
        tui = _make_tui()
        tui.add_transcript("   \n\n\t  ")
        # Should still add an entry (even if empty), just timestamp + nothing
        assert len(tui._transcript_lines) == 1


class TestActivityHistory:
    """AC-5: 履歴 append 型。チャットと tool の行が後続 event で消えない。"""

    def test_history_accumulates_across_turns(self):
        """置換ではなく append: 過去の行が後続 event で消えない。"""
        tui = _make_tui()
        tui.add_chat_question("Q1")
        tui.add_chat_reply("A1")
        tui.add_chat_question("Q2")
        tui.add_chat_reply("A2")
        text = _activity_text(tui)
        assert all(word in text for word in ("Q1", "A1", "Q2", "A2"))

    def test_thinking_is_transient_not_history(self):
        tui = _make_tui()
        tui.set_thinking()
        assert tui._thinking is True
        assert len(tui._activity_lines) == 0  # 履歴には積まない
        tui.add_chat_reply("応答")
        assert tui._thinking is False  # 応答が出たら thinking は消える

    def test_set_raw_truncates(self):
        tui = _make_tui()
        tui.set_raw("\n".join(f"row {i}" for i in range(50)), label="議事録")
        text = _activity_text(tui)
        assert "row 0" in text
        assert "row 49" not in text  # max_lines=5 で打ち切り

    def test_set_error_appends(self):
        tui = _make_tui()
        tui.set_error("boom")
        assert "boom" in _activity_text(tui)

    def test_caps_at_max_activity_lines(self):
        tui = _make_tui()
        for i in range(tui.MAX_ACTIVITY_LINES + 50):
            tui.set_error(f"e{i}")
        assert len(tui._activity_lines) == tui.MAX_ACTIVITY_LINES


class TestActivityScroll:
    """#1444: activity ペインは全量描画（crop 廃止）＋ 下端追従 ＋ スクロール可能。"""

    # 1 行が右カラム（2/3 幅）で複数視覚行に折り返す長さ。空白が無いので 1 単語扱いになる。
    WRAPPING_REPLY = "あ" * 400

    @staticmethod
    def _fill(tui: ListenTUI, count: int = 40) -> None:
        for i in range(count):
            tui.add_chat_notice(f"notice-{i}")

    def test_max_activity_lines_is_scrollback_depth(self):
        """AC-5: 表示 crop をやめた分、buffer は scrollback 深度として持つ。"""
        assert ListenTUI.MAX_ACTIVITY_LINES == 1000

    async def test_pane_is_vertical_scroll_and_holds_whole_buffer(self):
        """AC-1: `#shepherd` は VerticalScroll。buffer 全量が仮想領域に載る。"""
        tui = _make_tui()
        app = ListenApp(tui)
        async with app.run_test(size=(120, 40)) as pilot:
            scroll = app.query_one("#shepherd", VerticalScroll)
            assert scroll.max_scroll_y == 0  # 内容が短いうちはスクロールしない（上詰め）
            self._fill(tui)
            app._sync()
            await pilot.pause()
            assert scroll.max_scroll_y > 0  # widget 高で crop せず全量が載っている

    async def test_latest_visual_line_visible_after_wrapped_reply(self):
        """AC-2: 折返しを伴う長い chat 応答の直後でも最新行が視界にある。"""
        tui = _make_tui()
        app = ListenApp(tui)
        async with app.run_test(size=(120, 40)) as pilot:
            scroll = app.query_one("#shepherd", VerticalScroll)
            self._fill(tui, 20)
            tui.add_chat_reply(self.WRAPPING_REPLY)
            tui.set_error("最新の行")
            app._sync()
            await pilot.pause()
            assert scroll.is_vertical_scroll_end
            assert any("最新の行" in line for line in _screen_lines(app))

    async def test_page_up_parks_and_new_lines_do_not_pull_back(self):
        """AC-3: 上へスクロール中は新着で下端へ引き戻されない。"""
        tui = _make_tui()
        app = ListenApp(tui)
        async with app.run_test(size=(120, 40)) as pilot:
            scroll = app.query_one("#shepherd", VerticalScroll)
            self._fill(tui)
            app._sync()
            await pilot.pause()

            await pilot.press("pageup")
            await pilot.pause()
            parked = scroll.scroll_offset.y
            assert parked < scroll.max_scroll_y  # 実際に上へ動いた

            tui.set_error("新着")
            app._sync()
            await pilot.pause()
            assert scroll.scroll_offset.y == parked

    async def test_returning_to_bottom_resumes_follow(self):
        """AC-4: 下端へ戻すと追従が再開する（下端での余分な PageDown で解除されたままにしない）。"""
        tui = _make_tui()
        app = ListenApp(tui)
        async with app.run_test(size=(120, 40)) as pilot:
            scroll = app.query_one("#shepherd", VerticalScroll)
            self._fill(tui)
            app._sync()
            await pilot.pause()

            await pilot.press("pageup")
            await pilot.pause()
            for _ in range(4):  # 下端に着いた後も余分に叩く
                await pilot.press("pagedown")
                await pilot.pause()
            assert scroll.is_vertical_scroll_end

            tui.set_error("追従再開後の新着")
            app._sync()
            await pilot.pause()
            assert scroll.is_vertical_scroll_end
            assert any("追従再開後の新着" in line for line in _screen_lines(app))

    async def test_transcript_pane_is_out_of_scope(self):
        """AC-6: Transcript は同構造だが本 Issue の対象外。Static + height crop のまま。"""
        tui = _make_tui()
        app = ListenApp(tui)
        async with app.run_test(size=(120, 40)):
            transcript = app.query_one("#transcript")
            assert isinstance(transcript, Static)
            assert not isinstance(transcript, VerticalScroll)
        for i in range(20):
            tui.add_transcript(f"line {i}")
        # 1 行目は入力状態ヘッダ（#2569）。残り 2 行に最新の transcript を下詰めする。
        lines = _rendered_lines(tui.render_transcript(3))
        assert len([line for line in lines if line]) == 3
        assert "line 19" in lines[2] and "line 18" in lines[1]


class TestPreMeeting:
    def test_set_pre_meeting_with_context_marks_loaded(self):
        tui = _make_tui()
        ctx = PreMeetingContext(
            root_question="Q?",
            day_one_hypothesis=["H."],
            recent_decisions=["d1"],
            suggested_agenda=["A?"],
            position_to_agenda=[AgendaPosition(position="P", reasons=["r"])],
        )
        tui.set_pre_meeting(PreMeetingResult(context=ctx))
        assert tui._pre_meeting_loaded is True
        assert tui._pre_meeting is not None

    def test_set_pre_meeting_with_invalid_response_still_loaded(self):
        tui = _make_tui()
        tui.set_pre_meeting(PreMeetingResult(context=None, invalid_response="raw text"))
        # invalid_response でもパネルは表示状態に切り替える（loading へは戻さない）
        assert tui._pre_meeting_loaded is True
        assert tui._pre_meeting is not None

    def test_set_pre_meeting_error_marks_loaded(self):
        tui = _make_tui()
        tui.set_pre_meeting_error("network down")
        assert tui._pre_meeting_loaded is True
        assert tui._pre_meeting is not None


# schema（core/schema/shepherd_pre_meeting.json）の字数上限いっぱいで空白を含まない CJK。
# 1/3 幅の context ペイン（≒ 36 桁）では必ず折り返す。
_LONG_CJK_CONTEXT = PreMeetingContext(
    root_question="架空の食品卸サンプル商事の営業部門において営業担当者一人当たりの売上を数年以内に大きく引き上げるための最も効果的な打ち手は何か",
    day_one_hypothesis=[
        "既存顧客の深掘りではなく未取引の地域小売店への新規開拓に人員を再配分することが最大のレバーである"
    ],
    recent_decisions=["前回の会議で新規開拓の対象を一定規模以上の地域小売店に限定することが決定された"],
    suggested_agenda=["新規開拓に人員を再配分する場合に既存顧客への対応品質をどう維持するのか"],
    position_to_agenda=[
        AgendaPosition(
            position="既存顧客への定型対応は本社の受注窓口へ集約し営業担当者は新規開拓に専念させるべきである",
            reasons=["定型対応は標準化が効く業務であり集約による品質向上と工数削減が同時に実現できるため"],
        )
    ],
)

_CONTEXT_PANE_WIDTH = 36  # 120 桁端末で左カラム 1/3 − border − padding


def _context_lines(tui: ListenTUI, width: int = _CONTEXT_PANE_WIDTH) -> list[str]:
    """context ペインをオフラインレンダリングして視覚行の list を返す。"""
    from rich.console import Console

    console = Console(record=True, width=width, force_terminal=False)
    console.print(tui.render_context())
    return [line.rstrip() for line in console.export_text().split("\n")]


class TestPreMeetingRendering:
    """#1442: 長文 CJK が折り返しても hanging indent が保たれる（オフライン描画で検証）。"""

    def _rendered(self) -> list[str]:
        tui = _make_tui()
        tui.set_pre_meeting(PreMeetingResult(context=_LONG_CJK_CONTEXT))
        return _context_lines(tui)

    def test_wraps_and_is_not_a_single_line(self):
        """前提: fixture はこの幅で実際に折り返している（折り返さないと本 Issue が検証されない）。"""
        lines = self._rendered()
        assert len(lines) > 12
        assert all(len(line) <= _CONTEXT_PANE_WIDTH for line in lines)

    def test_no_orphan_marker_line(self):
        """マーカー（`-` / `Q:` / `A:` / `∵`）だけが取り残された行が生じない（AC-1）。"""
        import re

        for line in self._rendered():
            stripped = line.strip()
            assert stripped != "-"
            assert stripped != "∵"
            assert not re.fullmatch(r"(\d+\. )?[QA]:", stripped)

    def test_continuation_lines_align_to_body_column(self):
        """折返しの継続行が、その行の本文開始カラムに揃う（AC-2）。"""
        lines = self._rendered()
        # マーカー文字列 → 本文開始カラム（= マーカーの表示幅）
        for marker, body_col in (("Question: ", 10), ("  - ", 4), ("  1. Q: ", 8), ("     A: ", 8), ("        ∵ ", 10)):
            idx = next(i for i, line in enumerate(lines) if line.startswith(marker))
            assert lines[idx][body_col] != " "  # 1 行目の本文は本文列から始まる
            nxt = lines[idx + 1]
            assert nxt.startswith(" " * body_col), f"{marker!r} の継続行が本文列に揃っていない: {nxt!r}"
            assert nxt[body_col] != " "

    def test_sections_separated_by_blank_line(self):
        """Question / Hypothesis / Decisions / Agenda & Position の間に空行が入る（AC-3）。"""
        lines = self._rendered()
        for heading in ("Hypothesis:", "Decisions:", "Agenda & Position:"):
            idx = lines.index(heading)
            assert lines[idx - 1] == "", f"{heading} の前に空行が無い"
        assert lines[0].startswith("Question: ")  # 先頭セクションの前には空行を入れない

    def test_invalid_response_soft_fail_unchanged(self):
        """soft-fail（`(invalid_response)` + raw）の表示は現状維持（AC-4）。"""
        tui = _make_tui()
        tui.set_pre_meeting(PreMeetingResult(context=None, invalid_response="broken json here"))
        lines = _context_lines(tui)
        assert lines[0] == "(invalid_response)"
        assert "broken json here" in "".join(lines[1:])


class TestContextScroll:
    """#1457: Context ペインは表示領域を超える本文でもスクロール可能（トラックパッド想定）。

    Activity ペイン（#1444・``TestActivityScroll``）と同型の検証。Context は pre-meeting 時に
    1 度だけ確定し会議中に追記されないため（意思決定 #1）、下端 anchor の検証は行わない。
    """

    @staticmethod
    def _long_error(lines: int = 60) -> str:
        return "\n".join(f"context line {i}: これは長めのコンテキスト本文です。" for i in range(lines))

    async def test_context_is_vertical_scroll_and_allows_scroll(self):
        """AC-1: `#context` は VerticalScroll で、表示領域を超えると scrollable になる。"""
        tui = _make_tui()
        app = ListenApp(tui)
        async with app.run_test(size=(120, 40)) as pilot:
            scroll = app.query_one("#context", VerticalScroll)
            assert scroll.max_scroll_y == 0  # 内容が短いうちはスクロールしない（上詰め、AC-3）
            tui.set_pre_meeting_error(self._long_error())
            app._sync()
            await pilot.pause()
            assert scroll.max_scroll_y > 0  # widget 高で crop せず全量が載っている
            assert scroll.allow_vertical_scroll is True

    async def test_scroll_page_down_actually_moves(self):
        """AC-2: スクロール操作（トラックパッド / ホイール相当）で scroll_offset が実際に動く。"""
        tui = _make_tui()
        app = ListenApp(tui)
        async with app.run_test(size=(120, 40)) as pilot:
            scroll = app.query_one("#context", VerticalScroll)
            tui.set_pre_meeting_error(self._long_error())
            app._sync()
            await pilot.pause()

            before = scroll.scroll_offset.y
            scroll.scroll_page_down(animate=False)
            await pilot.pause()
            assert scroll.scroll_offset.y > before

    async def test_short_content_stays_top_anchored_without_extra_space(self):
        """AC-3: 表示領域より短い本文は従来どおり上詰めで、余計な空白スクロール領域が生まれない。"""
        tui = _make_tui()
        app = ListenApp(tui)
        async with app.run_test(size=(120, 40)) as pilot:
            scroll = app.query_one("#context", VerticalScroll)
            tui.set_pre_meeting_error("short context")
            app._sync()
            await pilot.pause()
            assert scroll.max_scroll_y == 0
            assert scroll.scroll_offset.y == 0


def _rendered_lines(renderable, width: int = 160) -> list[str]:
    console = Console(record=True, width=width, force_terminal=False)
    console.print(renderable)
    return [line.rstrip() for line in console.export_text().split("\n")]


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class TestTranscriptInputHeader:
    """#2569: Transcript ペインに音源ごとの入力状態を常設する。会議中は録音だけ（#3185）。"""

    def _tui(self) -> tuple[ListenTUI, _Clock]:
        clock = _Clock()
        return ListenTUI(project_name="doggies", session_ts="20261019_1200", clock=clock), clock

    def _started(self, tui: ListenTUI) -> None:
        _dispatch(ev.SessionStarted("doggies", "20261019_1200"), tui)

    def test_off_header_and_recording_placeholder(self):
        """AC-1"""
        tui, _ = self._tui()
        self._started(tui)
        _dispatch(ev.AudioInputStatus("onsite", "active"), tui)
        _dispatch(ev.AudioInputStatus("remote", "silent"), tui)
        lines = _rendered_lines(tui.render_transcript(10))
        assert "live STT" not in lines[0]
        assert lines[0].startswith("マイク: 入力あり")
        assert "PC音声: 無信号" in lines[0]
        assert lines[1] == "録音中。会議後に全文を文字起こしします"
        assert "(待機中...)" not in "\n".join(lines)

    def test_failed_and_waiting_states(self):
        """AC-2"""
        tui, _ = self._tui()
        self._started(tui)
        header = _rendered_lines(tui.render_transcript(5))[0]
        assert "マイク: 入力待ち" in header and "PC音声: 入力待ち" in header
        _dispatch(ev.AudioInputStatus("remote", "failed"), tui)
        assert "PC音声: 取得失敗" in _rendered_lines(tui.render_transcript(5))[0]

    def test_stalled_after_five_seconds_but_failed_stays_failed(self):
        """AC-3"""
        tui, clock = self._tui()
        self._started(tui)
        _dispatch(ev.AudioInputStatus("onsite", "active"), tui)
        _dispatch(ev.AudioInputStatus("remote", "failed"), tui)
        clock.now += 5.0
        assert "マイク: 入力あり" in _rendered_lines(tui.render_transcript(5))[0]
        clock.now += 0.1
        header = _rendered_lines(tui.render_transcript(5))[0]
        assert "マイク: 入力が途切れています" in header
        assert "PC音声: 取得失敗" in header

    def test_placeholder_waits_until_the_session_starts(self):
        """#3185: 開始前は待機中、開始後は「録音中」。会議中の文字起こしの案内は出さない。"""
        tui, _ = self._tui()
        assert _rendered_lines(tui.render_transcript(5))[1] == "(待機中...)"
        self._started(tui)
        assert _rendered_lines(tui.render_transcript(5))[1] == "録音中。会議後に全文を文字起こしします"

    def test_join_shows_meeting_source_only(self):
        tui, _ = self._tui()
        tui.set_audio_sources(("meeting",))
        header = _rendered_lines(tui.render_transcript(5))[0]
        assert "会議音声: 入力待ち" in header and "マイク" not in header


class TestAudioCaptureFailure:
    """#2570: 音源の取得失敗は理由つきで状態欄に赤で常設し、後続の status 行に押し出されない。"""

    def test_capture_failure_is_pinned_in_meta_and_survives_status_flood(self):
        tui = _make_tui()
        tui.set_meta({"cwd": "/p"})
        _dispatch(ev.AudioCaptureFailed("remote", "[systap] error: invalid --stt-backend: pcm", at_startup=True), tui)
        for i in range(50):
            tui.append_status(f"status {i}")
        meta = [line for line in _rendered_lines(tui.render_meta(6)) if line]
        failure = [line for line in meta if "PC音声を取得できていません" in line]
        assert failure and "invalid --stt-backend: pcm" in failure[0]
        assert "status 49" in meta[-1]
        rendered = tui.render_meta(6)
        pinned = [r for r in rendered.renderables if "PC音声を取得できていません" in str(r)]  # type: ignore[union-attr]
        assert pinned[0].style == "bold red"
        assert "PC音声: 取得失敗" in _rendered_lines(tui.render_transcript(5))[0]

    def test_no_failure_no_warning(self):
        tui = _make_tui()
        _dispatch(ev.AudioInputStatus("onsite", "active"), tui)
        _dispatch(ev.AudioInputStatus("remote", "active"), tui)
        assert "取得できていません" not in "\n".join(_rendered_lines(tui.render_meta()))


def test_capture_failure_wire_envelope():
    """#2570: Desktop へは audio_capture_failed（level=error）として理由と開始直後かを渡す。"""
    from doggies.commands.shepherd.event_handlers import _WIRE_HANDLERS

    record = _WIRE_HANDLERS[ev.AudioCaptureFailed](ev.AudioCaptureFailed("remote", "boom", at_startup=True))
    assert record is not None
    assert record["event"] == "audio_capture_failed"
    assert record["level"] == "error"
    assert record["payload"] == {"source": "remote", "reason": "boom", "at_startup": True}


def test_capture_target_and_missing_audio_wire_envelopes():
    """#45 AC-4/AC-5: 録っている対象と、PC 音声が届かない案内を Desktop へ渡す。 # [LOGIC]"""
    from doggies.commands.shepherd.event_handlers import _WIRE_HANDLERS

    target = _WIRE_HANDLERS[ev.AudioCaptureTarget](ev.AudioCaptureTarget("remote", "process"))
    assert target is not None
    assert target["event"] == "audio_capture_target"
    assert target["payload"] == {"source": "remote", "mode": "process", "name": None}
    missing = _WIRE_HANDLERS[ev.RemoteAudioMissing](ev.RemoteAudioMissing("remote", "device", "LG", 31.04))
    assert missing is not None
    assert missing["event"] == "remote_audio_missing"
    assert missing["level"] == "warning"
    assert missing["payload"] == {"source": "remote", "mode": "device", "name": "LG", "silent_for_s": 31.0}


def test_missing_audio_stays_in_the_header_until_input_arrives():
    """#45 AC-5: 届いていないことは入力状態ヘッダに残り（案内の行が押し出されても、時間が経っても）、
    入力が届いたら消える。 # [LOGIC]"""
    clock = _Clock()
    tui = ListenTUI(project_name="doggies", session_ts="20261019_1200", clock=clock)
    _dispatch(ev.SessionStarted("doggies", "20261019_1200"), tui)
    _dispatch(ev.RemoteAudioMissing("remote", "device", "LG ULTRAWIDE", 31.0), tui)
    assert "PC音声が届いていません" in "\n".join(_rendered_lines(tui.render_meta()))
    clock.now += 60
    assert "PC音声: 届いていません" in _rendered_lines(tui.render_transcript(5))[0]
    _dispatch(ev.AudioInputStatus("remote", "active"), tui)
    assert "PC音声: 入力あり" in _rendered_lines(tui.render_transcript(5))[0]
    # 取得失敗は終端状態。その後に「届いていない」が来ても書き換えず、案内も足さない。
    _dispatch(ev.AudioCaptureFailed("remote", "boom", at_startup=False), tui)
    before = _rendered_lines(tui.render_meta())
    _dispatch(ev.RemoteAudioMissing("remote", "device", "LG ULTRAWIDE", 31.0), tui)
    assert "PC音声: 取得失敗" in _rendered_lines(tui.render_transcript(5))[0]
    assert _rendered_lines(tui.render_meta()) == before


def test_missing_audio_message_depends_on_what_is_recorded():
    """#45 AC-5: 機器 1 台ならスピーカーをそろえる案内、すべてのアプリなら音が出ているかの案内。 # [LOGIC]"""
    device = ev.remote_audio_missing_message("device", "LG ULTRAWIDE")
    assert "Teams の設定 → デバイス → スピーカーを LG ULTRAWIDE にそろえてください" in device
    process = ev.remote_audio_missing_message("process", None)
    assert "ミュート・音量" in process
    assert "スピーカー" not in process


def test_inputs_silent_wire_envelope():
    """#345 AC-6: 両方の無音の案内を Desktop へ audio_inputs_silent（level=warning）として渡す。 # [LOGIC]"""
    from doggies.commands.shepherd.event_handlers import _WIRE_HANDLERS

    record = _WIRE_HANDLERS[ev.AudioInputsSilent](ev.AudioInputsSilent(60.04))
    assert record is not None
    assert record["event"] == "audio_inputs_silent"
    assert record["level"] == "warning"
    assert record["payload"] == {"silent_for_s": 60.0}


def test_inputs_silent_stays_pinned_until_a_source_has_audio():
    """#345 AC-6: 両方の無音の案内は固定領域に残り、どちらかの音源に音が戻ったら消える。 # [LOGIC]"""
    tui = ListenTUI(project_name="doggies", session_ts="20261019_1200", clock=_Clock())
    _dispatch(ev.SessionStarted("doggies", "20261019_1200"), tui)
    _dispatch(ev.AudioInputsSilent(60.0), tui)
    for _ in range(10):
        tui.append_status("後から来た通知")
    assert "マイクにもPC音声にも音が届いていません" in "\n".join(_rendered_lines(tui.render_meta()))
    _dispatch(ev.AudioInputStatus("onsite", "silent"), tui)
    assert "マイクにもPC音声にも音が届いていません" in "\n".join(_rendered_lines(tui.render_meta()))
    _dispatch(ev.AudioInputStatus("onsite", "active"), tui)
    assert "マイクにもPC音声にも音が届いていません" not in "\n".join(_rendered_lines(tui.render_meta()))


def test_audio_peak_expires_but_device_name_remains():
    clock = _Clock()
    tui = ListenTUI(project_name="doggies", session_ts="20261019_1200", clock=clock)
    tui.set_audio_sources(("onsite", "remote"))
    _dispatch(ev.AudioCaptureTarget("remote", "device", "機器A"), tui)
    _dispatch(ev.AudioInputStatus("remote", "active", 0.125), tui)
    assert "入力あり (0.125) 機器A" in tui._transcript_header().plain
    assert "PC音声" in _rendered_lines(tui.render_transcript(5))[1]
    clock.now += 6
    assert "0.125" not in tui._transcript_header().plain
    assert "入力が途切れています 機器A" in tui._transcript_header().plain
    _dispatch(ev.AudioCaptureTarget("remote", "device", "機器B"), tui)
    assert "入力待ち 機器B" in tui._transcript_header().plain


async def test_f6_changes_only_one_source_and_allows_returning_to_auto():
    from unittest.mock import AsyncMock, Mock, call

    tui = _make_tui()
    app = ListenApp(tui)
    inspect = AsyncMock(
        return_value={
            "devices": [dict(source="remote", id="x", name="再生先", peak=0.5, default=True)],
            "errors": {},
        }
    )
    select = Mock()
    app.enable_audio_selection(inspect, select)
    async with app.run_test(size=(130, 40)) as pilot:
        await pilot.press("f6", "down", "down", "enter")
        select.assert_called_once_with("remote", "x")
        _dispatch(ev.AudioDeviceSelected("remote", "x"), tui)
        tui.set_audio_target("remote", "再生先")
        tui.set_audio_input("remote", "active", 0.5)
        tui.set_audio_failure("remote", "切断")
        await pilot.press("f6", "escape")
        select.assert_called_once()
        await pilot.press("f6", "down", "enter")
        assert select.call_args_list == [call("remote", "x"), call("remote", None)]
        _dispatch(ev.AudioDeviceSelected("remote", None), tui)
        assert "入力待ち" in tui._transcript_header().plain
        assert "再生先" not in tui._transcript_header().plain
        assert "remote" not in tui._audio_failures
        assert "入力あり" not in tui._transcript_header().plain
