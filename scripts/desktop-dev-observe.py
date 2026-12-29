#!/usr/bin/env python3
"""Foreground dev launcher and bounded native parent observation (#2414 POSIX, #2880 Windows).

Tauri kills its tracked cargo/runner PID on rebuild. A pipe-owned monitor outside
that PID owns native wait(), surviving controller SIGKILL. EOF ends the native
process group and monitor; no daemon, raw terminal capture, dependencies or PID
lookup. A per-launch file lock serializes cleanup before the next native spawn.

On macOS the native binary runs from inside a thin `.app` shell (#2547): Info.plist
plus copies beside the binary, ad-hoc signed, so UN notifications and TCC see a dev bundle
identity separate from the distributed app. The identity is per checkout
(`com.stellar-aiz.doggies.dev.<checkout folder>`): a notification click is routed by bundle ID, so a
shared ID let macOS launch another worktree's stale shell (#2863).

On Windows (#2880) there is no process group, fd passing or exec. Tauri starts the runner as the venv
interpreter on a checkout-local stub that calls this script (#2959). The runner hands the monitor a
stdin pipe instead of a passed fd. For native, the foreground launcher starts the monitor outside
Cargo's job and the runner controls it through a local authenticated connection. Terminating the
cargo runner closes its job, stopping Cargo and its descendants; losing the connection tells the
monitor to stop native and record its exit. Other roles retain the detached launcher.
"""

from __future__ import annotations

import contextlib
import json
from multiprocessing.connection import Client, Listener
import os
from pathlib import Path
from collections.abc import Callable
import plistlib
import re
import select
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid

WINDOWS = sys.platform == "win32"
if not WINDOWS:
    import fcntl

# This developer script is not delivered to confined dogs.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from doggies.services.desktop_applog import app_log_dir  # noqa: E402

SCRIPT = Path(__file__).resolve()
TAURI_DIR = SCRIPT.parents[1] / "desktop" / "src-tauri"
APP_SHELL_IDENTIFIER_PREFIX = "com.stellar-aiz.doggies.dev"
APP_SHELL_NAME = "doggies (DEV)"


def app_shell_identifier(checkout: Path = SCRIPT.parents[1]) -> str:
    """Bundle ID unique to a checkout, the main one included.

    The bare prefix stays with old shells and `dev-*` builds, so no new shell collides with them.
    """
    return f"{APP_SHELL_IDENTIFIER_PREFIX}.{re.sub(r'[^A-Za-z0-9-]', '-', checkout.name)}"


def app_shell(
    executable: Path,
    *,
    usage_plist: Path | None = None,
    icon: Path | None = None,
    identifier: str | None = None,
    sign: Callable[[Path], None] | None = None,
) -> Path:
    """Regenerate `doggies-dev.app` beside the binary and return the executable path inside it.

    Info.plist plus copies of the binary and icon, then an ad-hoc signature. codesign rejects
    a symlinked main executable, and the copy keeps the signature out of cargo's own artifact.
    The shell is never shipped (`target/` is a cargo artifact). The microphone usage text is
    the distributed one so TCC attributes listen to this bundle with the same explanation (#2190).
    """
    executable = executable.resolve()
    contents = executable.parent / "doggies-dev.app" / "Contents"
    (contents / "MacOS").mkdir(parents=True, exist_ok=True)
    (contents / "Resources").mkdir(exist_ok=True)
    usage = plistlib.loads((usage_plist or TAURI_DIR / "Info.plist").read_bytes())["NSMicrophoneUsageDescription"]
    info = {
        "CFBundleIdentifier": app_shell_identifier(),
        "CFBundleName": APP_SHELL_NAME,
        "CFBundleDisplayName": APP_SHELL_NAME,
        "CFBundleExecutable": executable.name,
        "CFBundlePackageType": "APPL",
        "CFBundleIconFile": "icon.icns",
        "CFBundleInfoDictionaryVersion": "6.0",
        "NSHighResolutionCapable": True,
        "NSMicrophoneUsageDescription": usage,
    }
    (contents / "Info.plist").write_bytes(plistlib.dumps(info))
    copies = {
        contents / "MacOS" / executable.name: executable,
        contents / "Resources" / "icon.icns": icon or TAURI_DIR / "icons-local" / "icon.icns",
    }
    for copy, source in copies.items():
        if copy.is_symlink() or copy.exists():
            copy.unlink()
        shutil.copy2(source, copy)
    (sign or sign_app_shell)(contents.parent)
    return contents / "MacOS" / executable.name


