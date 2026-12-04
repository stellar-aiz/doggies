"""名前付きUAT fixtureの書き込み先を専用の隔離領域内へ制限する。"""

from __future__ import annotations

import shutil
from pathlib import Path


def fixture_home(home: Path) -> Path:
    """Git Bashとnative Pythonで同じ隔離領域を使い、実HOMEには書かない。"""
    root = Path("/tmp/doggies-uat")
    root = root.resolve()
    home = home.resolve()
    if home == root or home == Path.home().resolve() or not home.is_relative_to(root):
        raise ValueError("fixture_home_required")
    return home


def fresh_project(home: Path, name: str) -> Path:
    """UAT が書き換える fixture のプロジェクトを空で作り直す。fixture HOME の projects/ 直下でなければ消さない。"""
    projects = home / "projects"
    project = projects / name
    resolved = project.resolve()
    if project.is_symlink() or resolved.parent != projects.resolve() or not resolved.is_relative_to(home):
        raise ValueError("fixture_project_outside_home")
    if project.exists():
        shutil.rmtree(project)
    project.mkdir(parents=True)
    return project
