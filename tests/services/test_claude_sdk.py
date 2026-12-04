"""Tests for claude.py — SDK option builders and prompt functions."""

from __future__ import annotations

import json

from doggies.services.claude import (
    _extract_json_block,
    debug_log_path,
    project_display_name,
)


def _write_proj_settings(dir_path, data):
    """Helper: write {dir}/.doggies/settings.json."""
    doggies = dir_path / ".doggies"
    doggies.mkdir(parents=True, exist_ok=True)
    (doggies / "settings.json").write_text(json.dumps(data))


class TestProjectDisplayName:
    def test_returns_dir_name(self, tmp_path):
        assert project_display_name(tmp_path) == tmp_path.name

    def test_ignores_settings(self, tmp_path):
        """display_name is no longer a tracked setting — folder name is authoritative."""
        _write_proj_settings(tmp_path, {"project": {"slack_channel_id": "C1"}})
        assert project_display_name(tmp_path) == tmp_path.name


class TestDebugLogPath:
    def test_creates_log_dir(self, tmp_path):
        path = debug_log_path(tmp_path)
        assert path.parent.exists()
        assert "claude-debug" in path.name
        assert path.suffix == ".log"


# Option ビルダー責務は ``services/llm/backend/claude.ClaudeBackend._build_options``
# が持つ。``async with backend as be: be.turn(...)`` を駆動する end-to-end
# テストは ``tests/services/llm/backend/test_claude.py`` を参照。


class TestExtractJsonBlock:
    """Tests for _extract_json_block — robust JSON extraction from LLM output."""

    def test_plain_json(self):
        text = '{"key": "value"}'
        assert _extract_json_block(text) == '{"key": "value"}'

    def test_code_fence_at_start(self):
        text = '```json\n{"key": "value"}\n```'
        assert _extract_json_block(text) == '{"key": "value"}'

    def test_preamble_with_code_fence(self):
        """The actual failure pattern from production logs."""
        text = 'I now have all the information.\n\n```json\n{"approved": true}\n```'
        assert _extract_json_block(text) == '{"approved": true}'

    def test_preamble_with_bare_json(self):
        text = 'Let me review.\n{"approved": false, "summary": "bad"}'
        assert '{"approved": false, "summary": "bad"}' == _extract_json_block(text)

    def test_no_json_returns_stripped_text(self):
        assert _extract_json_block("no json here") == "no json here"

    def test_code_fence_without_json_label(self):
        text = '```\n{"key": 1}\n```'
        assert _extract_json_block(text) == '{"key": 1}'

    def test_unclosed_json_fence_returns_body(self):
        """Reviewer truncation: opening fence present, closing fence missing."""
        text = '```json\n{"approved": false, "issues": ["長すぎて途中で切れた'
        body = _extract_json_block(text)
        assert body.startswith('{"approved"')
