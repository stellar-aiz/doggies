"""データと作業のタグが使う、照合して置き換える処理と退避（``records.replace_if_unchanged``・``records._keep``）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from doggies.commands import pinned_files
from doggies.commands.doberman import records
from doggies.commands.doberman.chat_lock import pinned_directory


def _replace(project: Path, before: bytes | None, data: bytes) -> str | None:
    with pinned_directory(project, Path("dir"), create=True) as (directory, dir_fd):
        return records.replace_if_unchanged(directory, dir_fd, "TAG.md", before, data)


def test_replaces_only_while_the_content_is_as_read(tmp_path):
    path = tmp_path / "dir" / "TAG.md"
    assert _replace(tmp_path, None, b"new") is None and path.read_bytes() == b"new"  # 無かったものを作る
    assert _replace(tmp_path, b"new", b"new") == "unchanged"
    assert _replace(tmp_path, b"new", b"newer") is None and path.read_bytes() == b"newer"
    path.write_bytes(b"edited by hand")
    assert _replace(tmp_path, b"newer", b"newest") == "tag_changed" and path.read_bytes() == b"edited by hand"
    assert _replace(tmp_path, None, b"x") == "tag_changed"  # 読んだときに無かったのに、今はある


def test_a_write_that_does_not_read_back_is_a_verify_mismatch(tmp_path, monkeypatch):
    monkeypatch.setattr(pinned_files, "replace_file", lambda *args, **kwargs: None)  # 書いたつもりで書けていない
    with pytest.raises(records.Mismatch, match="verify_mismatch"):
        _replace(tmp_path, None, b"new")


def test_keep_does_not_stack_the_same_backup_and_refuses_a_different_one(tmp_path):
    records._keep(tmp_path, Path("backups"), "a.md", b"one")
    records._keep(tmp_path, Path("backups"), "a.md", b"one")
    assert (tmp_path / "backups" / "a.md").read_bytes() == b"one"
    with pytest.raises(records.Mismatch, match="backup_mismatch"):
        records._keep(tmp_path, Path("backups"), "a.md", b"two")
    with pytest.raises(ValueError):
        records._keep(tmp_path, Path("backups"), "a.txt", b"one", check=_md_only)


def _md_only(name: str) -> None:
    if not name.endswith(".md"):
        raise ValueError(name)
