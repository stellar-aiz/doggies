"""UAT 用の案件（``scripts/uat_fixture_doberman_chat.py``）の台帳を、今の doggies が意図どおり読めるか。"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.doberman import context_proposals

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "uat_fixture_doberman_chat.py"
_spec = importlib.util.spec_from_file_location("uat_fixture_doberman_chat", _SCRIPT)
assert _spec is not None and _spec.loader is not None
fixture = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fixture)


@pytest.fixture
def scenarios(tmp_path, monkeypatch) -> dict[str, Path]:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    return {name: Path(path) for name, path in fixture._seed_context_checks(tmp_path, []).items()}


def test_key_context_scenarios_are_read_as_intended(scenarios):
    """新着の議事録がある案件は自動反映の対象になり、整理案の返事待ちはそれを止めない。"""
    results = {name: context_proposals.plan(project) for name, project in scenarios.items() if name != "failure"}
    due = {name for name, result in results.items() if result["status"] == "due"}
    assert due == {"first", "due", "both", "disabled", "stopped_today", "recently_checked"}
    assert [item["kind"] for item in results["both"]["waiting"]] == ["tidy"]
    assert "tidy_start" in results["tidy"]


@pytest.mark.parametrize("reason", ["disabled", "stopped_today", "recently_checked"])
def test_skipped_scenarios_skip_the_check_for_their_own_reason(scenarios, reason):
    result = CliRunner().invoke(cli, ["doberman", "patrol", "--due", "--json", str(scenarios[reason])])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout.strip().splitlines()[-1])["payload"]
    assert (payload["due"], payload["reason"]) == (False, reason)
