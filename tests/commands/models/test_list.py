"""Tests for `doggies models list` (Issue #1259).

検証項目は Issue #1259 の `## 受け入れ条件 / ### 検証項目` AC-1 / AC-2 をミラーする。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.models.list import collect_model_entries


@pytest.fixture(autouse=True)
def _isolate_home(tmp_path, monkeypatch):
    """settings 層は $HOME を読むため、テスト間で漏れないよう隔離する。"""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)


def _entries_by_stage(entries: list[dict]) -> dict[tuple[str, str], dict]:
    return {(e["dog"], e["stage"]): e for e in entries}


# ---------------------------------------------------------------------------
# AC-1 [LOGIC]: 全犬 × 全 stage が frontmatter 宣言値と一致する
# ---------------------------------------------------------------------------
class TestFrontmatterModels:
    def test_json_envelope_shape(self, tmp_path):
        runner = CliRunner()
        result = runner.invoke(cli, ["models", "list", str(tmp_path), "--json"])
        assert result.exit_code == 0, result.output
        env = json.loads(result.output.strip())
        assert env["event"] == "models_listed"
        assert env["stage"] is None
        assert env["level"] == "info"
        models = env["payload"]["models"]
        assert models, "expected at least one stage"
        for m in models:
            # ``source`` はモデル名の出所（常に frontmatter）、``backend_source`` は backend が
            # どの設定層から来たか（#2037）。別軸なので別キーで出す。
            assert set(m) == {
                "dog",
                "stage",
                "backend",
                "backend_source",
                "model",
                "available",
                "unavailable_reason",
                "impact",
                "remedy",
                "source",
                "effort",
                "effort_source",
            }
            assert m["backend"] == "claude"
            assert m["source"] == "frontmatter"
            assert m["effort"] is None
            assert m["effort_source"] == "provider_default"

    def test_declared_frontmatter_values(self, tmp_path):
        by = _entries_by_stage(collect_model_entries(tmp_path))
        # frontmatter-driven dogs (Issue の宣言表)
        assert by[("husky", "chat")]["model"] == "opus"
        assert by[("shepherd", "doctor")]["model"] == "opus"
        # doberman（文脈整備AI、#1947）。#1872 では shepherd-reframe だった。
        assert by[("doberman", "reframe")]["model"] == "opus"
        assert ("shepherd", "reframe") not in by
        # セッションタイトル生成（#1963）。犬ではない stage として dog="chat" で並び（#3461）、
        # husky は通常のchat stageと、メンションに答える 2 段（#177）。
        assert by[("chat", "title")]["model"] == "haiku"
        assert [k for k in by if k[0] == "husky"] == [
            ("husky", "chat"),
            ("husky", "mention-question"),
            ("husky", "mention-answer"),
        ]

    def test_shepherd_stages_use_declared_values(self, tmp_path):
        by = _entries_by_stage(collect_model_entries(tmp_path))
        expected = {
            "pre-meeting": "opus",
            "backyard-chat": "sonnet",
            "post-meeting": "opus",
            "lead": "sonnet",
            "correct": "opus",
        }
        for stage, model in expected.items():
            assert by[("shepherd", stage)]["model"] == model
            assert by[("shepherd", stage)]["source"] == "frontmatter"
        assert ("shepherd", "in-meeting") not in by  # 会議中の助言の stage は #3185 で無くなった


# ---------------------------------------------------------------------------
# AC-2 [LOGIC]: settings.json の models.shepherd プロファイルが実効モデルに反映される
# ---------------------------------------------------------------------------
class TestSettingsIgnored:
    def _project_with_shepherd_profile(self, tmp_path: Path, **phases: str) -> Path:
        proj = tmp_path / "proj"
        (proj / ".doggies").mkdir(parents=True)
        (proj / ".doggies" / "settings.json").write_text(
            json.dumps({"models": {"shepherd": {"active": "default", "profiles": {"default": phases}}}}),
            encoding="utf-8",
        )
        return proj

    def test_backyard_chat_and_post_meeting_are_not_overridden(self, tmp_path):
        proj = self._project_with_shepherd_profile(tmp_path, backyard_chat="opus", post_meeting="opus")
        by = _entries_by_stage(collect_model_entries(proj))
        assert by[("shepherd", "backyard-chat")] == {
            "dog": "shepherd",
            "stage": "backyard-chat",
            "backend": "claude",
            "backend_source": "default",
            "model": "sonnet",
            "available": True,
            "unavailable_reason": None,
            "impact": None,
            "remedy": None,
            "source": "frontmatter",
            "effort": None,
            "effort_source": "provider_default",
        }
        assert by[("shepherd", "post-meeting")]["model"] == "opus"
        assert by[("shepherd", "post-meeting")]["source"] == "frontmatter"

    def test_lead_uses_frontmatter(self, tmp_path):
        proj = self._project_with_shepherd_profile(tmp_path, in_meeting="sonnet", post_meeting="opus")
        by = _entries_by_stage(collect_model_entries(proj))
        assert by[("shepherd", "lead")]["model"] == "sonnet"
        assert by[("shepherd", "lead")]["source"] == "frontmatter"

    def test_codex_backend_uses_frontmatter(self, tmp_path):
        proj = self._project_with_shepherd_profile(tmp_path, pre_meeting="opus")
        by = _entries_by_stage(collect_model_entries(proj, backend="codex"))
        assert by[("shepherd", "pre-meeting")]["model"] == "gpt-6.1-sol"
        assert by[("shepherd", "backyard-chat")]["model"] == "gpt-6.1-sol"

    def test_codex_stages_are_available(self, tmp_path):
        by = _entries_by_stage(collect_model_entries(tmp_path, backend="codex"))
        assert {(dog, stage) for (dog, stage), entry in by.items() if not entry["available"]} == set()
        assert by[("shepherd", "correct")]["model"] == "gpt-6.1-sol"
        assert by[("doberman", "digest")]["available"] is True
        assert by[("doberman", "reframe")]["available"] is True
        assert by[("doberman", "digest")]["model"] == "gpt-6.1-sol"
