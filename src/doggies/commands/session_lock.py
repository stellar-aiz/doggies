"""Shared session exclusion using persistent OS-owned locks (#1928).

Acquisition is nonblocking and fail-closed. Lock files are never removed or
replaced; neither PID nor RunLog identity grants ownership. Keep the returned
handle alive through the last session mutation. Different conversation keys
never exclude each other. No project or file lock exists.

Windows pins every directory from the project root down with handles denying
delete sharing, then opens the actual lock entry with OPEN_REPARSE_POINT and
verifies its attributes. POSIX opens the project root, walks the relative
chain with openat/O_NOFOLLOW and opens the entry relative to the held
directory. Nothing above the project root is ever opened: under confinement
the ancestors are metadata-only (#1544 / #2145). No new dependency or shared
lock service is involved.

On Windows every lock (Husky's conversations, #201; Doberman's conversations, proposal, context
and patrol, #204; meetings, #203) lives in the user's local area
(``<Local AppData>\\doggies\\session-locks``), not in the project: a sync client (Box Drive) keeps failing
to upload a held lock file (#201). The local area is the Local AppData known folder as the shell
resolves it for the OS user, never the ``LOCALAPPDATA`` variable: two processes of one user with
different environments still meet at one lock. The folder is named by the project's real
location as the OS reports it for the open project root, so the same project reached through
another drive letter maps to the same lock. That project root handle (no delete sharing) is held
until release, so the project and its ancestors cannot be renamed under a held lock and every
other process reaches the same name. The chain is pinned from the local area root down; the
project is not written. Exclusion holds for one machine and one OS user only. If the area or the
project's identity cannot be resolved the lock is refused, never moved back into the project.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import os
import re
import stat
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import NamedTuple

from doggies.paths import is_reparse_stat
from doggies.services.runlog import current_runlog

SESSION_KEY_RE = re.compile(r"sk1-[0-9a-f]{32}\Z")


class SessionLockError(RuntimeError):
    """The requested authority could not be acquired safely."""


class SessionBusy(SessionLockError):
    """Another OS handle owns this session lock."""


def _diagnostic(
    reason: str, name: str, exc: BaseException | None = None, *, location: str = "project", cause: str | None = None
) -> None:
    log = current_runlog()
    if log is not None:
        log.event_sync(
            "resource",
            stage="session",
            component="session_lock",
            reason=reason,
            lock_name=name,
            # ``project`` = under the project, ``local_area`` = the user's local area (#201).
            location=location,
            # Why the local area was not used: ``local_area_unavailable`` / ``project_identity_unavailable``.
            cause=cause,
            error_type=type(exc).__name__ if exc else None,
            errno=getattr(exc, "errno", None),
            winerror=getattr(exc, "winerror", None),
        )


def validate_session_key(value: object) -> str:
    if not isinstance(value, str) or not SESSION_KEY_RE.fullmatch(value):
        raise SessionLockError("invalid_session_key")
    return value


def _component(value: str) -> None:
    if value in ("", ".", "..") or value.endswith((".", " ")) or ":" in value:
        raise SessionLockError("path_alias")


def _windows_open(path: Path, *, directory: bool, create: bool = True) -> int:
    """Return a CRT fd owning a verified native, non-reparse handle."""
    if os.name != "nt":
        raise SessionLockError("unsupported_windows_handle")
    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    allow_create = create
    create_file = kernel.CreateFileW
    create_file.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    create_file.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    close.restype = wintypes.BOOL
    # FILE_SHARE_READ | FILE_SHARE_WRITE, deliberately no FILE_SHARE_DELETE.
    handle = create_file(
        str(path),
        0x80000000 if directory else 0xC0000000,
        3,
        None,
        3 if directory or not allow_create else 4,
        0x00200000 | (0x02000000 if directory else 0),
        None,
    )
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY if directory else os.O_RDWR)
    except BaseException:
        close(handle)
        raise
    try:
        info = os.fstat(fd)
        if getattr(info, "st_file_attributes", 0) & 0x400:
            raise SessionLockError("reparse_entry")
        if directory != stat.S_ISDIR(info.st_mode):
            raise SessionLockError("unexpected_entry_type")
        if not directory and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
            raise SessionLockError("aliased_lock_entry")
        return fd
    except BaseException:
        os.close(fd)
        raise


def _pin_refused(operation: str, root: Path, target: Path, exc: OSError) -> None:
    """Name the refused directory operation before the OSError propagates (#2145).

    ``FileNotFoundError`` is an expected absence for non-creating callers
    (``read_document`` → ``None``), not a
    refusal, so it is not recorded. Everything else (EPERM from a sandbox
    profile, ELOOP from an alias, EACCES) is what ``doctor`` needs to see by
    name: which path, which operation, which errno. The path is project
    relative, so no tenant path leaks into the RunLog.
    """
    if isinstance(exc, FileNotFoundError):
        return
    log = current_runlog()
    if log is not None:
        try:
            shown = str(target.relative_to(root)) if target != root else "."
        except ValueError:  # pragma: no cover - target is always root or below
            shown = "?"
        log.event_sync(
            "resource",
            stage="session",
            component="session_lock",
            reason="directory_pin_refused",
            operation=operation,
            path=shown,
            error_type=type(exc).__name__,
            errno=exc.errno,
            winerror=getattr(exc, "winerror", None),
        )


@contextlib.contextmanager
def pinned_directory(project_dir: Path, relative: Path, *, create: bool = False) -> Iterator[tuple[Path, int]]:
    """Hold the verified directory chain for a Doberman file operation.

    The caller uses the returned dir_fd for POSIX operations; Windows must use
    the path while this context holds the project root and every directory
    below it against rename/replacement. Reject aliases rather than silently
    following a linked project or subroot.

    The chain starts **at the project root**, never above it (#2145). A confined
    ``doberman chat`` runs under a profile that grants ancestors of the project
    ``file-read-metadata`` only (#1544: siblings must not even see names), so
    ``open(O_DIRECTORY)`` on ``/Users`` is EPERM there while ``stat`` succeeds.
    Pinning ancestors bought nothing under confinement anyway: the root itself
    is what the grant fixes. The root is opened with ``O_NOFOLLOW`` (POSIX) /
    ``OPEN_REPARSE_POINT`` (Windows) so a linked project root is still refused.
    """
    if relative.is_absolute() or any(p in (".", "..") for p in relative.parts):
        raise SessionLockError("invalid_relative_root")
    root = Path(os.path.abspath(project_dir))
    handles: list[int] = []
    try:
        if os.name not in ("nt", "posix"):
            raise SessionLockError("unsupported_lock_platform")
        current = root
        fd = _open_pinned(root, current, None, None)
        handles.append(fd)
        for part in relative.parts:
            _component(part)
            current /= part
            if create:
                _mkdir_pinned(root, current, part, fd)
            fd = _open_pinned(root, current, part, fd)
            handles.append(fd)
        yield current, fd
    finally:
        for fd in reversed(handles):
            os.close(fd)


def _open_pinned(root: Path, current: Path, part: str | None, dir_fd: int | None) -> int:
    """Open one directory of the chain; ``part is None`` opens the project root itself."""
    try:
        if os.name == "nt":
            return _windows_open(current, directory=True)
        if part is None:
            return os.open(current, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        return os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dir_fd)
    except OSError as exc:
        _pin_refused("open_directory", root, current, exc)
        raise


def _mkdir_pinned(root: Path, current: Path, part: str, dir_fd: int) -> None:
    try:
        if os.name == "nt":
            current.mkdir()
        else:
            os.mkdir(part, mode=0o700, dir_fd=dir_fd)
    except FileExistsError:
        pass
    except OSError as exc:
        _pin_refused("mkdir", root, current, exc)
        raise


class PinnedTreeLinked(SessionLockError):
    """消すフォルダの中に reparse point（リンク・ジャンクション）があった。たどらず、そこで止めた。"""

    def __init__(self) -> None:
        super().__init__("linked_entry")


class PinnedTreeRemoveFailed(SessionLockError):
    """OS が削除を拒んだ。落ちた段階（``chmod`` / ``unlink`` / ``rmdir``）・パス・元の ``OSError`` を持つ。"""

    def __init__(self, stage: str, path: Path, cause: OSError) -> None:
        super().__init__(stage)
        self.stage, self.path, self.cause = stage, path, cause


def _clear_read_only(path: Path, info: os.stat_result) -> None:
    # Codex の plugin 取得の git の object（#3325）や、同期クライアントが付けたフォルダ（#39・#42）は、
    # 読み取り専用の属性を外さないと消せない。呼ぶ前に lstat でリンクではないことを確かめておく。
    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_READONLY:
        os.chmod(path, stat.S_IWRITE)


def _staged(stage: str, path: Path, action: Callable[[], None]) -> None:
    try:
        action()
    except OSError as exc:
        raise PinnedTreeRemoveFailed(stage, path, exc) from exc


def remove_pinned_tree(root: Path, relative: Path) -> None:
    """Windows: ``root / relative`` を、フォルダごとに固定しながら中身ごと消す（Husky と Doberman が共有）。

    reparse point を見つけたら ``PinnedTreeLinked`` で止め、たどらない。読み取り専用の属性は、リンクでは
    ないと ``lstat`` で確かめた後にだけ外す。OS の拒否は ``PinnedTreeRemoveFailed`` にして投げる。
    失敗の名前の付け方は呼び手（各犬）が決める。
    """
    with pinned_directory(root, relative) as (folder, _fd):
        for entry in folder.iterdir():
            info = entry.lstat()
            if is_reparse_stat(info):
                raise PinnedTreeLinked()
            _staged("chmod", entry, lambda entry=entry, info=info: _clear_read_only(entry, info))
            if stat.S_ISDIR(info.st_mode):
                remove_pinned_tree(root, relative / entry.name)
            else:
                _staged("unlink", entry, entry.unlink)
    target = root / relative
    info = target.lstat()
    if is_reparse_stat(info):
        raise PinnedTreeLinked()
    _staged("chmod", target, lambda: _clear_read_only(target, info))
    _staged("rmdir", target, target.rmdir)


class SessionLock:
    """Opaque lock owner. Releasing an already released handle is harmless."""

    def __init__(self, fd: int, directories: contextlib.ExitStack, name: str, location: str = "project") -> None:
        self._fd: int | None = fd
        self._directories = directories
        self._name = name
        self._location = location

    def release(self) -> None:
        fd, self._fd = self._fd, None
        if fd is None:
            return
        try:
            # Closing the unique owner fd unlocks on both supported platforms.
            os.close(fd)
        finally:
            self._directories.close()
            _diagnostic("lock_released", self._name, location=self._location)

    def __enter__(self) -> SessionLock:
        return self

    def __exit__(self, *exc: object) -> None:
        self.release()


def _acquire(project_dir: Path, name: str, lock_reldir: Path, *, location: str = "project") -> SessionLock:
    stack = contextlib.ExitStack()
    fd: int | None = None
    try:
        directory, dir_fd = stack.enter_context(pinned_directory(project_dir, lock_reldir, create=True))
        if os.name == "nt":
            import msvcrt

            fd = _windows_open(directory / name, directory=False, create=True)
            # Windows byte-range locks may cover bytes beyond EOF; no write is
            # needed, even for a newly created empty persistent lock file.
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                if exc.errno in (errno.EAGAIN, errno.EACCES):
                    raise SessionBusy("lock_busy_or_access_denied") from exc
                raise
        else:
            import fcntl

            flags = os.O_RDWR | os.O_NOFOLLOW | os.O_CREAT
            try:
                fd = os.open(name, flags, 0o600, dir_fd=dir_fd)
            except FileNotFoundError:
                # macOS: two processes creating the same entry with openat(O_CREAT | O_NOFOLLOW)
                # at once can make the loser's lookup fail with ENOENT instead of opening the
                # file the winner just created (measured 2026-11-01, #2893). The entry exists
                # now, so one more open suffices; a second ENOENT is a real failure.
                fd = os.open(name, flags, 0o600, dir_fd=dir_fd)
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise SessionLockError("aliased_lock_entry")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise SessionBusy("lock_busy") from exc
        _diagnostic("lock_acquired", name, location=location)
        return SessionLock(fd, stack, name, location)
    except BaseException as exc:
        if fd is not None:
            os.close(fd)
        stack.close()
        _diagnostic("lock_refused", name, exc.__cause__ or exc, location=location)
        if isinstance(exc, OSError):
            raise SessionLockError(f"lock_io_failure:{type(exc).__name__}") from exc
        raise


# kind of lock -> (key pattern, lock directory, local area folder). One row is one kind of lock
# (#204), so a caller names only its kind and its key; a key that does not match its pattern is
# refused before any directory is opened. Conversations (husky / doberman) are keyed by ``sk1-…``;
# shepherd keys a recording session by its ``session_ts`` (#2893); Doberman's context and patrol
# locks have one fixed key each.
# 会話のロックの置き場 ``session-locks/`` は、会話の名前を chat にした後も変えない（#3461。保存先と同じ扱い）。
# The third column: on Windows the lock lives in this folder of the user's local area instead
# (#201, #204, #203). Only ``_lock_place`` reads the second and third columns.
_SESSION_KINDS: dict[str, tuple[re.Pattern[str], Path, str]] = {
    "husky": (SESSION_KEY_RE, Path(".doggies/chat/husky/session-locks"), "husky"),
    "doberman": (SESSION_KEY_RE, Path(".doggies/chat/doberman/session-locks"), "doberman"),
    "doberman-context": (re.compile(r"context-files\Z"), Path(".doggies/chat/doberman/session-locks"), "doberman"),
    "doberman-patrol": (re.compile(r"patrol\Z"), Path(".doggies/doberman"), "doberman"),
    "shepherd": (re.compile(r"[0-9]{8}-[0-9]{6}\Z"), Path(".doggies/shepherd/session-locks"), "shepherd"),
    # Chat mentions (#177): one per mention (``sk1-…``) and one watch per project (``watch``). Not a dog.
    "react": (re.compile(r"sk1-[0-9a-f]{32}\Z|watch\Z"), Path(".doggies/react/session-locks"), "react"),
}


_LOCAL_AREA_RELDIR = Path("doggies") / "session-locks"


def _uses_local_area() -> bool:
    return os.name == "nt"


# FOLDERID_LocalAppData
_LOCAL_APP_DATA_ID = "F1B32785-6FBA-4FCF-9D55-7B8E7F157091"


def _local_app_data() -> str:
    """The Local AppData known folder of this OS user, as the shell resolves it (#201).

    Not ``os.environ["LOCALAPPDATA"]``: a process started with another value would
    otherwise reach another lock for the same conversation. The process token is passed
    explicitly: with no token the shell expands ``%USERPROFILE%`` from the process
    environment (measured on Windows CI), with one it uses the user's own profile.
    Tests point this at a temporary folder (``tests/conftest.py`` and ``tests/_site``).
    """
    if os.name != "nt":
        raise SessionLockError("unsupported_windows_handle")
    import ctypes
    import uuid
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    ole = ctypes.WinDLL("ole32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    open_token = advapi.OpenProcessToken
    open_token.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    open_token.restype = wintypes.BOOL
    get_path = shell.SHGetKnownFolderPath
    get_path.argtypes = [ctypes.c_char_p, wintypes.DWORD, wintypes.HANDLE, ctypes.POINTER(ctypes.c_void_p)]
    get_path.restype = ctypes.c_long
    ole.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    ole.CoTaskMemFree.restype = None
    token = wintypes.HANDLE()
    # TOKEN_QUERY | TOKEN_IMPERSONATE
    if not open_token(kernel.GetCurrentProcess(), 0x0008 | 0x0004, ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    buffer = ctypes.c_void_p()
    try:
        result = get_path(uuid.UUID(_LOCAL_APP_DATA_ID).bytes_le, 0, token, ctypes.byref(buffer))
        if result != 0:
            # An HRESULT; kept signed so that it fits ``winerror``.
            raise OSError(None, "SHGetKnownFolderPath failed", None, result)
        return ctypes.wstring_at(buffer.value) if buffer.value else ""
    finally:
        ole.CoTaskMemFree(buffer)
        kernel.CloseHandle(token)


def _local_area_root() -> Path:
    """The user's local area: per user, per machine and not synced. Unknown or relative is refused."""
    try:
        value = _local_app_data()
    except OSError as exc:
        raise SessionLockError("local_area_unavailable") from exc
    if not value or not os.path.isabs(value):
        raise SessionLockError("local_area_unavailable")
    return Path(value)


def _final_path(fd: int) -> str:
    """The path Windows reports for an open handle (subst / mapped drive letters and short names resolved)."""
    if os.name != "nt":
        raise SessionLockError("unsupported_windows_handle")
    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    get_final = kernel.GetFinalPathNameByHandleW
    get_final.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
    get_final.restype = wintypes.DWORD
    handle = msvcrt.get_osfhandle(fd)
    size = 512
    while True:
        buffer = ctypes.create_unicode_buffer(size)
        # FILE_NAME_NORMALIZED | VOLUME_NAME_DOS
        length = get_final(handle, buffer, size, 0)
        if length == 0:
            raise ctypes.WinError(ctypes.get_last_error())
        if length < size:
            return buffer.value
        size = length + 1


def _project_identity(project_dir: Path) -> tuple[int, str]:
    """Name the project by its real location, not by the spelling it was opened with (#201).

    The project root is opened like the pinned chain (a linked root is refused) and the OS
    reports where the handle points. Case is folded as Windows does. Hashed so that no
    tenant path is written into the folder name. Returns the open root handle with the
    name: whoever holds the lock keeps it (no delete sharing), so the project cannot be
    renamed to another name while the lock is held.
    """
    fd = _windows_open(Path(os.path.abspath(project_dir)), directory=True)
    try:
        final = _final_path(fd)
    except BaseException:
        os.close(fd)
        raise
    return fd, hashlib.sha256(os.path.normcase(final).encode("utf-8")).hexdigest()[:32]


class _LockPlace(NamedTuple):
    """Where one lock lives: the chain is pinned from ``root`` down through ``reldir``."""

    root: Path
    reldir: Path
    location: str
    # Local area only: the open project root, owned by the caller (closed on release).
    project_fd: int | None = None


def _lock_place(project_dir: Path, dog: str, name: str) -> _LockPlace:
    """The one place that decides where ``dog``'s lock lives (#201).

    Acquiring and checking existence both go through here, so switching a row of
    ``_SESSION_KINDS`` to the local area moves every reader of that lock at once.
    If the local area or the project's identity cannot be resolved the lock is
    refused, never moved back into the project. Nothing is created here. The caller
    owns ``project_fd`` and must close it.
    """
    _pattern, lock_reldir, local_folder = _SESSION_KINDS[dog]
    if not _uses_local_area():
        return _LockPlace(Path(project_dir), lock_reldir, "project")
    try:
        root = _local_area_root()
        project_fd, identity = _project_identity(project_dir)
    except (SessionLockError, OSError) as exc:
        refusal = exc if isinstance(exc, SessionLockError) else SessionLockError("project_identity_unavailable")
        # The OS reason (``winerror``) of an unavailable known folder is on ``__cause__``.
        _diagnostic("lock_refused", name, exc.__cause__ or exc, location="local_area", cause=str(refusal))
        if refusal is exc:
            raise
        raise refusal from exc
    return _LockPlace(root, _LOCAL_AREA_RELDIR / identity / local_folder, "local_area", project_fd)


def _validated(dog: str, session_key: object) -> str:
    """The lock file name for ``session_key``, refused before any directory is opened."""
    kind = _SESSION_KINDS.get(dog)
    if kind is None:
        raise SessionLockError("invalid_session_dog")
    if not isinstance(session_key, str) or not kind[0].fullmatch(session_key):
        raise SessionLockError("invalid_session_key")
    return f"{session_key}.lock"


def acquire_session_lock(project_dir: Path, session_key: str, *, dog: str) -> SessionLock:
    name = _validated(dog, session_key)
    place = _lock_place(project_dir, dog, name)
    with contextlib.ExitStack() as held:
        if place.project_fd is not None:
            held.callback(os.close, place.project_fd)
        lock = _acquire(place.root, name, place.reldir, location=place.location)
        # The lock owns the open project root from here on and closes it on release.
        lock._directories.push(held.pop_all())
        return lock


# The _SESSION_KINDS row for a meeting (a recording session keyed by its session_ts).
_MEETING = "shepherd"


def acquire_meeting_lock(project_dir: Path, session_ts: str) -> SessionLock:
    """Hold the lock of one meeting (``YYYYMMDD-HHMMSS``), nonblocking like ``acquire_session_lock``.

    The dog that processes the meeting and a dog that must not touch it meanwhile take the
    same lock without naming whose location it is (#3336). Raises SessionBusy / SessionLockError.
    """
    return acquire_session_lock(project_dir, session_ts, dog=_MEETING)


def meeting_may_be_held(project_dir: Path, session_ts: str) -> bool:
    """Whether a caller that only needs "is anyone processing this meeting" must acquire to find out.

    In the project, an absent file means never held, so acquiring (which would add a persistent
    file, #3205) is skipped. In the local area (Windows) absence proves nothing: a meeting processed
    by an older version or on another machine has no file there yet (#203). On True,
    ``acquire_meeting_lock`` decides busy or not.
    """
    name = _validated(_MEETING, session_ts)
    if _uses_local_area():
        return True
    place = _lock_place(project_dir, _MEETING, name)
    return (place.root / place.reldir / name).exists()


def acquire_context_lock(project_dir: Path) -> SessionLock:
    """Serialize Doberman context-file compare-and-replace operations."""
    return acquire_session_lock(project_dir, "context-files", dog="doberman-context")


def acquire_patrol_lock(project_dir: Path) -> SessionLock:
    """Hold one project's patrol for the lifetime of the host process."""
    return acquire_session_lock(project_dir, "patrol", dog="doberman-patrol")


def acquire_index_lock(project: Path, owner: str) -> SessionLock:
    """同一端末・同一利用者の索引更新を直列化する。同期先に鍵を置かない。"""
    from doggies.paths import DOGGIES_HOME_REL

    if os.name == "nt":
        with contextlib.ExitStack() as held:
            fd, identity = _project_identity(project)
            held.callback(os.close, fd)
            name = hashlib.sha256(owner.encode()).hexdigest() + ".lock"
            lock = _acquire(_local_area_root(), name, _LOCAL_AREA_RELDIR / identity / "index", location="local_area")
            lock._directories.push(held.pop_all())
            return lock
    info = project.stat()
    key = hashlib.sha256(f"{info.st_dev}:{info.st_ino}:{owner}".encode()).hexdigest()
    return _acquire(Path.home(), key + ".lock", DOGGIES_HOME_REL / "session-locks/index", location="local_area")
