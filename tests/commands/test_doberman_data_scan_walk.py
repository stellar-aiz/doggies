"""Doberman: データの走査を ``os.scandir`` のエントリの情報で行う（Issue #210）。

1 件ずつ名前から問い合わせ直さないこと、変更前と同じ結果（扱えないものの理由・バイト数・更新日時・印）を返すことを
確かめる。実 LLM は呼ばない。
"""

from __future__ import annotations

import errno
import json
import os
import sys
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path

import pytest

from doggies import paths
from doggies.commands.doberman import data_scan
from doggies.services.runlog import RunLog

from tests.link_fixtures import make_dir_link, make_symlink


def _tree(project: Path) -> Path:
    root = project / "2_Data"
    (root / "a" / "b").mkdir(parents=True)
    (root / "a" / "x.csv").write_bytes(b"1" * 10)
    (root / "a" / "b" / "y.xlsx").write_bytes(b"2" * 20)
    (root / "loose.txt").write_bytes(b"l")
    (root / "MAINTENANCE.md").write_bytes(b"m")
    (root / "a" / "TAG.md").write_bytes(b"t")
    (root / ".hidden").mkdir()
    (root / ".hidden" / "q.csv").write_bytes(b"q")
    return root


def _events(run: Path) -> list[dict]:
    return [json.loads(line) for line in (run / "events.jsonl").read_text(encoding="utf-8").splitlines()]


class _Entry:
    """``os.DirEntry`` の代わり。``fail`` に挙げた操作だけを権限エラーにする。"""

    def __init__(self, entry: os.DirEntry[str], fail: set[str]):
        self._entry = entry
        self._fail = fail

    def __getattr__(self, name):
        attribute = getattr(self._entry, name)
        if name in self._fail:

            def denied(*args, **kwargs):
                raise PermissionError(errno.EACCES, "denied", self._entry.path)

            return denied
        return attribute


def _fail_entries(monkeypatch, failures: dict[str, set[str]]) -> None:
    """名前が ``failures`` にあるエントリの、挙げた操作だけを失敗させる。"""
    real = os.scandir

    @contextmanager
    def scandir(path):
        with real(path) as entries:
            yield [_Entry(entry, failures[entry.name]) if entry.name in failures else entry for entry in entries]

    monkeypatch.setattr(os, "scandir", scandir)


def test_links_are_not_followed_and_kept_as_link(tmp_path):
    """AC-1: ファイルとフォルダのリンク（Windows ではフォルダはジャンクション）に降りず、``link`` で外す。"""
    root = _tree(tmp_path)
    make_dir_link(root / "a" / "dirlink", root / "a" / "b")
    make_dir_link(root / "toplink", root / "a")
    make_symlink(root / "a" / "filelink", root / "a" / "x.csv")
    found = data_scan.scan(tmp_path)
    reasons = {item["path"]: item["reason"] for item in found.unsupported}
    linked = {path for path, reason in reasons.items() if reason == "link"}
    # Windows のジャンクションはフォルダとして見え、末尾が / になる（変更前の ``Path.walk`` と同じ分け方）
    assert {path.rstrip("/") for path in linked} == {"a/dirlink", "toplink", "a/filelink"}
    assert all(not folder.path.startswith(("a/dirlink", "toplink")) for folder in found.folders)
    assert [folder.path for folder in found.folders] == ["a/", "a/b/"]


def test_names_with_control_characters_are_invalid(tmp_path):
    """AC-2: 名前に制御文字を含むファイルとフォルダは ``invalid_name``。"""
    if sys.platform == "win32":
        pytest.skip("Windows では名前に制御文字を使えない")
    root = _tree(tmp_path)
    (root / "bad\x01dir").mkdir()
    (root / "bad\x01dir" / "z.csv").write_bytes(b"z")
    (root / "a" / "bad\x02.csv").write_bytes(b"x")
    found = data_scan.scan(tmp_path)
    assert {"path": "bad\x01dir/", "reason": "invalid_name"} in found.unsupported
    assert {"path": "a/bad\x02.csv", "reason": "invalid_name"} in found.unsupported
    [folder] = [folder for folder in found.folders if folder.path == "a/"]
    assert ("a/bad\x02.csv", "invalid_name") in {(file.path, file.problem) for file in folder.files}


def test_sizes_times_and_stamps_match_a_stat_of_each_file(tmp_path):
    """AC-3: ``folders``・``loose``・``unsupported`` と、各ファイルのバイト数・更新日時（ns）・印が変更前と同じ。

    変更前は名前から ``stat`` した値で ``File`` を作っていたので、その値と、同じ式で作った印と比べる。
    """
    root = _tree(tmp_path)
    found = data_scan.scan(tmp_path)
    assert [(folder.path, [file.path for file in folder.files]) for folder in found.folders] == [
        ("a/", ["a/x.csv"]),
        ("a/b/", ["a/b/y.xlsx"]),
    ]
    assert [file.path for file in found.loose] == ["loose.txt"]
    assert found.unsupported == [] and found.complete
    for file in [*found.loose, *(file for folder in found.folders for file in folder.files)]:
        info = (root / file.path).stat()
        assert (file.size, file.mtime) == (info.st_size, info.st_mtime_ns)
        name = file.path.rsplit("/", 1)[-1]
        encoded = json.dumps([[name, info.st_size, info.st_mtime_ns]], ensure_ascii=False)
        assert file.stamp == sha256(encoded.encode("utf-8")).hexdigest()[:32]