def sign_app_shell(app: Path) -> None:
    """Ad-hoc sign the shell so its code identity is `CFBundleIdentifier`.

    cargo's linker already ad-hoc signs the binary as `doggies_desktop-<hash>`; with that
    identity UN leaves `requestAuthorization` undetermined without a dialog (#2547 AC-1).
    `--force` replaces the linker signature in the copy only.
    """
    subprocess.run(["codesign", "--sign", "-", "--force", str(app)], check=True, capture_output=True, text=True)


@contextlib.contextmanager
def locked(path: Path):
    """Exclusive inter-process lock held for the block (flock on POSIX, a 1-byte msvcrt lock on Windows)."""
    with path.open("a+", encoding="utf-8") as lock:
        if WINDOWS:
            import msvcrt

            while True:
                try:
                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)  # type: ignore[attr-defined]
                    break
                except OSError:
                    time.sleep(0.02)
            try:
                yield
            finally:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)  # type: ignore[attr-defined]
        else:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield


def record(event: str, **fields: object) -> None:
    """Only callers' fixed diagnostic fields; serialize/rotate under a process lock."""
    root = Path(os.environ.get("DOGGIES_DEV_LOG_DIR", str(app_log_dir())))
    try:
        root.mkdir(parents=True, exist_ok=True)
        with locked(root / "doggies-desktop-dev.lock"):
            path = root / "doggies-desktop-dev.log"
            if path.exists() and path.stat().st_size >= 1_000_000:
                for index in range(3, 0, -1):
                    source = path if index == 1 else path.with_name(f"{path.name}.{index - 1}")
                    if source.exists():
                        source.replace(path.with_name(f"{path.name}.{index}"))
            entry = {
                "source": "parent",
                "event": event,
                "time_ms": time.time_ns() // 1_000_000,
                "launcher": os.environ.get("DOGGIES_DEV_LAUNCHER"),
                **fields,
            }
            with path.open("a", encoding="utf-8") as stream:
                stream.write("desktop_lifecycle " + json.dumps(entry, separators=(",", ":")) + "\n")
    except OSError:
        # Report a name only; logging failure is not another uncaught exception.
        print("desktop_lifecycle_write_failed kind=write", file=sys.stderr)


def relay_stderr(child: subprocess.Popen, fields: dict[str, object]) -> None:
    assert child.stderr is not None
    # Relay all terminal bytes without retaining them. Only the known watcher
    # transition becomes a record; do not save its path or other terminal text.
    pending = bytearray()
    while chunk := child.stderr.read1(4096):
        sys.stderr.buffer.write(chunk)
        sys.stderr.buffer.flush()
        pending.extend(chunk)
        while b"\n" in pending:
            line, _, remainder = pending.partition(b"\n")
            pending[:] = remainder
            clean = re.sub(rb"\x1b\[[0-9;]*m", b"", line)
            if re.fullmatch(rb"\s*Info File .+ changed\. Rebuilding application\.\.\.\s*", clean):
                record("watcher_restart", **fields)
        # Arbitrary terminal lines can be huge. Never persist/trust them.
        if len(pending) > 8192:
            pending.clear()


def signal_child(child: subprocess.Popen, sig: int, fields: dict[str, object]) -> None:
    if WINDOWS:
        # No process groups or signals: terminate the direct child (exit code 1). Tauri/Vite own
        # their own trees; native is the child itself.
        with contextlib.suppress(OSError):
            child.kill()
        return
    try:
        os.killpg(child.pid, sig)
    except ProcessLookupError:
        pass
    except PermissionError:
        record("observer_error", **fields, error_kind="control", signal=sig)
        # Some macOS tool hosts disallow group signalling but permit the child PID.
        # The direct child remains the sole source of the reported wait status.
        child.send_signal(sig)


