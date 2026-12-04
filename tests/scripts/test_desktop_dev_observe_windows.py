"""#2880: Windows の開発起動で、native の終わり方を外側の wait で applog に残す（windows-ci で実行）。

実際の Tauri は使わず、dummy native（python）で通常終了・非 0 終了・外部からの強制終了・runner の
木ごとの強制終了と cargo runner 単独の強制終了を起こす。
"""

import importlib.util
import json
import os
import signal
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from doggies.services.desktop_applog import probe_lifecycle

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/desktop-dev-observe.py"
pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows dev launcher (#2880)")
SLEEP = [sys.executable, "-c", "import time; time.sleep(60)"]


def entries(tmp_path):
    path = tmp_path / "logs/doggies-desktop-dev.log"
    if not path.exists():
        return []
    return [json.loads(line.split("desktop_lifecycle ", 1)[1]) for line in path.read_text().splitlines()]


def wait_event(tmp_path, name, count=1):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        found = [e for e in entries(tmp_path) if e["event"] == name]
        if len(found) >= count:
            return found[-1]
        time.sleep(0.05)
    raise AssertionError(f"no {name}: {entries(tmp_path)}")


def environment(tmp_path):
    return {
        **os.environ,
        "DOGGIES_DEV_LOG_DIR": str(tmp_path / "logs"),
        "DOGGIES_DEV_CONTROL_DIR": str(tmp_path),
        "DOGGIES_DEV_LAUNCHER": "fixture",
    }


def alive(pid):
    out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
    return str(pid) in out


@pytest.mark.parametrize("code", [0, 7])
def test_native_exit_code_and_identity_are_recorded_by_the_outer_wait(tmp_path, code):
    """#2954 AC-10 / #2880 AC-2: 通常終了・非 0 終了。"""
    command = [sys.executable, str(SCRIPT), "native-runner", sys.executable, "-c"]
    command.append(f'print("meeting-secret"); raise SystemExit({code})')
    result = subprocess.run(command, env=environment(tmp_path), capture_output=True, timeout=60)
    assert result.returncode == code
    events = [e for e in entries(tmp_path) if e.get("role") == "native"]
    assert [e["event"] for e in events] == ["process_spawn", "process_exit"]
    assert events[0]["pid"] == events[1]["pid"] and events[0]["instance"] == events[1]["instance"]
    assert events[1]["code"] == code and events[1]["signal"] is None
    assert "meeting-secret" not in json.dumps(entries(tmp_path))


def test_external_kill_of_native_is_recorded_with_its_exit_code(tmp_path):
    """#2954 AC-10 / #2880 AC-2: 外部からの強制終了。"""
    runner = subprocess.Popen([sys.executable, str(SCRIPT), "native-runner", *SLEEP], env=environment(tmp_path))
    try:
        native = wait_event(tmp_path, "process_spawn")
        os.kill(native["pid"], signal.SIGTERM)  # TerminateProcess(exit code 15)
        assert runner.wait(timeout=60) == 15
        end = wait_event(tmp_path, "process_exit")
        assert end["pid"] == native["pid"] and end["code"] == 15 and end["instance"] == native["instance"]
    finally:
        if runner.poll() is None:
            runner.kill()


def test_tree_kill_of_runner_is_survived_by_the_monitor_and_relaunch_is_distinct(tmp_path):
    """#2954 AC-11 / #2880 AC-3: runner の木ごとの強制終了 → 次の native。"""
    command = [sys.executable, str(SCRIPT), "native-runner", *SLEEP]
    first_runner = subprocess.Popen(command, env=environment(tmp_path))
    second_runner = None
    try:
        first = wait_event(tmp_path, "process_spawn")
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(first_runner.pid)], capture_output=True, check=False)
        first_runner.wait(timeout=60)
        second_runner = subprocess.Popen(command, env=environment(tmp_path))
        second = wait_event(tmp_path, "process_spawn", 2)
        events = entries(tmp_path)
        lost = next(e for e in events if e["event"] == "controller_lost")
        ending = next(e for e in events if e["event"] == "process_exit" and e["pid"] == first["pid"])
        assert lost["instance"] == first["instance"] == ending["instance"]
        assert events.index(ending) < events.index(second)
        assert second["instance"] != first["instance"]
        assert not alive(first["pid"])
        report = probe_lifecycle(tmp_path / "logs")
        statuses = {i["instance"]: i for i in report["instances"]}
        assert statuses[first["instance"]]["status"] == "parent_confirmed_exit"
        assert statuses[first["instance"]]["controller_lost"] is True
    finally:
        for runner in (first_runner, second_runner):
            if runner is not None and runner.poll() is None:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(runner.pid)], capture_output=True, check=False)
        time.sleep(0.5)
        for e in entries(tmp_path):
            if e["event"] == "process_spawn" and e.get("role") == "native" and alive(e["pid"]):
                subprocess.run(["taskkill", "/F", "/PID", str(e["pid"])], capture_output=True, check=False)


