"""Unified per-command-run structured logging foundation.

Each command execution (husky chat / shepherd listen / ...)
owns one ``RunLog`` directory under
``.doggies/logs/{dog}/{YYYYMMDD-HHmmss}-{run_kind}/`` containing:

  - ``events.jsonl``    — time-ordered structured events (1 JSON per line).
                           Written to a local spool while the run is active and
                           placed here once at the end (``runlog_spool``)
  - ``summary.json``    — start/end timestamps, final status, the ``build``
                           identity of the code that ran (#2238), and whatever
                           dog-specific aggregates the caller passes in
  - ``claude-debug.log`` — SDK raw debug log (produced by the SDK, path is
                           surfaced via ``claude_debug_path``)
  - ``claude-stderr.log`` — raw stderr of the ``claude`` CLI subprocess
                           (piped via ``ClaudeAgentOptions.stderr``, path is
                           surfaced via ``claude_stderr_path``). The SDK's own
                           ``ProcessError`` message is a fixed placeholder
                           ("Check stderr output for details") regardless of
                           whether stderr was actually captured, so this file
                           is the only place the real crash reason survives.
  - ``confined-stderr.log`` — raw stderr of the confined child process
                           (tee'd by ``services/confinement/child_stderr``, path
                           is surfaced via ``confined_stderr_path``). The seam
                           returns only an exit code, so without this file a
                           confined failure leaves nothing but "exit N" (#2078).

Design principles (see Issue #124):

- **All files are always-on.** Verbose only affects stdout/stderr verbosity,
  not file logging. Lossy observability defeats the whole purpose.
- **I/O failures never abort the main process.** Losing a single event is
  strictly better than aborting a multi-hour run. Writes emit
  ``warnings.warn`` and continue.
- **ContextVar-scoped "current RunLog"** so helpers like ``debug_log_path``
  and ``_record_tool_activity`` can discover the active run without every
  options builder / SDK call site threading a ``runlog=`` argument.
- **Async-safe.** Parallel jobs (research, sections) share one RunLog
  and append through an ``asyncio.Lock``. Sync callers use append-mode file
  semantics for safety in non-event-loop contexts.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import stat
import threading
import time
import warnings
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from doggies import paths
from doggies.paths import LOGS_DIR
from doggies.services import runlog_spool
from doggies.services.build_identity import probe_build

#: symlink を辿らず・FIFO で待たずに開く flag（無い OS では 0）。
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
_O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
#: dir を fd で掴んで相対に開けるか（POSIX）。無い OS（Windows）では path と lstat / junction の検査で代用する。
_HAS_DIR_FD = os.open in os.supports_dir_fd and os.mkdir in os.supports_dir_fd


_WINDOWS = os.name == "nt"
# summary.json の置き換えを待ってやり直す条件と間隔（合計約 1.5 秒。#41）。
_REPLACE_RETRY_WINERRORS = (32, 5)
_REPLACE_RETRY_DELAYS = (0.1, 0.2, 0.4, 0.8)
#: ``dog`` / ``run_kind`` として受け付ける形。RunLog の dir 名に入るので、path の区切りや ``..`` を含む名前は作らせない
#: （呼び手は全部 core の定数か、検査済みの名前。#2461）。
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def _check_name(kind: str, value: str) -> None:
    if not _NAME_RE.match(value) or ".." in value:
        raise ValueError(f"RunLog の {kind} が不正です: {value!r}")


#: Windows の ``st_file_attributes`` の reparse point（symlink / junction）。
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400


def _windows_open(path: Path, *, directory: bool, disposition: int, append: bool = False) -> int:
    """Windows: ``CreateFileW`` を ``FILE_FLAG_OPEN_REPARSE_POINT`` で開き、reparse point なら拒む。

    ``dir_fd`` の無い Windows で POSIX の ``O_NOFOLLOW`` + ``dir_fd`` の鎖に相当するもの（``husky.session_lock`` と
    同じ手法）。dir の handle は ``FILE_SHARE_DELETE`` 無しで開くので、持っている間はその dir を rename / delete
    できず、途中の dir を差し替えられない。返すのは CRT の fd（``os.fdopen`` / ``os.fstat`` が使える）。
    ``disposition``: 1 = CREATE_NEW（O_EXCL 相当）/ 3 = OPEN_EXISTING / 4 = OPEN_ALWAYS。
    """
    if os.name != "nt":  # pyright（pythonPlatform = Darwin）はこの下を Windows 専用として読む
        raise OSError("Windows 専用")
    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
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
    generic_read, generic_write = 0x80000000, 0x40000000
    open_reparse_point, backup_semantics = 0x00200000, 0x02000000
    handle = create_file(
        str(path),
        generic_read if directory else generic_write,
        3,  # FILE_SHARE_READ | FILE_SHARE_WRITE。FILE_SHARE_DELETE は付けない（rename / delete を止める）
        None,
        disposition,
        open_reparse_point | (backup_semantics if directory else 0),
        None,
    )
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY if directory else (os.O_APPEND if append else 0))
    except BaseException:
        close(handle)
        raise
    try:
        info = os.fstat(fd)
        if getattr(info, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT:
            raise OSError(f"{path} は reparse point（symlink / junction）です")
        if directory != stat.S_ISDIR(info.st_mode):
            raise OSError(f"{path} の種類が違います")
        return fd
    except BaseException:
        os.close(fd)
        raise


_current: ContextVar["RunLog | None"] = ContextVar("doggies_current_runlog", default=None)


@dataclass(frozen=True)
class RecordScope:
    """いま走っている処理の単位（#2313）。この scope の中で書く RunLog の record に ``fields`` を混ぜる。

    1 つの RunLog を並列の turn が共有しても（plugin の犬は子の RunLog を開かない）、backend が書く
    ``tool_use`` / ``permission_decision`` などが「どの turn のものか」を ``turn_seq`` と ``label`` で
    読めるようにするためのもの。ContextVar なので asyncio の task ごとに独立する。``debug_name`` は
    ``claude-debug.log`` の代わりに使うファイル名（turn ごとに debug log を分ける）。
    """

    fields: dict[str, Any]
    debug_name: str | None = None


_scope: ContextVar[RecordScope | None] = ContextVar("doggies_runlog_record_scope", default=None)


def current_record_scope() -> RecordScope | None:
    return _scope.get()


@contextmanager
def record_scope(fields: dict[str, Any], *, debug_name: str | None = None) -> Iterator[RecordScope]:
    """この with の間（同じ task の中）に書く record に ``fields`` を混ぜる。"""
    scope = RecordScope(fields=dict(fields), debug_name=debug_name)
    token = _scope.set(scope)
    try:
        yield scope
    finally:
        _scope.reset(token)


def _build_identity() -> dict[str, Any] | None:
    """実行コードの同定子（``build``）を best-effort で返す（#2238）。

    ``probe_build()`` は内部で全 probe を畳んでいるが、ここは**全犬の全 run が必ず通る**
    1 点なので、想定外の例外（distribution metadata の破損等）でも run の開始を妨げないよう
    もう一段包む。本 module の設計原則「I/O 失敗は主処理を止めない」と同じ扱いで、
    失敗は ``warnings.warn`` に落として ``build: null`` を残す（「取れなかった」ことも観測点。
    憲章 5）。
    """
    try:
        return probe_build()
    except Exception as exc:  # noqa: BLE001 — probe の失敗で run を止めない
        warnings.warn(f"RunLog build probe failed: {exc}", stacklevel=2)
        return None


#: host の記録を子の RunLog へ渡す env（#3144）。値は ``[{"ts": str, "event": str, "payload": dict}, ...]`` の JSON。
HANDOFF_ENV = "DOGGIES_RUNLOG_HANDOFF"


def _now() -> str:
    return datetime.now().isoformat(timespec="milliseconds")


def record_or_handoff(event: str, **payload: Any) -> dict[str, str]:
    """檻の子を起動する前の host の記録を、いま開いている RunLog か、無ければ子の RunLog に残す（#3144）。

    RunLog が開いていれば、そこへ書いて ``{}`` を返す（子へは渡さない。同じ事実を 2 か所に載せない）。
    開いていなければ（husky / doberman の会話のように、RunLog を子が開く経路）、子の env に足す
    ``{HANDOFF_ENV: ...}`` を返す。呼び手はこれを子の env に重ねる。書き写すのは ``RunLog.__enter__``。
    """
    runlog = current_runlog()
    if runlog is None:
        row = {"ts": _now(), "event": event, "payload": payload}
        # ASCII だけにして渡す（日本語のパスを含んでも、env の文字コードに左右されない）。
        return {HANDOFF_ENV: json.dumps([row])}
    runlog.event_sync(event, **payload)
    return {}


def merge_handoffs(*envs: dict[str, str]) -> dict[str, str]:
    """``record_or_handoff`` の戻り値をいくつか、子の env に重ねる 1 つにまとめる（行は渡した順。#3244）。

    1 つの子へ 2 件以上を渡すとき、そのまま重ねると後の値が前の値を上書きして行が消えるため。
    """
    rows = [row for env in envs if HANDOFF_ENV in env for row in json.loads(env[HANDOFF_ENV])]
    return {HANDOFF_ENV: json.dumps(rows)} if rows else {}


def _report_link_check_failed(path: Path | str, error: BaseException) -> None:
    """リンクかどうかを調べられなかったことを、いまの RunLog に残す。RunLog の外なら logging（#3302）。"""
    runlog = current_runlog()
    if runlog is None:
        paths.warn_link_check_failed(path, error)
    else:
        runlog.record_link_check_failed(path, error)


