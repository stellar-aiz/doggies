"""Archived minutes stay discoverable, editable and confined (#3201)."""

import json
from pathlib import Path

import pytest

from doggies.commands.doberman.minutes_ledger import unreviewed, write_record
from doggies.commands.shepherd.correct import _resolve_target_minutes, _snapshot_other_minutes, _CorrectStageContext
from doggies.commands.shepherd.minutes_mcp import MinutesOperations
from doggies.commands.shepherd.minutes_rename import MinutesRenameError, rename_minutes
from doggies.commands.shepherd.minutes_tools import MinutesTarget
from doggies.commands.shepherd.prompt_context import recent_minutes_titles
from doggies.domain.shepherd.meeting_diagram import meeting_diagram_path
from tests.link_fixtures import make_dir_link
from doggies.commands.list_tree import _build_tree


@pytest.fixture
def archived(tmp_path):
    paths = []
    for name in ("20261101_1000_current.md", "202610/20261020_1000_month.md", "2026/202610/20261010_1000_year.md"):
        path = tmp_path / "1_Communication/Minutes" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"# {path.stem}\nold text\n", encoding="utf-8")
        paths.append(path)
    hidden = tmp_path / "1_Communication/Minutes/.hidden/20261201_1000_hidden.md"
    hidden.parent.mkdir()
    hidden.write_text("hidden", encoding="utf-8")
    return tmp_path, paths


def test_discovery_orders_by_filename_and_review_survives_move(archived):
    project, paths = archived
    found = unreviewed(project)
    assert [entry.name for entry in found] == [path.name for path in reversed(paths)]
    assert recent_minutes_titles(project) == ["current", "month", "year"]
    write_record(project, found[-1], run_id="uat")
    paths[0].rename(paths[1].parent / paths[0].name)
    assert [entry.name for entry in unreviewed(project)] == [paths[2].name, paths[1].name]


def test_nested_edit_rename_and_followups(archived):
    project, paths = archived
    target = paths[1]
    target.with_suffix(".pdf").write_bytes(b"pdf")
    sidecar = project / ".doggies/sessions/session/.post-meeting-result.json"
    sidecar.parent.mkdir(parents=True)
    sidecar.write_text(json.dumps({"minutes_rel": target.relative_to(project).as_posix()}), encoding="utf-8")
    state = project / "state"
    operations = MinutesOperations(project, target.relative_to(project), state)
    assert operations.call("edit_minutes", {"old_text": "old text", "new_text": "new text"})["ok"]
    result = operations.call("rename_minutes", {"new_name": "20261020_1000_renamed.md"})
    assert result["ok"]
    renamed = target.with_name("20261020_1000_renamed.md")
    assert renamed.is_file() and renamed.with_suffix(".pdf").is_file()
    assert json.loads(sidecar.read_text(encoding="utf-8"))["minutes_rel"] == renamed.relative_to(project).as_posix()
    assert _resolve_target_minutes(project, result["minutes_path"]) == renamed
    holder = MinutesTarget(target)
    context = _CorrectStageContext(cwd=project, backend_name="claude", target=holder, resume_session_id=None)
    context._state_path = state
    context.sync_target()
    assert holder.path == renamed
    assert (
        meeting_diagram_path(renamed, project)
        == project / f"1_Communication/Materials/{renamed.stem}/{renamed.stem}.html"
    )


def test_other_archives_are_snapshotted_and_write_gated(archived):
    project, paths = archived
    target = paths[1]
    before = _snapshot_other_minutes(project, target)
    assert before is not None and set(before) == {p.relative_to(project).as_posix() for p in (paths[0], paths[2])}
    context = _CorrectStageContext(
        cwd=project, backend_name="claude", target=MinutesTarget(target), resume_session_id=None
    )
    assert context.write_gate("Edit", {"file_path": str(target)}) is None
    assert context.write_gate("Edit", {"file_path": str(paths[2])}) is not None
    paths[2].write_text("changed", encoding="utf-8")
    assert _snapshot_other_minutes(project, target) != before


