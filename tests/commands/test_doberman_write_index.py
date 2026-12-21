"""``records.write_index`` は目次を 1 ファイルで書く（#11）。ほかのファイルには触らない（#20）。書けなかったことも
例外ではなく結果（``IndexWritten``）で返す（#3569 の見直し）。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from doggies.commands import pinned_files
from doggies.commands.doberman import records
from doggies.domain.doberman.index_page import NAME

_RELDIR = Path(".doggies/index/x")
_DATA = b"---\ngenerated_by: doggies doberman\n---\n- a\n"


def _write(project: Path, data: bytes = _DATA) -> records.IndexWritten:
    return records.write_index(project, _RELDIR, data, NAME)


def test_written_then_unchanged(tmp_path):
    assert _write(tmp_path) == records.IndexWritten("written")
    assert (tmp_path / _RELDIR / "ALL_INDEX.md").read_bytes() == _DATA
    result = _write(tmp_path)
    assert result == records.IndexWritten("unchanged") and result.failure == {}


def test_a_page_not_written_by_doggies_is_refused_and_kept(tmp_path):
    (tmp_path / _RELDIR).mkdir(parents=True)
    (tmp_path / _RELDIR / "ALL_INDEX.md").write_text("# 人が書いた\n", encoding="utf-8")
    assert _write(tmp_path) == records.IndexWritten("refused_unmarked")
    assert (tmp_path / _RELDIR / "ALL_INDEX.md").read_text(encoding="utf-8") == "# 人が書いた\n"


def test_os_error_is_returned_with_errno(tmp_path, monkeypatch):
    def denied(*_args, **_kwargs):
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(pinned_files, "replace_file", denied)
    result = _write(tmp_path)
    assert (result.outcome, result.reason, result.errno) == ("write_failed", "PermissionError", 13)
    assert result.failure == {"errno": 13, "winerror": None}


@pytest.mark.skipif(os.name == "nt", reason="POSIX のリンク")
def test_linked_folder_is_not_followed_and_returned_as_an_os_error(tmp_path, tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside")
    (tmp_path / ".doggies").symlink_to(outside, target_is_directory=True)
    result = _write(tmp_path)
    assert (result.outcome, result.reason) == ("write_failed", "NotADirectoryError") and "errno" in result.failure
    assert not list(outside.rglob("ALL_INDEX*.md"))  # リンクの先には書かない


def test_folder_that_cannot_be_pinned_is_returned_without_errno(tmp_path):
    result = records.write_index(tmp_path, Path("a/../b"), _DATA, NAME)
    assert result == records.IndexWritten("write_failed", "invalid_relative_root") and result.failure == {}


@pytest.mark.skipif(os.name == "nt", reason="POSIX のリンク")
def test_unsafe_page_is_returned_with_its_reason(tmp_path, tmp_path_factory):
    target = tmp_path_factory.mktemp("outside") / "page.md"
    target.write_bytes(b"x")
    (tmp_path / _RELDIR).mkdir(parents=True)
    os.link(target, tmp_path / _RELDIR / "ALL_INDEX.md")
    result = _write(tmp_path)
    assert result == records.IndexWritten("write_failed", "unsafe_file_entry")


def test_other_files_in_the_folder_are_left_alone(tmp_path):
    """#20: 以前の続きのページ（生成の印つきでも）など、同じフォルダのほかのファイルには触らない。"""
    folder = tmp_path / _RELDIR
    folder.mkdir(parents=True)
    page = b"---\ngenerated_by: doggies doberman\npage: 2\n---\n- b\n"
    (folder / "ALL_INDEX_2.md").write_bytes(page)
    assert _write(tmp_path) == records.IndexWritten("written")
    assert (folder / "ALL_INDEX_2.md").read_bytes() == page
    assert _write(tmp_path) == records.IndexWritten("unchanged")
