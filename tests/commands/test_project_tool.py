"""``doggies project tool allow / revoke / list``（#2451）。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands import approval
from doggies.services import tool_grants


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: h))
    monkeypatch.setattr(approval, "stdin_is_tty", lambda: True)  # 既定は「端末がある」。allow は y を入力する
    return h


def _invoke(*args: str, input: str | None = None) -> tuple[int, list[dict], str]:
    result = CliRunner().invoke(cli, ["project", "tool", *args], input=input)
    lines = [json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]
    return result.exit_code, lines, result.stderr


def test_allow_list_revoke(home: Path, tmp_path: Path) -> None:
    """[LOGIC] AC-3: allow → list に出る → revoke で消える。端末の y は approved_by: tty（#2659 AC-2）。"""
    code, lines, err = _invoke("allow", str(tmp_path), "fx:echo", "a", "b", input="y\n")
    assert code == 0 and lines[0]["event"] == "tool_granted" and lines[0]["payload"]["prefix"] == ["a", "b"]
    assert lines[0]["payload"]["approved_by"] == "tty"
    assert "聞かずに" in err
    assert tool_grants.granted(tmp_path, "fx:echo", ["a", "b", "c"]) == ["a", "b"]
    code, lines, _ = _invoke("list", str(tmp_path), "--json")
    assert lines[0]["payload"]["grants"] == {"fx:echo": [["a", "b"]]}
    code, lines, _ = _invoke("revoke", str(tmp_path), "fx:echo", "a", "b")
    assert code == 0 and lines[0]["event"] == "tool_grant_revoked"
    assert tool_grants.listing(tmp_path) == {}


def test_any_args_requires_the_flag(home: Path, tmp_path: Path) -> None:
    code, _, err = _invoke("allow", str(tmp_path), "fx:echo", input="y\n")
    assert code != 0 and "--any-args" in err
    code, lines, _ = _invoke("allow", str(tmp_path), "fx:echo", "--any-args", input="y\n")
    assert code == 0 and lines[0]["payload"]["prefix"] == []


def test_tty_decline(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    code, lines, _ = _invoke("allow", str(tmp_path), "fx:echo", "a", input="n\n")
    assert code == 2 and lines[0]["payload"]["reason"] == "declined"
    assert tool_grants.listing(tmp_path) == {}


def test_bad_spec(home: Path, tmp_path: Path) -> None:
    code, _, err = _invoke("allow", str(tmp_path), "fx", "a", input="y\n")
    assert code != 0 and "<plugin>:<name>" in err


def test_allow_without_a_terminal_is_refused(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """[LOGIC] #2659 AC-1 後半: ``--yes`` 無しの非対話では許可を書かない（既定は閉じたまま）。"""
    monkeypatch.setattr(approval, "stdin_is_tty", lambda: False)
    code, lines, err = _invoke("allow", str(tmp_path), "fx:echo", "a")
    assert code == 2 and lines[0]["payload"]["reason"] == "approval_unavailable"
    assert "--yes" in err and tool_grants.granted(tmp_path, "fx:echo", ["a"]) is None


def test_yes_writes_without_a_terminal(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """[LOGIC][MUTATING] #2659 AC-1: ``--yes`` なら非対話でも書き、approved_by: yes が残る。"""
    monkeypatch.setattr(approval, "stdin_is_tty", lambda: False)
    code, lines, _ = _invoke("allow", "--yes", str(tmp_path), "fx:echo", "a")
    assert code == 0 and lines[0]["event"] == "tool_granted"
    assert lines[0]["payload"]["approved_by"] == "yes" and lines[0]["payload"]["added"] is True
    assert tool_grants.granted(tmp_path, "fx:echo", ["a"]) == ["a"]


def test_yes_after_spec_is_a_tool_argument(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """[LOGIC] SPEC より後ろの ``--yes`` は道具の引数（許可の先頭）で、承認にはならない。"""
    monkeypatch.setattr(approval, "stdin_is_tty", lambda: False)
    code, lines, _ = _invoke("allow", str(tmp_path), "fx:echo", "--yes", "a")
    assert code == 2 and lines[0]["payload"]["reason"] == "approval_unavailable"
    assert lines[0]["payload"]["prefix"] == ["--yes", "a"] and tool_grants.listing(tmp_path) == {}


def test_confined_caller_is_refused_before_touching_the_ledger(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[LOGIC] #2659 AC-3: 檻の中からは ``--yes`` でも書かず、host_only で拒む。"""
    monkeypatch.setenv("DOGGIES_IN_CONTAINER", "1")
    code, lines, err = _invoke("allow", "--yes", str(tmp_path), "fx:echo", "a")
    assert code == 2 and lines[0]["payload"]["reason"] == "host_only" and "host" in err
    assert tool_grants.listing(tmp_path) == {} and not tool_grants.ledger_path().exists()
