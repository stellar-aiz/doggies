"""Doberman continuation metadata. Display history never reconstructs provider context.

Safe pinned handles protect project boundaries. Metadata replacement is atomic;
initial creation is exclusive. Only genuine absence means a new conversation.

置き換えの一時ファイルは、同じフォルダの中の短い名前（``.<16 進 8 桁>.tmp``、13 文字）にする。元の名前に接尾辞を
足す形（``<名前>.<32 桁>.tmp``）だと、Windows でフルパスが 260 文字の上限を超え、元のファイルは読めるのに置き換え
だけが ``FileNotFoundError``（winerror 3）で失敗した（#3255）。ドットで始まるので、フォルダを走査する側
（データ・作業・議事録）は拾わない。書き込み先のパスが上限に収まるかは ``fits`` で、LLM を呼ぶ前に確かめる。
"""

from __future__ import annotations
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
from doggies.domain.doberman.index_page import is_generated

# 保存先の ``sessions/`` と記録の項目 ``session_key`` は変えない（#3461。過去の会話をそのまま開くため）。
SESSIONS_RELDIR = Path(".doggies/chat/doberman/sessions")


class JournalError(RuntimeError):
    """Invalid or unsafe persisted conversation."""


class Mismatch(JournalError):
    """書いた・退避したファイルを読み直したら、書いたつもりの中身と違った。

    メッセージは理由の名前（``backup_mismatch``・``verify_mismatch``）で、タグの ``_safe`` がそのまま失敗の理由にする。
    """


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


def create_file(directory: Path, dir_fd: int, name: str, data: bytes) -> None:
    """固定済みのフォルダ内に新しく作る。同じ名前が既にあれば、置き換えずに ``FileExistsError``（Issue #292）。

    書き込みに失敗したら、途中までのファイルを残さない。
    """
    fd = _open_file(directory, dir_fd, name, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        _discard_temporary(directory, dir_fd, name)
        raise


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


def write_index(project: Path, reldir: Path, data: bytes, name: str) -> IndexWritten:
    """目次 ``name`` を書く。印の無い同じ名前のファイルは置き換えない（``refused_unmarked``）。

    目次は対象ごとに ``.doggies/index/`` の下の 1 ファイル（#11）。ほかの名前のファイルには触らない（以前の形の目次を
    消す処理は持たない、#20）。データ（#3501）・議事録（#3493）・作業（#3569）の目次が使う。
    書けなかったことも例外ではなく結果（``write_failed``）で返すので、呼ぶ側は必ず結果を見る（捨てると失敗に
    気づけない）。
    """
    try:
        return IndexWritten(_write_index(project, reldir, data, name))
    except OSError as exc:
        winerror = getattr(exc, "winerror", None)
        return IndexWritten("write_failed", type(exc).__name__, exc.errno, winerror, os_error=True)
    except (SessionLockError, JournalError) as exc:
        return IndexWritten("write_failed", str(exc))


def _write_index(project: Path, reldir: Path, data: bytes, name: str) -> str:
    with pinned_directory(project, reldir, create=True) as (directory, dir_fd):
        current = _read_optional(directory, dir_fd, name)
        if current == data:
            return "unchanged"
        if current is not None and not has_generated_mark(current):
            return "refused_unmarked"
        replace_file(directory, dir_fd, name, data)
    return "written"


def list_pages(
    project: Path, reldir: Path, pattern: re.Pattern[str]
) -> tuple[list[tuple[re.Match[str], str]], list[str]]:
    """``reldir`` の直下で ``pattern`` に当たる目次のページと、project からの相対パス（#3608）。

    フォルダはリンクを辿らずに掴み、ページは普通のファイル（リンク・ハードリンク・FIFO などでない）だけを返す。
    当たる名前でも普通のファイルでないものは、2 つ目の値に名前で返す（黙って落とさない）。フォルダが無ければ空。
    並びはファイル名順。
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


def has_generated_mark(data: bytes) -> bool:
    """バイト列の先頭に Doberman の生成の印があるか（``.doggies/index/`` の目次の上書き判定、#11）。"""
    return is_generated(data.decode("utf-8", errors="replace"))


def index_state(project: Path, reldir: Path, data: bytes, *, empty_ok: bool) -> str:
    """``.doggies/index/`` の目次が ``current``・``stale``（作り直せば変わる）・``unmarked``（作り直すと変わる目次が、
    人が書いた物）か（議事録・データ・作業の目次、#3569・#11）。

    見るのは ``reldir`` の目次 1 ファイルだけ（以前の形の目次が残っていても古さに数えない、#20）。``empty_ok`` なら、
    目次が無いことを古さに数えない（行が 1 件も無いとき）。
    """
    directory = project / reldir
    try:
        current = (directory / index_page.NAME).read_bytes()
    except OSError:
        current = None
    if current is None and not empty_ok:
        return "stale"
    if current is not None and current != data:
        return "stale" if has_generated_mark(current) else "unmarked"
    return "current"


def _keep(project: Path, relative: Path, name: str, data: bytes, *, check: Callable[[str], None] = _filename) -> None:
    """``data`` を新しいファイルとして書き、読み直して確かめる（タグの退避）。同じ内容が既にあれば何もしない。

    同じ名前で中身の違うファイルがある・書いた後に読み直して違えば ``Mismatch("backup_mismatch")``。
    """
    with pinned_directory(project, relative, create=True) as (directory, dir_fd):
        try:
            fd = _open_file(directory, dir_fd, name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, check=check)
        except FileExistsError:
            pass
        else:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
        if read_optional(directory, dir_fd, name, check=check) != data:
            raise Mismatch("backup_mismatch")


def replace_if_unchanged(
    directory: Path,
    dir_fd: int,
    name: str,
    before: bytes | None,
    data: bytes,
    *,
    check: Callable[[str], None] = _filename,
) -> str | None:
    """今の中身が読んだときのまま（``before``。無かったなら ``None``）のときだけ ``data`` に置き換える。

    タグの書き込みに使う。書いたら ``None``、書かなかったら理由の名前: ``unchanged``（もう ``data`` と同じ）・
    ``tag_changed``（読んだ後に誰かが書き換えた。利用者が直した中身を上書きしない）。置き換えた後に読み直して
    違えば ``Mismatch("verify_mismatch")``。
    """
    current = read_optional(directory, dir_fd, name, check=check)
    if current == data:
        return "unchanged"
    if current != before:
        return "tag_changed"
    replace_file(directory, dir_fd, name, data, check=check)
    if read_optional(directory, dir_fd, name, check=check) != data:
        raise Mismatch("verify_mismatch")
    return None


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
