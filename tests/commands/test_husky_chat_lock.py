"""Real process exclusion, crash recovery and path safety for #1928."""

from __future__ import annotations

import multiprocessing
import os
from pathlib import Path

import pytest

from doggies.commands import session_lock
from doggies.commands.session_lock import acquire_session_lock, SessionBusy, SessionLockError

KEY = "sk1-" + "a" * 32
OTHER = "sk1-" + "b" * 32


def local_area() -> Path:
    from doggies.commands import session_lock

    return session_lock._local_area_root()


def identity(project: Path) -> str:
    """project の実体の名前（Windows のみ）。開いた project のハンドルはすぐ閉じる。"""
    from doggies.commands import session_lock

    fd, name = session_lock._project_identity(project)
    os.close(fd)
    return name


def lock_dir(project: Path) -> Path:
    """Husky の会話のロックの置き場。Windows では利用者の端末内の領域（#201）、他では project の中。"""
    if os.name == "nt":
        return local_area() / "doggies" / "session-locks" / identity(project) / "husky"
    return project / session_lock._SESSION_KINDS["husky"][1]


def _holder(directory, key, pipe):
    try:
        lock = acquire_session_lock(Path(directory), key, dog="husky")
        with lock:
            pipe.send("acquired")
            pipe.recv()
        pipe.send("released")
    except Exception as exc:
        pipe.send(type(exc).__name__)
    finally:
        pipe.close()


@pytest.fixture
def holder(tmp_path):
    children = []

    def start(key=KEY):
        context = multiprocessing.get_context("spawn")
        parent, child = context.Pipe()
        process = context.Process(target=_holder, args=(str(tmp_path), key, child))
        process.start()
        child.close()
        children.append((process, parent))
        assert parent.poll(15), "holder failed to respond"
        return process, parent, parent.recv()

    yield start
    for process, pipe in children:
        if process.is_alive():
            process.terminate()
        process.join(15)
        pipe.close()
        assert not process.is_alive()


def test_real_process_same_key_busy_different_key_parallel(tmp_path, holder):
    process, pipe, result = holder()
    assert result == "acquired"
    with pytest.raises(SessionBusy):
        acquire_session_lock(tmp_path, KEY, dog="husky")
    with acquire_session_lock(tmp_path, OTHER, dog="husky"):
        pass
    pipe.send("release")
    assert pipe.poll(15)
    assert pipe.recv() == "released"
    process.join(15)
    with acquire_session_lock(tmp_path, KEY, dog="husky"):
        pass


def test_holder_crash_releases_os_lock_without_removing_file(tmp_path, holder):
    process, _, result = holder()
    assert result == "acquired"
    entry = lock_dir(tmp_path) / f"{KEY}.lock"
    before = entry.stat().st_ino
    process.terminate()
    process.join(15)
    assert not process.is_alive()
    with acquire_session_lock(tmp_path, KEY, dog="husky"):
        assert entry.stat().st_ino == before
    assert entry.exists()


def test_old_handle_double_release_does_not_release_new_owner(tmp_path, holder):
    old = acquire_session_lock(tmp_path, KEY, dog="husky")
    old.release()
    new = acquire_session_lock(tmp_path, KEY, dog="husky")
    try:
        old.release()
        _, _, result = holder()
        assert result == "SessionBusy"
    finally:
        new.release()


@pytest.mark.parametrize("key", ["", "../x", KEY.upper(), KEY + ".", KEY + " ", KEY + ":stream", "sk1-0"])
def test_alias_or_invalid_key_has_no_filesystem_side_effect(tmp_path, key):
    with pytest.raises(SessionLockError, match="invalid_session_key"):
        acquire_session_lock(tmp_path, key, dog="husky")
    assert list(tmp_path.iterdir()) == []


def test_lock_hardlink_refused(tmp_path):
    with acquire_session_lock(tmp_path, KEY, dog="husky"):
        pass
    path = lock_dir(tmp_path) / f"{KEY}.lock"
    os.link(path, path.parent / "alias")
    with pytest.raises(SessionLockError, match="aliased_lock_entry"):
        acquire_session_lock(tmp_path, KEY, dog="husky")


def test_directory_as_lock_refused(tmp_path):
    directory = lock_dir(tmp_path)
    directory.mkdir(parents=True)
    (directory / f"{KEY}.lock").mkdir()
    with pytest.raises(SessionLockError):
        acquire_session_lock(tmp_path, KEY, dog="husky")


def test_reparse_directory_refused(tmp_path, monkeypatch):
    outside = tmp_path / "outside"
    outside.mkdir()
    if os.name == "nt":
        from doggies.commands import session_lock

        (tmp_path / "local").mkdir()
        monkeypatch.setattr(session_lock, "_local_app_data", lambda: str(tmp_path / "local"))
    # Windows では置き場の最上位（端末内の領域の doggies）、他では project の .doggies をリンクにする。
    link = local_area() / "doggies" if os.name == "nt" else tmp_path / ".doggies"
    if os.name == "nt":
        # Junction creation needs no elevated symlink privilege. No deletion or
        # moving is delegated to another shell; pytest owns the fixture tree.
        import subprocess

        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], check=True, capture_output=True)
    else:
        link.symlink_to(outside, target_is_directory=True)
    with pytest.raises(SessionLockError):
        acquire_session_lock(tmp_path, KEY, dog="husky")
    assert list(outside.iterdir()) == []


