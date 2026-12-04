"""Canonical date/datetime parsing for doggies schemas.

All schema-level dates use ISO 8601 with hyphenated separators:
- deadline:     YYYY-MM-DDTHH:MM[:SS]  (nullable)
- meeting_date: YYYY-MM-DD

``datetime.fromisoformat`` is intentionally not used directly: in Python 3.11+
it accepts compact ISO forms like ``20260418-1400`` which we want to reject.
"""

from __future__ import annotations

import re
from datetime import date, datetime

_DEADLINE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?$")
_MEETING_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def parse_deadline(raw: str | None) -> datetime | None:
    """Parse an ISO 8601 deadline. Returns None for null/empty/invalid input."""
    if raw is None:
        return None
    s = raw.strip()
    if not _DEADLINE_RE.match(s):
        return None
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        return None


def parse_meeting_date(raw: str) -> date:
    """Parse an ISO 8601 date (YYYY-MM-DD). Raises ValueError on invalid input."""
    s = raw.strip()
    if not _MEETING_DATE_RE.match(s):
        raise ValueError(f"invalid meeting_date (expected YYYY-MM-DD): {raw!r}")
    return date.fromisoformat(s)
