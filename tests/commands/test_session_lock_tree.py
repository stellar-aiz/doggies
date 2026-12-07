"""Windows で、固定しながらフォルダを中身ごと消す ``remove_pinned_tree``（Husky と Doberman が共有。#39・#42）。

読み取り専用の属性とジャンクションは Windows のものなので、ここは Windows でだけ動く（他の OS では skip）。
犬ごとの失敗の名前への読み替えは、各犬のテスト（``test_husky_chat_records``・``test_doberman_groom``）が見る。
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from doggies.commands.session_lock import PinnedTreeLinked, PinnedTreeRemoveFailed, remove_pinned_tree

from tests.link_fixtures import make_dir_link

pytestmark = pytest.mark.skipif(os.name != "nt", reason="読み取り専用の属性とジャンクションは Windows のもの")


def test_read_only_files_and_folders_are_removed(tmp_path: Path):
    """中のファイル・中のフォルダ・消すフォルダ自身が読み取り専用でも消える。"""
    target = tmp_path / "target"
    sub = target / "sub"
    sub.mkdir(parents=True)
    leaf = sub / "pack.idx"
    leaf.write_bytes(b"x")
    for path in (leaf, sub, target):
        os.chmod(path, stat.S_IREAD)

    remove_pinned_tree(tmp_path, Path("target"))

    assert not target.exists()


def test_junction_is_refused_and_its_target_is_untouched(tmp_path: Path):
    """中にジャンクションがあれば止まり、リンク先の属性もファイルも変わらない。"""
    outside = tmp_path / "outside"
    outside.mkdir()
    kept = outside / "kept.txt"
    kept.write_text("keep", encoding="utf-8")
    os.chmod(kept, stat.S_IREAD)
    target = tmp_path / "target"
    target.mkdir()
    make_dir_link(target / "link", outside)

    with pytest.raises(PinnedTreeLinked):
        remove_pinned_tree(tmp_path, Path("target"))

    assert kept.read_text(encoding="utf-8") == "keep"
    assert not os.stat(kept).st_mode & stat.S_IWRITE


def test_os_refusal_names_the_stage_and_path(tmp_path: Path):
    """ほかのハンドルが開いているファイルは消せず、段階・パス・元の OSError を返す。"""
    target = tmp_path / "target"
    target.mkdir()
    busy = target / "busy.txt"
    busy.write_text("x", encoding="utf-8")

    with open(busy, encoding="utf-8"), pytest.raises(PinnedTreeRemoveFailed) as raised:
        remove_pinned_tree(tmp_path, Path("target"))

    assert (raised.value.stage, raised.value.path) == ("unlink", busy)
    assert getattr(raised.value.cause, "winerror", None) == 32
