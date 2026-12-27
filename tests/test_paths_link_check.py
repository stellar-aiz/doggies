"""リンクかどうかを調べられなかったら、リンクとして扱う（#3302）。

``paths.is_link`` は ``os.lstat(long_path(path))`` で調べる。「無い」（``FileNotFoundError``・``NotADirectoryError``）は
今までどおり False、ほかの失敗はリンクとして扱い、RunLog に ``link_check_failed`` を残す。``lstat`` の失敗は
特定のパスでだけ差し替えて起こす（macOS・Linux では 260 文字の上限が無いため）。実 Windows の長いジャンクションは
末尾のテスト（Windows CI）。
"""

from __future__ import annotations

import errno
import json
import logging
import os
import sys
from pathlib import Path

import pytest

from doggies import paths
from doggies.services import project_memory, runlog
from doggies.services.project_memory import MemoryOperationError
from doggies.services.runlog import RunLog

from tests.link_fixtures import make_dir_link, make_symlink


def _old_is_link(path: Path) -> bool:
    """#3302 より前の判定（無い・短いパスで結果が変わらないことの比べ相手）。"""
    return path.is_symlink() or os.path.isjunction(path)


def _plain(path) -> str:
    """比べるための綴り（``long_path`` の拡張長の接頭辞を外す。Windows の ``lstat`` は拡張長の綴りで呼ばれる）。"""
    text = os.path.abspath(path)
    if text.startswith("\\\\?\\UNC\\"):
        return "\\\\" + text[len("\\\\?\\UNC\\") :]
    return text.removeprefix("\\\\?\\")


def _fail_lstat(monkeypatch, target: Path, error: BaseException) -> list[str]:
    """``target`` の ``lstat`` だけを ``error`` で失敗させる。呼ばれた綴りを返す。"""
    real = os.lstat
    called: list[str] = []

    def lstat(path, *args, **kwargs):
        if _plain(path) == _plain(target):
            called.append(os.fspath(path))
            raise error
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", lstat)
    return called


def _events(run: Path) -> list[dict]:
    return [json.loads(line) for line in (run / "events.jsonl").read_text(encoding="utf-8").splitlines()]


def test_results_for_short_paths_are_unchanged(tmp_path):
    """AC-4: 普通のフォルダ・ファイル・無いパス・途中がファイルのパス・リンク・先の無いリンクで、今までと同じ。"""
    folder = tmp_path / "folder"
    folder.mkdir()
    file = tmp_path / "file.txt"
    file.write_text("x", encoding="utf-8")
    dir_link = tmp_path / "dir-link"
    make_dir_link(dir_link, folder)
    file_link = tmp_path / "file-link"
    make_symlink(file_link, file)
    dangling = tmp_path / "dangling"
    make_symlink(dangling, tmp_path / "gone")
    cases = {
        folder: False,
        file: False,
        tmp_path / "missing": False,
        file / "under-a-file": False,
        dir_link: True,
        file_link: True,
        dangling: True,
        dir_link / "inside-the-target": False,
    }
    for path, expected in cases.items():
        assert paths.is_link(path) is expected, path
        assert paths.is_link(path) is _old_is_link(path), path


def test_lstat_is_called_with_the_long_path_spelling(tmp_path, monkeypatch):
    seen: list[str] = []
    real = paths.long_path

    def long_path(path):
        seen.append(os.fspath(path))
        return real(path)

    monkeypatch.setattr(paths, "long_path", long_path)
    paths.is_link(tmp_path)
    assert seen == [os.fspath(tmp_path)]
    if os.name != "nt":
        assert real(tmp_path) == str(tmp_path)  # Windows 以外では綴りを変えない


@pytest.mark.parametrize(
    "error",
    [
        PermissionError(errno.EACCES, "denied"),
        OSError(errno.ENAMETOOLONG, "name too long"),
        OSError(errno.ELOOP, "loop"),
        ValueError("embedded null byte"),
    ],
    ids=["permission", "name_too_long", "loop", "value_error"],
)
def test_a_path_that_cannot_be_checked_is_treated_as_a_link(tmp_path, monkeypatch, error):
    """AC-1/AC-6: 調べられなければリンクとして扱い、通知の口に渡す。"""
    folder = tmp_path / "folder"
    folder.mkdir()
    reported: list[tuple] = []
    monkeypatch.setattr(paths, "on_link_check_failed", lambda path, exc: reported.append((path, exc)))
    _fail_lstat(monkeypatch, folder, error)
    assert paths.is_link(folder) is True
    assert reported == [(folder, error)]
    with pytest.raises(paths.LinkCheckFailed):
        paths.lstat_no_follow(folder)


@pytest.mark.parametrize(
    "error", [FileNotFoundError(errno.ENOENT, "missing"), NotADirectoryError(errno.ENOTDIR, "not a directory")]
)
def test_a_missing_path_is_not_a_link_and_is_not_reported(tmp_path, monkeypatch, error):
    folder = tmp_path / "folder"
    reported: list[tuple] = []
    monkeypatch.setattr(paths, "on_link_check_failed", lambda path, exc: reported.append((path, exc)))
    _fail_lstat(monkeypatch, folder, error)
    assert paths.is_link(folder) is False
    assert paths.lstat_no_follow(folder) is None
    assert reported == []


