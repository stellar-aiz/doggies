"""作業フォルダの中のファイルの列挙 ``work_tags._listing``（Issue #208）。

Box Drive などの同期フォルダでは、ファイル 1 件ごとの「リンクかどうか」の問い合わせが遅く、作業が増えるほど
件数の数え直しが待たされていた。列挙で得たエントリの情報でリンクを判定し、1 件ずつ問い合わせ直さない。
リンクを辿らない・調べられなければリンクとして扱う、という安全条件と、列挙の順序・上限は変えない。

列挙できないフォルダで作業ごと読めないものにすること（#3667）は ``test_doberman_patrol_sources.py`` の
``test_ac3_unlisted_work_is_unreadable_not_partial``、Windows の 260 文字超は同じファイルの
``test_ac1_ac2_long_paths_under_a_work_are_read`` が確かめる。
"""

from __future__ import annotations

import errno
import os
from contextlib import contextmanager
from pathlib import Path

from doggies import paths
from doggies.commands.doberman import work_tags
from tests.link_fixtures import make_dir_link, make_symlink

_WORK = "20261110_0000_作業"


def _put(path: Path, text: str = "x") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_ac1_links_are_neither_followed_nor_listed(tmp_path):
    outside = tmp_path / "outside"
    _put(outside / "secret.md", "外の資料")
    work = tmp_path / "project" / "3_Work" / _WORK
    _put(work / "memo.md")
    _put(work / "v1" / "outputs" / "report.md")
    make_dir_link(work / "linked", outside)  # Windows ではジャンクション、ほかでは symlink
    make_dir_link(work / "v1" / "linked", outside)
    make_symlink(work / "secret.md", outside / "secret.md")
    assert work_tags._listing(work) == ["memo.md", "v1/outputs/report.md"]
    [unit] = work_tags.scan(tmp_path / "project").units
    assert unit.material is not None and "secret" not in unit.material()


def test_ac2_order_and_limit_are_kept(tmp_path):
    work = tmp_path / "3_Work" / _WORK
    _put(work / "TAG.md", "---\n---\n")
    _put(work / "z.md")
    _put(work / ".hidden.md")
    _put(work / "a_dump" / "TAG.md")  # 作業の直下でなければ TAG.md も載せる
    for i in range(work_tags.MAX_LISTED_FILES):
        _put(work / "a_dump" / f"{i:04}.txt")
    _put(work / "v2" / "outputs" / "deck.pptx")
    _put(work / "v2" / "notes" / "n.md")
    _put(work / "v10" / "outputs" / "report.md")
    _put(work / "outputs" / "final.md")
    _put(work / ".git" / "config")
    listed = work_tags._listing(work)
    assert len(listed) == work_tags.MAX_LISTED_FILES
    assert listed[:6] == [
        "z.md",
        "outputs/final.md",
        "v10/outputs/report.md",
        "v2/outputs/deck.pptx",
        "v2/notes/n.md",
        "a_dump/0000.txt",
    ]
    assert listed[-1] == f"a_dump/{work_tags.MAX_LISTED_FILES - 6:04}.txt"


def test_ac4_entries_are_not_asked_one_by_one(tmp_path, monkeypatch):
    work = tmp_path / "3_Work" / _WORK
    for i in range(20):
        _put(work / f"d{i}" / f"{i}.md")
        _put(work / f"{i}.txt")
    calls: list[object] = []
    monkeypatch.setattr(paths, "lstat_no_follow", lambda path: calls.append(path))
    monkeypatch.setattr(work_tags, "is_link", lambda path: calls.append(path) or False)
    assert len(work_tags._listing(work)) == 40
    assert calls == []


def test_ac5_long_paths_are_listed(tmp_path):
    work = tmp_path / "3_Work" / _WORK
    folder = work / "v1" / "outputs"
    parts = []
    while len(str(folder.joinpath(*parts))) < 300:
        parts.append("d" * 40)
    deep = folder.joinpath(*parts) / "results.md"
    Path(paths.long_path(deep.parent)).mkdir(parents=True)
    Path(paths.long_path(deep)).write_text("# deep", encoding="utf-8")
    # 読むための綴りは呼ぶ側（``scan``）が決めて渡す
    assert work_tags._listing(Path(paths.long_path(work))) == [deep.relative_to(work).as_posix()]


def test_an_entry_that_cannot_be_checked_is_asked_again_and_kept_out(tmp_path, monkeypatch):
    """エントリで判定できなければ ``is_link`` に問い合わせ直す。調べられなければリンクとして外す（#3302）。"""
    work = tmp_path / "3_Work" / _WORK
    _put(work / "ok.md")
    _put(work / "blocked.md")
    _put(work / "sub" / "a.md")
    real_scandir = os.scandir

    class Unknown:
        def __init__(self, entry):
            self.path = entry.path
            self.name = entry.name
            self.is_dir = entry.is_dir

        def is_symlink(self):
            raise PermissionError(errno.EACCES, "denied", self.path)

    @contextmanager
    def scandir(path):
        with real_scandir(path) as entries:
            yield (Unknown(entry) if entry.name in {"blocked.md", "sub"} else entry for entry in entries)

    asked: list[str] = []

    def is_link(path):
        asked.append(path.name)
        return path.name == "blocked.md"  # 調べられなかった（リンクとして扱う）ものと、普通のフォルダ

    monkeypatch.setattr(os, "scandir", scandir)
    monkeypatch.setattr(work_tags, "is_link", is_link)
    assert work_tags._listing(work) == ["ok.md", "sub/a.md"]
    assert sorted(asked) == ["blocked.md", "sub"]