def test_a_cache_written_before_the_change_still_hits(tmp_path, monkeypatch):
    """AC-4: 変更前の印で作ったハッシュのキャッシュに当たり、``digest`` が埋まる。"""
    root = _tree(tmp_path)
    info = (root / "a" / "x.csv").stat()
    before = data_scan.File("a/x.csv", info.st_size, info.st_mtime_ns).stamp
    cache = {"a/x.csv": {"stamp": before, "sha256": "0" * 64}}
    monkeypatch.setattr(data_scan, "read_cache", lambda project, log: cache)
    found = data_scan.scan(tmp_path)
    [file] = [file for folder in found.folders for file in folder.files if file.path == "a/x.csv"]
    assert file.digest == "0" * 64


def test_walk_does_not_ask_again_for_each_entry(tmp_path, monkeypatch):
    """AC-5: ``_walk`` は 1 件ごとに ``is_link`` / ``lstat_no_follow`` / ``Path.stat`` を呼ばない。"""
    root = _tree(tmp_path)
    calls: list[str] = []

    def counted(name, real):
        def call(*args, **kwargs):
            calls.append(name)
            return real(*args, **kwargs)

        return call

    monkeypatch.setattr(paths, "is_link", counted("is_link", paths.is_link))
    monkeypatch.setattr(paths, "lstat_no_follow", counted("lstat_no_follow", paths.lstat_no_follow))
    monkeypatch.setattr(Path, "stat", counted("Path.stat", Path.stat))
    monkeypatch.setattr(os, "lstat", counted("os.lstat", os.lstat))
    monkeypatch.setattr(os, "stat", counted("os.stat", os.stat))
    folders, loose, unsupported = data_scan._walk(root)
    assert calls == []
    assert len(loose) == 1 and len(folders) == 2 and unsupported == []


def test_a_path_over_260_characters_is_walked_as_before(tmp_path):
    """AC-6: 260 文字を超えるパスでも、変更前と同じ結果（Windows 以外では上限が無く、普通に辿れる）。"""
    root = _tree(tmp_path)
    deep = root / "d"
    for _ in range(6):
        deep = deep / ("p" * 50)
    try:
        deep.mkdir(parents=True)
        (deep / f"{'f' * 60}.csv").write_bytes(b"deep")
    except OSError:
        pytest.skip("この環境では 260 文字を超えるパスを作れない")
    assert len(os.path.abspath(deep / f"{'f' * 60}.csv")) > 260
    found = data_scan.scan(tmp_path)
    relative = f"{deep.relative_to(root).as_posix()}/"
    [folder] = [folder for folder in found.folders if folder.path == relative]
    assert [(file.name, file.size) for file in folder.files] == [(f"{'f' * 60}.csv", 4)]
    assert found.unsupported == [] and found.complete


def test_an_unverifiable_link_is_link_and_an_unreadable_file_is_unreadable(tmp_path, monkeypatch):
    """AC-9: リンクかどうかを調べられなければ辿らず ``link``、RunLog に ``link_check_failed``。リンクでないと
    確かめた後に属性を取れなければ ``unreadable``。フォルダの中のファイルなら ``File.problem`` にも同じ理由。"""
    root = _tree(tmp_path)
    (root / "a" / "z.csv").write_bytes(b"z")
    _fail_entries(monkeypatch, {"b": {"is_symlink"}, "x.csv": {"is_symlink"}, "z.csv": {"stat"}})
    with RunLog(cwd=tmp_path, dog="doberman", run_kind="patrol") as log:
        found = data_scan.scan(tmp_path)
        run = log.dir
    assert found.unsupported == [
        {"path": "a/b/", "reason": "link"},
        {"path": "a/x.csv", "reason": "link"},
        {"path": "a/z.csv", "reason": "unreadable"},
    ]
    [folder] = found.folders
    assert {(file.path, file.problem) for file in folder.files} == {("a/x.csv", "link"), ("a/z.csv", "unreadable")}
    failed = {row["payload"]["path"] for row in _events(run) if row["event"] == "link_check_failed"}
    assert failed == {"2_Data/a/b", "2_Data/a/x.csv"}


def test_an_unlistable_nested_folder_is_unreadable_and_the_walk_goes_on(tmp_path, monkeypatch):
    """AC-10: 入れ子のフォルダを列挙できなければ、データのルートからの相対パス（末尾 /）が ``unreadable``、
    ``complete`` は False。読めるほかのフォルダは辿る。"""
    root = _tree(tmp_path)
    (root / "c").mkdir()
    (root / "c" / "w.csv").write_bytes(b"w")
    real = os.scandir
    blocked = os.path.abspath(root / "a" / "b")

    def scandir(path):
        if os.path.abspath(path) == blocked:
            raise PermissionError(errno.EACCES, "denied", os.fspath(path))
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)
    found = data_scan.scan(tmp_path)
    assert {"path": "a/b/", "reason": "unreadable"} in found.unsupported
    assert not found.complete
    assert [folder.path for folder in found.folders] == ["a/", "c/"]