def test_cargo_runner_kill_stops_descendants_but_monitor_records_exit(tmp_path, monkeypatch):
    """#2961 AC-4: Tauri stops only its runner; the job stops cargo's descendants."""
    runner_file = tmp_path / "runner.py"
    cargo_pid = tmp_path / "cargo.pid"
    cargo_file = tmp_path / "cargo.py"
    cargo_file.write_text(
        "import os, pathlib, subprocess, sys\n"
        f"pathlib.Path({str(cargo_pid)!r}).write_text(str(os.getpid()))\n"
        f"subprocess.call([sys.executable, {str(SCRIPT)!r}, 'native-runner', sys.executable, '-c', "
        "'import time; time.sleep(60)'])\n"
    )
    runner_file.write_text(
        "import importlib.util, subprocess, sys\n"
        f"spec = importlib.util.spec_from_file_location('observer', {str(SCRIPT)!r})\n"
        "module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)\n"
        "module.windows_cargo_job()\n"
        f"sys.exit(subprocess.call([sys.executable, {str(cargo_file)!r}]))\n"
    )
    module = load_module()
    for name, value in environment(tmp_path).items():
        if name.startswith("DOGGIES_DEV_"):
            monkeypatch.setenv(name, value)
    monkeypatch.setenv("DOGGIES_DEV_MONITOR_KEY", os.urandom(32).hex())
    broker = module.windows_monitor_broker()
    broker.__enter__()
    runner = subprocess.Popen([sys.executable, str(runner_file)], env=os.environ.copy())
    try:
        first = wait_event(tmp_path, "process_spawn")
        os.kill(runner.pid, signal.SIGTERM)
        runner.wait(timeout=60)
        lost = wait_event(tmp_path, "controller_lost")
        ending = wait_event(tmp_path, "process_exit")
        assert first["instance"] == lost["instance"] == ending["instance"]
        assert not alive(int(cargo_pid.read_text()))
        assert not alive(first["pid"])
    finally:
        if runner.poll() is None:
            runner.kill()
        broker.__exit__(None, None, None)
        for event in entries(tmp_path):
            if event["event"] == "process_spawn" and alive(event["pid"]):
                subprocess.run(["taskkill", "/F", "/PID", str(event["pid"])], capture_output=True, check=False)


def test_broker_keeps_runner_working_directory_and_exit_code(tmp_path, monkeypatch):
    module = load_module()
    for name, value in environment(tmp_path).items():
        if name.startswith("DOGGIES_DEV_"):
            monkeypatch.setenv(name, value)
    monkeypatch.setenv("DOGGIES_DEV_MONITOR_KEY", os.urandom(32).hex())
    with module.windows_monitor_broker():
        command = [
            sys.executable,
            str(SCRIPT),
            "native-runner",
            sys.executable,
            "-c",
            "import os; raise SystemExit(7 if os.path.exists('marker') else 3)",
        ]
        (tmp_path / "marker").touch()
        result = subprocess.run(command, cwd=tmp_path, env=os.environ.copy(), timeout=60)
        assert result.returncode == 7
    events = entries(tmp_path)
    assert [event["event"] for event in events] == ["process_spawn", "process_exit"]
    assert events[-1]["code"] == 7


def test_broker_shutdown_stops_active_native(tmp_path, monkeypatch):
    module = load_module()
    for name, value in environment(tmp_path).items():
        if name.startswith("DOGGIES_DEV_"):
            monkeypatch.setenv(name, value)
    monkeypatch.setenv("DOGGIES_DEV_MONITOR_KEY", os.urandom(32).hex())
    with module.windows_monitor_broker():
        runner = subprocess.Popen([sys.executable, str(SCRIPT), "native-runner", *SLEEP], env=os.environ.copy())
        first = wait_event(tmp_path, "process_spawn")
    runner.wait(timeout=60)
    lost = wait_event(tmp_path, "controller_lost")
    ending = wait_event(tmp_path, "process_exit")
    assert first["instance"] == lost["instance"] == ending["instance"]
    assert not alive(first["pid"])


