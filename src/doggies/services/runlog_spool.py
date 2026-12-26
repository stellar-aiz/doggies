"""実行中の RunLog の ``events.jsonl`` を、同期されない端末内に置く（Issue #540）。

案件のフォルダは OneDrive / Box の同期対象であることが多い。そこへイベントごとに追記すると、同期クライアントが
途中までの版を別名で残し続け、容量を圧迫する。そこで実行中は端末内の作業分（spool）へ書き、終わってから案件へ
1 回だけ配置する。配置は ``services/runlog`` が行い、この module は作業分の置き場・ロック・引き取りだけを持つ。

置き場は、書く側が檻の外か中かで決まる:

- host: ``~/.doggies/runlogs/<案件の digest>/<犬>+<run_id>.jsonl``（host だけが使い、どの檻にも開けない）。
- 檻の子: 既に rw で開いている session tmp の中（host が :data:`SPOOL_ENV` で渡す）。檻の許可は増やさない。
  子が終わると host が残りを :func:`collect` で host 側へ引き取る。

host ごと落ちても見つけられるように、host は子を起動する前に session tmp の場所を host 側へ書いておく
（:func:`remember_session`）。session tmp は LLM が書ける場所なので、中の自己申告は信用せず、リンク・別名
（hardlink）・通常ファイル以外は辿らない。

書いている間は OS のファイルロックを持ち続ける。プロセスが落ちれば OS が外すので、ロックを取れた作業分は
「書き手がもう居ない」と判断できる。
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import re
import stat
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from doggies import paths
from doggies.services.project_registry import canonical_path

log = logging.getLogger(__name__)

#: 檻の子が作業分を置く root（session tmp の中）を host が渡す env。
SPOOL_ENV = "DOGGIES_RUNLOG_SPOOL"
#: session tmp の中の作業分の root。
SESSION_DIRNAME = "doggies-runlogs"

_ENTRY = re.compile(r"(?P<dog>[A-Za-z0-9][A-Za-z0-9._-]*)\+(?P<run_id>\d{8}-\d{6}-[A-Za-z0-9][A-Za-z0-9._-]*)\.jsonl")
_SESSION_SUFFIX = ".session"
_CHUNK = 1024 * 1024
#: Windows の byte-range lock は他のハンドルの読み取りも止めるので、中身の無い遠い位置を掴む。
_LOCK_OFFSET = 1 << 30
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
_O_BINARY = getattr(os, "O_BINARY", 0)


class SpoolBusy(OSError):
    """書き手がまだ動いている（ロックを取れない）。"""


class EventsMismatch(OSError):
    """置き先に、作業分と違う内容がある。"""


def unplaced_reason(exc: OSError) -> str:
    if isinstance(exc, EventsMismatch):
        return "existing_differs"
    if isinstance(exc, FileNotFoundError):
        return "run_dir_missing"
    return type(exc).__name__


@dataclass(frozen=True)
class Entry:
    """1 つの run の作業分。"""

    path: Path
    dog: str
    run_id: str


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:16]


def _project_key(project: Path) -> str:
    return _digest(canonical_path(project))


def host_dir(project: Path) -> Path:
    return paths.runlogs_dir() / _project_key(project)


def writer_dir(project: Path) -> Path | None:
    """このプロセスが ``project`` の作業分を書く dir。檻の中で host から置き場を渡されていなければ ``None``。"""
    from doggies.services.confinement import is_confined  # confinement が runlog を import するので遅延する

    if not is_confined():
        return host_dir(project)
    root = os.environ.get(SPOOL_ENV)
    return Path(root) / _project_key(project) if root else None


def entry_name(dog: str, run_id: str) -> str:
    return f"{dog}+{run_id}.jsonl"


def _lock(fd: int) -> None:
    """``fd`` の排他ロックを待たずに取る。ロックは ``fd`` を閉じるかプロセスが終わるまで続く。"""
    try:
        if os.name == "nt":
            import msvcrt

            os.lseek(fd, _LOCK_OFFSET, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            os.lseek(fd, 0, os.SEEK_SET)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (BlockingIOError, PermissionError) as exc:
        raise SpoolBusy(exc.errno, "RunLog の作業分は書き込み中です") from exc


@contextlib.contextmanager
def _pinned_parent(path: Path) -> Iterator[int | None]:
    """作業分の親 dir を、リンクを辿らずに 1 段ずつ掴む。``dir_fd`` の無い OS（Windows）では検査だけして ``None``。

    作業分は必ず ``<信用できる dir>/<root>/<案件の digest>/<名前>`` にある。後ろの 2 段は檻の子が差し替えうる。
    """
    if os.open not in os.supports_dir_fd:
        if paths.is_link(path.parents[1]) or paths.is_link(path.parents[0]) or paths.is_link(path):
            raise OSError(f"{path} の途中にリンクがあります")
        yield None
        return
    fd = os.open(path.parents[2], os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in (path.parents[1].name, path.parents[0].name):
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | _O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def remove(path: Path) -> None:
    with _pinned_parent(path) as parent:
        os.unlink(path if parent is None else path.name, dir_fd=parent)


def discard(path: Path) -> None:
    """配置を確かめた作業分を消す。消せなくても、次の回収が「配置済み」と確かめて消し直す。"""
    try:
        remove(path)
    except FileNotFoundError:  # 同じ時に回収した別のプロセスが消した
        pass
    except OSError as exc:
        log.warning("配置済みの RunLog の作業分を消せません: %s: %s", path, exc)


def open_locked(path: Path, *, create: bool = False) -> int:
    """作業分をリンクを辿らずに開き、ロックを取って fd を返す。``create`` なら新しく作れたときだけ。"""
    flags = os.O_RDWR | os.O_APPEND | _O_NOFOLLOW | _O_NONBLOCK | _O_BINARY
    if create:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        flags |= os.O_CREAT | os.O_EXCL
    with _pinned_parent(path) as parent:
        fd = os.open(path if parent is None else path.name, flags, 0o600, dir_fd=parent)
    try:
        _lock(fd)
        info = os.fstat(fd)
        # nlink が 0 なら、開いてからロックを取るまでに別のプロセスが片付けた。2 以上なら別名がある。
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise OSError(f"{path} は別名の無い通常ファイルではありません")
        return fd
    except BaseException:
        os.close(fd)
        raise


def write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view) :]


def copy(source: int, target: int) -> None:
    os.lseek(source, 0, os.SEEK_SET)
    while chunk := os.read(source, _CHUNK):
        write_all(target, chunk)


def starts_with(fd: int, prefix: int) -> bool:
    """``fd`` の中身が ``prefix`` の中身で始まるか（配置の後に足された行は許す）。"""
    size = os.fstat(prefix).st_size
    if os.fstat(fd).st_size < size:
        return False
    with (
        os.fdopen(os.dup(fd), "rb") as whole,
        os.fdopen(os.dup(prefix), "rb") as head,
    ):
        whole.seek(0)
        head.seek(0)
        while chunk := head.read(_CHUNK):
            if whole.read(len(chunk)) != chunk:
                return False
    return True


def entries(directory: Path) -> list[Entry]:
    """``directory`` の空でない作業分を、名前の順に返す。読めなければ空。"""
    if paths.is_link(directory):
        return []
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return []
    found = []
    for name in names:
        match = _ENTRY.fullmatch(name)
        path = directory / name
        # 空のものは、作ってからロックを取るまでの間の書き手かもしれないので触らない。
        if match and (info := _lstat(path)) is not None and info.st_size:
            found.append(Entry(path, match["dog"], match["run_id"]))
    return found


def _lstat(path: Path) -> os.stat_result | None:
    try:
        return paths.lstat_no_follow(path)
    except paths.LinkCheckFailed:
        return None


# --- 檻の子の session tmp


def _session_dir(project: Path, session_tmp: Path) -> Path:
    return session_tmp / SESSION_DIRNAME / _project_key(project)


def _session_note(project: Path, session_tmp: Path) -> Path:
    return host_dir(project) / (_digest(str(session_tmp)) + _SESSION_SUFFIX)


def remember_session(project: Path, session_tmp: Path) -> dict[str, str]:
    """子を起動する前に session tmp の場所を host 側へ残し、子に渡す env を返す。"""
    note = _session_note(project, session_tmp)
    note.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    note.write_text(str(session_tmp), encoding="utf-8")
    return {SPOOL_ENV: str(session_tmp / SESSION_DIRNAME)}


def forget_session(project: Path, session_tmp: Path) -> None:
    _session_note(project, session_tmp).unlink(missing_ok=True)


def sessions(project: Path) -> Iterator[Path]:
    """この案件の子に使った session tmp。もう無い場所の控えは消す。"""
    try:
        notes = sorted(host_dir(project).glob(f"*{_SESSION_SUFFIX}"))
    except OSError:
        return
    for note in notes:
        with contextlib.suppress(OSError, UnicodeError):
            session_tmp = Path(note.read_text(encoding="utf-8"))
            if session_tmp.is_dir():
                yield session_tmp
            else:
                note.unlink(missing_ok=True)


def session_entries(project: Path, session_tmp: Path) -> list[Entry]:
    # 途中の dir は子が書けるので、リンクに差し替えられていたら読まない。
    return [] if paths.is_link(session_tmp / SESSION_DIRNAME) else entries(_session_dir(project, session_tmp))


def collect(project: Path, session_tmp: Path) -> list[tuple[Entry, OSError]]:
    """session tmp に残った作業分を host 側へ引き取り、引き取れなかったものと理由を返す。"""
    failed = []
    for entry in session_entries(project, session_tmp):
        try:
            _adopt(entry, host_dir(project) / entry.path.name)
        except OSError as exc:
            failed.append((entry, exc))
    return failed


def _adopt(entry: Entry, target: Path) -> None:
    source = open_locked(entry.path)
    try:
        if _lstat(target) is None:
            part = target.with_suffix(".part")
            part.unlink(missing_ok=True)
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            copied = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_BINARY, 0o600)
            try:
                copy(source, copied)
            finally:
                os.close(copied)
            os.replace(part, target)
        else:
            existing = open_locked(target)
            try:
                if not starts_with(existing, source):
                    raise EventsMismatch(f"{target} に別の内容があります")
            finally:
                os.close(existing)
    finally:
        os.close(source)
    remove(entry.path)


def find(project: Path, dog: str, run_id: str) -> Path | None:
    """まだ案件へ配置していない作業分（実行中のものを含む）。host だけが使う。"""
    name = entry_name(dog, run_id)
    if _is_plain(path := host_dir(project) / name):
        return path
    for session_tmp in sessions(project):
        directory = _session_dir(project, session_tmp)
        if not paths.is_link(directory.parent) and not paths.is_link(directory) and _is_plain(directory / name):
            return directory / name
    return None


def _is_plain(path: Path) -> bool:
    info = _lstat(path)
    return info is not None and stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size > 0