def control_closed(control_fd: int) -> threading.Event:
    """Windows: a pipe cannot be polled with select, so a thread reads it and flags EOF."""
    closed = threading.Event()

    def read() -> None:
        try:
            while os.read(control_fd, 1):
                pass
        except OSError:
            pass
        closed.set()

    threading.Thread(target=read, daemon=True).start()
    return closed


def wait_control(child: subprocess.Popen, control_fd: int | None, fields: dict[str, object]) -> int:
    closed = control_closed(control_fd) if WINDOWS and control_fd is not None else None
    while child.poll() is None:
        if closed is not None:
            if closed.wait(0.05):
                record("controller_lost", **fields, reason="controller_lost")
                signal_child(child, signal.SIGTERM, fields)
                break
        elif control_fd is not None:
            readable, _, _ = select.select([control_fd], [], [], 0.05)
            if readable and not os.read(control_fd, 1):
                record("controller_lost", **fields, reason="controller_lost")
                signal_child(child, signal.SIGKILL, fields)
                break
        else:
            time.sleep(0.05)
    return child.wait()


def observed(
    command: list[str],
    role: str,
    *,
    control_fd: int | None = None,
    instance: str | None = None,
    launch: str | None = None,
) -> int:
    identity = uuid.uuid4().hex
    fields: dict[str, object] = {"role": role, "process_id": identity, "observer_pid": os.getpid()}
    if instance:
        fields["instance"] = instance
    if launch:
        fields["launch"] = launch
    env = os.environ.copy()
    if instance:
        env["DOGGIES_DESKTOP_INSTANCE"] = instance
    try:
        child = subprocess.Popen(
            command,
            env=env,
            # Windows monitor: our stdin is the control pipe; the child must not share it.
            stdin=subprocess.DEVNULL if WINDOWS and control_fd == 0 else None,
            start_new_session=not WINDOWS,
            stderr=subprocess.PIPE if role == "tauri" else None,
        )
    except OSError:
        record("observer_error", **fields, error_kind="spawn")
        return 127
    fields["pid"] = child.pid
    record("process_spawn", **fields)

    relay_thread = threading.Thread(target=relay_stderr, args=(child, fields)) if role == "tauri" else None
    if relay_thread:
        relay_thread.start()

    def forward(sig: int, _frame: object) -> None:
        record("observer_signal", **fields, signal=sig)
        signal_child(child, sig, fields)

    old_handlers = {sig: signal.signal(sig, forward) for sig in (signal.SIGINT, signal.SIGTERM)}
    # Windows reports TerminateProcess as a plain exit code; there is no negative (signal) status.
    try:
        code = wait_control(child, control_fd, fields)
        record("process_exit", **fields, code=code if code >= 0 else None, signal=-code if code < 0 else None)
    finally:
        for sig, handler in old_handlers.items():
            signal.signal(sig, handler)
        if relay_thread:
            relay_thread.join()
    return code if code >= 0 else 128 - code


