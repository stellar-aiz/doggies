"""Google Meet の参加でログイン済みセッションを connector から受け取る（#3506 AC-6〜AC-8）。

fake connector（``tests/services/fake_connector.py``）を本物と同じ経路で起動する。``HOME`` は tmp に向ける。
"""

from __future__ import annotations

import json
import os
import stat
import tempfile
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.shepherd import container
from doggies.commands.shepherd.meeting_session import (
    SESSION_PATH_ENV,
    meeting_session_env,
    meeting_session_file,
)
from doggies.services.connector_meeting_session import MeetingSessionError
from doggies.services.runlog import RunLog
from tests.services import fake_connector
from doggies.paths import user_config_dir

MEET = "https://meet.google.com/abc-defg-hij"
ZOOM = "https://zoom.us/j/1"


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    isolated = tmp_path / "home"
    isolated.mkdir()
    monkeypatch.setenv("HOME", str(isolated))
    monkeypatch.setenv("USERPROFILE", str(isolated))
    monkeypatch.delenv(SESSION_PATH_ENV, raising=False)
    return isolated


@pytest.fixture
def project(tmp_path: Path) -> Path:
    path = tmp_path / "proj"
    (path / ".doggies").mkdir(parents=True)
    return path


def _install(home: Path, name: str = "meet", *, signed_in: bool = True) -> Path:
    path = fake_connector.install(home / ".doggies" / "connectors", name, {}, provides=["meeting_session"])
    if signed_in:
        data_dir = home / ".doggies" / "connector-data" / name
        data_dir.mkdir(parents=True, exist_ok=True)
        (data_dir / "session.json").write_text(json.dumps({"cookies": [{"value": "secret-cookie-value"}]}))
    return path


def _events(runlog: RunLog, name: str) -> list[dict[str, Any]]:
    if not runlog.events_path.exists():
        return []
    lines = runlog.events_path.read_text(encoding="utf-8").splitlines()
    return [e["payload"] for e in map(json.loads, lines) if e["event"] == name]


def test_session_is_written_outside_the_project_privately_and_removed_after(home, project, tmp_path):
    _install(home)
    with RunLog(cwd=project, dog="shepherd", run_kind="test") as runlog:
        with meeting_session_file(project, MEET, runlog=runlog, wire_out=None) as path:
            assert path is not None and path.is_file()
            assert "secret-cookie-value" in path.read_text()
            assert not path.resolve().is_relative_to(project.resolve())
            assert path.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve())
            if os.name != "nt":
                assert stat.S_IMODE(path.stat().st_mode) == 0o600
                assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
        assert not path.exists() and not path.parent.exists()
    assert [e["status"] for e in _events(runlog, "meeting_session")] == ["received"]
    assert _events(runlog, "meeting_session_removed") == [{"removed": True}]
    assert all("secret-cookie-value" not in p.read_text() for p in runlog.dir.rglob("*") if p.is_file())


def test_session_file_is_removed_even_when_the_join_fails(home, project):
    _install(home)
    with RunLog(cwd=project, dog="shepherd", run_kind="test") as runlog:
        with pytest.raises(RuntimeError, match="join broke"):
            with meeting_session_file(project, MEET, runlog=runlog, wire_out=None) as path:
                raise RuntimeError("join broke")
    assert path is not None and not path.parent.exists()


def test_no_provider_yields_nothing_and_is_recorded(home, project):
    with RunLog(cwd=project, dog="shepherd", run_kind="test") as runlog:
        with meeting_session_file(project, MEET, runlog=runlog, wire_out=None) as path:
            assert path is None
    assert [e["status"] for e in _events(runlog, "meeting_session")] == ["no_provider"]


def test_two_providers_stop_with_their_names(home, project):
    _install(home, "meet_a")
    _install(home, "meet_b")
    with RunLog(cwd=project, dog="shepherd", run_kind="test") as runlog:
        with pytest.raises(MeetingSessionError) as caught:
            with meeting_session_file(project, MEET, runlog=runlog, wire_out=None):
                pass
    assert caught.value.code == "ambiguous" and caught.value.connectors == ["meet_a", "meet_b"]
    assert "meet_a" in str(caught.value) and "meet_b" in str(caught.value)


def test_not_signed_in_stops_with_the_setup_hint(home, project):
    _install(home, signed_in=False)
    with RunLog(cwd=project, dog="shepherd", run_kind="test") as runlog:
        with pytest.raises(MeetingSessionError) as caught:
            with meeting_session_file(project, MEET, runlog=runlog, wire_out=None):
                pass
    assert caught.value.code == "login_required"
    assert "doggies connector setup meet" in str(caught.value)


