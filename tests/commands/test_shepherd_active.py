"""``shepherd active``（Issue #306）のテスト。

画面を失った desktop が、続いている録音を見つけ直すための読み取り経路。録音中 = 録音中の目印があり、
目印に書かれた録音の pid が生きていて、かつセッションのロックが持たれている。会議後処理（ロックだけ）や、
異常終了の残骸（死んだ pid の目印）は、作り直し・取り込みがロックしていても録音中に数えない。
生きている持ち主には実プロセスを使う。
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.shepherd.listen_ipc import HOST_STOP_SENTINEL_FILENAME, LISTEN_RECORDING_FILENAME
from tests.commands.test_shepherd_session_guard import _start_holder

TS = "20261222-100000"


def _dead_pid() -> int:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


def _session(project: Path, ts: str = TS, *, pid: int | None = None) -> Path:
    """セッションを作る。``pid`` を渡せば、その pid の録音中の目印を置く。"""
    session = project / ".doggies" / "sessions" / ts
    session.mkdir(parents=True, exist_ok=True)
    if pid is not None:
        (session / LISTEN_RECORDING_FILENAME).write_text(str(pid), encoding="utf-8")
    return session


def _active(*projects: Path) -> list[dict]:
    result = CliRunner().invoke(cli, ["shepherd", "active", "--json", "--", *map(str, projects)])
    assert result.exit_code == 0, result.output
    # stderr（確かめられなかった理由）も混ざるので、envelope の行だけを読む。
    (line,) = [ln for ln in result.output.splitlines() if ln.startswith("{")]
    envelope = json.loads(line)
    assert envelope["event"] == "active_recordings"
    return envelope["payload"]["projects"]


def test_post_progress_is_separate_from_recording(tmp_path: Path) -> None:
    from doggies.commands.shepherd.post_meeting import post_meeting_progress

    holder = _start_holder(tmp_path, TS)
    marker = _session(tmp_path) / "listen.post"
    try:
        marker.write_text(str(holder.pid), encoding="utf-8")
        assert _active(tmp_path)[0]["processing"][0]["step"] == "recording"
        report = post_meeting_progress(None, marker)
        report("transcription", done=3, total=4, failed=1)
        project = _active(tmp_path)[0]
        assert not project["recordings"]
        assert project["processing"][0]["done"] == 3
        report("minutes")
        assert _active(tmp_path)[0]["processing"][0]["failed"] == 1
    finally:
        holder.communicate(input="", timeout=30)
    assert "processing" not in _active(tmp_path)[0]


def test_marker_and_live_lock_is_recording(tmp_path: Path) -> None:
    holder = _start_holder(tmp_path, TS)
    _session(tmp_path, pid=holder.pid)
    try:
        projects = _active(tmp_path)
    finally:
        holder.kill()
        holder.wait()
    assert projects == [
        {"project_dir": str(tmp_path), "checked": True, "recordings": [{"session_ts": TS, "stop_requested": False}]}
    ]


def test_stop_requested_is_reported_until_recording_ends(tmp_path: Path) -> None:
    holder = _start_holder(tmp_path, TS)
    session = _session(tmp_path, pid=holder.pid)
    (session / HOST_STOP_SENTINEL_FILENAME).touch()
    try:
        projects = _active(tmp_path)
    finally:
        holder.kill()
        holder.wait()
    assert projects[0]["recordings"] == [{"session_ts": TS, "stop_requested": True}]


def test_leftover_marker_without_live_owner_is_not_recording(tmp_path: Path) -> None:
    """異常終了で目印だけ残ったセッション（ロックは OS が外している）。"""
    _session(tmp_path, pid=_dead_pid())
    assert _active(tmp_path)[0]["recordings"] == []


def test_leftover_marker_while_regenerating_is_not_recording(tmp_path: Path) -> None:
    """異常終了の残骸を作り直し・取り込みがロックしている間も、録音の pid は死んでいるので録音中にしない。"""
    _session(tmp_path, pid=_dead_pid())
    regenerating = _start_holder(tmp_path, TS)
    try:
        assert _active(tmp_path)[0]["recordings"] == []
    finally:
        regenerating.kill()
        regenerating.wait()


def test_lock_without_marker_is_not_recording(tmp_path: Path) -> None:
    """会議後処理・作り直し・取り込みはロックを持つが目印を置かない。"""
    _session(tmp_path)
    holder = _start_holder(tmp_path, TS)
    try:
        assert _active(tmp_path)[0]["recordings"] == []
    finally:
        holder.kill()
        holder.wait()


def test_many_projects_in_one_call_including_missing(tmp_path: Path) -> None:
    a, b, missing = tmp_path / "a", tmp_path / "b", tmp_path / "gone"
    a.mkdir()
    b.mkdir()
    holder = _start_holder(a, TS)
    _session(a, pid=holder.pid)
    try:
        projects = _active(a, b, missing)
    finally:
        holder.kill()
        holder.wait()
    assert [p["project_dir"] for p in projects] == [str(a), str(b), str(missing)]
    assert [len(p["recordings"]) for p in projects] == [1, 0, 0]


def test_unreadable_project_does_not_hide_other_projects(tmp_path: Path) -> None:
    """読み取り拒否を直接再現する。長い名前は Windows で単なる不存在になることがある。"""
    from unittest.mock import patch

    denied = tmp_path / "denied"
    denied.mkdir()
    original = Path.is_dir

    def is_dir(path: Path) -> bool:
        if path == denied:
            raise PermissionError
        return original(path)

    holder = _start_holder(tmp_path, TS)
    _session(tmp_path, pid=holder.pid)
    try:
        with patch.object(Path, "is_dir", is_dir):
            projects = _active(denied, tmp_path)
    finally:
        holder.kill()
        holder.wait()
    assert [len(p["recordings"]) for p in projects] == [0, 1]
    # 読めなかった案件は「録音が無い」ではなく「確かめられなかった」として返す。
    assert [p["checked"] for p in projects] == [False, True]


def test_unreadable_marker_is_reported_as_unchecked(tmp_path: Path) -> None:
    """目印を読めないセッションは録音中にせず、案件を確かめられなかったとして返す。"""
    session = _session(tmp_path)
    (session / LISTEN_RECORDING_FILENAME).mkdir()  # 読めば IsADirectoryError（OSError）
    (project,) = _active(tmp_path)
    assert project["recordings"] == []
    assert project["checked"] is False
