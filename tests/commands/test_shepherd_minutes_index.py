"""機械が書いた目次（先頭に ``generated_by``）は議事録にせず、人が置いた ``INDEX.md`` は議事録に数える（Issue #24）。"""

from pathlib import Path

from doggies.commands.shepherd.correct import _snapshot_other_minutes
from doggies.commands.shepherd.prompt_context import recent_minutes_titles
from doggies.domain.shepherd.minutes import iter_minutes

MARKED = "---\ngenerated_by: doggies doberman\n---\n\n# 目次\n"


def _project(tmp_path: Path, root_index: str, nested_index: str | None = MARKED) -> tuple[Path, Path]:
    root = tmp_path / "1_Communication/Minutes"
    files = {"20261101_1000_current.md": "# current\n", "202610/20261020_1000_month.md": "# month\n"}
    files["INDEX.md"] = root_index
    if nested_index is not None:
        files["202610/INDEX.md"] = nested_index
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return tmp_path, root


def test_generated_index_is_not_minutes(tmp_path):
    """AC-1/AC-3: 印のある INDEX.md は直下でも下位でも、列挙・題名の一覧・修正時の見張りのどれにも入らない。"""
    project, root = _project(tmp_path, MARKED)
    assert sorted(p.name for p in iter_minutes(project)) == ["20261020_1000_month.md", "20261101_1000_current.md"]
    assert sorted(recent_minutes_titles(project)) == ["current", "month"]
    watched = _snapshot_other_minutes(project, root / "20261101_1000_current.md")
    assert watched is not None and set(watched) == {"1_Communication/Minutes/202610/20261020_1000_month.md"}


def test_human_index_is_minutes(tmp_path):
    """AC-2/AC-3: 印の無い INDEX.md（人が置いた議事録）は直下でも列挙され、見張りにも入る。"""
    project, root = _project(tmp_path, "# 人が置いた議事録\n", nested_index=None)
    assert "INDEX.md" in {p.name for p in iter_minutes(project)}
    assert "INDEX" in recent_minutes_titles(project)
    watched = _snapshot_other_minutes(project, root / "20261101_1000_current.md")
    assert watched is not None and "1_Communication/Minutes/INDEX.md" in watched


def test_generated_mark_in_body_does_not_exclude(tmp_path):
    """frontmatter の外（本文）に書かれた generated_by は印ではない。"""
    project, _ = _project(tmp_path, "# メモ\n\ngenerated_by: x\n", nested_index=None)
    assert "INDEX.md" in {p.name for p in iter_minutes(project)}