def load_module():
    spec = importlib.util.spec_from_file_location("dev_observe", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_tauri_and_vite_exits_are_not_native_exits(tmp_path, monkeypatch):
    """#2954 AC-12 / #2880 AC-4: npm・Tauri・Vite の終了を native の終了と取り違えない。"""
    module = load_module()
    for name, value in environment(tmp_path).items():
        if name.startswith("DOGGIES_DEV_"):
            monkeypatch.setenv(name, value)
    assert module.observed([sys.executable, "-c", "raise SystemExit(3)"], "tauri") == 3
    assert module.observed([sys.executable, "-c", "raise SystemExit(4)"], "vite") == 4
    exits = [e for e in entries(tmp_path) if e["event"] == "process_exit"]
    assert [(e["role"], e["code"]) for e in exits] == [("tauri", 3), ("vite", 4)]
    assert probe_lifecycle(tmp_path / "logs")["instances"] == []


def test_launch_uses_an_interpreter_runner_and_cmd_quoting(tmp_path, monkeypatch):
    """#2959 AC-5: Tauri は runner の直後に `run` を置く。その引数と終了コードが script まで素通りする。"""
    module = load_module()
    for name, value in environment(tmp_path).items():
        if name.startswith("DOGGIES_DEV_"):
            monkeypatch.setenv(name, value)
    probe = tmp_path / "scripts" / "desktop-dev-observe.py"
    probe.parent.mkdir()
    runner_dir = probe.parent / "desktop-dev-runner"
    runner_dir.mkdir()
    shutil.copy(SCRIPT.parent / "desktop-dev-runner" / "run", runner_dir / "run")
    tauri_dir = tmp_path / "desktop" / "src-tauri"
    tauri_dir.mkdir(parents=True)
    probe.write_text("import json, os, sys; print(json.dumps([os.getcwd(), *sys.argv[1:]])); raise SystemExit(7)")
    monkeypatch.setattr(module, "SCRIPT", probe)
    calls = []

    def fake_observed(command, role):
        runner = json.loads(command[6])["build"]["runner"]
        # Run the checked-in stub exactly as Tauri does.
        argv = [runner["cmd"], "run", "--x", "a b"]
        result = subprocess.run(argv, cwd=runner["cwd"], capture_output=True, text=True, timeout=60)
        calls.append((command, runner, result, os.environ["DOGGIES_DEV_CONTROL_DIR"]))
        return 0

    monkeypatch.setattr(module, "observed", fake_observed)
    config = {
        "build": {"devUrl": "http://localhost:5999", "beforeDevCommand": "npm run dev -- --port 5999 --strictPort"}
    }
    assert module.main(["launch", "--config", json.dumps(config)]) == 0
    reversed_config = {"build": dict(reversed(list(config["build"].items())))}
    assert module.main(["launch", "--config", json.dumps(reversed_config)]) == 0
    command, runner, result, control = calls[0]
    assert runner == calls[1][1] and control != calls[1][3]
    assert command[6] == calls[1][0][6]
    # Tauri's rebuild kills only its direct child: that must stay the interpreter, not a wrapper.
    assert runner["cmd"] == sys.executable and "args" not in runner
    assert json.loads(result.stdout) == [str(tauri_dir), "run", "--x", "a b"] and result.returncode == 7
    runtime = json.loads(command[6])
    assert runtime["build"]["beforeDevCommand"].endswith("vite --port 5999 --strictPort")
    assert "'" not in runtime["build"]["beforeDevCommand"]


def test_shared_stub_keeps_concurrent_runner_environment_separate(tmp_path):
    scripts = tmp_path / "scripts"
    runner_dir = scripts / "desktop-dev-runner"
    runner_dir.mkdir(parents=True)
    (tmp_path / "desktop" / "src-tauri").mkdir(parents=True)
    shutil.copy(SCRIPT.parent / "desktop-dev-runner" / "run", runner_dir / "run")
    (scripts / "desktop-dev-observe.py").write_text(
        "import os, time; time.sleep(1); print(os.environ['DOGGIES_DEV_CONTROL_DIR'])", encoding="utf-8"
    )
    processes = [
        subprocess.Popen(
            [sys.executable, "run"],
            cwd=runner_dir,
            env={**os.environ, "DOGGIES_DEV_CONTROL_DIR": str(tmp_path / name)},
            stdout=subprocess.PIPE,
            text=True,
        )
        for name in ("first", "second")
    ]
    try:
        for process, name in zip(processes, ("first", "second"), strict=True):
            output, _ = process.communicate(timeout=30)
            assert process.returncode == 0 and output.strip() == str(tmp_path / name)
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.wait()
