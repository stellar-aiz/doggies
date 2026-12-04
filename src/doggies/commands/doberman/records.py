"""Doberman continuation metadata. Display history never reconstructs provider context.

Safe pinned handles protect project boundaries. Metadata replacement is atomic;
initial creation is exclusive. Only genuine absence means a new conversation.

置き換えの一時ファイルは、同じフォルダの中の短い名前（``.<16 進 8 桁>.tmp``、13 文字）にする。元の名前に接尾辞を
足す形（``<名前>.<32 桁>.tmp``）だと、Windows でフルパスが 260 文字の上限を超え、元のファイルは読めるのに置き換え
だけが ``FileNotFoundError``（winerror 3）で失敗した（#3255）。ドットで始まるので、フォルダを走査する側
（データ・作業・議事録）は拾わない。書き込み先のパスが上限に収まるかは ``fits`` で、LLM を呼ぶ前に確かめる。
"""

from __future__ import annotations
import errno
import re
import json
import os
import stat
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4
from doggies.commands.doberman.chat_lock import SessionLockError, pinned_directory, validate_chat_key
from doggies.domain.doberman import index_page
from doggies.domain.doberman.minutes_index import is_generated
from doggies.services.runlog import RunLog

# 保存先の ``sessions/`` と記録の項目 ``session_key`` は変えない（#3461。過去の会話をそのまま開くため）。
SESSIONS_RELDIR = Path(".doggies/chat/doberman/sessions")


class JournalError(RuntimeError):
    """Invalid or unsafe persisted conversation."""


#: Windows の通常のパス（``\\?\`` を付けない）で、ファイルを開けるフルパスの長さの上限（MAX_PATH の 260 から終端の 1）。
WINDOWS_MAX_PATH = 259
#: 書き込み先のパスが長すぎて書けないときの理由の名前（#3255）。
PATH_TOO_LONG = "path_too_long"
_TEMPORARY = re.compile(r"\.[0-9a-f]{8}\.tmp")
_TEMPORARY_CHARS = 13
#: 以前の形の一時ファイル（``<名前>.<32 桁>.tmp``）。もう作らないが、中断で残ったものを走査で拾わない（#3255）。
_LEGACY_TEMPORARY = re.compile(r".+\.(?:md|json)\.[0-9a-f]{32}\.tmp")


def _filename(name: str) -> None:
    if not re.fullmatch(r"[a-zA-Z0-9_-]+\.(?:json|md)", name):
        raise JournalError("invalid_filename")


def _temporary_name() -> str:
    """同じフォルダの中で置き換えるための一時ファイルの名前（短い名前、``_TEMPORARY``）。"""
    return f".{uuid4().hex[:8]}.tmp"


def _temporary(name: str) -> None:
    if not _TEMPORARY.fullmatch(name):
        raise JournalError("invalid_filename")


def is_temporary(name: str) -> bool:
    """置き換えの一時ファイルの名前か（今の短い形と、以前の形）。フォルダを走査する側が対象から除く。"""
    return bool(_TEMPORARY.fullmatch(name) or _LEGACY_TEMPORARY.fullmatch(name))


def fits(directory: Path, name: str) -> bool:
    """``directory`` の中で ``name`` を作る・置き換える（一時ファイルを含む）ときのフルパスが、上限に収まるか。

    Windows 以外では常に真。Windows では、書き込み先と一時ファイルの長いほうが ``WINDOWS_MAX_PATH`` 以下か。
    """
    if os.name != "nt":
        return True
    folder = os.path.abspath(directory)
    return len(folder) + 1 + max(len(name), _TEMPORARY_CHARS) <= WINDOWS_MAX_PATH


