"""``Minutes/`` の ``.md`` は、名前（``INDEX.md``）や先頭の ``generated_by`` によらず議事録に数える（Issue #35）。

doggies の目次は ``.doggies/index/`` の下だけで、それ以外の場所の Markdown はただのファイルとして扱う。
"""

from pathlib import Path

from doggies.commands.shepherd.correct import _snapshot_other_minutes
from doggies.commands.shepherd.prompt_context import recent_minutes_titles
from doggies.domain.shepherd.minutes import iter_minutes

DOBERMAN_MARK = "---\ngenerated_by: doggies doberman\n---\n\n# 目次\n"
OTHER_TOOL_MARK = "---\ngenerated_by: other-tool\n---\n\n# 書き出し\n"


def _project(tmp_path: Path, files: dict[str, str]) -> tuple[Path, Path]:
    root = tmp_path / "1_Communication/Minutes"
    for name, text in {"20261101_1000_current.md": "# current\n", **files}.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return tmp_path, root


def test_generated_by_does_not_exclude_minutes(tmp_path):
    """AC-3: 先頭に generated_by を持つ INDEX.md（直下・下位）と書き出しの議事録も、列挙・題名・見張りに入る。"""
    project, root = _project(
        tmp_path,
        {
            "INDEX.md": DOBERMAN_MARK,
            "20261101_書き出し.md": OTHER_TOOL_MARK,
            "202610/INDEX.md": DOBERMAN_MARK,
        },
    )
    listed = {p.relative_to(root).as_posix() for p in iter_minutes(project)}
    assert listed == {"20261101_1000_current.md", "20261101_書き出し.md", "202610/INDEX.md", "INDEX.md"}
    assert {"current", "書き出し", "INDEX"} <= set(recent_minutes_titles(project))
    watched = _snapshot_other_minutes(project, root / "20261101_1000_current.md")
    assert watched is not None and set(watched) == {
        "1_Communication/Minutes/INDEX.md",
        "1_Communication/Minutes/20261101_書き出し.md",
        "1_Communication/Minutes/202610/INDEX.md",
    }


def test_plain_index_is_minutes(tmp_path):
    """AC-3: 印の無い INDEX.md も直下で列挙され、見張りにも入る。"""
    project, root = _project(tmp_path, {"INDEX.md": "# 人が置いた議事録\n"})
    assert "INDEX.md" in {p.name for p in iter_minutes(project)}
    assert "INDEX" in recent_minutes_titles(project)
    watched = _snapshot_other_minutes(project, root / "20261101_1000_current.md")
    assert watched is not None and "1_Communication/Minutes/INDEX.md" in watched
