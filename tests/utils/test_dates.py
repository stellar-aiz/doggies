"""Tests for doggies.utils.dates module."""

from __future__ import annotations

from datetime import date, datetime

import pytest

from doggies.utils.dates import parse_deadline, parse_meeting_date


class TestParseDeadline:
    def test_parses_iso_datetime_without_seconds(self):
        assert parse_deadline("2026-04-18T14:00") == datetime(2026, 4, 18, 14, 0)

    def test_parses_iso_datetime_with_seconds(self):
        assert parse_deadline("2026-04-18T14:00:30") == datetime(2026, 4, 18, 14, 0, 30)

    def test_returns_none_for_none(self):
        assert parse_deadline(None) is None

    def test_returns_none_for_empty_string(self):
        assert parse_deadline("") is None

    def test_returns_none_for_whitespace(self):
        assert parse_deadline("   ") is None

    def test_returns_none_for_invalid_format(self):
        assert parse_deadline("20260418-1400") is None  # old YYYYMMDD-HHMM rejected
        assert parse_deadline("not a date") is None

    def test_strips_whitespace(self):
        assert parse_deadline("  2026-04-18T14:00  ") == datetime(2026, 4, 18, 14, 0)


class TestParseMeetingDate:
    def test_parses_iso_date(self):
        assert parse_meeting_date("2026-04-10") == date(2026, 4, 10)

    def test_strips_whitespace(self):
        assert parse_meeting_date("  2026-04-10  ") == date(2026, 4, 10)

    def test_raises_on_invalid(self):
        with pytest.raises(ValueError):
            parse_meeting_date("20260410")

    def test_raises_on_empty(self):
        with pytest.raises(ValueError):
            parse_meeting_date("")