def _open_file(directory: Path, dir_fd: int, name: str, flags: int, *, check: Callable[[str], None] = _filename) -> int:
    """``check`` は名前の検査（既定は ASCII の記録名。議事録は呼び出し側が自分の検査を渡す、#3206）。"""
    check(name)
    if os.name == "nt":
        # OPEN_REPARSE_POINT prevents following the *opened entry*, not merely
        # a path inspected before open. Ancestors are pinned by the caller.
        import ctypes
        import msvcrt
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        create = kernel.CreateFileW
        create.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        ]
        create.restype = wintypes.HANDLE
        writing = bool(flags & (os.O_WRONLY | os.O_RDWR))
        handle = create(
            str(directory / name),
            0xC0000000 if writing else 0x80000000,
            3,
            None,
            1 if flags & os.O_EXCL else 3,
            0x00200000,
            None,
        )
        if handle == ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            fd = msvcrt.open_osfhandle(handle, (os.O_RDWR if writing else os.O_RDONLY) | os.O_BINARY)
        except BaseException:
            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel.CloseHandle(handle)
            raise
    else:
        fd = os.open(name, flags | os.O_NOFOLLOW, 0o600, dir_fd=dir_fd)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or getattr(info, "st_file_attributes", 0) & 0x400:
            raise JournalError("unsafe_file_entry")
    except BaseException:
        os.close(fd)
        raise
    return fd


def read_optional(directory: Path, dir_fd: int, name: str, *, check: Callable[[str], None] = _filename) -> bytes | None:
    """固定済みのフォルダ内でリンクを辿らずに読む。ファイルが無ければ ``None``。"""
    try:
        with os.fdopen(_open_file(directory, dir_fd, name, os.O_RDONLY, check=check), "rb") as stream:
            return stream.read()
    except FileNotFoundError:
        return None


def read_document(project: Path, relative: Path, name: str) -> dict | None:
    """Strict JSON read; only actual absence is None, all other failures raise."""
    try:
        with pinned_directory(project, relative) as (directory, dir_fd):
            with os.fdopen(_open_file(directory, dir_fd, name, os.O_RDONLY), "rb") as stream:
                data = json.loads(stream.read().decode("utf-8"), object_pairs_hook=_unique_fields)
    except FileNotFoundError:
        return None
    if not isinstance(data, dict):
        raise JournalError("invalid_document")
    return data


def _unique_fields(pairs: list[tuple[str, object]]) -> dict:
    value = {}
    for key, item in pairs:
        if key in value:
            raise JournalError("duplicate_document_field")
        value[key] = item
    return value


