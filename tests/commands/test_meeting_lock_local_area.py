"""Windows では会議のロックを project の外（利用者の端末内の領域）に置く（Issue #203）。

#201 の共通処理（``session_lock._lock_place``）を会議の行で使う。Shepherd（``session_guard``）と Doberman
（議事録の退避 ``minutes_bury``・整理 ``groom``）が同じ会議の鍵で排他することを、ここで固定する:
(1) どの取得経路も project にロックを作らない、(2) 同じ会議だけが競合し別の会議は妨げない、
(3) 端末内の領域にファイルが無い会議（旧版で処理した・別端末から同期された）でも退避は必ず鍵を取り、
旧い project のファイルだけでは使用中と判定しない、(4) 保持プロセスが異常終了しても消さずに取り直せる、
(5) 端末内の領域を使えないときは議事録を動かさず、理由を RunLog に残す。

Windows の切り替えを差し込んで全 OS で走らせる（project の実体の引き方だけを差し替える）。
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import textwrap
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.services.runlog_paths import project_logs
from doggies.cli import cli
from doggies.commands import session_lock
from doggies.commands.doberman import minutes_bury
from doggies.commands.shepherd import session_guard
from tests.commands.conftest import read_runlog_events, take_after_kill

TS = "20261014-103000"
OTHER_TS = "20261015-103000"
LOCAL_RELDIR = Path("doggies") / "session-locks"
_MINUTES = Path("1_Communication/Minutes")
_NAME = "20261014_1030_定例.md"
_OLD_LOCK = Path(".doggies/shepherd/session-locks") / f"{TS}.lock"


def _posix_identity(project: Path) -> tuple[int, str]:
    return os.open(project, os.O_RDONLY), hashlib.sha256(os.path.realpath(project).encode()).hexdigest()[:32]


@pytest.fixture
def local(tmp_path, monkeypatch):
    """Windows の切り替えを有効にし、端末内の領域を tmp に置く。"""
    area = tmp_path / "local-area"
    area.mkdir()
    monkeypatch.setattr(session_lock, "_local_app_data", lambda: str(area))
    if os.name != "nt":
        monkeypatch.setattr(session_lock, "_uses_local_area", lambda: True)
        monkeypatch.setattr(session_lock, "_project_identity", _posix_identity)
    return area


@pytest.fixture(autouse=True)
def _bury_today(monkeypatch):
    monkeypatch.setattr(minutes_bury, "_sleep", lambda _seconds: None)
    monkeypatch.setattr(minutes_bury, "_today", lambda: date(2026, 11, 14))


def _project(tmp_path: Path, name: str = "project") -> Path:
    project = tmp_path / name
    project.mkdir()
    return project


def _locks(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*.lock"))


def _area_of(local: Path, project: Path) -> Path:
    fd, identity = session_lock._project_identity(project)
    os.close(fd)
    return local / LOCAL_RELDIR / identity / "shepherd"


def _minutes(project: Path) -> Path:
    """Shepherd の会議 ``TS`` の議事録（先月なので退避の対象）。"""
    path = project / _MINUTES / _NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\ntitle: 定例\nsession_id: {TS}\n---\n# 定例\n", encoding="utf-8")
    return path


def _bury(project: Path) -> dict:
    argv = ["doberman", "patrol", str(project), "--target", "minutes", "--json", "--limit", "0"]
    result = CliRunner().invoke(cli, argv)
    lines = [json.loads(line) for line in result.output.splitlines() if line.startswith("{")]
    return lines[-1]["payload"]


def _kept(payload: dict) -> dict[str, str]:
    return {item["path"]: item["reason"] for item in payload["bury"]["kept"]}


def _moved(project: Path) -> bool:
    return (project / _MINUTES / "202610" / _NAME).is_file()


def _lock_events(project: Path, run_kind: str) -> list[dict]:
    run = sorted((project_logs(project) / "doberman").glob(f"*-{run_kind}*"))[-1]
    payloads = [event.get("payload", {}) for event in read_runlog_events(run)]
    return [p for p in payloads if p.get("component") == "session_lock"]


def _session(project: Path, ts: str) -> None:
    """groom の候補になる、議事録まで済んだ古い会議（文字起こしの途中ファイルを持つ）。"""
    folder = project / ".doggies/sessions" / ts
    (folder / "transcription/abc").mkdir(parents=True)
    (folder / "transcription/abc/part-0.json").write_text("{}", encoding="utf-8")
    (folder / "transcript.txt").write_text("発言", encoding="utf-8")
    (folder / "manifest.json").write_text("{}", encoding="utf-8")
    md = project / _MINUTES / f"{ts}_会議.md"
    md.parent.mkdir(parents=True, exist_ok=True)
    md.write_text("議事録", encoding="utf-8")
    sidecar = {"minutes_rel": md.relative_to(project).as_posix(), "summary_text": ""}
    (folder / ".post-meeting-result.json").write_text(json.dumps(sidecar), encoding="utf-8")


def _groom_excluded(project: Path) -> set[tuple[str, str]]:
    result = CliRunner().invoke(cli, ["doberman", "groom", str(project), "--json"])
    assert result.exit_code == 0, result.output
    run = sorted((project_logs(project) / "doberman").glob("*-groom*"))[-1]
    excluded = [e["payload"] for e in read_runlog_events(run) if e["event"] == "groom_excluded"]
    return {(p["id"], p["reason"]) for p in excluded if "id" in p}


def test_every_meeting_acquisition_leaves_the_project_untouched(tmp_path, local):
    """AC-6 の機械の部分: Shepherd の処理・一覧の確認、Doberman の退避のどれも project にロックを作らない。"""
    project = _project(tmp_path)
    _minutes(project)
    with session_guard.acquire_session(project, TS):
        assert _locks(project) == []
    assert session_guard.session_busy(project, OTHER_TS) == (False, None)
    _bury(project)
    assert _moved(project)
    assert _locks(project) == []
    assert sorted(p.name for p in _area_of(local, project).iterdir()) == [f"{TS}.lock", f"{OTHER_TS}.lock"]


def test_shepherd_holding_a_meeting_keeps_doberman_away_until_release(tmp_path, local):
    """AC-1: Shepherd の処理中は、同じ会議の議事録の退避と途中ファイルの整理を断り、解放後は処理できる。"""
    project = _project(tmp_path)
    _minutes(project)
    old = (datetime.now() - timedelta(days=40)).strftime("%Y%m%d-%H%M%S")
    _session(project, old)
    with session_guard.acquire_session(project, TS), session_guard.acquire_session(project, old):
        assert _kept(_bury(project))[_NAME] == "session_busy"
        assert (f"r2:{old}:transcription", "session_busy") in _groom_excluded(project)
    assert not _moved(project)
    assert _NAME not in _kept(_bury(project)) and _moved(project)
    assert (f"r2:{old}:transcription", "session_busy") not in _groom_excluded(project)
    assert _locks(project) == []


def test_doberman_holding_a_meeting_refuses_only_that_meeting(tmp_path, local):
    """AC-2: Doberman が会議の鍵を持つ間、Shepherd は同じ会議だけが断られ、別の会議は処理できる。"""
    project = _project(tmp_path)
    with session_lock.acquire_meeting_lock(project, TS):
        with pytest.raises(session_guard.SessionBusy):
            session_guard.acquire_session(project, TS)
        assert session_guard.session_busy(project, TS) == (True, None)
        with session_guard.acquire_session(project, OTHER_TS):
            pass
    with session_guard.acquire_session(project, TS):
        pass
    assert _locks(project) == []


@pytest.mark.parametrize("old_file", [False, True], ids=["no_lock_yet", "old_project_file_only"])
def test_first_acquisition_right_after_the_check_still_keeps_the_minutes(tmp_path, local, monkeypatch, old_file):
    """AC-3: 端末内の領域にファイルが無い会議でも、退避は確かめた直後に始まった処理と同時に動かさない。

    旧版の置き場（project）のファイルは読まず、取得を省く根拠にも使用中の根拠にもしない。
    """
    project = _project(tmp_path)
    _minutes(project)
    if old_file:
        (project / _OLD_LOCK).parent.mkdir(parents=True)
        (project / _OLD_LOCK).write_bytes(b"")
    held: list[session_lock.SessionLock] = []
    checked = session_lock.meeting_may_be_held

    def check_then_shepherd_starts(project_dir, session_ts):
        answer = checked(project_dir, session_ts)
        held.append(session_guard.acquire_session(project_dir, session_ts))  # 初回の取得がファイルを作る
        return answer

    monkeypatch.setattr(session_lock, "meeting_may_be_held", check_then_shepherd_starts)
    try:
        assert _kept(_bury(project))[_NAME] == "session_busy"
        assert not _moved(project)
    finally:
        for lock in held:
            lock.release()
    monkeypatch.setattr(session_lock, "meeting_may_be_held", checked)
    assert _bury(project)["bury"]["kept"] == [] and _moved(project)
    # 旧いファイルは使用中の根拠にならず、消しもしない。新しいロックは project に作らない。
    assert _locks(project) == ([_OLD_LOCK.as_posix()] if old_file else [])


def test_month_folder_with_two_minutes_of_one_meeting_moves(tmp_path, local, monkeypatch):
    """月フォルダの一括退避で同じ会議の議事録が 2 つあっても、自分の鍵に断られずに動く。"""
    monkeypatch.setattr(minutes_bury, "_today", lambda: date(2027, 1, 15))  # 前年の月フォルダを年の下へ
    project = _project(tmp_path)
    for name in ("20261014_1030_定例.md", "20261014_1030_定例_再生成.md"):
        path = project / _MINUTES / "202610" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"---\nsession_id: {TS}\n---\n# 定例\n", encoding="utf-8")
    assert _bury(project)["bury"]["kept"] == []
    assert (project / _MINUTES / "2026/202610/20261014_1030_定例_再生成.md").is_file()


def test_meeting_may_be_held_off_windows_reads_the_project_file(tmp_path):
    """切り替えない OS では今までどおり: ファイルの無い会議は取得を省き、project にロックを増やさない（#3205）。"""
    if os.name == "nt":
        pytest.skip("Windows では常に端末内の領域")
    project = _project(tmp_path)
    assert not session_lock.meeting_may_be_held(project, TS)
    with session_lock.acquire_meeting_lock(project, TS):
        pass
    assert session_lock.meeting_may_be_held(project, TS)
    assert _locks(project) == [_OLD_LOCK.as_posix()]


