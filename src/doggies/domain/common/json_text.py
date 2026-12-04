"""Extract a JSON value from an LLM answer without provider knowledge."""

from __future__ import annotations

import re


def extract_json_block(text: str) -> str:
    """Extract JSON from text that may contain a preamble or code fences."""
    match = re.search(r"```(?:json)?\s*\n(.*?)\n```", text, re.DOTALL)
    if match:
        return match.group(1).strip()
    match = re.search(r"```(?:json)?\s*\n", text)
    if match:
        return text[match.end() :].strip()
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        return text[start : end + 1]
    return text.strip()
