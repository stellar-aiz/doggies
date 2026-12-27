"""Doberman: リンクかどうかを調べられなかった物を、リンクとして外す（#3302）。

``lstat`` の失敗は特定のパスでだけ差し替えて起こす（macOS・Linux では 260 文字の上限が無いため）。外のフォルダの
中身が変わらないこと、既存の理由の名前（``linked_entry``・``link``）で外れること、RunLog と ``doctor doberman`` に
``link_check_failed`` が残ることを確かめる。実 LLM は呼ばない。
"""

from __future__ import annotations

import errno
import json
import os
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.services.runlog_paths import project_logs
from doggies.cli import cli
from doggies import paths
from doggies.commands.doberman import data_scan, minutes_bury, work_bury, work_sources
from doggies.services.runlog import RunLog

from tests.commands.test_doberman_groom import _fixture, _groom
from tests.commands.test_doberman_work_bury import _work
from tests.link_fixtures import make_dir_link


def _plain(path) -> str:
    """比べるための綴り（``long_path`` の拡張長の接頭辞を外す。Windows の ``lstat`` は拡張長の綴りで呼ばれる）。"""
    text = os.path.abspath(path)
    if text.startswith("\\\\?\\UNC\\"):
        return "\\\\" + text[len("\\\\?\\UNC\\") :]
    return text.removeprefix("\\\\?\\")