_HOLDER = textwrap.dedent(
    """
    import hashlib, os, sys, time
    from pathlib import Path
    from doggies.commands import session_lock

    area, project, ts = sys.argv[1], Path(sys.argv[2]), sys.argv[3]
    session_lock._local_app_data = lambda: area
    if os.name != "nt":
        session_lock._uses_local_area = lambda: True
        session_lock._project_identity = lambda p: (
            os.open(p, os.O_RDONLY), hashlib.sha256(os.path.realpath(p).encode()).hexdigest()[:32]
        )
    lock = session_lock.acquire_meeting_lock(project, ts)
    print("acquired", flush=True)
    time.sleep(120)
    """
)


def test_killed_holder_releases_without_manual_cleanup(tmp_path, local):
    """AC-4: 別プロセスが持つ間は断られ、異常終了後は手動で消さずに取り直せる。"""
    project = _project(tmp_path)
    holder = subprocess.Popen(
        [sys.executable, "-c", _HOLDER, str(local), str(project), TS], stdout=subprocess.PIPE, text=True
    )
    try:
        assert holder.stdout is not None and holder.stdout.readline().strip() == "acquired"
        with pytest.raises(session_guard.SessionBusy):
            session_guard.acquire_session(project, TS)
    finally:
        holder.kill()
        holder.wait(30)
    with take_after_kill(lambda: session_guard.acquire_session(project, TS), session_guard.SessionBusy):
        pass
    assert _locks(project) == []


