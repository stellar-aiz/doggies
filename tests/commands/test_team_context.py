"""名簿から取り込んだ ``0_KeyContext/team.md`` を、犬 3 匹が会話の最初に受け取る（#3621）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from doggies.commands.doberman import context_files
from doggies.commands.doberman.turn_context import _read_charter_context as doberman_context
from doggies.commands.husky.chat import _read_charter_context as husky_context
from doggies.commands.shepherd.prompt_context import read_charter_context as shepherd_context

READERS = pytest.mark.parametrize(
    "read", [husky_context, shepherd_context, doberman_context], ids=["husky", "shepherd", "doberman"]
)


def _project(tmp_path: Path, *, team: str | None) -> Path:
    context = tmp_path / "0_KeyContext"
    context.mkdir()
    (context / "charter.md").write_text("問い: X", encoding="utf-8")
    if team is not None:
        (context / "team.md").write_text(team, encoding="utf-8")
    return tmp_path


@READERS
def test_dog_receives_team_with_the_charter(read, tmp_path: Path) -> None:
    """AC-9: team.md がある案件では、charter と一緒に本文が入る。"""
    text = read(_project(tmp_path, team="# 自社（members）\n\n### 青木 一\n\n代表。\n"))
    assert "### charter.md" in text and "問い: X" in text
    assert "### team.md" in text and "### 青木 一" in text and "代表。" in text


@READERS
def test_dog_context_is_unchanged_without_team(read, tmp_path: Path) -> None:
    """AC-9: team.md が無い案件では今と同じ。"""
    text = read(_project(tmp_path, team=None))
    assert "### charter.md" in text and "team.md" not in text


def test_doberman_cannot_read_or_write_team_through_context_file(tmp_path: Path) -> None:
    """AC-10: team.md は取り込みの持ち物で、Doberman の context_file は受け付けない。"""
    project = _project(tmp_path, team="x")
    for command in ("read", "write"):
        result = context_files.operate(project, command=command, path="team.md", expected="missing", text="y")
        assert result == {"ok": False, "reason": "path_outside_context"}
    assert (project / "0_KeyContext" / "team.md").read_text(encoding="utf-8") == "x"
