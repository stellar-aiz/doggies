"""Doberman の議事録の目次 ``Minutes/INDEX.md`` を Shepherd が議事録と取り違えない（#3223）。"""

from pathlib import Path

from doggies.commands.shepherd.correct import _snapshot_other_minutes
from doggies.commands.shepherd.prompt_context import recent_minutes_titles
from doggies.domain.shepherd.minutes import iter_minutes


def _project(tmp_path: Path) -> tuple[Path, Path]:
    root = tmp_path / "1_Communication/Minutes"
    for name in ("20261101_1000_current.md", "202610/20261020_1000_month.md", "INDEX.md"):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"# {path.stem}\n", encoding="utf-8")
    return tmp_path, root


def test_root_index_is_not_minutes(tmp_path):
    """AC-1: 直下の INDEX.md は列挙・題名の一覧・修正時の見張りのどれにも入らない。"""
    project, root = _project(tmp_path)
    assert sorted(p.name for p in iter_minutes(project)) == ["20261020_1000_month.md", "20261101_1000_current.md"]
    assert recent_minutes_titles(project) == ["current", "month"]
    watched = _snapshot_other_minutes(project, root / "20261101_1000_current.md")
    assert watched is not None and set(watched) == {"1_Communication/Minutes/202610/20261020_1000_month.md"}


def test_nested_index_stays_minutes(tmp_path):
    """AC-2: 下位フォルダの INDEX.md は議事録として返る（除くのは直下の 1 つだけ）。"""
    project, root = _project(tmp_path)
    (root / "202610/INDEX.md").write_text("# nested\n", encoding="utf-8")
    found = {p.relative_to(project).as_posix() for p in iter_minutes(project)}
    assert "1_Communication/Minutes/202610/INDEX.md" in found
    assert "1_Communication/Minutes/INDEX.md" not in found
