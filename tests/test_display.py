"""Tests for display.py — console output functions."""

from __future__ import annotations

from io import StringIO
from unittest.mock import patch

from rich.console import Console

from doggies.display import (
    print_error,
    print_info,
    print_post_meeting_timing,
    print_transcript,
)
from doggies.services.claude import PostMeetingMetrics


def _render_with(fn, *args, **kwargs) -> str:
    """Call a display function against a real in-memory Console and return the text."""
    buf = StringIO()
    recording = Console(file=buf, width=200, highlight=False)
    with patch("doggies.display.console", recording):
        fn(*args, **kwargs)
    return buf.getvalue()


class TestPrintError:
    def test_prints_error(self):
        with patch("doggies.display.console") as mock:
            print_error("エラー発生")
            calls = [str(c) for c in mock.print.call_args_list]
            assert any("エラー発生" in c for c in calls)


class TestPrintInfo:
    def test_prints_info(self):
        with patch("doggies.display.console") as mock:
            print_info("情報")
            mock.print.assert_called()


class TestPrintTranscript:
    def test_prints_line(self):
        with patch("doggies.display.console") as mock:
            print_transcript("発言内容")
            mock.print.assert_called()

    def test_remote_line_uses_magenta(self):
        with patch("doggies.display.console") as mock:
            print_transcript("[remote] 相手の発言")
            call_str = str(mock.print.call_args)
            assert "magenta" in call_str

    def test_onsite_line_uses_default_style(self):
        with patch("doggies.display.console") as mock:
            print_transcript("[onsite] 自分の発言")
            call_str = str(mock.print.call_args)
            assert "magenta" not in call_str

    def test_plain_line_uses_default_style(self):
        with patch("doggies.display.console") as mock:
            print_transcript("プレフィックスなし")
            call_str = str(mock.print.call_args)
            assert "magenta" not in call_str


class TestPrintPostMeetingTiming:
    def test_wall_only_when_metrics_is_none(self):
        with patch("doggies.display.console") as mock:
            print_post_meeting_timing(12345, None)
            output = str(mock.print.call_args)
            assert "wall 12.3s" in output
            assert "sdk" not in output
            assert "api" not in output

    def test_all_fields_when_metrics_provided(self):
        metrics = PostMeetingMetrics(duration_ms=22100, duration_api_ms=20800, num_turns=3, total_cost_usd=0.42)
        with patch("doggies.display.console") as mock:
            print_post_meeting_timing(23500, metrics)
            output = str(mock.print.call_args)
            assert "wall 23.5s" in output
            assert "sdk 22.1s" in output
            assert "api 20.8s" in output
            assert "3 turns" in output
            assert "$0.42" in output

    def test_unreported_fields_are_omitted(self):
        """Codex が返さない項目（None）は表示しない（#2710 AC-4）。"""
        metrics = PostMeetingMetrics(duration_ms=22100, duration_api_ms=None, num_turns=None, total_cost_usd=None)
        with patch("doggies.display.console") as mock:
            print_post_meeting_timing(23500, metrics)
            output = str(mock.print.call_args)
            assert "sdk 22.1s" in output
            assert "api" not in output
            assert "turns" not in output
            assert "$" not in output

    def test_zero_cost_displays_correctly(self):
        metrics = PostMeetingMetrics(duration_ms=1000, duration_api_ms=800, num_turns=1, total_cost_usd=0.0)
        with patch("doggies.display.console") as mock:
            print_post_meeting_timing(1200, metrics)
            output = str(mock.print.call_args)
            assert "$0.00" in output
