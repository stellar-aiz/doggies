"""案件ごとの端末内実行ログだけを許可する（#540）。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from doggies.services import confinement
from doggies.services.confinement import bwrap, seatbelt, tool_gate, windows_tool_gate
from doggies.services.runlog_paths import ensure_project_logs, project_logs
from tests.services.confinement import canary


@pytest.fixture
def logs(fx, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(fx.home))
    monkeypatch.setenv("USERPROFILE", str(fx.home))
    other = tmp_path / "other" / fx.project.name
    other.mkdir(parents=True)
    own, foreign = (ensure_project_logs(p) for p in (fx.project, other))
    for root in (own, foreign):
        for run in ("past", "current"):
            directory = root / "shepherd" / run
            directory.mkdir(parents=True)
            (directory / "events.jsonl").write_text("{}", encoding="utf-8")
    return own, foreign


@pytest.mark.parametrize("plan", [seatbelt.confinement_plan, bwrap.confinement_plan, windows_tool_gate.plan])
def test_only_own_project_logs_are_granted(plan, fx, logs):
    own, foreign = logs
    grants = plan(project=fx.project, session_tmp=fx.session_tmp)
    for allowed in (grants.can_read, grants.can_write):
        for run in ("past", "current"):
            assert allowed(own / "shepherd" / run / "events.jsonl")
            assert not allowed(foreign / "shepherd" / run / "events.jsonl")
        assert not allowed(own.parent)


@pytest.mark.parametrize("plan", [seatbelt.confinement_plan, bwrap.confinement_plan, windows_tool_gate.plan])
def test_linked_log_directory_is_not_granted(plan, fx, logs, caplog):
    own, foreign = logs
    own.rename(own.with_suffix(".old"))
    if sys.platform == "win32":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(own), str(foreign)], check=True, capture_output=True)
    else:
        own.symlink_to(foreign, target_is_directory=True)
    grants = plan(project=fx.project, session_tmp=fx.session_tmp)
    assert not grants.can_read(foreign)
    assert not grants.can_write(foreign)
    assert "実行ログ領域を許可できません" in caplog.text


def test_windows_direct_tools_reject_hardlink(fx, logs):
    own, foreign = logs
    link = own / "link"
    link.hardlink_to(foreign / "shepherd/past/events.jsonl")
    grants = windows_tool_gate.plan(project=fx.project, session_tmp=fx.session_tmp)
    for roots in (grants.read_roots, grants.write_roots):
        assert not tool_gate.path_within_roots(str(link), fx.project, roots)
        assert tool_gate.path_within_roots(str(own / "shepherd/current/events.jsonl"), fx.project, roots)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows は直接ツールのみを検査する")
def test_runtime_project_logs(fx, logs, tmp_path, monkeypatch):
    own, foreign = logs
    secret = foreign / "shepherd/past/events.jsonl"
    (own / "hard").hardlink_to(secret)
    (own / "soft").symlink_to(secret)
    probe = canary.make_runtime_probe(fx, tmp_path)
    for run in ("past", "current"):
        path = own / "shepherd" / run / "events.jsonl"
        assert probe.read(path)
        assert probe.write(path)
    outside = own.parent / "outside"
    outside.write_text("other", encoding="utf-8")
    for path in (secret, own / "hard", own / "soft"):
        assert not probe.read(path)
        assert not probe.write(path)
    assert not probe.read(outside)
    if sys.platform == "darwin":
        assert not probe.read(own.parent)
        assert not probe.write(outside)
    # Linux の親は mount namespace に作られた仮想階層。ホストの一覧を渡さない。
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    result = probe.run_doggies_snippet(
        """
from pathlib import Path
from doggies.services.runlog import RunLog
with RunLog(Path.cwd(), dog="husky", run_kind="test") as run:
    run.event_sync("child")
root = run.dir.parent.parent
try:
    entries = list(root.parent.iterdir())
except PermissionError:
    pass
else:
    assert entries == [root]
print(run.dir)
"""
    )
    assert result.returncode == 0, result.stderr
    run_dir = Path(result.stdout.strip())
    assert run_dir.parent.parent == project_logs(fx.project)
    assert "child" in (run_dir / "events.jsonl").read_text(encoding="utf-8")
    assert (run_dir / "summary.json").is_file()
