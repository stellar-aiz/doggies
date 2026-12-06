"""``Minutes/INDEX.md`` は目次ではなく普通の ``.md`` として扱う（目次の正本は ``.doggies/index/``、Issue #24）。"""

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


def test_root_index_is_listed(tmp_path):
    """AC-1: 直下の INDEX.md もほかの .md と同じに列挙される。"""
    project, _ = _project(tmp_path)
    assert sorted(p.name for p in iter_minutes(project)) == [
        "20261020_1000_month.md",
        "20261101_1000_current.md",
        "INDEX.md",
    ]


def test_root_index_treated_like_other_md(tmp_path):
    """AC-2: 題名の一覧と修正時の見張りも INDEX.md をほかの .md と同じに扱う。"""
    project, root = _project(tmp_path)
    assert sorted(recent_minutes_titles(project)) == ["INDEX", "current", "month"]
    watched = _snapshot_other_minutes(project, root / "20261101_1000_current.md")
    assert watched is not None
    assert set(watched) == {
        "1_Communication/Minutes/202610/20261020_1000_month.md",
        "1_Communication/Minutes/INDEX.md",
    }