def publish_document(project: Path, relative: Path, name: str, value: dict, *, exclusive: bool = False) -> None:
    """Strict O_EXCL reservation or atomic replacement under the caller's lock.

    A crash during initial O_EXCL publication can leave corrupt data. Readers
    refuse it rather than treating it as fresh. Replacement uses a distinct
    exclusive temporary file; orphan temporary files never grant authority.

    A failed replacement cleans up its own temporary file. An exclusive reservation stays in place.
    """
    encoded = (json.dumps(value, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
    with pinned_directory(project, relative, create=True) as (directory, dir_fd):
        target = name if exclusive else _temporary_name()
        check = _filename if exclusive else _temporary
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        fd = _open_file(directory, dir_fd, target, flags, check=check)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(encoded)
            if exclusive:
                return
            # Validate any existing destination, including its actual handle.
            try:
                existing = _open_file(directory, dir_fd, name, os.O_RDONLY)
            except FileNotFoundError:
                pass
            else:
                os.close(existing)
            if os.name == "nt":
                os.replace(directory / target, directory / name)
            else:
                os.replace(target, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        except BaseException:
            if not exclusive:
                _discard_temporary(directory, dir_fd, target)
            raise


def _discard_temporary(directory: Path, dir_fd: int, temporary: str) -> None:
    """失敗した置き換えの一時ファイルを消す。消せなくても元の例外を隠さない（残っても走査は拾わない）。"""
    try:
        if os.name == "nt":
            (directory / temporary).unlink(missing_ok=True)
        else:
            os.unlink(temporary, dir_fd=dir_fd)
    except OSError:
        pass


def replace_file(
    directory: Path, dir_fd: int, name: str, data: bytes, *, check: Callable[[str], None] = _filename
) -> None:
    """Atomically replace one file in a pinned directory; the temporary never survives.

    A failed replacement leaves the previous content in place (#3019). ``check`` validates the
    destination name; the temporary uses the short internal name (``_temporary_name``, #3255).
    """
    check(name)
    temporary = _temporary_name()
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        with os.fdopen(_open_file(directory, dir_fd, temporary, flags, check=_temporary), "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if os.name == "nt":
            os.replace(directory / temporary, directory / name)
        else:
            os.replace(temporary, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
    finally:
        try:
            if os.name == "nt":
                (directory / temporary).unlink(missing_ok=True)
            else:
                os.unlink(temporary, dir_fd=dir_fd)
        except FileNotFoundError:
            pass


def unlink(directory: Path, dir_fd: int, name: str) -> None:
    if os.name == "nt":
        (directory / name).unlink()
    else:
        os.unlink(name, dir_fd=dir_fd)


@dataclass(frozen=True)
class IndexWritten:
    """``write_index`` の結果。``outcome`` は ``written``・``unchanged``・``refused_unmarked``・``write_failed``。

    ``write_failed`` の ``reason`` は、``OSError`` なら例外の型の名前（``errno``・``winerror`` も持つ）、フォルダを
    掴めない・安全でないファイルなら例外の文（``unsafe_file_entry`` など）。それ以外の ``reason`` は ``None``。
    """

    outcome: str
    reason: str | None = None
    errno: int | None = None
    winerror: int | None = None
    os_error: bool = False  # ``OSError`` で書けなかった（ログに ``errno``・``winerror`` を足す）

    @property
    def failure(self) -> dict:
        """``*_index_written`` のログに足す値（``OSError`` のときだけ ``errno``・``winerror``）。"""
        return {"errno": self.errno, "winerror": self.winerror} if self.os_error else {}


def write_index(
    project: Path,
    reldir: Path,
    data: bytes,
    name: str,
    pattern: re.Pattern[str],
    removed: Callable[[str], None],
) -> IndexWritten:
    """目次 ``name`` を書き、以前の続きのページを消す。印の無い同じ名前のファイルは置き換えも削除もしない。

    目次は対象ごとに 1 ファイル（#11）。``pattern`` は目次と以前の続きのページの名前（group 1 が続きの番号）で、
    番号のある名前のうち生成の印のある物を消し、消した名前で ``removed`` を呼ぶ。データ（#3501）・議事録（#3493）・
    作業（#3569）・ユースケース（#3351）の目次が使う。書けなかったことも例外ではなく結果（``write_failed``）で返す
    ので、呼ぶ側は必ず結果を見る（捨てると失敗に気づけない）。
    """
    try:
        return IndexWritten(_write_index(project, reldir, data, name, pattern, removed))
    except OSError as exc:
        winerror = getattr(exc, "winerror", None)
        return IndexWritten("write_failed", type(exc).__name__, exc.errno, winerror, os_error=True)
    except (SessionLockError, JournalError) as exc:
        return IndexWritten("write_failed", str(exc))


def _write_index(
    project: Path,
    reldir: Path,
    data: bytes,
    name: str,
    pattern: re.Pattern[str],
    removed: Callable[[str], None],
) -> str:
    outcome = "unchanged"
    with pinned_directory(project, reldir, create=True) as (directory, dir_fd):
        current = _read_optional(directory, dir_fd, name)
        if current != data:
            if current is not None and not _generated(current):
                return "refused_unmarked"
            replace_file(directory, dir_fd, name, data)
            outcome = "written"
        for page in _old_pages(directory, dir_fd, pattern):
            unlink(directory, dir_fd, page)
            removed(page)
            outcome = "written"
    return outcome


def _old_pages(directory: Path, dir_fd: int, pattern: re.Pattern[str]) -> list[str]:
    """生成の印のある以前の続きのページ（``pattern`` の group 1 の番号がある名前）。リンクを辿らずに読み、読めない・
    安全でない物は数えない（``write_index`` が消し、``index_state`` が古さに数える物）。"""
    pages = []
    for name in sorted(os.listdir(directory)):
        if not ((match := pattern.fullmatch(name)) and match[1]):
            continue
        try:
            found = _read_optional(directory, dir_fd, name)
        except (OSError, JournalError):
            continue
        if found is not None and _generated(found):
            pages.append(name)
    return pages


def list_pages(
    project: Path, reldir: Path, pattern: re.Pattern[str]
) -> tuple[list[tuple[re.Match[str], str]], list[str]]:
    """``reldir`` の直下で ``pattern`` に当たる目次のページと、project からの相対パス（#3608）。

    フォルダはリンクを辿らずに掴み、ページは普通のファイル（リンク・ハードリンク・FIFO などでない）だけを返す。
    当たる名前でも普通のファイルでないものは、2 つ目の値に名前で返す（黙って落とさない）。フォルダが無ければ空。
    並びはファイル名順で、番号順に並べるのは呼ぶ側。
    """
    found: list[tuple[re.Match[str], str]] = []
    refused: list[str] = []
    try:
        with pinned_directory(project, reldir) as (directory, dir_fd):
            for name in sorted(os.listdir(directory)):
                if (match := pattern.fullmatch(name)) is None:
                    continue
                try:
                    os.close(_open_file(directory, dir_fd, name, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)))
                except FileNotFoundError:
                    continue  # 数えている間に消えた
                except (OSError, JournalError):
                    refused.append(name)
                    continue
                found.append((match, (reldir / name).as_posix()))
    except FileNotFoundError:
        return [], []
    return found, refused


def _read_optional(directory: Path, dir_fd: int, name: str) -> bytes | None:
    try:
        with os.fdopen(_open_file(directory, dir_fd, name, os.O_RDONLY), "rb") as stream:
            return stream.read()
    except FileNotFoundError:
        return None


def _generated(data: bytes) -> bool:
    return is_generated(data.decode("utf-8", errors="replace"))


def index_state(project: Path, reldir: Path, data: bytes, legacy: Path, *, empty_ok: bool) -> str:
    """``.doggies/index/`` の目次が ``current``・``stale``（作り直せば変わる・以前の続きのページや以前の目次が
    残っている）・``unmarked``（作り直すと変わる目次が、人が書いた物）か（議事録・データ・作業の目次、#3569・#11）。

    ``legacy`` は以前の目次（project からの相対）。リンクを辿らずに読み、生成の印があれば ``stale``（リンクなど
    ``remove_legacy`` が消さない物は古さに数えない）。以前の続きのページ（``ALL_INDEX_2.md``…）も、生成の印が
    あれば ``stale``（印の無い物は patrol も消さないので、古さに数えない）。``empty_ok`` なら、目次が無いことを
    古さに数えない（行が 1 件も無いとき）。
    """
    directory = project / reldir
    try:
        current = (directory / index_page.NAME).read_bytes()
    except OSError:
        current = None
    if current is None and not empty_ok:
        return "stale"
    if current is not None and current != data:
        return "stale" if _generated(current) else "unmarked"
    try:
        with pinned_directory(project, reldir) as (folder, dir_fd):
            if _old_pages(folder, dir_fd, index_page.PAGE):
                return "stale"
    except (OSError, SessionLockError, JournalError):
        pass
    try:
        with pinned_directory(project, legacy.parent) as (folder, dir_fd):
            found = _read_optional(folder, dir_fd, legacy.name)
    except (OSError, SessionLockError, JournalError):
        found = None
    return "stale" if found is not None and _generated(found) else "current"


#: 以前の目次を消さなかった理由の説明（印の無い物は人が書いた物なので、表示では何も言わない）。理由の名前は
#: ``remove_legacy`` の docstring。
LEGACY_KEPT = {
    "unsafe_entry": "リンクか、普通のファイルではない",
    "unsafe_folder": "フォルダをリンクを辿らずに開けなかった",
    "unreadable": "読めなかった",
    "remove_failed": "消せなかった",
}


def legacy_message(index: dict, legacy: Path) -> str | None:
    """以前の目次を消した・残したことの、人向けの 1 行（言うことが無ければ ``None``）。"""
    if index.get("legacy") == "removed":
        return f"以前の目次 {legacy.as_posix()} を消しました。"
    if (reason := index.get("legacy_reason")) in LEGACY_KEPT:
        return f"以前の目次 {legacy.as_posix()} は{LEGACY_KEPT[reason]}ため、消さずに残しました。"
    return None


def remove_legacy(project: Path, legacy: Path, log: RunLog, event: str) -> tuple[str | None, str | None]:
    """生成の印のある以前の目次 ``legacy``（project からの相対）を消す（#3493・#3569）。

    ``(removed / kept / None（無い）, 残した理由)``。ログは ``{event}_legacy_removed``（``bytes``）と
    ``{event}_legacy_kept``（``reason``）。残した・消せなかったことは、呼ぶ側で失敗に数えない。理由の名前：
    ``unmarked``（生成の印が無い。人が書いた物）・``unsafe_entry``（リンク・ハードリンク・普通のファイルでない物。
    辿らない）・``unsafe_folder``（フォルダをリンクを辿らずに開けなかった）・``unreadable``・``remove_failed``
    （どちらも ``errno``・``winerror`` を残す）。
    """

    def kept(reason: str, **values: object) -> tuple[str, str]:
        log.event_sync(f"{event}_legacy_kept", stage="patrol", level="warning", reason=reason, **values)
        return "kept", reason

    try:
        with pinned_directory(project, legacy.parent) as (directory, dir_fd):
            try:
                current = _read_optional(directory, dir_fd, legacy.name)
            except JournalError:
                return kept("unsafe_entry")
            except OSError as exc:
                reason = "unsafe_entry" if exc.errno == errno.ELOOP else "unreadable"
                return kept(reason, errno=exc.errno, winerror=getattr(exc, "winerror", None))
            if current is None:
                return None, None
            if not _generated(current):
                log.event_sync(f"{event}_legacy_kept", stage="patrol", reason="unmarked", bytes=len(current))
                return "kept", "unmarked"
            try:
                unlink(directory, dir_fd, legacy.name)
            except OSError as exc:
                return kept("remove_failed", errno=exc.errno, winerror=getattr(exc, "winerror", None))
    except FileNotFoundError:
        return None, None
    except SessionLockError:
        return kept("unsafe_folder")
    log.event_sync(f"{event}_legacy_removed", stage="patrol", bytes=len(current))
    return "removed", None


def _keep(project: Path, relative: Path, name: str, data: bytes) -> None:
    """``data`` を新しいファイルとして書き、読み直して確かめる。同じ内容が既にあれば何もしない。"""
    with pinned_directory(project, relative, create=True) as (directory, dir_fd):
        try:
            fd = _open_file(directory, dir_fd, name, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
        except FileExistsError:
            pass
        else:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
        if _read_optional(directory, dir_fd, name) != data:
            raise JournalError("backup_mismatch")


def read(project: Path, key: str) -> dict | None:
    validate_chat_key(key)
    record = read_document(project, SESSIONS_RELDIR, f"{key}.json")
    if record is None:
        return None
    if record.get("session_key") != key or record.get("version") != 1:
        raise JournalError("invalid_chat_record")
    for field in ("session_id", "title"):
        if record.get(field) is not None and not isinstance(record[field], str):
            raise JournalError("invalid_chat_record")
    if record.get("backend") not in ("claude", "codex"):
        raise JournalError("unsupported_chat_backend")
    if type(record.get("sent")) is not bool:
        raise JournalError("invalid_chat_record")
    if record["sent"] and not record.get("session_id"):
        raise JournalError("provider_identity_missing")
    return record


def write(project: Path, record: dict, *, exclusive: bool = False) -> None:
    key = validate_chat_key(record["session_key"])
    publish_document(project, SESSIONS_RELDIR, f"{key}.json", record, exclusive=exclusive)