def test_denied_local_area_keeps_the_minutes_and_names_the_cause(tmp_path, local, monkeypatch):
    """AC-5: 端末内の領域に書けなければ議事録を動かさず、project に代わりを作らず、RunLog に理由を残す。"""
    project = _project(tmp_path)
    _minutes(project)
    original_mkdir = session_lock._mkdir_pinned

    def deny(root, current, part, dir_fd):
        if part == "session-locks":
            raise PermissionError(13, "Access is denied", str(current))
        return original_mkdir(root, current, part, dir_fd)

    monkeypatch.setattr(session_lock, "_mkdir_pinned", deny)
    assert _kept(_bury(project))[_NAME] == "session_lock_unavailable"
    assert not _moved(project) and _locks(project) == []
    refused = [e for e in _lock_events(project, "patrol") if e.get("reason") == "lock_refused"]
    assert refused and refused[0]["location"] == "local_area" and refused[0]["error_type"] == "PermissionError"
    with pytest.raises(session_guard.SessionLockUnavailable) as caught:
        session_guard.acquire_session(project, TS)
    assert caught.value.cause == "lock_io_failure:PermissionError"


def test_unavailable_local_area_is_named_for_shepherd_and_doberman(tmp_path, local, monkeypatch):
    """AC-5: 端末内の領域が分からなければ、Shepherd は始めず、退避は動かさず、どちらも理由名を返す。"""
    project = _project(tmp_path)
    _minutes(project)
    monkeypatch.setattr(session_lock, "_local_app_data", lambda: "")
    with pytest.raises(session_guard.SessionLockUnavailable) as caught:
        session_guard.acquire_session(project, TS)
    assert caught.value.cause == "local_area_unavailable"
    assert session_guard.session_busy(project, TS) == (None, "local_area_unavailable")
    assert _kept(_bury(project))[_NAME] == "session_lock_unavailable"
    refused = [e for e in _lock_events(project, "patrol") if e.get("reason") == "lock_refused"]
    assert refused[0]["location"] == "local_area" and refused[0]["cause"] == "local_area_unavailable"
    assert not _moved(project) and _locks(project) == []
