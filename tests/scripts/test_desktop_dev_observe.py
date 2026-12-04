"""Actual parent/child wait and watcher-like controller death without a real meeting."""

import importlib.util
import json
import os
from pathlib import Path
import plistlib
import re
import signal
import shutil
import subprocess
import sys
import time

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/desktop-dev-observe.py"
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX dev launcher")


def entries(tmp_path):
    path = tmp_path / "logs/doggies-desktop-dev.log"
    return (
        [json.loads(line.split("desktop_lifecycle ", 1)[1]) for line in path.read_text().splitlines()]
        if path.exists()
        else []
    )


def wait_event(tmp_path, name, count=1):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        found = [e for e in entries(tmp_path) if e["event"] == name]
        if len(found) >= count:
            return found[-1]
        time.sleep(0.03)
    raise AssertionError(f"no {name}: {entries(tmp_path)}")


def environment(tmp_path):
    return {
        **os.environ,
        "DOGGIES_DEV_LOG_DIR": str(tmp_path / "logs"),
        "DOGGIES_DEV_CONTROL_DIR": str(tmp_path),
        "DOGGIES_DEV_LAUNCHER": "fixture",
    }


@pytest.mark.parametrize("code", [0, 7])
def test_native_exit_preserves_identity_and_no_terminal_text(tmp_path, code):
    command = [
        sys.executable,
        str(SCRIPT),
        "native-runner",
        sys.executable,
        "-c",
        f'print("meeting-secret"); raise SystemExit({code})',
    ]
    result = subprocess.run(command, env=environment(tmp_path), capture_output=True, timeout=15)
    assert result.returncode == code
    events = entries(tmp_path)
    assert [e["event"] for e in events] == ["process_spawn", "process_exit"]
    assert events[0]["pid"] == events[1]["pid"]
    assert events[0]["instance"] == events[1]["instance"]
    assert events[0]["observer_pid"] != events[0]["pid"]
    assert events[1]["code"] == code and events[1]["signal"] is None
    assert events[0]["launch"] == "unbundled"
    assert "meeting-secret" not in json.dumps(events)


def test_native_sigkill_is_recorded_by_surviving_parent(tmp_path):
    frontend = subprocess.Popen(
        [sys.executable, str(SCRIPT), "native-runner", sys.executable, "-c", "import time; time.sleep(60)"],
        env=environment(tmp_path),
    )
    try:
        native = wait_event(tmp_path, "process_spawn")
        os.kill(native["pid"], signal.SIGKILL)
        assert frontend.wait(timeout=15) == 137
        end = wait_event(tmp_path, "process_exit")
        assert end["pid"] == native["pid"] and end["signal"] == 9 and end["code"] is None
    finally:
        if frontend.poll() is None:
            frontend.kill()
            frontend.wait()


def test_watcher_killing_frontend_reaps_native_before_relaunch(tmp_path):
    command = [sys.executable, str(SCRIPT), "native-runner", sys.executable, "-c", "import time; time.sleep(60)"]
    frontend = subprocess.Popen(command, env=environment(tmp_path))
    try:
        first = wait_event(tmp_path, "process_spawn")
        frontend.kill()
        frontend.wait()
        # Start next runner immediately, deliberately racing cleanup.
        second = subprocess.Popen(command, env=environment(tmp_path))
        try:
            spawn = wait_event(tmp_path, "process_spawn", 2)
            events = entries(tmp_path)
            ending = next(e for e in events if e["event"] == "process_exit" and e["pid"] == first["pid"])
            assert ending["signal"] == 9
            assert events.index(ending) < events.index(spawn)
            assert spawn["instance"] != first["instance"]
            with pytest.raises(ProcessLookupError):
                os.kill(first["pid"], 0)
        finally:
            second.terminate()
            second.wait(timeout=15)
    finally:
        if frontend.poll() is None:
            frontend.kill()
            frontend.wait()