# 依存の向きは runlog → paths のまま。RunLog の外では _report_link_check_failed が logging に回す（#3302）。
paths.on_link_check_failed = _report_link_check_failed


def _display_path(project: Path, path: Path | str) -> str:
    """記録に書く綴り。project の中は相対、ホームの下は ``~/…``、ほかは絶対（#3302）。"""
    absolute = Path(os.path.abspath(path))
    for base, prefix in ((Path(os.path.abspath(project)), ""), (Path(os.path.abspath(Path.home())), "~/")):
        if absolute.is_relative_to(base):
            return prefix + absolute.relative_to(base).as_posix()
    return absolute.as_posix()


def current_runlog() -> "RunLog | None":
    """Return the ``RunLog`` active in the current async/sync context, if any.

    Helpers that need to tag their output to the running command (Claude SDK
    debug file path, tool activity recording, etc.) read this instead of
    taking a ``runlog=`` argument. Returns ``None`` when called outside any
    ``with RunLog(...):`` block — callers must have a legacy fallback.
    """
    return _current.get()


@dataclass
class RunLog:
    """One command execution's structured log directory.

    Construct with ``cwd`` (the project root where ``.doggies/logs/`` lives),
    ``dog`` (e.g. ``"husky"``), and ``run_kind`` (e.g. ``"task-42"`` or
    ``"listen"``). Use as a context manager so entry/exit are recorded in
    ``summary.json`` and the ``ContextVar`` is set/reset correctly.

    Example::

        with RunLog(cwd, dog="husky", run_kind=f"task-{task.seq}") as runlog:
            await runlog.event("plan_start", stage="plan", model="opus")
            runlog.write_summary(worker_attempts=2, approved=True)
    """

    cwd: Path
    dog: str
    run_kind: str
    started_at: datetime = field(default_factory=datetime.now)
    _summary_accum: dict[str, Any] = field(default_factory=dict, init=False, repr=False)
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False, repr=False)
    _cv_token: Token | None = field(default=None, init=False, repr=False)
    # ターン中 liveness の転送フック（#1036）。設定すると ``event`` / ``event_sync`` が
    # ディスク専用のフィルタを適用する前の record dict を同期的に受け取る。呼び出しは
    # best-effort（observer 内の例外は ``warnings.warn`` に落とす）で、ファイル書き込み
    # （主処理）を決して止めない。デフォルト ``None`` ＝ 既存の全呼び出し元は無影響。
    observer: Callable[[dict[str, Any]], None] | None = field(default=None, init=False, repr=False)
    # The host can omit sensitive fields from disk while live observers still receive the full event.
    disk_event_filter: Callable[[dict[str, Any]], dict[str, Any]] | None = field(default=None, init=False, repr=False)
    # 例外を投げずに run を failed 扱いにする理由（#1568）。``mark_failed`` だけが積む。
    # 「failed か」はこのリストが空でないことと同値なので、真偽フラグは別に持たない。
    _failed_reasons: list[dict[str, Any]] = field(default_factory=list, init=False, repr=False)
    # 同じ秒・同じ run_kind の run が既にあったときの通し番号（#2313）。``__enter__`` が決める。
    _collision: int = field(default=0, init=False, repr=False)
    # 書き出す値から秘密を伏せる関数（#2313）。plugin の犬の run では本体が secret の値を伏せる関数を
    # 置き、backend が直接書く record（tool の結果の preview など）・summary・claude の stderr の log を
    # すべてここに通す。``None`` なら何もしない（既存の全犬は無影響）。
    redact: Callable[[Any], Any] | None = field(default=None, init=False, repr=False)
    # run の dir までの途中（``.doggies`` / ``logs`` / ``logs/{dog}``）に symlink があった（#2461）。犬が書ける
    # project で host が辿って外へ書かないよう、見つけたら書き込みを全部やめる（run は止めない）。
    _refused: str | None = field(default=None, init=False, repr=False)
    # run の dir を掴んだ fd（POSIX）。events / summary はこの fd に相対で開くので、途中の dir の差し替えに乗らない。
    _dir_fd: int | None = field(default=None, init=False, repr=False)
    # Windows: 途中の dir と run の dir の handle（CRT fd）。持っている間は差し替えられない。
    _dir_handles: list[int] = field(default_factory=list, init=False, repr=False)
    _claimed: bool = field(default=False, init=False, repr=False)
    # 書き込み中の ``events.jsonl``（端末内の作業分。Issue #540）。``None`` は、まだ書いていないか、案件へ直接書く run。
    _spool: Path | None = field(default=None, init=False, repr=False)
    _spool_fd: int | None = field(default=None, init=False, repr=False)
    # 最初のイベントで決め、run の途中で書き先を変えない（前半と後半が別のファイルに分かれないように）。
    _events_started: bool = field(default=False, init=False, repr=False)
    # 別スレッド（会議後処理の中断）の書き込みと、配置を重ねない。
    _events_lock: threading.RLock = field(default_factory=threading.RLock, init=False, repr=False)
    # リンクかどうかを調べられなかったパス（表示の綴り）と回数（#3302）。event は同じパスにつき 1 回だけ書く。
    _link_check_failures: dict[str, int] = field(default_factory=dict, init=False, repr=False)

    def __post_init__(self) -> None:
        _check_name("dog", self.dog)
        _check_name("run_kind", self.run_kind)

    @classmethod
    def existing(cls, project: Path, dog: str, run_id: str) -> RunLog:
        """既にある run を指す。その run の dir が消えていても、新しくは作らない。"""
        try:
            stamp, run_kind = datetime.strptime(run_id[:15], "%Y%m%d-%H%M%S"), run_id[16:]
            run = cls(cwd=project, dog=dog, run_kind=run_kind, started_at=stamp)
        except ValueError as exc:
            raise OSError(f"run の名前が不正です: {dog}/{run_id}") from exc
        run._claimed = True
        return run

    @property
    def run_id(self) -> str:
        """``{YYYYMMDD-HHMMSS}-{run_kind}``。同じ秒に同じ run_kind の run が既にあれば ``-{n}``（n ≥ 2）を足す。"""
        stamp = self.started_at.strftime("%Y%m%d-%H%M%S")
        suffix = f"-{self._collision}" if self._collision else ""
        return f"{stamp}-{self.run_kind}{suffix}"

    @property
    def dir(self) -> Path:
        return self.cwd / LOGS_DIR / self.dog / self.run_id

    @property
    def events_path(self) -> Path:
        """いま記録がある場所。書いている間は端末内の作業分、配置した後は案件の ``events.jsonl``（Issue #540）。"""
        return self._spool or self._placed_events_path

    @property
    def _placed_events_path(self) -> Path:
        return self.dir / "events.jsonl"

    @property
    def summary_path(self) -> Path:
        return self.dir / "summary.json"

    @property
    def claude_debug_path(self) -> Path:
        return self.dir / "claude-debug.log"

    @property
    def claude_stderr_path(self) -> Path:
        return self.dir / "claude-stderr.log"

    @property
    def confined_stderr_path(self) -> Path:
        return self.dir / "confined-stderr.log"

    def ensure_dir(self) -> None:
        """run の dir を確保する。``with`` を通らない呼び手のために ``_claim_dir`` を 1 回だけ通す。"""
        if not self._claimed:
            self._claim_dir()

    @property
    def debug_path(self) -> Path:
        """SDK の ``debug-file``。record scope が ``debug_name`` を持てばそのファイル（turn ごと）。"""
        scope = _scope.get()
        return self.dir / scope.debug_name if scope is not None and scope.debug_name else self.claude_debug_path

    def redact_value(self, value: Any) -> Any:
        return self.redact(value) if self.redact is not None else value

    def _build_event(self, event: str, stage: str | None, level: str, payload: dict[str, Any]) -> dict[str, Any]:
        scope = _scope.get()
        if scope is not None:
            payload = {**scope.fields, **payload}
        return {
            "ts": _now(),
            "level": level,
            "stage": stage,
            "event": event,
            "payload": self.redact_value(payload),
        }

    def _open_regular(self, path: Path, flags: int) -> int:
        """run の dir の中の file を、symlink を辿らず（``O_NOFOLLOW``）・FIFO 等で待たず（``O_NONBLOCK``）開く。

        project は犬（LLM）が書ける場所。host が turn の途中にここへ書く経路（#2451 の中継、shepherd の host run）で、
        犬が先に置いた symlink を辿って host の file に書かない、FIFO を置かれて host が止まらない（#2461）。
        POSIX では ``_claim_dir`` が掴んだ run の dir の fd に相対で開く（途中の dir を差し替えられても乗らない）。
        開けた物が regular file でない・別名（hardlink）を持つなら閉じて ``OSError``。
        Windows は途中の dir の handle を持ったまま ``CreateFileW(OPEN_REPARSE_POINT)`` で開く。
        どちらも無い OS では path で開く。
        """
        if self._refused is not None:
            raise OSError(f"RunLog は書きません（{self._refused} がリンクか、リンクかどうかを調べられない）")
        if self._dir_fd is not None:
            fd = os.open(path.name, flags | _O_NOFOLLOW | _O_NONBLOCK, 0o644, dir_fd=self._dir_fd)
        elif _HAS_DIR_FD:
            # ``with`` を出た後（fd は閉じた）に書く呼び手も、path に戻さず同じ鎖で run の dir を掴み直す。
            dfd = self._walk_fd(create=False)
            try:
                fd = os.open(path.name, flags | _O_NOFOLLOW | _O_NONBLOCK, 0o644, dir_fd=dfd)
            finally:
                os.close(dfd)
        elif _WINDOWS:
            # 途中の dir の handle を持った状態で、最後の名前だけ reparse point を拒んで開く。
            with self._pinned_windows():
                disposition = 1 if flags & os.O_EXCL else 4  # CREATE_NEW / OPEN_ALWAYS
                fd = _windows_open(path, directory=False, disposition=disposition, append=bool(flags & os.O_APPEND))
        else:
            fd = os.open(path, flags | _O_NOFOLLOW | _O_NONBLOCK, 0o644)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise OSError(f"{path.name} が regular file ではありません")
            if st.st_nlink > 1:  # 別名（hardlink）で host の file に書かされない。檻の hardlink deny の二重底
                raise OSError(f"{path.name} に別名があります（nlink={st.st_nlink}）")
        except OSError:
            os.close(fd)
            raise
        return fd

    def _write_event_line(self, record: dict[str, Any]) -> None:
        self.ensure_dir()
        if self.disk_event_filter is not None:
            record = self.disk_event_filter(record)
        with self._events_lock:
            if not self._events_started:
                self._events_started = True
                self._open_spool()
            line = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
            if self._spool_fd is not None:
                runlog_spool.write_all(self._spool_fd, line)
                return
            # 配置に失敗した後の行は、配置できなかった作業分の続きに足す。それ以外は案件のファイルへ直接。
            if self._spool is not None:
                fd = runlog_spool.open_locked(self._spool)
            else:
                fd = self._open_regular(self._placed_events_path, os.O_WRONLY | os.O_APPEND | os.O_CREAT)
            try:
                runlog_spool.write_all(fd, line)
            finally:
                os.close(fd)

    def _open_spool(self) -> None:
        """この run の作業分を端末内に作る。作れなければ案件へ直接書き、理由を残す（記録を失わない方を優先する）。"""
        if self._refused is not None or not (self._dir_fd is not None or self._dir_handles or self.dir.is_dir()):
            return  # run の dir を確保できていない。案件へ書く経路が従来どおり理由つきで失敗する
        directory = runlog_spool.writer_dir(self.cwd)
        if directory is None:
            self.event_sync("runlog_spool_unavailable", level="warning", reason="session_tmp_not_given")
            return
        spool = directory / runlog_spool.entry_name(self.dog, self.run_id)
        try:
            self._spool_fd = runlog_spool.open_locked(spool, create=True)
        except OSError as exc:
            self.event_sync(
                "runlog_spool_unavailable",
                level="warning",
                reason=type(exc).__name__,
                errno=exc.errno,
                winerror=getattr(exc, "winerror", None),
            )
            return
        self._spool = spool

    def publish_events(self) -> None:
        """端末内の作業分を案件の ``events.jsonl`` として配置する（Issue #540）。``with`` を抜けずに終わる呼び手も使う。

        配置できなければ作業分を残す。次に同じ案件の RunLog を開いたときに
        :func:`runlog_recovery.recover_events` がやり直す。
        """
        with self._events_lock:
            fd, spool = self._spool_fd, self._spool
            if fd is None or spool is None:
                return
            self._spool_fd = None
            failure: OSError | None = None
            size = os.fstat(fd).st_size
            try:
                self._place_events(fd)
            except OSError as exc:
                failure = exc
            finally:
                os.close(fd)
            if failure is None:
                self._spool = None
                runlog_spool.discard(spool)
                return
            warnings.warn(f"RunLog events placement failed: {failure}", stacklevel=2)
            self.write_summary(
                events_unplaced={"reason": runlog_spool.unplaced_reason(failure), "errno": failure.errno, "bytes": size}
            )

    def _place_events(self, spool_fd: int) -> None:
        """``spool_fd`` の中身を ``events.jsonl`` として置き、読み直して確かめる。別の内容があれば変えずに上げる。"""
        if self._holds(spool_fd):
            return
        tmp = self._placed_events_path.with_suffix(".jsonl.tmp")
        self._unlink(tmp)
        fd = self._open_regular(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
        try:
            runlog_spool.copy(spool_fd, fd)
        finally:
            os.close(fd)
        self._replace_retrying(tmp, self._placed_events_path)
        if not self._holds(spool_fd):
            raise runlog_spool.EventsMismatch("配置した events.jsonl を確かめられません")

    def _holds(self, spool_fd: int) -> bool:
        """案件の ``events.jsonl`` が作業分を含むか。無いか空なら ``False``、別の内容なら ``EventsMismatch``。"""
        try:
            fd = self._open_events_to_read()
        except FileNotFoundError:
            return False
        try:
            if os.fstat(fd).st_size == 0:
                return False
            if not runlog_spool.starts_with(fd, spool_fd):
                raise runlog_spool.EventsMismatch("events.jsonl に別の内容があります")
            return True
        finally:
            os.close(fd)

    def _open_events_to_read(self) -> int:
        if not _WINDOWS:
            return self._open_regular(self._placed_events_path, os.O_RDONLY)
        with self._pinned_windows():
            if paths.is_link(self._placed_events_path):
                raise OSError(f"{self._placed_events_path.name} はリンクです")
            return os.open(self._placed_events_path, os.O_RDONLY | getattr(os, "O_BINARY", 0))

    def _notify_observer(self, record: dict[str, Any]) -> None:
        if self.observer is None:
            return
        try:
            self.observer(record)
        except Exception as exc:  # noqa: BLE001 — observer の失敗で run を止めない
            warnings.warn(f"RunLog observer failed: {exc}", stacklevel=3)

    async def event(
        self,
        event: str,
        *,
        stage: str | None = None,
        level: str = "info",
        **payload: Any,
    ) -> None:
        """Append an event to ``events.jsonl`` (async, lock-serialized).

        Use from async call sites (especially parallel jobs that share one
        RunLog). I/O failure emits ``warnings.warn`` and continues.
        """
        record = self._build_event(event, stage, level, payload)
        try:
            async with self._lock:
                self._write_event_line(record)
        except OSError as exc:
            warnings.warn(f"RunLog.event write failed: {exc}", stacklevel=2)
        self._notify_observer(record)

    def event_sync(
        self,
        event: str,
        *,
        stage: str | None = None,
        level: str = "info",
        **payload: Any,
    ) -> None:
        """Synchronous event append for non-async call sites.

        Append-mode file semantics make single-line writes atomic on POSIX
        even without a lock, which is good enough for sync paths that never
        overlap with parallel async jobs.
        """
        record = self._build_event(event, stage, level, payload)
        try:
            self._write_event_line(record)
        except OSError as exc:
            warnings.warn(f"RunLog.event_sync write failed: {exc}", stacklevel=2)
        self._notify_observer(record)

    def mark_failed(self, reason: str, **fields: Any) -> None:
        """例外を投げずに run を ``failed`` として確定させる (#1568)。

        ``reason`` は呼び出し側が決める短い機械可読ラベル（呼び出し側の語彙。ここでは例示もしない
        — 共有基盤が特定ドメインの理由名を知っている形にしないため）で、
        ``fields`` はその理由に固有の付随情報。**RunLog は中身を解釈しない** — どの理由が
        どういう意味かを知るのは呼び出し側（ドメインを知っている層）の責務で、ここは
        「理由が 1 件でも積まれたら failed」という lifecycle 判定だけを持つ。
        ``services/{provider}/`` の ``Channel`` が View / Form を解釈せず運ぶだけなのと同型。

        こうしておかないと、「例外なしで failed にしたい」要求が出るたびに専用フィールドと
        ``__exit__`` の ``or`` 節が積み増され、全犬が通る共有基盤がドメイン判定の集積所に
        なる。

        累積を RunLog 側に置くのは、1 run に複数の stage session（＝複数 backend
        インスタンス）が並ぶ犬がいるため（plugin の犬の多工程の run 等）。呼び出し側に
        溜めると後続の ``write_summary`` が前段のリストを丸ごと上書きしてしまう。
        """
        self._failed_reasons.append({"reason": reason, **fields})
        self.write_summary(failed_reasons=list(self._failed_reasons))

    def write_summary(self, **extra: Any) -> None:
        """Atomically (re)write ``summary.json``.

        Each call merges ``extra`` into the accumulated summary dict and
        rewrites the whole file via ``tmp.replace()`` so a crash mid-write
        never leaves a partial JSON on disk. Safe to call many times during
        a run — the final call wins.
        """
        self._summary_accum.update(extra)
        payload = {
            "dog": self.dog,
            "run_kind": self.run_kind,
            "run_id": self.run_id,
            "started_at": self.started_at.isoformat(timespec="seconds"),
            **self._summary_accum,
        }
        payload = self.redact_value(payload)
        try:
            self.ensure_dir()
            tmp = self.summary_path.with_suffix(".json.tmp")
            # 一時名は O_EXCL で新しく作る（犬が先に置いた symlink を辿らない。#2461）。前回の落ちた run の
            # 残りがあれば消してから。replace は symlink そのものを置き換えるので summary.json 側は安全。
            self._unlink(tmp)
            fd = self._open_regular(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
            # events_path() は encoding="utf-8" 明示済みだが、summary.json だけ未指定で locale 依存だった
            # （#1935）。ja-JP Windows（cp932）で日本語値は cp932 バイトになり、CP932 外の文字は
            # UnicodeEncodeError で書き込み自体が失敗する。明示後は任意の Unicode 文字列を符号化できる。
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(json.dumps(payload, ensure_ascii=False, indent=2))
            self._replace_retrying(tmp, self.summary_path)
        except OSError as exc:
            warnings.warn(f"RunLog.write_summary failed: {exc}", stacklevel=2)
            # 失敗したこと自体を残す（#41）。最後の状態は残った summary.json.tmp にある。
            self.event_sync(
                "summary_write_failed",
                level="warning",
                error_type=type(exc).__name__,
                errno=exc.errno,
                winerror=getattr(exc, "winerror", None),
                attempts=getattr(exc, "_doggies_attempts", 1),
            )

    def increment_summary(self, **increments: int | float) -> None:
        """Merge numeric increments into the in-memory summary.

        The caller owns the vocabulary (for example ``turn_count`` and
        ``total_cost_usd``); RunLog only provides the lifecycle-safe addition
        primitive. This keeps cost semantics in ``domain/common/telemetry``
        while ensuring a failed turn's totals survive the final failed-status
        write.
        """
        updated: dict[str, int | float] = {}
        for key, increment in increments.items():
            current = self._summary_accum.get(key, 0)
            if not isinstance(current, (int, float)) or isinstance(current, bool):
                current = 0
            updated[key] = current + increment
        self.write_summary(**updated)

    def __enter__(self) -> RunLog:
        """Open the run, stamping *which build of the code* is about to run (#2238).

        ``build`` を ``summary.json`` に置くのは、``__enter__`` が **15 経路 / 6 犬が必ず通る
        唯一の RunLog 開始点**だから。犬ごとの開始 event（``lead_start`` …）に
        足すと同じ語彙を 6 犬ぶん増やすことになり、憲章 5 の「新形式は最後の手段」に反する。
        ``summary.json`` なら ``events.jsonl`` を 1 行も持たない run にも残る。

        shepherd の ``env_snapshot.payload.snapshot.build`` は**そのまま残す**（#2238 意思決定 2）。
        ``probe_build()`` は ``lru_cache`` なので同一プロセスでは同じ値が両方に載り drift しない。
        """
        self._claim_dir()
        self._cv_token = _current.set(self)
        self.write_summary(status="running", build=_build_identity())
        self._replay_handoff()
        from doggies.services import runlog_recovery  # runlog_recovery が本 module を import するので遅延する

        self.record_recovery(runlog_recovery.recover_events(self.cwd))
        return self

    def record_recovery(self, recovery: dict[str, Any]) -> None:
        if recovery:
            level = "warning" if recovery["kept"] else "info"
            self.event_sync("runlog_events_recovered", level=level, **recovery)

    def _replay_handoff(self) -> None:
        """``record_or_handoff`` が host から渡した記録を、この run の ``events.jsonl`` に書き写す（#3144）。

        ``ts`` は host が記録した時刻のまま、``stage`` は無し。読んだら env から消す（次に開く RunLog にも
        孫プロセスにも載せない）。値が壊れていても run は止めず、捨てたことを警告で残す。
        """
        raw = os.environ.pop(HANDOFF_ENV, None)
        if not raw:
            return
        try:
            rows = [(str(row["ts"]), str(row["event"]), dict(row["payload"])) for row in json.loads(raw)]
        except (ValueError, TypeError, KeyError) as exc:
            warnings.warn(f"RunLog handoff dropped: {type(exc).__name__}", stacklevel=2)
            return
        for ts, event, payload in rows:
            try:
                self._write_event_line(self._build_event(event, None, "info", payload) | {"ts": ts})
            except OSError as exc:
                warnings.warn(f"RunLog handoff write failed: {exc}", stacklevel=2)

    def _claim_dir(self) -> None:
        """run のディレクトリを**新しく作れたもの**に決める（#2313）。途中の dir は symlink を辿らない（#2461）。

        ``run_id`` は秒の精度なので、同じ verb を 1 秒以内に 2 回起動すると同じディレクトリに書かれていた。
        ``mkdir(exist_ok=False)`` はプロセスをまたいで原子的なので、作れなかったら通し番号を進める。

        project は犬が書ける場所なので、``.doggies`` → ``logs`` → ``logs/{dog}`` を 1 段ずつ **fd で掴みながら**
        作り（``mkdir`` と ``open(O_DIRECTORY | O_NOFOLLOW)`` を同じ親 fd に相対で行う）、symlink なら辿らずに
        この run の書き込みを全部やめる。Windows は ``CreateFileW(OPEN_REPARSE_POINT)`` の handle を段ごとに持つ
        （``_pin_windows``）。どちらも無い OS では path で同じ順に作り、lstat の検査だけ。
        """
        self._claimed = True
        try:
            self.cwd.mkdir(parents=True, exist_ok=True)
            if _HAS_DIR_FD:
                self._claim_dir_with_fd()
            elif _WINDOWS:
                self._dir_handles = self._pin_windows(create=True)
            else:
                self._claim_dir_with_paths()
        except OSError as exc:  # 書けない置き場でも run は止めない（本 module の原則）
            if self._refused is None:  # symlink の拒否は _refuse_dir が既に warning を出している
                warnings.warn(f"RunLog dir claim failed: {exc}", stacklevel=3)

    def _refuse_dir(self, path: Path) -> None:
        self._refused = str(path)
        warnings.warn(f"RunLog dir claim refused: {path} はリンクか、リンクかどうかを調べられない", stacklevel=4)

    def _claim_dir_with_fd(self) -> None:
        self._dir_fd = self._walk_fd(create=True)

    def _walk_fd(self, *, create: bool) -> int:
        """``cwd`` から run の dir まで、親の fd に相対で 1 段ずつ開いて run の dir の fd を返す。

        ``create`` なら途中の dir を作り、run の dir は新しく作れた名前に決める（#2313 の通し番号）。途中が symlink
        （``O_NOFOLLOW`` で開けない）なら ``_refused`` にして ``OSError``。呼び手が fd を閉じる。
        """
        fd = os.open(
            self.cwd, os.O_RDONLY | _O_DIRECTORY
        )  # project の root は利用者が選んだ path。ここだけは辿ってよい
        try:
            current = self.cwd
            for part in self.dir.parent.relative_to(self.cwd).parts:
                current = current / part
                if create:
                    try:
                        os.mkdir(part, 0o777, dir_fd=fd)
                    except FileExistsError:
                        pass
                fd = self._descend(fd, part, current)
            if create:
                while True:
                    try:
                        os.mkdir(self.run_id, 0o777, dir_fd=fd)
                        break
                    except FileExistsError:
                        self._collision = 2 if self._collision == 0 else self._collision + 1
            return self._descend(fd, self.run_id, self.dir)
        except BaseException:
            os.close(fd)
            raise

    def _descend(self, fd: int, part: str, current: Path) -> int:
        """``fd`` の中の ``part`` を symlink を辿らずに開いて ``fd`` を閉じ、新しい fd を返す。symlink なら拒む。"""
        try:
            nfd = os.open(part, os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW, dir_fd=fd)
        except OSError:
            if paths.is_link(current):
                self._refuse_dir(current)
            raise
        os.close(fd)
        return nfd

    def _claim_dir_with_paths(self) -> None:
        current = self.cwd
        for part in self.dir.parent.relative_to(self.cwd).parts:
            current = current / part
            if paths.is_link(current):
                self._refuse_dir(current)
                return
            current.mkdir(exist_ok=True)
        while True:
            try:
                self.dir.mkdir()
                return
            except FileExistsError:
                self._collision = 2 if self._collision == 0 else self._collision + 1

    def _unlink(self, path: Path) -> None:
        try:
            if _HAS_DIR_FD:
                with self._run_dir_fd() as dfd:
                    os.unlink(path.name, dir_fd=dfd)
            elif _WINDOWS:
                with self._pinned_windows():
                    os.unlink(path)
            else:
                os.unlink(path)
        except FileNotFoundError:
            pass

    def _replace_retrying(self, src: Path, dst: Path) -> int:
        """同期クライアントが掴んでいる間（共有違反 32 / アクセス拒否 5）だけ、短く待ってやり直す（#41）。

        試した回数を返す。やり直しても通らない・ほかの ``OSError`` のときは、試した回数を
        ``_doggies_attempts`` に載せてそのまま上げる。
        """
        for attempt, delay in enumerate((*_REPLACE_RETRY_DELAYS, None), start=1):
            try:
                self._replace(src, dst)
                return attempt
            except OSError as exc:
                if delay is None or getattr(exc, "winerror", None) not in _REPLACE_RETRY_WINERRORS:
                    exc._doggies_attempts = attempt  # type: ignore[attr-defined]
                    raise
                time.sleep(delay)
        raise AssertionError("unreachable")

    def _replace(self, src: Path, dst: Path) -> None:
        """同じ run の dir の中で置き換える（rename は symlink そのものを置き換えるので dst 側は安全）。"""
        if _HAS_DIR_FD:
            with self._run_dir_fd() as dfd:
                os.rename(src.name, dst.name, src_dir_fd=dfd, dst_dir_fd=dfd)
        elif _WINDOWS:
            with self._pinned_windows():
                os.replace(src, dst)
        else:
            os.replace(src, dst)

    def _pin_windows(self, *, create: bool) -> list[int]:
        """Windows: ``.doggies`` → ``logs`` → ``logs/{dog}`` → run の dir の handle を順に開いて持つ。

        各段は ``mkdir``（あれば無視）→ ``CreateFileW(OPEN_REPARSE_POINT)`` で、reparse point なら ``_refused`` に
        して ``OSError``。持っている handle は ``FILE_SHARE_DELETE`` 無しなので、下の段を開く間に上の段を差し替え
        られない。
        """
        handles: list[int] = []
        try:
            current = self.cwd
            for part in self.dir.parent.relative_to(self.cwd).parts:
                current = current / part
                if create:
                    current.mkdir(exist_ok=True)
                handles.append(self._open_windows_dir(current))
            if create:
                while True:
                    try:
                        self.dir.mkdir()
                        break
                    except FileExistsError:
                        self._collision = 2 if self._collision == 0 else self._collision + 1
            handles.append(self._open_windows_dir(self.dir))
            return handles
        except BaseException:
            for fd in reversed(handles):
                os.close(fd)
            raise

    def _open_windows_dir(self, current: Path) -> int:
        try:
            return _windows_open(current, directory=True, disposition=3)
        except OSError:
            if paths.is_link(current):
                self._refuse_dir(current)
            raise

    @contextmanager
    def _pinned_windows(self) -> Iterator[None]:
        """Windows: 途中の dir の handle を持った状態。``with`` を出た後なら掴み直して、使い終わりに閉じる。"""
        if self._dir_handles:
            yield
            return
        handles = self._pin_windows(create=False)
        try:
            yield
        finally:
            for fd in reversed(handles):
                os.close(fd)

    @contextmanager
    def _run_dir_fd(self) -> Iterator[int]:
        """掴んである run の dir の fd。``with`` を出た後なら同じ鎖で掴み直して、使い終わりに閉じる。"""
        if self._dir_fd is not None:
            yield self._dir_fd
            return
        dfd = self._walk_fd(create=False)
        try:
            yield dfd
        finally:
            os.close(dfd)

    def _release_dir(self) -> None:
        if self._dir_fd is not None:
            os.close(self._dir_fd)
            self._dir_fd = None
        for fd in reversed(self._dir_handles):
            os.close(fd)
        self._dir_handles = []

    def record_link_check_failed(self, path: Path | str, error: BaseException) -> None:
        """リンクかどうかを調べられず、リンクとして扱ったこと（#3302）。同じパスは 1 回だけ書き、回数は summary に。

        パスは project の中なら相対、ホームの下なら ``~`` からの綴りで書く（ホームの絶対パスを出さない）。
        """
        shown = _display_path(self.cwd, path)
        seen = self._link_check_failures.get(shown, 0)
        self._link_check_failures[shown] = seen + 1
        if seen:
            return
        self.event_sync(
            "link_check_failed",
            level="warning",
            path=shown,
            error=type(error).__name__,
            errno=getattr(error, "errno", None),
            winerror=getattr(error, "winerror", None),
        )

    def record_failure(self, kind: str, message: str) -> None:
        """run を失敗として閉じる記録（``run_failed`` イベントと ``summary.json`` の ``failed``）。

        ``__exit__`` が例外で抜けた run に使う唯一の書き手。例外で ``with`` を抜けられない呼び手
        （event loop が固まったまま自分のプロセスを終える会議後処理の中断、#2892）もここを使い、
        run の終わりの記録を 2 系統にしない。
        """
        ended_at = datetime.now().isoformat(timespec="seconds")
        self.event_sync("run_failed", level="error", kind=kind, message=message)
        self.write_summary(status="failed", ended_at=ended_at, error_type=kind, error_message=message)

    def __exit__(self, exc_type: type | None, exc: BaseException | None, tb: object) -> None:
        """Close the run, recording *why* it failed when it failed (#1565).

        Before #1565 ``exc`` was used only as a boolean for ``status``, so a run
        that died before any dog-level handler ran (e.g. a ``PermissionError``
        raised during startup) left ``events.jsonl`` at its single ``*_start``
        line and ``summary.json`` with a bare ``status: "failed"`` — the reason
        survived nowhere and diagnosis had to fall back on timing correlation.

        The failure keys are deliberately **not** ``error``: several call sites
        already write their own, richer ``error`` into the summary *before*
        raising (``commands/shepherd/listen.py`` flushes the real audio failure
        reason and then raises ``SystemExit(1)``), and reusing the key here
        would clobber that with ``str(SystemExit(1))`` == ``"1"``. Do not
        "unify" these onto ``error``.
        """
        ended_at = datetime.now().isoformat(timespec="seconds")
        if self._link_check_failures:
            self._summary_accum["link_check_failed"] = {
                "paths": len(self._link_check_failures),
                "checks": sum(self._link_check_failures.values()),
            }
        try:
            if exc is not None:
                # str() が空の例外（NotImplementedError() 等）でも失敗理由を残す（#1699）。
                # 犬側の handler が既に ``error`` イベントを出している経路とは重複しうるが、
                # 「failed な run には必ず失敗行が 1 行以上ある」構造保証を優先する。
                self.record_failure(type(exc).__name__, str(exc) or type(exc).__name__)
            elif self._failed_reasons:
                # ``failed`` は例外由来とは限らない（#1568）。``mark_failed`` が理由を積んだ run も
                # 失敗である。観測点で raise すると課金済みのターンを中断するだけで何も救えない
                # ため、例外を投げずにここへ畳む。理由の意味は解釈しない（積まれたか否かだけ見る）。
                # ``error_type`` / ``error_message`` は付けない — 例外は起きていないため。
                self.write_summary(status="failed", ended_at=ended_at)
            else:
                self.write_summary(status="completed", ended_at=ended_at)
        finally:
            if self._cv_token is not None:
                _current.reset(self._cv_token)
                self._cv_token = None
            self.publish_events()
            self._release_dir()


def events_file(run_dir: Path) -> Path:
    """``run_dir`` の記録を読む場所。案件に配置済みならそれを、まだなら端末内の作業分を返す（Issue #540）。

    どちらも無ければ案件の ``events.jsonl``（読み手は従来どおり「無い」と扱う）。
    """
    placed = run_dir / "events.jsonl"
    if os.path.lexists(placed):
        return placed
    dog_dir = run_dir.parent
    return runlog_spool.find(dog_dir.parents[len(LOGS_DIR.parts)], dog_dir.name, run_dir.name) or placed