def test_session_that_is_not_a_json_object_is_rejected(home, project):
    _install(home)
    (home / ".doggies" / "connector-data" / "meet" / "session_mode").write_text("not_object")
    with RunLog(cwd=project, dog="shepherd", run_kind="test") as runlog:
        with pytest.raises(MeetingSessionError) as caught:
            with meeting_session_file(project, MEET, runlog=runlog, wire_out=None):
                pass
    assert caught.value.code == "invalid_session"


def test_teams_and_zoom_never_call_a_connector(home, project):
    _install(home)
    with RunLog(cwd=project, dog="shepherd", run_kind="test") as runlog:
        for url in (ZOOM, "https://teams.microsoft.com/l/meetup-join/x"):
            with meeting_session_file(project, url, runlog=runlog, wire_out=None) as path:
                assert path is None
    assert _events(runlog, "meeting_session") == [] and _events(runlog, "connector_call") == []


def test_host_join_sees_the_session_through_its_own_env_and_restores_the_users(home, project, monkeypatch):
    _install(home)
    monkeypatch.setenv(SESSION_PATH_ENV, str(project / ".doggies" / "google-meet-storage-state.json"))
    with RunLog(cwd=project, dog="shepherd", run_kind="test") as runlog:
        with meeting_session_env(project, MEET, runlog=runlog, wire_out=None) as path:
            assert os.environ[SESSION_PATH_ENV] == str(path)
    assert os.environ[SESSION_PATH_ENV] == str(project / ".doggies" / "google-meet-storage-state.json")
    assert _events(runlog, "meeting_session_legacy") == [{"found": ["env"]}]


def test_legacy_leftovers_are_warned_and_left_alone(home, project, capsys):
    _install(home)
    legacy = project / ".doggies" / "google-meet-storage-state.json"
    legacy.write_text("{}")
    user_settings = user_config_dir(home) / "settings.json"
    user_settings.parent.mkdir(parents=True)
    user_settings.write_text(json.dumps({"env": {"GOOGLE_MEET_STORAGE_STATE_PATH": str(legacy)}}))
    with RunLog(cwd=project, dog="shepherd", run_kind="test") as runlog:
        with meeting_session_file(project, MEET, runlog=runlog, wire_out=None) as path:
            assert path is not None and path != legacy
    assert _events(runlog, "meeting_session_legacy") == [{"found": ["setting", "default_file"]}]
    assert legacy.read_text() == "{}"  # 読まないし、消さない
    assert "削除してください" in capsys.readouterr().err


def test_container_join_mounts_the_session_read_only_and_removes_it(home, project, monkeypatch):
    _install(home)
    seen: dict[str, Any] = {}

    async def _fake_broker(docker_cmd, speech_bin, container_name, **kwargs):
        mount = next(part for part in docker_cmd if part.endswith(":/tmp/google-meet-storage-state.json:ro"))
        host_path = Path(mount.split(":")[0])
        seen.update(cmd=docker_cmd, host_path=host_path, existed=host_path.is_file())
        return 1, None  # 会議後の処理には進まない

    monkeypatch.setattr(container, "_ensure_docker", lambda image: None)
    monkeypatch.setattr(container, "_run_join_with_broker", _fake_broker)
    with pytest.raises(Exception, match="container exited"):
        container.run_container_join(str(project), join_url=MEET)
    assert seen["existed"] and not seen["host_path"].exists()
    assert f"{SESSION_PATH_ENV}=/tmp/google-meet-storage-state.json" in seen["cmd"]


def test_login_google_command_and_setting_key_are_gone(project):
    runner = CliRunner()
    assert runner.invoke(cli, ["login", "google"]).exit_code != 0
    result = runner.invoke(cli, ["project", "settings", "set", str(project), "google_meet_storage_state_path", "/x"])
    assert result.exit_code != 0


def test_shepherd_does_not_call_connector_parts_directly():
    """犬は会議参加のセッションの窓口（services）だけを呼び、connector の部品を直接は知らない（#3506）。"""
    import ast

    from doggies.commands.shepherd import meeting_session

    tree = ast.parse(Path(meeting_session.__file__).read_text(encoding="utf-8"))
    modules = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    assert not modules & {
        "doggies.services.connector_store",
        "doggies.services.connector_runtime",
        "doggies.services.connector_settings",
    }