def test_without_a_hook_the_failure_goes_to_logging(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(paths, "on_link_check_failed", None)
    _fail_lstat(monkeypatch, tmp_path, PermissionError(errno.EACCES, "denied"))
    with caplog.at_level(logging.WARNING, logger="doggies.paths"):
        assert paths.is_link(tmp_path) is True
    assert "#3302" in caplog.text and "PermissionError" in caplog.text


def test_a_hook_that_raises_does_not_change_the_result(tmp_path, monkeypatch, caplog):
    def broken(_path, _error):
        raise RuntimeError("broken hook")

    monkeypatch.setattr(paths, "on_link_check_failed", broken)
    _fail_lstat(monkeypatch, tmp_path, PermissionError(errno.EACCES, "denied"))
    with caplog.at_level(logging.WARNING, logger="doggies.paths"):
        assert paths.is_link(tmp_path) is True
    assert "#3302" in caplog.text


def test_runlog_records_each_path_once_and_counts_every_failure(tmp_path, monkeypatch):
    """AC-3: 同じ実行の同じパスは 1 行だけ。回数は summary。project の中は相対で書く。"""
    project = tmp_path / "project"
    inside = project / "2_Data" / "deep"
    inside.mkdir(parents=True)
    other = project / "3_Work" / "x"
    other.mkdir(parents=True)
    with RunLog(cwd=project, dog="doberman", run_kind="patrol") as log:
        _fail_lstat(monkeypatch, inside, PermissionError(errno.EACCES, "denied"))
        for _ in range(3):
            assert paths.is_link(inside)
        monkeypatch.undo()
        _fail_lstat(monkeypatch, other, OSError(errno.ENAMETOOLONG, "long"))
        assert paths.is_link(other)
        run = log.dir
    rows = [row for row in _events(run) if row["event"] == "link_check_failed"]
    assert [(row["level"], row["payload"]) for row in rows] == [
        ("warning", {"path": "2_Data/deep", "error": "PermissionError", "errno": errno.EACCES, "winerror": None}),
        ("warning", {"path": "3_Work/x", "error": "OSError", "errno": errno.ENAMETOOLONG, "winerror": None}),
    ]
    summary = json.loads((run / "summary.json").read_text(encoding="utf-8"))
    assert summary["link_check_failed"] == {"paths": 2, "checks": 4}


def test_runlog_writes_paths_under_home_with_a_tilde(tmp_path, monkeypatch):
    home = tmp_path / "home"
    target = home / ".doggies" / "plugins" / "x"
    target.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    with RunLog(cwd=tmp_path / "project", dog="doberman", run_kind="patrol") as log:
        _fail_lstat(monkeypatch, target, PermissionError(errno.EACCES, "denied"))
        assert paths.is_link(target)
        run = log.dir
    monkeypatch.undo()
    [row] = [row for row in _events(run) if row["event"] == "link_check_failed"]
    assert row["payload"]["path"] == "~/.doggies/plugins/x"
    assert str(home) not in json.dumps(row)


def test_the_hook_reports_to_the_current_run_and_to_logging_outside(tmp_path, monkeypatch, caplog):
    """口は runlog の読み込みで置かれたまま。入れ子ではいまの実行に、RunLog の外では logging に残る。"""
    assert paths.on_link_check_failed is runlog._report_link_check_failed
    project = tmp_path / "project"
    inner_target, outer_target, outside_target = (project / name for name in ("inner", "outer", "outside"))
    for target in (inner_target, outer_target, outside_target):
        target.mkdir(parents=True)
    _fail_lstat(monkeypatch, inner_target, PermissionError(errno.EACCES, "denied"))
    with RunLog(cwd=project, dog="doberman", run_kind="outer") as outer:
        with RunLog(cwd=project, dog="doberman", run_kind="inner") as inner:
            assert paths.is_link(inner_target)
        monkeypatch.undo()
        _fail_lstat(monkeypatch, outer_target, PermissionError(errno.EACCES, "denied"))
        assert paths.is_link(outer_target)
    monkeypatch.undo()
    _fail_lstat(monkeypatch, outside_target, PermissionError(errno.EACCES, "denied"))
    with caplog.at_level(logging.WARNING, logger="doggies.paths"):
        assert paths.is_link(outside_target)
    assert "outside" in caplog.text and "PermissionError" in caplog.text
    for run, expected in ((inner.dir, ["inner"]), (outer.dir, ["outer"])):
        assert [row["payload"]["path"] for row in _events(run) if row["event"] == "link_check_failed"] == expected


def test_hook_replacements_in_these_tests_are_restored():
    """ほかのテストが monkeypatch で差し替えた口は、終われば元（runlog の口）に戻っている。"""
    assert paths.on_link_check_failed is runlog._report_link_check_failed


def test_runlog_claim_refuses_a_component_that_cannot_be_checked(tmp_path, monkeypatch):
    """AC-6: path で作る経路（dir_fd も Windows の handle も無い OS）。無い段は作り、調べられない段では書かない。"""
    monkeypatch.setattr(runlog, "_HAS_DIR_FD", False)
    monkeypatch.setattr(runlog, "_WINDOWS", False)
    fresh = tmp_path / "fresh"
    with RunLog(cwd=fresh, dog="doberman", run_kind="patrol") as log:
        pass
    assert (log.dir / "summary.json").is_file()

    blocked = tmp_path / "blocked"
    from doggies.services.runlog_paths import project_logs

    dog_dir = project_logs(blocked) / "doberman"
    _fail_lstat(monkeypatch, dog_dir, PermissionError(errno.EACCES, "denied"))
    with pytest.warns(UserWarning, match="refused"):
        with RunLog(cwd=blocked, dog="doberman", run_kind="patrol") as log:
            pass
    assert not dog_dir.exists()


def test_project_memory_rejects_a_component_that_cannot_be_checked(tmp_path, monkeypatch):
    """AC-6: メモリの段が調べられなければ ``symlink_rejected``。新しいファイル（無い）は今までどおり通る。"""
    project = tmp_path / "project"
    (project / ".doggies" / "memories").mkdir(parents=True)
    relative = Path(".doggies/memories/new.md")
    assert project_memory._safe_path(project, relative) == project / relative
    _fail_lstat(monkeypatch, project / ".doggies" / "memories", PermissionError(errno.EACCES, "denied"))
    with pytest.raises(MemoryOperationError) as raised:
        project_memory._safe_path(project, relative)
    assert raised.value.reason == "symlink_rejected"


@pytest.mark.skipif(os.name != "nt", reason="260 文字の上限とジャンクションは Windows のもの")
def test_a_junction_longer_than_260_characters_is_a_link_on_windows(tmp_path):
    """AC-1（実 Windows）: 通常の綴りで 271 文字になるジャンクションをリンクとして扱い、外を変えない。

    ``LongPathsEnabled`` が 0 なら通常の綴りの ``lstat`` は ``WinError 3`` で失敗し、拡張長で調べ直す経路を通る。
    1 なら通常の綴りでも調べられるので、その経路は通らない（値を出力に残す）。
    """
    assert sys.platform == "win32"  # 型検査の機種の絞り込み（skipif と同じ条件）
    import _winapi
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\FileSystem") as key:
            enabled = winreg.QueryValueEx(key, "LongPathsEnabled")[0]
    except OSError:
        enabled = None
    print(f"LongPathsEnabled={enabled}")

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("外", encoding="utf-8")
    base = tmp_path / "project"
    remaining = 271 - len(os.path.abspath(base)) - 2  # 区切り 2 つ（base\<フォルダ>\<ジャンクション>）
    assert 2 <= remaining <= 2 * 255, "一時フォルダの深さでテストできない"
    parent = base / ("d" * (remaining // 2))
    os.makedirs(paths.long_path(parent))
    link = parent / ("j" * (remaining - remaining // 2))
    assert len(os.path.abspath(link)) == 271
    _winapi.CreateJunction(str(outside.absolute()), paths.long_path(link))

    assert paths.is_link(link) is True
    assert paths.is_reparse_point(link) is True
    assert paths.is_link(parent) is False
    assert sorted(p.name for p in outside.iterdir()) == ["keep.txt"]
    os.rmdir(paths.long_path(link))  # ジャンクションだけを外す（先は消えない）
    assert (outside / "keep.txt").read_text(encoding="utf-8") == "外"


def test_is_link_entry_answers_like_is_link_and_reports_through_the_hook(tmp_path, monkeypatch):
    """Issue #210: エントリだけで ``is_link`` と同じ答え。調べられなければ口に通知してリンクとして扱う。"""
    (tmp_path / "folder").mkdir()
    (tmp_path / "file.txt").write_text("x", encoding="utf-8")
    make_dir_link(tmp_path / "dirlink", tmp_path / "folder")
    with os.scandir(tmp_path) as stream:
        entries = {entry.name: entry for entry in stream}
    assert (
        {name: paths.is_link_entry(entry) for name, entry in entries.items()}
        == {name: paths.is_link(tmp_path / name) for name in entries}
        == {"folder": False, "file.txt": False, "dirlink": True}
    )

    class Unverifiable:
        path = str(tmp_path / "folder")

        def is_symlink(self):
            raise PermissionError(errno.EACCES, "denied", self.path)

    reported = []
    monkeypatch.setattr(paths, "on_link_check_failed", lambda path, error: reported.append((path, type(error))))
    assert paths.is_link_entry(Unverifiable()) is True  # type: ignore[arg-type]
    assert reported == [(str(tmp_path / "folder"), PermissionError)]

    def broken(path, error):
        raise RuntimeError("hook")

    monkeypatch.setattr(paths, "on_link_check_failed", broken)
    assert paths.is_link_entry(Unverifiable()) is True  # type: ignore[arg-type]  # 口の失敗で答えを変えない
