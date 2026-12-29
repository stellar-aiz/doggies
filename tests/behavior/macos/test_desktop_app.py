"""behavior/macos/support/desktop_app.py: desktop を起動する前提の確かめと起動の組み立て（#3454）。

desktop は起動しない（起動と終了は、子を持つ偽のプロセスで確かめる）。
"""

from __future__ import annotations

import json
import os
import socket
import subprocess

import pytest

from behavior.macos.support import desktop_app
from doggies.paths import user_config_dir

PROVISIONED = {
    "ready": True,
    "endpoints": {"desktop_dev": "http://localhost:5674"},
    "fixtures": {"desktop_home": {"path": "/tmp/doggies-uat/home-x"}},
}


@pytest.fixture
def repo(tmp_path, monkeypatch):
    (tmp_path / "desktop" / "node_modules").mkdir(parents=True)
    (tmp_path / "desktop" / "src-tauri" / "binaries" / "doggies").mkdir(parents=True)
    monkeypatch.setattr(desktop_app.sys, "platform", "darwin")
    monkeypatch.setattr(desktop_app.shutil, "which", lambda name: f"/usr/bin/{name}")
    return tmp_path


def test_precondition_ok(repo):
    assert desktop_app.precondition_problem(repo) is None


@pytest.mark.parametrize(
    ("break_it", "expected"),
    [
        (lambda repo, mp: mp.setattr(desktop_app.sys, "platform", "win32"), "macOS 以外"),
        (lambda repo, mp: mp.setattr(desktop_app.shutil, "which", lambda name: None), "npm が見つからない"),
        (lambda repo, mp: (repo / "desktop" / "node_modules").rmdir(), "npm install"),
        (lambda repo, mp: (repo / "desktop" / "src-tauri" / "binaries" / "doggies").rmdir(), "doggies core が無い"),
    ],
)
def test_precondition_problems(repo, monkeypatch, break_it, expected):
    break_it(repo, monkeypatch)
    problem = desktop_app.precondition_problem(repo)
    assert problem is not None
    assert expected in problem


def test_fixture_home_must_have_a_registry(tmp_path):
    assert "fixture HOME（desktop_home）を返さなかった" in (desktop_app.fixture_home_problem(None) or "")
    assert "プロジェクトの登録" in (desktop_app.fixture_home_problem(str(tmp_path)) or "")
    registry = user_config_dir(tmp_path) / "projects.json"
    registry.parent.mkdir(parents=True)
    registry.write_text('{"projects": []}', encoding="utf-8")
    assert desktop_app.fixture_home_problem(str(tmp_path)) is None


def test_plan_passes_fixture_home_to_dev_server_and_enables_webdriver(tmp_path):
    launch = desktop_app.plan(tmp_path, PROVISIONED, 45678)
    assert launch.argv[:7] == ["npm", "run", "tauri", "--", "dev", "--features", "webdriver"]
    config = json.loads(launch.argv[launch.argv.index("--config") + 1])
    assert config == {
        "build": {"devUrl": "http://localhost:5674", "beforeDevCommand": "npm run dev -- --port 5674 --strictPort"}
    }
    assert launch.env["VITE_DOGGIES_FIXTURE_HOME"] == "/tmp/doggies-uat/home-x"
    assert launch.env["TAURI_WEBDRIVER_PORT"] == "45678"
    assert launch.cwd == tmp_path / "desktop"
    described = launch.describe()
    assert "env" not in described
    assert described["webdriver_port"] == 45678


def test_provision_reads_the_last_json_line(tmp_path, monkeypatch):
    out = "uv sync...\n" + json.dumps(PROVISIONED) + "\n"
    monkeypatch.setattr(
        desktop_app.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=out, stderr="")
    )
    assert desktop_app.provision(tmp_path) == PROVISIONED


def test_provision_failure_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(
        desktop_app.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, stdout="", stderr="壊れた")
    )
    with pytest.raises(RuntimeError, match="壊れた"):
        desktop_app.provision(tmp_path)


def test_free_port_is_bindable():
    port = desktop_app.free_port()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", port))


def _fake_launch(tmp_path, code: str) -> desktop_app.LaunchPlan:
    import os
    import sys

    return desktop_app.LaunchPlan(
        argv=[sys.executable, "-c", code],
        cwd=tmp_path,
        env=dict(os.environ),
        dev_url="http://localhost:5674",
        webdriver_port=desktop_app.free_port(),  # 誰も待ち受けていないポート
        fixture_home=tmp_path,
    )


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


posix_only = pytest.mark.skipif(os.name == "nt", reason="desktop の起動と終了は POSIX のプロセスグループを使う")


@posix_only
def test_start_times_out_and_stops_the_process_group(tmp_path):
    # 子を 1 つ起こしてから眠る（npm → vite・desktop のように、グループの中に子が居る形）
    code = (
        "import subprocess, sys, time; "
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
        "print(p.pid, flush=True); time.sleep(60)"
    )
    app = desktop_app.DesktopApp(_fake_launch(tmp_path, code), tmp_path / "desktop.log")
    with pytest.raises(TimeoutError, match="応答しなかった"):
        app.start(timeout=1)
    child = int((tmp_path / "desktop.log").read_text(encoding="utf-8").split()[0])
    import time

    for _ in range(50):
        if not _alive(child):
            break
        time.sleep(0.1)
    assert not _alive(child), "グループの中の子が残った"


@posix_only
def test_start_reports_early_exit(tmp_path):
    app = desktop_app.DesktopApp(
        _fake_launch(tmp_path, "print('壊れた'); raise SystemExit(3)"), tmp_path / "desktop.log"
    )
    with pytest.raises(RuntimeError, match="returncode=3"):
        app.start(timeout=30)
    assert "壊れた" in (tmp_path / "desktop.log").read_text(encoding="utf-8")


def test_stop_without_start_is_harmless(tmp_path):
    desktop_app.DesktopApp(_fake_launch(tmp_path, "pass"), tmp_path / "desktop.log").stop()