def controlled_runner(command: list[str], role: str) -> int:
    if WINDOWS:
        return controlled_runner_windows(command, role)
    read_fd, write_fd = os.pipe()
    parent = os.getppid()  # cargo may remain as parent rather than exec the runner.
    monitor = subprocess.Popen(
        [sys.executable, str(SCRIPT), "monitor", role, str(read_fd), *command],
        pass_fds=(read_fd,),
        start_new_session=True,
    )
    os.close(read_fd)

    def close_control(_sig: int, _frame: object) -> None:
        nonlocal write_fd
        if write_fd >= 0:
            os.close(write_fd)
            write_fd = -1

    old = {sig: signal.signal(sig, close_control) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        while monitor.poll() is None:
            if os.getppid() != parent:
                close_control(0, None)
            time.sleep(0.05)
        return monitor.wait()
    finally:
        close_control(0, None)
        for sig, handler in old.items():
            signal.signal(sig, handler)


# Windows process creation flags (#2880).
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
SYNCHRONIZE = 0x00100000
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
STILL_ACTIVE = 259


class WindowsProcess:
    """A process handle opened by pid: survives the process so its exit code can still be read."""

    def __init__(self, pid: int) -> None:
        import ctypes

        self.kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        from ctypes import wintypes

        self.kernel32.OpenProcess.restype = wintypes.HANDLE  # the default int would truncate a 64-bit handle
        self.handle = self.kernel32.OpenProcess(SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, False, pid)

    def exit_code(self) -> int | None:
        import ctypes

        if not self.handle:
            return None
        code = ctypes.c_ulong()
        if not self.kernel32.GetExitCodeProcess(self.handle, ctypes.byref(code)) or code.value == STILL_ACTIVE:
            return None
        return code.value

    def close(self) -> None:
        if self.handle:
            self.kernel32.CloseHandle(self.handle)
            self.handle = None


def controlled_runner_windows(command: list[str], role: str) -> int:
    """Control a monitor through the foreground broker for native or a detached pipe for other roles.

    A closed broker connection or control pipe tells the monitor to stop its child and record why.
    """
    if role == "native" and os.environ.get("DOGGIES_DEV_MONITOR_ADDRESS"):
        address = ("127.0.0.1", int(os.environ["DOGGIES_DEV_MONITOR_ADDRESS"]))
        with Client(address, authkey=bytes.fromhex(os.environ["DOGGIES_DEV_MONITOR_KEY"])) as connection:
            connection.send((command, os.getcwd()))
            return connection.recv()

    parent = WindowsProcess(os.getppid())
    fd, pid_file = tempfile.mkstemp(prefix="doggies-dev-monitor-", suffix=".pid")
    os.close(fd)
    try:
        # stdout/stderr stay the console: native's terminal output must never fill a pipe we do not read.
        launcher = subprocess.Popen(
            [sys.executable, str(SCRIPT), "detach", pid_file, "monitor", role, "0", *command],
            stdin=subprocess.PIPE,
            creationflags=CREATE_NEW_PROCESS_GROUP,
        )
        launcher.wait()
        text = Path(pid_file).read_text(encoding="ascii").strip()
    finally:
        with contextlib.suppress(OSError):
            os.unlink(pid_file)
    monitor = WindowsProcess(int(text)) if text.isdigit() else None
    if monitor is None:
        record("observer_error", role=role, error_kind="spawn")

    def close_control(_sig: int = 0, _frame: object = None) -> None:
        with contextlib.suppress(OSError):
            launcher.stdin.close()  # type: ignore[union-attr]

    old = {sig: signal.signal(sig, close_control) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        while monitor is not None and (code := monitor.exit_code()) is None:
            if parent.handle and parent.exit_code() is not None:
                close_control()
            time.sleep(0.05)
        return code if monitor is not None and code is not None else 127
    finally:
        close_control()
        parent.close()
        if monitor is not None:
            monitor.close()
        for sig, handler in old.items():
            signal.signal(sig, handler)


def detach(pid_file: str, args: list[str]) -> int:
    """Start `SCRIPT <args>` outside our process tree, write its pid to `pid_file` and exit (Windows, #2880).

    The child inherits our stdin (the runner's control pipe) and the console. Breaking away from a
    job is refused when the job forbids it; then the child stays in the job (the tree escape still holds).
    """
    command = [sys.executable, str(SCRIPT), *args]
    # stdin is passed explicitly: only redirected standard handles are inherited (the control pipe).
    try:
        child = subprocess.Popen(
            command, stdin=sys.stdin, creationflags=CREATE_NEW_PROCESS_GROUP | CREATE_BREAKAWAY_FROM_JOB
        )
    except OSError:
        child = subprocess.Popen(command, stdin=sys.stdin, creationflags=CREATE_NEW_PROCESS_GROUP)
    Path(pid_file).write_text(str(child.pid), encoding="ascii")
    return 0


def serve_windows_monitor(connection, stopping):
    child = None
    try:
        command, cwd = connection.recv()
        child = subprocess.Popen(
            [sys.executable, str(SCRIPT), "monitor", "native", "0", *command], stdin=subprocess.PIPE, cwd=cwd
        )
        while child.poll() is None:
            if stopping.is_set():
                break
            if connection.poll(0.05):
                try:
                    connection.recv()
                except (EOFError, OSError):
                    pass
                break
        if child.poll() is None:
            child.stdin.close()
        code = child.wait()
        with contextlib.suppress(EOFError, OSError):
            connection.send(code)
    except (EOFError, OSError):
        record("observer_error", role="native", error_kind="control")
    finally:
        if child is not None and child.poll() is None:
            child.stdin.close()
            child.wait()
        connection.close()


@contextlib.contextmanager
def windows_monitor_broker():
    """Launch native monitors outside Cargo's job; each runner owns one connection."""
    listener = Listener(("127.0.0.1", 0), authkey=bytes.fromhex(os.environ["DOGGIES_DEV_MONITOR_KEY"]))
    os.environ["DOGGIES_DEV_MONITOR_ADDRESS"] = str(listener.address[1])
    handlers: list[threading.Thread] = []
    stopping = threading.Event()

    def accept():
        while not stopping.is_set():
            try:
                connection = listener.accept()
            except (OSError, EOFError):
                continue
            if stopping.is_set():
                connection.close()
                break
            handler = threading.Thread(target=serve_windows_monitor, args=(connection, stopping))
            handlers.append(handler)
            handler.start()

    thread = threading.Thread(target=accept, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stopping.set()
        with contextlib.suppress(OSError, EOFError):
            Client(listener.address, authkey=bytes.fromhex(os.environ["DOGGIES_DEV_MONITOR_KEY"])).close()
        thread.join()
        listener.close()
        for handler in handlers:
            handler.join()
        os.environ.pop("DOGGIES_DEV_MONITOR_ADDRESS", None)
        os.environ.pop("DOGGIES_DEV_MONITOR_KEY", None)


def native_command(args: list[str]) -> list[str]:
    """`--app-shell <binary> ...` runs the binary from inside the regenerated .app shell."""
    if args[:1] == ["--app-shell"]:
        return [str(app_shell(Path(args[1]))), *args[2:]]
    return args


def windows_cargo_job() -> None:
    """Bind this runner and its children to a job closed when the runner exits.

    The handle deliberately stays open until process exit: closing it while this runner
    belongs to the job would terminate the runner before it can return cargo's status.
    """
    import ctypes
    from ctypes import wintypes

    class BasicLimits(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong),
            ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class IoCounters(ctypes.Structure):
        _fields_ = [
            (name, ctypes.c_ulonglong)
            for name in (
                "ReadOperationCount",
                "WriteOperationCount",
                "OtherOperationCount",
                "ReadTransferCount",
                "WriteTransferCount",
                "OtherTransferCount",
            )
        ]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", BasicLimits),
            ("IoInfo", IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    job = kernel.CreateJobObjectW(None, None)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())  # type: ignore[attr-defined]
    limits = ExtendedLimits()
    limits.BasicLimitInformation.LimitFlags = 0x2000  # KILL_ON_JOB_CLOSE
    if not kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
        error = ctypes.get_last_error()
        kernel.CloseHandle(job)
        raise ctypes.WinError(error)  # type: ignore[attr-defined]
    if not kernel.AssignProcessToJobObject(job, kernel.GetCurrentProcess()):
        error = ctypes.get_last_error()
        kernel.CloseHandle(job)
        raise ctypes.WinError(error)  # type: ignore[attr-defined]


def exec_cargo(args: list[str]) -> int:
    triple = subprocess.check_output(["rustc", "--print", "host-tuple"], text=True).strip()
    runner = [sys.executable, str(SCRIPT), "native-runner"]
    if sys.platform == "darwin":
        runner.append("--app-shell")
    # TOML array handles spaces in interpreter/repo paths without shell parsing.
    config = f"target.{triple}.runner=" + json.dumps(runner)
    argv = ["cargo", "--config", config, *args]
    if WINDOWS:
        # No exec on Windows: os.exec* would end this process while cargo runs, and Tauri would
        # see the "runner" finish at once. Wait for cargo and pass its status through.
        windows_cargo_job()
        return subprocess.call(argv)
    os.execvp("cargo", argv)
    return 127


def monitor(args: list[str]) -> int:
    role = args.pop(0)
    fd = int(args.pop(0))
    if role != "native":
        return observed(args, role, control_fd=fd)
    # A later watcher relaunch cannot overlap earlier native cleanup.
    with locked(Path(os.environ["DOGGIES_DEV_CONTROL_DIR"]) / "native.lock"):
        if not WINDOWS:
            readable, _, _ = select.select([fd], [], [], 0)
            if readable and not os.read(fd, 1):
                return 130
        # Same vocabulary as the native `notification` record: doctor can tell
        # whether the OS saw a bundle before any notification was attempted.
        launch = "app_bundle" if "/Contents/MacOS/" in args[0] else "unbundled"
        return observed(args, role, control_fd=fd, instance=uuid.uuid4().hex, launch=launch)


def windows_runner() -> dict[str, str]:
    """A .py file is not executable on Windows, so Tauri runs this interpreter on a stub named `run`.

    Tauri puts `run` right after the runner's cmd and appends its object-form `args` after that
    (#2959), so python takes `run` as its script: the stub, found through the runner's cwd. A .cmd
    wrapper would make cmd.exe Tauri's direct child, the only process Tauri's rebuild kills, and
    leave this script running.
    """
    return {"cmd": sys.executable, "cwd": str(SCRIPT.parent / "desktop-dev-runner")}


def launch(args: list[str]) -> int:
    config = json.loads(args[1]) if args[:1] == ["--config"] else {}
    build = config.setdefault("build", {})
    # Preserve the existing dev port flags, wrapping only the executable.
    vite = build.get("beforeDevCommand", "npm run dev").removeprefix("npm run dev").strip()
    if vite.startswith("-- "):
        vite = vite[3:]
    before = [sys.executable, str(SCRIPT), "vite", *shlex.split(vite)]
    # Tauri runs beforeDevCommand through `cmd /C` on Windows: POSIX quoting would break paths.
    build["beforeDevCommand"] = subprocess.list2cmdline(before) if WINDOWS else shlex.join(before)
    os.environ["DOGGIES_DEV_LAUNCHER"] = uuid.uuid4().hex
    with tempfile.TemporaryDirectory(prefix="doggies-desktop-dev-") as directory:
        os.environ["DOGGIES_DEV_CONTROL_DIR"] = directory
        build["runner"] = windows_runner() if WINDOWS else str(SCRIPT)
        record("process_spawn", role="launcher", process_id=os.environ["DOGGIES_DEV_LAUNCHER"], pid=os.getpid())
        if WINDOWS:
            os.environ["DOGGIES_DEV_MONITOR_KEY"] = os.urandom(32).hex()
        broker = windows_monitor_broker() if WINDOWS else contextlib.nullcontext()
        with broker:
            code = observed(
                [
                    "node",
                    "node_modules/@tauri-apps/cli/tauri.js",
                    "dev",
                    "-c",
                    "src-tauri/tauri.local-dev.conf.json",
                    "-c",
                    json.dumps(config, sort_keys=WINDOWS),
                ],
                "tauri",
            )
        # Wait for outstanding native cleanup before removing its lock directory.
        with locked(Path(directory) / "native.lock"):
            pass
        record(
            "process_exit",
            role="launcher",
            process_id=os.environ["DOGGIES_DEV_LAUNCHER"],
            pid=os.getpid(),
            code=code,
        )
        return code


def main(args: list[str]) -> int:
    mode, *args = args
    if mode in {"run", "build"}:
        args = [mode, *args]
        mode = "cargo"
    if mode == "detach":
        return detach(args[0], args[1:])
    if mode == "monitor":
        return monitor(args)
    if mode == "native-runner":
        return controlled_runner(native_command(args), "native")
    if mode == "cargo":
        return exec_cargo(args)
    if mode == "vite":
        return controlled_runner(["node", "node_modules/vite/bin/vite.js", *args], "vite")
    if mode == "launch":
        return launch(args)
    raise ValueError("unsupported observer mode")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
