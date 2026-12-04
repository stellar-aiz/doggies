"""Husky の markdown-to-pdf の記録に載せてよい項目の検査（doctor と変換スクリプトが共有する）。

変換の手順は Husky のスキル（``core/skills/husky/basic/markdown-to-pdf/``）にある。ここに残すのは、
変換の別プロセスの報告を受け取るとき（``convert.py``）と、記録を読むとき（``doggies doctor husky``）の
両方が使う検査だけで、同じ検査で書き手と読み手をそろえる。原稿の文字は通さない。
"""

from __future__ import annotations

import re

from doggies.services.markdown_pdf import DEGRADED_KINDS

MAX_DEGRADED = 50
MAX_REASON_LINES = 20


def safe_font_checks(value: object) -> list[dict]:
    """Validate the bounded font diagnostics shared by the worker protocol and doctor."""
    if not isinstance(value, list) or len(value) > 2:
        raise ValueError("pdf_font_diagnostics_invalid")
    allowed = {
        "font_id",
        "version",
        "style",
        "result",
        "weight",
        "missing_codepoints",
        "missing_count",
        "omitted_count",
    }
    result = []
    for entry in value:
        if not isinstance(entry, dict) or set(entry) - allowed:
            raise ValueError("pdf_font_diagnostics_invalid")
        _validate_font_check(entry)
        result.append(dict(entry))
    return result


def _validate_font_check(entry: dict) -> None:
    if (
        entry.get("font_id") not in {"project_regular", "project_bold", "noto_sans_jp_regular", "noto_sans_jp_bold"}
        or entry.get("style") not in {"regular", "bold"}
        or entry.get("result") not in {"selected", "unavailable", "invalid", "missing_glyph", "weight_mismatch"}
        or not isinstance(entry.get("version"), str)
        or not re.fullmatch(r"(?:project|unavailable|[0-9]{1,4}(?:\.[0-9]{1,4}){0,3})", entry["version"])
    ):
        raise ValueError("pdf_font_diagnostics_invalid")
    if "weight" in entry and (type(entry["weight"]) is not int or not 1 <= entry["weight"] <= 1000):
        raise ValueError("pdf_font_diagnostics_invalid")
    missing_fields = {"missing_codepoints", "missing_count", "omitted_count"}
    if missing_fields.intersection(entry) and not missing_fields.issubset(entry):
        raise ValueError("pdf_font_diagnostics_invalid")
    if "missing_codepoints" in entry:
        codes = entry["missing_codepoints"]
        if (
            not isinstance(codes, list)
            or len(codes) > 32
            or any(not isinstance(c, str) or not re.fullmatch(r"U\+[0-9A-F]{4,6}", c) for c in codes)
        ):
            raise ValueError("pdf_font_diagnostics_invalid")
        numbers = [int(c[2:], 16) for c in codes]
        count, omitted = entry.get("missing_count"), entry.get("omitted_count")
        if (
            numbers != sorted(set(numbers))
            or any(n > 0x10FFFF or 0xD800 <= n <= 0xDFFF for n in numbers)
            or type(count) is not int
            or type(omitted) is not int
            or not 0 <= count <= 0x110000
            or omitted != count - len(codes)
            or omitted < 0
        ):
            raise ValueError("pdf_font_diagnostics_invalid")


def safe_degraded(value: object) -> list[dict]:
    """Bounded {line, kind} records shared by the worker protocol and doctor; never document text."""
    if not isinstance(value, list) or len(value) > MAX_DEGRADED:
        raise ValueError("pdf_degraded_invalid")
    for entry in value:
        if (
            not isinstance(entry, dict)
            or set(entry) != {"line", "kind"}
            or entry["kind"] not in DEGRADED_KINDS
            or type(entry["line"]) is not int
            or not 1 <= entry["line"] <= 1_000_000
        ):
            raise ValueError("pdf_degraded_invalid")
    return [dict(entry) for entry in value]


def safe_lines(value: object) -> list[int]:
    if (
        not isinstance(value, list)
        or len(value) > MAX_REASON_LINES
        or any(type(n) is not int or not 1 <= n <= 1_000_000 for n in value)
    ):
        raise ValueError("pdf_lines_invalid")
    return list(value)


def safe_lines_and_degraded(payload: dict) -> dict:
    """Validated ``degraded`` / ``degraded_count`` / ``reason_lines`` fields (raises ValueError if unsafe)."""
    result: dict = {}
    if "degraded" in payload:
        result["degraded"] = safe_degraded(payload["degraded"])
        count = payload.get("degraded_count")
        result["degraded_count"] = count if type(count) is int and count >= len(result["degraded"]) else 0
    if payload.get("reason_lines"):
        result["reason_lines"] = safe_lines(payload["reason_lines"])
    return result