def test_traversal_is_rejected_even_when_it_resolves_inside(archived):
    project, paths = archived
    relative = Path("1_Communication/Minutes/202610/../20261101_1000_current.md")
    operations = MinutesOperations(project, relative, project / "state")
    assert not operations.call("edit_minutes", {"old_text": "old text", "new_text": "bad"})["ok"]
    with pytest.raises(SystemExit):
        _resolve_target_minutes(project, str(relative))
    with pytest.raises(MinutesRenameError):
        rename_minutes(project, current=project / relative, new_name="20261101_1000_bad.md")


def test_linked_archive_cannot_escape_the_project(archived, tmp_path):
    project, paths = archived
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    outside.mkdir()
    victim = outside / "20261201_1000_secret.md"
    victim.write_text("secret", encoding="utf-8")
    link = paths[0].parent / "linked"
    make_dir_link(link, outside)
    target = link / victim.name
    assert len(unreviewed(project)) == 3
    assert recent_minutes_titles(project) == ["current", "month", "year"]
    with pytest.raises(SystemExit):
        _resolve_target_minutes(project, target.relative_to(project).as_posix())
    with pytest.raises(MinutesRenameError):
        rename_minutes(project, current=target, new_name="20261201_1000_bad.md")
    operations = MinutesOperations(project, target.relative_to(project), project / "state")
    assert not operations.call("edit_minutes", {"old_text": "secret", "new_text": "bad"})["ok"]
    assert victim.read_text(encoding="utf-8") == "secret"
    link.unlink() if link.is_symlink() else link.rmdir()


def test_recent_titles_keep_ten_newest_across_archives(archived):
    project, paths = archived
    for day in range(1, 13):
        path = paths[2].parent / f"202609{day:02}_1000_day{day:02}.md"
        path.write_text("# Older", encoding="utf-8")
    assert recent_minutes_titles(project) == ["current", "month", "year", *[f"day{day:02}" for day in range(12, 5, -1)]]


def test_desktop_tree_keeps_deep_archives_without_following_links(archived):
    project, paths = archived
    root = paths[0].parent
    deep = root / "2026/202610/a/b/c/d/e/20261001_1000_deep.md"
    deep.parent.mkdir(parents=True)
    deep.write_text("# Deep archive", encoding="utf-8")
    link = root / "cycle"
    make_dir_link(link, root)
    tree = _build_tree(project, 0, minutes_root=root)

    def filenames(nodes):
        return [node["name"] for node in nodes if node["type"] == "file"] + [
            name for node in nodes for name in filenames(node.get("children", []))
        ]

    assert filenames(tree).count(deep.name) == 1
    link.unlink() if link.is_symlink() else link.rmdir()


def test_minutes_with_common_frontmatter_count_once_in_doberman_sniff(tmp_path):
    """#3202 AC-11: frontmatter 付きの新しい議事録は新規 1 件と数えられ、確認後は未確認に戻らない。"""
    from click.testing import CliRunner

    from doggies.cli import cli
    from doggies.domain.shepherd.session import _write_minutes_md

    def status() -> list[dict]:
        result = CliRunner().invoke(cli, ["doberman", "patrol", "--sniff", "--json", str(tmp_path)])
        assert result.exit_code == 0, result.output
        lines = [json.loads(line) for line in result.output.splitlines() if line.startswith("{")]
        return lines[-1]["payload"]["unreviewed"]

    path = _write_minutes_md("# 定例\n\n本文\n", tmp_path, "20261114-103000")
    assert path is not None and path.read_text(encoding="utf-8").startswith("---\n")
    assert status() == [{"path": "1_Communication/Minutes/20261114_1030_定例.md", "kind": "new"}]
    write_record(tmp_path, unreviewed(tmp_path)[0], run_id="ac-11")
    assert status() == []