def test_open_io_failure_is_fail_closed(tmp_path, monkeypatch):
    from doggies.commands import session_lock

    def deny(*args, **kwargs):
        raise PermissionError("denied")

    monkeypatch.setattr(session_lock, "_windows_open" if os.name == "nt" else "pinned_directory", deny)
    with pytest.raises(SessionLockError):
        acquire_session_lock(tmp_path, KEY, dog="husky")


@pytest.mark.skipif(os.name != "nt", reason="Windows directory handle sharing contract")
def test_windows_directory_cannot_be_replaced_while_lock_is_owned(tmp_path):
    with acquire_session_lock(tmp_path, KEY, dog="husky"):
        with pytest.raises(PermissionError):
            lock_dir(tmp_path).rename(lock_dir(tmp_path).parent / "moved-locks")


def test_failure_diagnostics_distinguish_open_denied_from_contention(tmp_path, monkeypatch):
    from doggies.commands import session_lock
    from doggies.services.runlog import RunLog

    def deny(*args, **kwargs):
        raise PermissionError(13, "denied")

    with RunLog(cwd=tmp_path, dog="husky", run_kind="lock-test") as log:
        monkeypatch.setattr(session_lock, "_windows_open" if os.name == "nt" else "pinned_directory", deny)
        # Windows は先に project の実体を引くので、その名前で断る（#201）。
        expected = "project_identity_unavailable" if os.name == "nt" else "lock_io_failure"
        with pytest.raises(SessionLockError, match=expected):
            acquire_session_lock(tmp_path, KEY, dog="husky")
    events = (log.dir / "events.jsonl").read_text(encoding="utf-8")
    assert "lock_refused" in events and "PermissionError" in events


def _pin_events(log_dir: Path) -> list[dict]:
    import json

    events = (log_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()
    payloads = [json.loads(line).get("payload", {}) for line in events if line.strip()]
    return [p for p in payloads if p.get("reason") == "directory_pin_refused"]


def test_pinned_directory_never_opens_above_project_root(tmp_path, monkeypatch):
    """#2145: confined ``husky chat`` gets metadata-only ancestors (#1544), so the chain must start at root."""
    from doggies.commands import session_lock

    opened: list[Path] = []
    if os.name == "nt":
        original = session_lock._windows_open

        def record(path, **kwargs):
            opened.append(Path(path))
            return original(path, **kwargs)

        monkeypatch.setattr(session_lock, "_windows_open", record)
    else:
        original_open = os.open

        def record(path, flags, *args, **kwargs):
            if kwargs.get("dir_fd") is None:
                opened.append(Path(path))
            return original_open(path, flags, *args, **kwargs)

        monkeypatch.setattr(os, "open", record)

    with acquire_session_lock(tmp_path, KEY, dog="husky"):
        pass
    root = Path(os.path.abspath(tmp_path))
    # Windows の置き場は端末内の領域（#201）。その下だけを開く。
    roots = [root, Path(os.path.abspath(local_area()))] if os.name == "nt" else [root]
    assert opened, "nothing was opened by absolute path (the root must be)"
    above = [p for p in opened if not any(p == r or r in p.parents for r in roots)]
    assert above == [], f"opened above the project root: {above}"


def test_symlinked_project_root_refused(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "linked-project"
    if os.name == "nt":
        import subprocess

        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(real)], check=True, capture_output=True)
    else:
        link.symlink_to(real, target_is_directory=True)
    with pytest.raises(SessionLockError):
        acquire_session_lock(link, KEY, dog="husky")
    assert list(real.iterdir()) == []


def test_directory_pin_refusal_names_path_and_operation(tmp_path, monkeypatch):
    """#2145 (C): a refused directory is recorded by name, so ``doctor`` can reach the deny from the log."""
    from doggies.commands import session_lock
    from doggies.services.runlog import RunLog

    if os.name == "nt":
        original = session_lock._windows_open

        def deny(path, **kwargs):
            if Path(path).name == "session-locks":
                raise PermissionError(1, "Operation not permitted", str(path))
            return original(path, **kwargs)

        monkeypatch.setattr(session_lock, "_windows_open", deny)
    else:
        original_open = os.open

        def deny(path, flags, *args, **kwargs):
            if kwargs.get("dir_fd") is not None and path == "chat":
                raise PermissionError(1, "Operation not permitted", path)
            return original_open(path, flags, *args, **kwargs)

        monkeypatch.setattr(os, "open", deny)

    with RunLog(cwd=tmp_path, dog="husky", run_kind="lock-test") as log:
        with pytest.raises(SessionLockError, match="lock_io_failure:PermissionError"):
            acquire_session_lock(tmp_path, KEY, dog="husky")
    refused = _pin_events(log.dir)
    assert len(refused) == 1, refused
    assert refused[0]["operation"] == "open_directory"
    # Windows は端末内の領域からの相対名（#201）。
    expected = Path("doggies") / "session-locks" if os.name == "nt" else Path(".doggies") / "chat"
    assert refused[0]["path"] == str(expected)
    assert refused[0]["error_type"] == "PermissionError"
    assert refused[0]["errno"] == 1
