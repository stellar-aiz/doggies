"""``services/plugin_git`` の取得元の扱い（#2561）。git は起動せず、渡す引数と env を確かめる。"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from doggies.services import plugin_git


@pytest.mark.parametrize(
    ("url", "key"),
    [
        ("https://github.com/o/r.git", "github.com/o/r"),
        ("https://user:tok@GitHub.com/o/r/", "github.com/o/r"),
        ("git@github.com:o/r.git", "github.com/o/r"),
        ("ssh://git@github.com/o/r", "github.com/o/r"),
        ("github.com/o/r", "github.com/o/r"),
        ("/tmp/source", "/tmp/source"),
        ("file:///tmp/source.git", "file:///tmp/source"),
    ],
)
def test_source_key_ignores_transport(url: str, key: str) -> None:
    assert plugin_git.source_key(url) == key


def test_hosted_form_is_not_a_local_path() -> None:
    assert plugin_git.HOSTED_RE.match("github.com/o/r")
    assert not plugin_git.HOSTED_RE.match("o/r")
    assert not plugin_git.HOSTED_RE.match("src/o/r")  # host に . が無い


@pytest.fixture()
def runs(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """git の起動を記録し、ssh だけ失敗させる。"""
    seen: list[dict[str, Any]] = []

    def fake_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen.append({"args": args, "env": kwargs["env"]})
        code = 128 if args[-2].startswith("git@") else 0
        return subprocess.CompletedProcess(args, code, "", "Permission denied (publickey)." if code else "")

    monkeypatch.setattr(plugin_git.subprocess, "run", fake_run)
    monkeypatch.setattr(plugin_git.shutil, "which", lambda _: "/usr/bin/git")
    return seen


def test_never_prompts(runs: list[dict[str, Any]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GIT_SSH_COMMAND", raising=False)
    monkeypatch.delenv("GIT_TERMINAL_PROMPT", raising=False)
    fetch = plugin_git.clone("github.com/o/r", tmp_path)
    assert fetch is not None
    assert [r["args"][-2] for r in runs] == ["git@github.com:o/r.git", "https://github.com/o/r.git"]
    assert "BatchMode=yes" in runs[0]["env"]["GIT_SSH_COMMAND"]
    assert runs[1]["env"]["GIT_TERMINAL_PROMPT"] == "0"
    assert fetch["url"] == "https://github.com/o/r.git"
    assert fetch["failed"][0]["stderr"] == "Permission denied (publickey)."


def test_user_ssh_command_wins(runs: list[dict[str, Any]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_SSH_COMMAND", "ssh -i ~/.ssh/work")
    plugin_git.clone("github.com/o/r", tmp_path)
    assert runs[0]["env"]["GIT_SSH_COMMAND"] == "ssh -i ~/.ssh/work"