def _fail_lstat(monkeypatch, *targets: Path) -> None:
    real = os.lstat
    blocked = {_plain(target) for target in targets}

    def lstat(path, *args, **kwargs):
        if _plain(path) in blocked:
            raise PermissionError(errno.EACCES, "denied", os.fspath(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", lstat)


def _events(run: Path) -> list[dict]:
    return [json.loads(line) for line in (run / "events.jsonl").read_text(encoding="utf-8").splitlines()]


def _files(folder: Path) -> dict[str, bytes]:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def test_reparse_point_treats_an_unverifiable_path_as_a_link(tmp_path, monkeypatch):
    """AC-1/AC-4: 調べられなければ True。無い・普通のフォルダは False、リンクは True（今までどおり）。"""
    folder = tmp_path / "folder"
    folder.mkdir()
    link = tmp_path / "link"
    make_dir_link(link, folder)
    assert paths.is_reparse_point(folder) is False
    assert paths.is_reparse_point(tmp_path / "missing") is False
    assert paths.is_reparse_point(link) is True
    _fail_lstat(monkeypatch, folder)
    assert paths.is_reparse_point(folder) is True


def test_scans_treat_an_unverifiable_entry_as_a_link(tmp_path, monkeypatch):
    """AC-1: データの走査は ``link``、作業の走査はファイルの一覧から外す。"""
    work = tmp_path / "3_Work" / "work"
    (work / "sub").mkdir(parents=True)
    (work / "sub" / "a.md").write_text("a", encoding="utf-8")
    (work / "b.md").write_text("b", encoding="utf-8")
    assert sorted(name for name, _size in work_sources.read(tmp_path, work.name).entries) == ["b.md", "sub/a.md"]
    real_scandir = os.scandir

    class Unreadable:
        def __init__(self, entry):
            self.path = entry.path
            self.name = entry.name

        def stat(self, *, follow_symlinks):
            assert not follow_symlinks
            raise PermissionError(errno.EACCES, "denied", self.path)

    @contextmanager
    def scandir(path):
        with real_scandir(path) as entries:
            yield (Unreadable(entry) if entry.name in {"sub", "b.md"} else entry for entry in entries)

    monkeypatch.setattr(os, "scandir", scandir)
    assert work_sources.read(tmp_path, work.name).entries == ()
    monkeypatch.undo()
    data = tmp_path / "2_Data" / "folder"
    data.mkdir(parents=True)
    (data / "b.md").write_text("b", encoding="utf-8")

    class Unverifiable:
        def __init__(self, entry):
            self.path = entry.path
            self.name = entry.name

        def is_dir(self, *, follow_symlinks):
            return False

        def is_symlink(self):
            raise PermissionError(errno.EACCES, "denied", self.path)

    @contextmanager
    def unverifiable(path):
        with real_scandir(path) as entries:
            yield [Unverifiable(entry) if entry.name == "b.md" else entry for entry in entries]

    monkeypatch.setattr(os, "scandir", unverifiable)
    assert data_scan.scan(tmp_path).unsupported == [{"path": "folder/b.md", "reason": "link"}]


def test_groom_keeps_an_unverifiable_folder_and_records_why(tmp_path, monkeypatch):
    """AC-2/AC-3: 調べられない会議フォルダは候補にならず、選んでも消えない。RunLog と doctor に残る。"""
    project, ts = _fixture(tmp_path, datetime.now())
    session = project / f".doggies/sessions/{ts['a']}"
    before = _files(session)
    ident = f"r2:{ts['a']}:transcription"
    _, payload = _groom(project)
    assert ident in {item["id"] for item in payload["candidates"]}  # 調べられれば候補になる物
    _fail_lstat(monkeypatch, session)

    _, payload = _groom(project)
    assert {"path": f".doggies/sessions/{ts['a']}", "reason": "linked_entry"} in payload["excluded"]
    assert ident not in {item["id"] for item in payload["candidates"]}
    _, report = _groom(project, ident)
    assert ident not in {item["id"] for item in report["deleted"]}
    assert _files(session) == before

    found = [
        (run, row)
        for run in sorted((project_logs(project) / "doberman").glob("*-groom*"))
        for row in _events(run)
        if row["event"] == "link_check_failed"
    ]
    run, row = found[0]
    assert len({run for run, _row in found}) == len(found)  # 1 つの実行で同じパスは 1 行
    assert row["payload"] == {
        "path": f".doggies/sessions/{ts['a']}",
        "error": "PermissionError",
        "errno": errno.EACCES,
        "winerror": None,
    }
    monkeypatch.undo()
    response = CliRunner().invoke(cli, ["doctor", "doberman", str(project), "--json"])
    runs = json.loads(response.output)["runs"]
    [report] = [item for item in runs if item["run"] == run.name]
    shown = [entry for entry in report.get("events", ()) if entry["event"] == "link_check_failed"]
    assert shown and shown[0]["error"] == "PermissionError" and shown[0]["errno"] == errno.EACCES


@pytest.fixture
def _november(monkeypatch):
    monkeypatch.setattr(minutes_bury, "_sleep", lambda _seconds: None)
    monkeypatch.setattr(minutes_bury, "_today", lambda: date(2026, 11, 16))


def test_bury_keeps_an_unverifiable_link_and_leaves_the_outside_untouched(tmp_path, monkeypatch, _november):
    """AC-2: 外を指すリンクを調べられなくても、移さず（``linked_entry``）、外の中身は変わらない。"""
    project = tmp_path / "project"
    outside = _work(tmp_path / "outside", "x")
    before = _files(outside)
    link = project / "3_Work" / "20261003_0900_リンク"
    link.parent.mkdir(parents=True)
    make_dir_link(link, outside)
    _fail_lstat(monkeypatch, link)

    with RunLog(cwd=project, dog="doberman", run_kind="patrol") as log:
        data = work_bury.bury_works(project, log, dry_run=False)
        run = log.dir
    kept = {
        row["payload"]["path"]: row["payload"]["reason"] for row in _events(run) if row["event"] == "work_bury_kept"
    }
    assert kept == {"20261003_0900_リンク": "linked_entry"}
    assert data["moved"] == []
    assert _files(outside) == before
    assert [row["payload"]["path"] for row in _events(run) if row["event"] == "link_check_failed"] == [
        "3_Work/20261003_0900_リンク"
    ]
