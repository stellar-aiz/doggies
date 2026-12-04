"""``doggies project bind list / approve / revoke``（#2442）。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands import approval
from doggies.models.settings import PluginSection, Settings
from doggies.services import bind_consent
from doggies.services.project_registry import PROJECT_MARKERS


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    (h / ".doggies" / "repos" / "github.com" / "org" / "a").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: h))
    return h


@pytest.fixture
def project(tmp_path: Path) -> Path:
    p = tmp_path / "proj"
    (p / PROJECT_MARKERS[0]).mkdir(parents=True)
    (p / ".doggies").mkdir()
    settings = Settings(plugins={"softwaredev": PluginSection(bind=["~/.doggies/repos/github.com/org/a"])})
    (p / ".doggies" / "settings.json").write_text(settings.to_json(), encoding="utf-8")
    return p


def _invoke(*args: str, input: str | None = None) -> tuple[int, list[dict], str]:
    result = CliRunner().invoke(cli, ["project", "bind", *args], input=input)
    lines = [json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]
    return result.exit_code, lines, result.stderr


class TestList:
    def test_lists_pending_then_opened(self, home: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """[LOGIC] AC-1 / AC-2: list は判定をそのまま出す。"""
        code, lines, _ = _invoke("list", str(project), "--json")
        assert code == 0 and lines[0]["event"] == "binds_listed"
        assert lines[0]["payload"]["pending"] == ["~/.doggies/repos/github.com/org/a"]
        monkeypatch.setattr(approval, "stdin_is_tty", lambda: False)
        code, lines, _ = _invoke("approve", "--yes", str(project), "~/.doggies/repos/github.com/org/a")
        assert code == 0 and lines[0]["event"] == "bind_approved" and lines[0]["payload"]["approved_by"] == "yes"
        code, lines, _ = _invoke("list", str(project), "--json")
        assert lines[0]["payload"]["opened"] == [str((home / ".doggies/repos/github.com/org/a").resolve())]


class TestApprove:
    def test_tty_prompt_declined(self, home: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(approval, "stdin_is_tty", lambda: True)
        code, lines, err = _invoke("approve", str(project), "~/.doggies/repos/github.com/org/a", input="n\n")
        assert code == 2 and lines[0]["payload"]["reason"] == "declined"
        assert "秘密" in err  # 承認画面は配下の秘密も含めて rw になることを明記する
        assert bind_consent.load_ledger(home=home) == {}

    def test_tty_prompt_accepted(self, home: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(approval, "stdin_is_tty", lambda: True)
        code, lines, _ = _invoke("approve", str(project), "~/.doggies/repos/github.com/org/a", input="y\n")
        assert code == 0 and lines[0]["event"] == "bind_approved" and lines[0]["payload"]["approved_by"] == "tty"

    def test_without_yes_or_a_terminal_nothing_is_written(
        self, home: Path, project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """[LOGIC] #2659 AC-7: TTY 暗黙の書き込みは無い。``--yes`` も端末も無ければ approval_unavailable。"""
        monkeypatch.setattr(approval, "stdin_is_tty", lambda: False)
        code, lines, err = _invoke("approve", str(project), "~/.doggies/repos/github.com/org/a")
        assert code == 2 and lines[0]["payload"]["reason"] == "approval_unavailable" and "--yes" in err
        assert bind_consent.resolve(project).opened == []

    def test_confined_caller_is_refused(self, home: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """[LOGIC] #2659 AC-3: 檻の中からは ``--yes`` でも書かず、host_only で拒む。"""
        monkeypatch.setenv("DOGGIES_IN_CONTAINER", "1")
        code, lines, _ = _invoke("approve", "--yes", str(project), "~/.doggies/repos/github.com/org/a")
        assert code == 2 and lines[0]["payload"]["reason"] == "host_only"
        assert bind_consent.resolve(project).opened == []

    def test_refused_by_constraints(self, home: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """[LOGIC] AC-4: approve も縛りで拒む。"""
        monkeypatch.setattr(approval, "stdin_is_tty", lambda: False)
        code, lines, _ = _invoke("approve", "--yes", str(project), "/tmp/elsewhere")
        assert code == 1 and lines[0]["payload"]["reason"] == bind_consent.REASON_OUTSIDE_REPOS

    def test_revoke(self, home: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(approval, "stdin_is_tty", lambda: False)
        _invoke("approve", "--yes", str(project), "~/.doggies/repos/github.com/org/a")
        code, lines, _ = _invoke("revoke", str(project), "~/.doggies/repos/github.com/org/a")
        assert code == 0 and lines[0]["event"] == "bind_revoked"
        code, lines, _ = _invoke("revoke", str(project), "~/.doggies/repos/github.com/org/a")
        assert code == 1 and lines[0]["payload"]["reason"] == "not_approved"
