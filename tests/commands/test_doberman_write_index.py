"""``records.write_pages`` は書けなかったことも例外ではなく結果（``PagesWritten``）で返す（#3569 の見直し）。"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from doggies.commands.doberman import records
from doggies.domain.doberman.index_page import PAGE, page_name

_RELDIR = Path(".doggies/index/x")
_PAGES = [b"---\ngenerated_by: doggies doberman\npage: 1\n---\n- a\n"]


def _write(project: Path, pages: list[bytes] = _PAGES) -> records.PagesWritten:
    return records.write_pages(project, _RELDIR, pages, page_name, PAGE, lambda _name: None)


def test_written_then_unchanged(tmp_path):
    assert _write(tmp_path) == records.PagesWritten("written")
    assert (tmp_path / _RELDIR / "ALL_INDEX.md").read_bytes() == _PAGES[0]
    result = _write(tmp_path)
    assert result == records.PagesWritten("unchanged") and result.failure == {}


def test_a_page_not_written_by_doggies_is_refused_and_kept(tmp_path):
    (tmp_path / _RELDIR).mkdir(parents=True)
    (tmp_path / _RELDIR / "ALL_INDEX.md").write_text("# 人が書いた\n", encoding="utf-8")
    assert _write(tmp_path) == records.PagesWritten("refused_unmarked")
    assert (tmp_path / _RELDIR / "ALL_INDEX.md").read_text(encoding="utf-8") == "# 人が書いた\n"


def test_os_error_is_returned_with_errno(tmp_path, monkeypatch):
    def denied(*_args, **_kwargs):
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(records, "replace_file", denied)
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
    result = records.write_pages(tmp_path, Path("a/../b"), _PAGES, page_name, PAGE, lambda _name: None)
    assert result == records.PagesWritten("write_failed", "invalid_relative_root") and result.failure == {}


@pytest.mark.skipif(os.name == "nt", reason="POSIX のリンク")
def test_unsafe_page_is_returned_with_its_reason(tmp_path, tmp_path_factory):
    target = tmp_path_factory.mktemp("outside") / "page.md"
    target.write_bytes(b"x")
    (tmp_path / _RELDIR).mkdir(parents=True)
    os.link(target, tmp_path / _RELDIR / "ALL_INDEX.md")
    result = _write(tmp_path)
    assert result == records.PagesWritten("write_failed", "unsafe_file_entry")
