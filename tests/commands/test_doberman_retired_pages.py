"""通常の巡回が旧4目次を開いたり生成したりしないことを検査する。"""

import json
import os

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.index import files
from tests.doberman_index import db


def rebuild(project, code=0):
    result = CliRunner().invoke(cli, ["doberman", "patrol", "--index", "--json", "--", str(project)])
    assert result.exit_code == code, (result.exception, result.output)
    return json.loads(result.output)["payload"]["indexes"]


@pytest.mark.parametrize("target", ["minutes", "work", "data", "routine"])
def test_no_legacy_writes(tmp_path, target):
    page = tmp_path / files.ROOT / target / "ALL_INDEX.md"
    rebuild(tmp_path)
    assert not page.exists()
    page.parent.mkdir()
    page.write_bytes(b"---\ngenerated_by: doggies doberman\n---\nuser edits")
    before = page.stat().st_mtime_ns, page.read_bytes(), db(tmp_path).read_bytes()
    rebuild(tmp_path)
    assert before == (page.stat().st_mtime_ns, page.read_bytes(), db(tmp_path).read_bytes())


@pytest.mark.skipif(os.name == "nt", reason="リンクの作成に権限が必要")
@pytest.mark.parametrize("directory", [False, True])
def test_linked_legacy_entry_is_ignored(tmp_path, directory):
    root = tmp_path / "project"
    page = root / files.ROOT / "minutes" / "ALL_INDEX.md"
    outside = tmp_path / "outside"
    outside.mkdir()
    other = outside / page.name
    other.write_bytes(b"private")
    link = page.parent if directory else page
    link.parent.mkdir(parents=True)
    link.symlink_to(outside if directory else other, target_is_directory=directory)
    rebuild(root)
    assert link.is_symlink() and other.read_bytes() == b"private"


def test_publication_failure_reaches_the_panel(tmp_path):
    path = db(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_bytes(b"broken")
    report = rebuild(tmp_path, 1)
    assert len(report) == 4 and all(item["failed"] and item["reason"] == "object_catalog_failed" for item in report)
    assert path.read_bytes() == b"broken"
