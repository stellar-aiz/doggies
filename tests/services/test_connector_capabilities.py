"""connector を能力で選ぶ・connector 専用の置き場・login と meeting_session の操作（#3506 AC-1〜AC-5、AC-8）。

fake connector（``tests/services/fake_connector.py``）を本物と同じ ``doggies tool exec --python`` で起動する。
``HOME`` は tmp に向ける。
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest

from doggies import paths
from doggies.services import connector_runtime
from doggies.services.connector_runtime import ConnectorCallError, invoke
from doggies.services.connector_settings import Resolution
from doggies.services.connector_store import inspect_entry, lifecycle_record
from doggies.services.notifications.resolve import resolve_notifications
from doggies.services.project_registry import add_project
from doggies.services.runlog import RunLog

from . import fake_connector


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    isolated = tmp_path / "home"
    isolated.mkdir()
    monkeypatch.setenv("HOME", str(isolated))
    monkeypatch.setenv("USERPROFILE", str(isolated))
    monkeypatch.setattr("doggies.services.notifications.resolve.confinement.is_confined", lambda: False)
    return isolated


def _root(home: Path) -> Path:
    return home / ".doggies" / "connectors"


def _project(tmp_path: Path) -> Path:
    path = tmp_path / "projects" / "p"
    (path / "0_KeyContext").mkdir(parents=True)
    add_project(path, org_id="")
    return path


def _events(runlog: RunLog) -> list[dict[str, Any]]:
    return [json.loads(line) for line in runlog.events_path.read_text(encoding="utf-8").splitlines()]


def _ready(path: Path) -> tuple[Any, Resolution]:
    entry = inspect_entry(path)
    assert entry.status == "installed", entry.errors
    return entry, Resolution(entry.name, "ready", values={}, secrets=[])


def _data_dir(name: str) -> Path:
    return paths.connector_data_dir(name)


# ---------------------------------------------------------------------------
# AC-1: 通知先は「通知」を宣言した connector だけ
# ---------------------------------------------------------------------------


def test_notifications_go_only_to_connectors_that_provide_notification(home, tmp_path):
    record = tmp_path / "record.jsonl"
    optional = {"record": fake_connector.setting("project", required=False)}
    fake_connector.install(_root(home), "chat", optional)
    fake_connector.install(_root(home), "meet", optional, provides=["meeting_session"])
    project = _project(tmp_path)
    settings = {"project": {"connectors": {name: {"record": str(record)} for name in ("chat", "meet")}}}
    (project / ".doggies").mkdir(exist_ok=True)
    (project / ".doggies" / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        sender = resolve_notifications(project, dog="shepherd")
        assert sender is not None
        assert [d.id for d in sender.destinations] == ["connector:chat"]
        sender.post("hello")
    calls = [json.loads(line) for line in record.read_text().splitlines()]
    assert {c["request"]["operation"] for c in calls} == {"post"}
    assert len(calls) == 1  # meet には届かない
    dropped = [
        e for e in _events(runlog) if e["event"] == "notification_resolved" and e["payload"]["provider"] == "meet"
    ]
    assert [e["payload"]["status"] for e in dropped] == ["not_notification"]


# ---------------------------------------------------------------------------
# AC-2: 知らない能力は導入でき、名前が記録に残る
# ---------------------------------------------------------------------------


def test_unknown_capability_is_installed_and_named_as_unused(home):
    path = fake_connector.install(_root(home), "future", {}, provides=["telepathy", "notification"])
    entry = inspect_entry(path)
    assert entry.status == "installed", entry.errors
    assert entry.unused_provides == ["telepathy"]
    assert entry.provides("notification")
    assert entry.to_dict()["unused_provides"] == ["telepathy"]
    record = lifecycle_record("manifest", "succeeded", entry=entry)
    assert record["payload"]["connector"]["unused_provides"] == ["telepathy"]


def test_capability_names_must_still_be_names_and_api_mismatch_is_still_rejected(home):
    bad = fake_connector.install(_root(home), "bad", {}, provides=["Not A Name"])
    assert inspect_entry(bad).detail_code == "manifest_invalid"
    old = fake_connector.install(_root(home), "old", {})
    manifest = json.loads((old / "connector.json").read_text())
    manifest["requires"]["connector_api"] = 2
    (old / "connector.json").write_text(json.dumps(manifest))
    assert inspect_entry(old).detail_code == "api_mismatch"


# ---------------------------------------------------------------------------
# AC-3: connector 専用の置き場
# ---------------------------------------------------------------------------


def test_data_dir_is_under_doggies_home_private_and_survives_reinstall(home):
    path = fake_connector.install(_root(home), "meet", {}, provides=["meeting_session"], login=True)
    entry, resolution = _ready(path)
    invoke(entry, resolution, "login", {})
    data_dir = _data_dir("meet")
    assert data_dir == (home / ".doggies" / "connector-data" / "meet").resolve()
    if os.name != "nt":
        assert stat.S_IMODE(data_dir.stat().st_mode) == 0o700
    assert (data_dir / "session.json").is_file()
    shutil.rmtree(path)  # 入れ直し（作業ツリーを消して add し直す）
    path = fake_connector.install(_root(home), "meet", {}, provides=["meeting_session"], login=True)
    assert (data_dir / "session.json").is_file()


def test_data_dir_is_not_opened_to_any_cage(home):
    from doggies import assets

    roots = [Path(r).resolve() for r in assets.own_asset_roots(runtime_root=paths.resolve_repo_root())]
    data_root = (home / ".doggies" / "connector-data").resolve()
    assert not any(data_root == r or data_root.is_relative_to(r) or r.is_relative_to(data_root) for r in roots)


@pytest.mark.skipif(os.name == "nt", reason="POSIX の権限で確かめる")
def test_login_makes_an_existing_data_dir_private(home):
    path = fake_connector.install(_root(home), "meet", {}, provides=["meeting_session"], login=True)
    entry, resolution = _ready(path)
    _data_dir("meet").mkdir(parents=True, mode=0o755)
    _data_dir("meet").chmod(0o755)
    invoke(entry, resolution, "login", {})
    assert stat.S_IMODE(_data_dir("meet").stat().st_mode) == 0o700


def test_data_dir_rejects_names_that_leave_it():
    for name in ("", ".", "..", "a/b", "a\\b"):
        with pytest.raises(ValueError):
            paths.connector_data_dir(name)


# ---------------------------------------------------------------------------
# AC-4 / AC-5: login は上限なし・未準備でも起動・中止は子孫ごと止める・依存不足の分類
# ---------------------------------------------------------------------------


def test_login_is_not_cut_by_the_default_timeout_and_runs_without_ready_settings(home, monkeypatch, tmp_path):
    monkeypatch.setattr(connector_runtime, "DEFAULT_TIMEOUT_S", 0.5)
    path = fake_connector.install(_root(home), "meet", {}, provides=["meeting_session"], login=True)
    entry = inspect_entry(path)
    _data_dir("meet").mkdir(parents=True)
    (_data_dir("meet") / "login_mode").write_text("slow")
    not_ready = Resolution("meet", "missing_settings", values={}, secrets=[])
    with RunLog(cwd=tmp_path, dog="connector", run_kind="test") as runlog:
        result = invoke(entry, not_ready, "login", {})
    assert result["message"] == "signed in"
    (call,) = [e for e in _events(runlog) if e["event"] == "connector_call"]
    assert call["stage"] == "connector"
    assert call["payload"]["timeout_s"] is None and call["payload"]["ok"] is True


@pytest.mark.parametrize(("mode", "code"), [("cancel", "cancelled"), ("nodep", "dependency_missing")])
def test_login_failures_are_classified_and_save_nothing(home, mode, code):
    path = fake_connector.install(_root(home), "meet", {}, provides=["meeting_session"], login=True)
    entry, resolution = _ready(path)
    _data_dir("meet").mkdir(parents=True)
    (_data_dir("meet") / "login_mode").write_text(mode)
    with pytest.raises(ConnectorCallError) as caught:
        invoke(entry, resolution, "login", {})
    assert caught.value.code == code
    assert not (_data_dir("meet") / "session.json").exists()


@pytest.mark.skipif(os.name == "nt", reason="プロセスグループの検査は POSIX で行う")
def test_interrupting_login_stops_the_connector_and_its_descendants(home, monkeypatch):
    path = fake_connector.install(_root(home), "meet", {}, provides=["meeting_session"], login=True)
    entry, resolution = _ready(path)
    data_dir = _data_dir("meet")
    data_dir.mkdir(parents=True)
    (data_dir / "login_mode").write_text("grandchild")
    real_wait = subprocess.Popen.wait
    calls = {"n": 0}

    def wait(self, timeout=None):  # 1 回目（終わるのを待つところ）で Ctrl-C が来たことにする
        calls["n"] += 1
        if calls["n"] == 1:
            deadline = time.monotonic() + 30
            while not (data_dir / "grandchild.pid").exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            raise KeyboardInterrupt
        return real_wait(self, timeout=timeout)

    monkeypatch.setattr(subprocess.Popen, "wait", wait)
    with pytest.raises(KeyboardInterrupt):
        invoke(entry, resolution, "login", {})
    pid = int((data_dir / "grandchild.pid").read_text())
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        pytest.fail("孫のプロセスが残っている")
    assert not (data_dir / "session.json").exists()


# ---------------------------------------------------------------------------
# meeting_session の応答と記録（AC-8 の一部）
# ---------------------------------------------------------------------------


def test_meeting_session_returns_the_session_without_logging_it(home, tmp_path):
    path = fake_connector.install(_root(home), "meet", {}, provides=["meeting_session"])
    entry, resolution = _ready(path)
    invoke(entry, resolution, "login", {})
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        result = invoke(entry, resolution, "meeting_session", {}, dog="shepherd")
    assert "secret-cookie-value" in result["session"]
    assert "secret-cookie-value" not in result["message"]
    assert all("secret-cookie-value" not in p.read_text() for p in runlog.dir.rglob("*") if p.is_file())


def test_meeting_session_without_login_or_session_field_fails_with_a_class(home):
    path = fake_connector.install(_root(home), "meet", {}, provides=["meeting_session"])
    entry, resolution = _ready(path)
    with pytest.raises(ConnectorCallError) as caught:
        invoke(entry, resolution, "meeting_session", {})
    assert caught.value.code == "login_required"
    _data_dir("meet").mkdir(parents=True, exist_ok=True)
    (_data_dir("meet") / "session_mode").write_text("missing")
    with pytest.raises(ConnectorCallError) as caught:
        invoke(entry, resolution, "meeting_session", {})
    assert caught.value.code == "invalid_response"


def test_notification_operations_do_not_get_a_data_dir_and_test_does_not_create_it(home, tmp_path):
    record = tmp_path / "record.jsonl"
    path = fake_connector.install(_root(home), "chat", {"record": fake_connector.setting("project", required=False)})
    entry = inspect_entry(path)
    invoke(entry, Resolution("chat", "ready", values={"record": str(record)}, secrets=[]), "post", {"text": "hi"})
    (call,) = [json.loads(line) for line in record.read_text().splitlines()]
    assert "data_dir" not in call["request"]
    invoke(entry, Resolution("chat", "ready", values={"record": str(record)}, secrets=[]), "test", {"post": False})
    test_call = json.loads(record.read_text().splitlines()[-1])
    assert test_call["request"]["data_dir"] == str(_data_dir("chat"))
    assert not (home / ".doggies" / "connector-data" / "chat").exists()


def test_providers_selects_installed_connectors_by_capability(home):
    from doggies.services.connector_store import discover, providers

    fake_connector.install(_root(home), "chat", {})
    fake_connector.install(_root(home), "meet", {}, provides=["meeting_session"])
    fake_connector.install(_root(home), "broken", {}, provides=["Not A Name"])
    assert [e.name for e in providers("meeting_session")] == ["meet"]
    found = discover()
    assert [e.name for e in providers("notification", found)] == ["chat"]