def test_tauri_and_vite_statuses_are_distinct_and_watcher_path_not_saved(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("dev_observe", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for name, value in environment(tmp_path).items():
        if name.startswith("DOGGIES_DEV_"):
            monkeypatch.setenv(name, value)
    assert (
        module.observed(
            [
                sys.executable,
                "-c",
                'import sys; print("    Info File SECRET changed. Rebuilding application...", file=sys.stderr); '
                "sys.exit(3)",
            ],
            "tauri",
        )
        == 3
    )
    assert module.observed([sys.executable, "-c", "raise SystemExit(4)"], "vite") == 4
    data = entries(tmp_path)
    exits = [e for e in data if e["event"] == "process_exit"]
    assert [(e["role"], e["code"]) for e in exits] == [("tauri", 3), ("vite", 4)]
    assert any(e["event"] == "watcher_restart" for e in data)
    assert "SECRET" not in json.dumps(data)


def test_cargo_parent_death_closes_runner_control_pipe(tmp_path):
    command = [sys.executable, str(SCRIPT), "native-runner", sys.executable, "-c", "import time; time.sleep(60)"]
    parent = subprocess.Popen(
        [sys.executable, "-c", f"import subprocess,time; subprocess.Popen({command!r}); time.sleep(60)"],
        env=environment(tmp_path),
    )
    try:
        native = wait_event(tmp_path, "process_spawn")
        parent.kill()
        parent.wait()
        end = wait_event(tmp_path, "process_exit")
        assert end["pid"] == native["pid"]
        assert end["signal"] == 9
        assert any(e["event"] == "controller_lost" for e in entries(tmp_path))
    finally:
        if parent.poll() is None:
            parent.kill()
            parent.wait()


@pytest.mark.parametrize(
    "config",
    [{}, {"build": {"devUrl": "http://localhost:5999", "beforeDevCommand": "npm run dev -- --port 5999 --strictPort"}}],
)
def test_launch_keeps_isolated_endpoint_and_selects_local_icons(tmp_path, monkeypatch, config):
    spec = importlib.util.spec_from_file_location("dev_observe", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for name, value in environment(tmp_path).items():
        if name.startswith("DOGGIES_DEV_"):
            monkeypatch.setenv(name, value)
    commands = []
    monkeypatch.setattr(module, "observed", lambda command, role: commands.append(command) or 0)
    assert module.main(["launch", "--config", json.dumps(config)]) == 0
    (command,) = commands
    assert command[2] == "dev"
    icon_config = json.loads((SCRIPT.parents[1] / "desktop" / command[4]).read_text())
    assert all(path.startswith("icons-local/") for path in icon_config["bundle"]["icon"])
    runtime = json.loads(command[6])
    assert runtime["build"].get("devUrl") == config.get("build", {}).get("devUrl")
    if config:
        assert "--port 5999 --strictPort" in runtime["build"]["beforeDevCommand"]
    assert "bundle" not in runtime  # the endpoint override must not restore stable icons


def load_module():
    spec = importlib.util.spec_from_file_location("dev_observe", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def fake_binary(tmp_path, script="#!/bin/sh\nexit 0\n"):
    binary = tmp_path / "target" / "debug" / "doggies-desktop"
    binary.parent.mkdir(parents=True)
    binary.write_text(script)
    binary.chmod(0o755)
    return binary


def macho_binary(tmp_path):
    """A real Mach-O (a copy of /bin/sh) so codesign accepts the shell around it."""
    binary = tmp_path / "target" / "debug" / "doggies-desktop"
    binary.parent.mkdir(parents=True)
    # copyfile, not copy2: /bin/sh carries restricted flags that copystat may not set.
    shutil.copyfile("/bin/sh", binary)
    binary.chmod(0o755)
    return binary


def test_app_shell_carries_dev_identity_and_regenerates_in_place(tmp_path):
    module = load_module()
    binary = fake_binary(tmp_path)
    usage = tmp_path / "Info.plist"
    usage.write_bytes(plistlib.dumps({"NSMicrophoneUsageDescription": "mic reason"}))
    icon = tmp_path / "icon.icns"
    icon.write_bytes(b"icns")
    signed = []
    first = module.app_shell(binary, usage_plist=usage, icon=icon, sign=signed.append)
    # A watcher relaunch regenerates the shell over the previous one.
    second = module.app_shell(binary, usage_plist=usage, icon=icon, sign=signed.append)
    shell = tmp_path / "target" / "debug" / "doggies-dev.app"
    assert first == second == shell / "Contents" / "MacOS" / "doggies-desktop"
    assert signed == [shell, shell]
    # Copies, not symlinks: codesign rejects a symlinked main executable.
    assert not first.is_symlink() and first.read_bytes() == binary.read_bytes()
    assert first.stat().st_mode & 0o111
    assert (first.parents[1] / "Resources" / "icon.icns").read_bytes() == icon.read_bytes()
    info = plistlib.loads((first.parents[1] / "Info.plist").read_bytes())
    assert info["CFBundleIdentifier"] == module.app_shell_identifier()
    assert info["CFBundleName"] == "doggies (DEV)"
    assert info["CFBundleExecutable"] == "doggies-desktop"
    assert info["CFBundlePackageType"] == "APPL"
    assert info["NSMicrophoneUsageDescription"] == "mic reason"


def test_app_shell_identifier_is_unique_per_checkout_and_never_the_legacy_id():
    module = load_module()
    names = ["doggies", "tackle-2642-org-stakeholder-import", "my repo", "doggies.v2"]
    ids = [module.app_shell_identifier(Path("/work") / name) for name in names]
    assert len(set(ids)) == len(names)
    assert "com.stellar-aiz.doggies.dev" not in ids
    assert ids[0] == "com.stellar-aiz.doggies.dev.doggies"
    assert ids[2] == "com.stellar-aiz.doggies.dev.my-repo"
    assert all(re.fullmatch(r"[A-Za-z0-9.-]+", i) for i in ids)


def test_app_shell_defaults_read_the_distributed_usage_text_and_dev_icon(tmp_path):
    module = load_module()
    info_plist = SCRIPT.parents[1] / "desktop" / "src-tauri" / "Info.plist"
    inside = module.app_shell(fake_binary(tmp_path), sign=lambda app: None)
    info = plistlib.loads((inside.parents[1] / "Info.plist").read_bytes())
    distributed = plistlib.loads(info_plist.read_bytes())["NSMicrophoneUsageDescription"]
    assert info["NSMicrophoneUsageDescription"] == distributed
    icon = SCRIPT.parents[1] / "desktop" / "src-tauri" / "icons-local" / "icon.icns"
    assert (inside.parents[1] / "Resources" / "icon.icns").read_bytes() == icon.read_bytes()


@pytest.mark.skipif(sys.platform != "darwin", reason="codesign")
def test_sign_app_shell_gives_the_shell_its_own_code_identity(tmp_path):
    module = load_module()
    binary = macho_binary(tmp_path)
    inside = module.app_shell(binary)
    shell = inside.parents[2]
    detail = subprocess.run(["codesign", "-dv", str(shell)], capture_output=True, text=True, check=True).stderr
    assert "Identifier=com.stellar-aiz.doggies.dev" in detail
    subprocess.run(["codesign", "--verify", "--deep", "--strict", str(shell)], check=True)
    # cargo's artifact keeps its own (linker) signature; only the copy is re-signed.
    source = subprocess.run(["codesign", "-dv", str(binary)], capture_output=True, text=True, check=True).stderr
    assert "Identifier=com.stellar-aiz.doggies.dev" not in source


@pytest.mark.skipif(sys.platform != "darwin", reason="codesign")
def test_native_runner_app_shell_runs_the_binary_from_inside_the_shell(tmp_path):
    seen = tmp_path / "exec-path.txt"
    binary = macho_binary(tmp_path)
    # Two commands keep sh from exec-ing `ps` in place, so `$$` is the shell itself.
    probe = f'ps -o comm= -p $$ > "{seen}"; exit 0'
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "native-runner", "--app-shell", str(binary), "-c", probe],
        env=environment(tmp_path),
        capture_output=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert seen.read_text().strip().endswith("/doggies-dev.app/Contents/MacOS/doggies-desktop")
    spawn = wait_event(tmp_path, "process_spawn")
    assert spawn["launch"] == "app_bundle"
    assert wait_event(tmp_path, "process_exit")["launch"] == "app_bundle"


@pytest.mark.parametrize(("platform", "shelled"), [("darwin", True), ("linux", False)])
def test_cargo_mode_wraps_the_runner_in_the_app_shell_only_on_macos(monkeypatch, platform, shelled):
    module = load_module()
    captured = []
    monkeypatch.setattr(module.subprocess, "check_output", lambda *a, **k: "host-triple\n")
    monkeypatch.setattr(module.os, "execvp", lambda file, argv: captured.append(argv) or sys.exit(0))
    monkeypatch.setattr(sys, "platform", platform)
    with pytest.raises(SystemExit):
        module.main(["run", "--no-default-features"])
    (argv,) = captured
    runner = json.loads(argv[2].removeprefix("target.host-triple.runner="))
    assert runner[:3] == [sys.executable, str(SCRIPT), "native-runner"]
    assert ("--app-shell" in runner) is shelled
    assert argv[3:] == ["run", "--no-default-features"]
