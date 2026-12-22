"""``shepherd active``（Issue #306）のテスト。

画面を失った desktop が、続いている録音を見つけ直すための読み取り経路。録音中 = 録音中の目印があり、
かつセッションのロックを生きた処理が持っている。会議後処理・作り直し・取り込み（ロックだけ）や、
異常終了の残骸（目印だけ）は録音中に数えない。生きている持ち主には実プロセスを使う。
"""

from __future__ import annotations

import json
from pathlib import Path

from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.shepherd.listen_ipc import HOST_STOP_SENTINEL_FILENAME, LISTEN_RECORDING_FILENAME
from tests.commands.test_shepherd_session_guard import _start_holder

TS = "20261222-100000"


def _session(project: Path, ts: str = TS, *, marker: bool = True) -> Path:
    session = project / ".doggies" / "sessions" / ts
    session.mkdir(parents=True, exist_ok=True)
    if marker:
        (session / LISTEN_RECORDING_FILENAME).write_text("12345", encoding="utf-8")
    return session


def _active(*projects: Path) -> list[dict]:
    result = CliRunner().invoke(cli, ["shepherd", "active", "--json", "--", *map(str, projects)])
    assert result.exit_code == 0, result.output
    # stderr（確かめられなかった理由）も混ざるので、envelope の行だけを読む。
    (line,) = [ln for ln in result.output.splitlines() if ln.startswith("{")]
    envelope = json.loads(line)
    assert envelope["event"] == "active_recordings"
    return envelope["payload"]["projects"]


def test_marker_and_live_lock_is_recording(tmp_path: Path) -> None:
    _session(tmp_path)
    holder = _start_holder(tmp_path, TS)
    try:
        projects = _active(tmp_path)
    finally:
        holder.kill()
        holder.wait()
    assert projects == [{"project_dir": str(tmp_path), "recordings": [{"session_ts": TS, "stop_requested": False}]}]


def test_stop_requested_is_reported_until_recording_ends(tmp_path: Path) -> None:
    session = _session(tmp_path)
    (session / HOST_STOP_SENTINEL_FILENAME).touch()
    holder = _start_holder(tmp_path, TS)
    try:
        projects = _active(tmp_path)
    finally:
        holder.kill()
        holder.wait()
    assert projects[0]["recordings"] == [{"session_ts": TS, "stop_requested": True}]


def test_leftover_marker_without_live_owner_is_not_recording(tmp_path: Path) -> None:
    """異常終了で目印だけ残ったセッション（ロックは OS が外している）。"""
    _session(tmp_path)
    assert _active(tmp_path)[0]["recordings"] == []


def test_lock_without_marker_is_not_recording(tmp_path: Path) -> None:
    """会議後処理・作り直し・取り込みはロックを持つが目印を置かない。"""
    _session(tmp_path, marker=False)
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
    _session(a)
    holder = _start_holder(a, TS)
    try:
        projects = _active(a, b, missing)
    finally:
        holder.kill()
        holder.wait()
    assert [p["project_dir"] for p in projects] == [str(a), str(b), str(missing)]
    assert [len(p["recordings"]) for p in projects] == [1, 0, 0]


def test_unreadable_project_does_not_hide_other_projects(tmp_path: Path) -> None:
    """登録パスが読めない（名前が長すぎる等）案件があっても、他の案件の録音は返す。"""
    _session(tmp_path)
    holder = _start_holder(tmp_path, TS)
    try:
        projects = _active(tmp_path / ("x" * 300), tmp_path)
    finally:
        holder.kill()
        holder.wait()
    assert [len(p["recordings"]) for p in projects] == [0, 1]
