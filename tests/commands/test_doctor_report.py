"""本人の確認と、例外・他案件・提供範囲の境界を本物の ZIP で検査する。"""

import json
from pathlib import Path
from zipfile import ZipFile

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.services.project_registry import add_project
from doggies.services.runlog import RunLog
from doggies.services.runlog_paths import project_logs
from tests.link_fixtures import make_dir_link, make_symlink


def _project(root: Path) -> Path:
    project = root / "秘密案件"
    (project / "0_KeyContext").mkdir(parents=True)
    add_project(project)
    return project


def _report(project, confirm=None, run=None):
    args = ["doctor", "report", str(project)]
    if run:
        args.extend(["--run", run])
    if confirm:
        args.extend(["--confirm", confirm])
    result = CliRunner().invoke(cli, args)
    assert result.exit_code == 0, result.output
    return json.loads(result.output)["payload"]


def test_zip_only_contains_reviewed_diagnostics_and_real_frames(tmp_path, monkeypatch):
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    project = _project(tmp_path / "one")
    other = _project(tmp_path / "two")
    with RunLog(cwd=other, dog="shepherd", run_kind="listen") as unrelated:
        unrelated.write_summary(error_type="TimeoutError")
    with pytest.raises(ValueError):
        with RunLog(cwd=project, dog="husky", run_kind="chat") as log:
            log.event_sync("llm_backend_resolved", stage="husky-chat", model="opus", token="secret-token")
            log.event_sync("unknown", stage="listen", model="secret-model", prompt="社外秘の依頼")
            log.event_sync("backend_failure", reason="connect_failed", error_type="secret-exception")
            log.write_summary(private_note="secret-note", path=str(tmp_path))
            RunLog(cwd=project, dog="husky", run_kind="secret/exception")
    raw = json.loads(log.summary_path.read_text(encoding="utf-8"))
    raw["trace_frames"].append({"module": "doggies.cli", "function": "private_function", "line": 42})
    raw["trace_frames"][0]["locals"] = "secret-local"
    log.summary_path.write_text(json.dumps(raw))
    preview = _report(project)
    assert preview["path"] is None
    assert not list(tmp_path.rglob("*.zip"))
    exported = _report(project, preview["digest"])
    with ZipFile(exported["path"]) as archive:
        assert archive.namelist() == ["diagnostics.json"]
        text = archive.read("diagnostics.json").decode()
    data = json.loads(text)
    assert data == preview["diagnostics"]
    (run,) = data["runs"]
    assert run["error_type"] == "ValueError"
    assert run["stage"] == "husky-chat"
    assert run["model"] == "opus"
    assert run["reason"] == "connect_failed"
    assert run["status"] == "failed"
    assert run["duration_seconds"] >= 0
    assert any(f["function"] == "_check_name" and f["line"] > 0 for f in run["trace_frames"])
    assert all(set(f) == {"module", "function", "line"} for f in run["trace_frames"])
    for forbidden in ("secret", "社外秘", "秘密案件", "TimeoutError", str(tmp_path), "private", "error_message"):
        assert forbidden not in text


def test_missing_logs_and_changed_preview(tmp_path):
    project = _project(tmp_path)
    before = _report(project)
    assert before["diagnostics"]["runs"] == []
    with RunLog(cwd=project, dog="husky", run_kind="doctor"):
        pass
    after = _report(project, before["digest"])
    assert after["path"] is None and after["digest"] != before["digest"]
    assert after["diagnostics"]["runs"][0]["status"] == "completed"


def test_reject_cross_project_link_and_malformed_content(tmp_path):
    project = _project(tmp_path / "one")
    other = _project(tmp_path / "two")
    with RunLog(cwd=other, dog="husky", run_kind="chat") as source:
        source.event_sync("llm_backend_resolved", stage="husky-chat", model="opus")
    run = project_logs(project) / "husky" / source.run_id
    run.mkdir(parents=True)
    make_symlink(run / "events.jsonl", source.events_path)
    (run / "summary.json").write_text("{")
    assert _report(project)["diagnostics"]["runs"] == []


def test_reject_unregistered_or_confined(tmp_path, monkeypatch):
    runner = CliRunner()
    assert runner.invoke(cli, ["doctor", "report", str(tmp_path)]).exit_code != 0
    project = _project(tmp_path)
    monkeypatch.setenv("DOGGIES_IN_CONTAINER", "1")
    assert runner.invoke(cli, ["doctor", "report", str(project)]).exit_code != 0


def test_prefer_older_chat_and_reconfirm(tmp_path, monkeypatch):
    from datetime import datetime

    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    project = _project(tmp_path)
    with pytest.raises(ValueError):
        with RunLog(cwd=project, dog="doberman", run_kind="chat", started_at=datetime(2026, 1, 1)):
            raise ValueError("秘密の会話")
    for day in range(2, 5):
        with RunLog(cwd=project, dog="doberman", run_kind="patrol-due", started_at=datetime(2026, 1, day)):
            pass
    auto = _report(project)
    assert [r["status"] for r in auto["diagnostics"]["runs"]] == ["completed"] * 3
    first, second, _, chat = auto["options"]
    assert chat["label"] == "doberman · 2026-01-01 00:00:00 · chat"
    key = chat["key"]
    preview = _report(project, run=key)
    assert [r["status"] for r in preview["diagnostics"]["runs"]] == ["failed", "completed", "completed"]
    with ZipFile(_report(project, preview["digest"], key)["path"]) as archive:
        content = archive.read("diagnostics.json").decode()
    assert json.loads(content) == preview["diagnostics"]
    for value in ("秘密", str(tmp_path), "20260101-000000-chat", key, chat["label"]):
        assert value not in content
    success = _report(project, run=first["key"])
    assert _report(project, success["digest"], second["key"])["path"] is None


def test_selected_run_changed_removed_or_outside_project(tmp_path, monkeypatch):
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    project = _project(tmp_path / "one")
    other = _project(tmp_path / "two")
    with RunLog(cwd=project, dog="husky", run_kind="chat") as log:
        pass
    key = _report(project)["options"][0]["key"]
    preview = _report(project, run=key)
    log.summary_path.write_text('{"status":"failed"}')
    changed = _report(project, preview["digest"], key)
    assert changed["path"] is None
    assert changed["diagnostics"]["runs"][0]["status"] == "failed"
    moved = tmp_path / "removed"
    log.dir.rename(moved)

    def rejected(target, selection):
        args = ["doctor", "report", str(target), "--run", selection, "--confirm", changed["digest"]]
        assert CliRunner().invoke(cli, args).exit_code != 0

    rejected(project, key)
    make_dir_link(log.dir, moved)
    rejected(project, key)
    rejected(other, key)
    rejected(project, "../unknown")
    assert not list(tmp_path.rglob("*.zip"))
