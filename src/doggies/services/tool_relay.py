"""檻の中の犬が turn の途中で host に道具を頼む中継（#2451、#2421 子 ③b・意思決定 12・18）。

封筒は ③a（#2441）と同じ ``request.json`` / ``result.json``。置き場は会話の session tmp の ``tools/{id}/``
（檻の中では ``TMPDIR`` がそこを指し、host は ``confinement.conversation_session_tmp`` で同じ dir を引く）。

- **host**（``RelayServer``）: turn の間だけ thread で待ち受ける。``tools/.relay``（host の pid 等を書いた JSON）が
  待ち受けの目印。新しい ``request.json`` を見つけたら ``runner`` に渡し、``runner`` が同じ dir に **最後に**
  ``relay_result.json``（結果）か ``refused.json``（拒否）を書く。
- **犬側**（``request_via_relay``）: ``.relay`` が無ければ ``relay_not_available``。あれば request を書いて
  ``relay_result.json`` / ``refused.json`` を待つ（既定 600 秒。``DOGGIES_TOOL_RELAY_TIMEOUT``）。

**session tmp は犬（LLM）が自由に書ける場所**なので、host がそこへ触るときは ``RequestDir`` の作法に従う:
symlink を辿らない（``O_NOFOLLOW`` / ``lstat``）、dir は fd で掴んで途中の差し替えに乗らない（``dir_fd``）、
既存の名前に上書きしない（``O_EXCL``）、request は大きさの上限つきで regular file だけ読む。道具そのものは
host 自身の一時 dir で動く（``plugin_tool._invoke``）ので、犬が request の dir に何を置いても道具の入力・出力に
ならない。``dir_fd`` の無い OS（Windows）では path と ``lstat`` の検査だけになる（差し替えの競合は残る）。

socket も常駐プロセスも持たない（憲章 3）。request / result はそのまま RunLog の材料になる（憲章 5）。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import threading
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from doggies.paths import is_link, is_link_stat

#: session tmp の下の中継 dir と、待ち受けの目印。
RELAY_DIRNAME = "tools"
RELAY_MARKER = ".relay"
REQUEST_FILE = "request.json"
RELAY_RESULT_FILE = "relay_result.json"
REFUSED_FILE = "refused.json"

#: 犬側が host の結果を待つ上限（秒）と、host / 犬が file を見に行く間隔（秒）。
DEFAULT_TIMEOUT_SECONDS = 600.0
TIMEOUT_ENV = "DOGGIES_TOOL_RELAY_TIMEOUT"
POLL_SECONDS = 0.5

#: request の id の形（``new_request_id``）。host はこの形の dir だけを request として扱う。
_ID_RE = re.compile(r"^[0-9a-f]{16}$")
#: host が読む request.json の大きさの上限（犬が巨大な file を置いても読み込まない）。
REQUEST_MAX_BYTES = 1 << 20

_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_HAS_DIR_FD = os.open in os.supports_dir_fd and os.stat in os.supports_dir_fd and os.rename in os.supports_dir_fd


class RelayUnavailable(RuntimeError):
    """host が待ち受けを起こせない（``reason`` は RunLog / 表示用の名前）。"""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


def relay_dir(session_tmp: Path) -> Path:
    return session_tmp / RELAY_DIRNAME


def cage_session_tmp() -> Path | None:
    """檻の中から見た session tmp（enforcement が ``TMPDIR`` を向けている）。無ければ ``None``。"""
    raw = os.environ.get("TMPDIR") or os.environ.get("TMP") or os.environ.get("TEMP")
    return Path(raw) if raw else None


def new_request_id() -> str:
    return uuid.uuid4().hex[:16]


def _is_plain_dir(st: os.stat_result) -> bool:
    return stat.S_ISDIR(st.st_mode) and not stat.S_ISLNK(st.st_mode)


def _owned_by_me(st: os.stat_result) -> bool:
    """同じ uid が作った物か（uid の無い OS では常に真）。共有 ``/tmp`` で他の利用者が先に作った dir に乗らない。"""
    return not hasattr(os, "getuid") or st.st_uid == os.getuid()


def _others_can_write(st: os.stat_result) -> bool:
    """誰でも書ける mode か。group の書き込みは見ない（umask 002 の端末で session tmp が 0775 になるため。uid の検査が
    request ごとに掛かるので、同じ group の他人が置いた request は owner が違って拾われない）。"""
    return hasattr(os, "getuid") and bool(st.st_mode & stat.S_IWOTH)


class RequestDir:
    """犬が書ける dir を host が触るときの作法（module docstring）。``fd`` が ``None`` なら path で代用する。

    ``runner`` が受け取る request の dir もこれ。``path`` は表示・RunLog 用で、書くのは ``write_result`` /
    ``write_refused`` 経由。project の中の RunLog の dir（犬が書ける）へ host が写すときも同じ作法を使う。
    """

    def __init__(self, path: Path, fd: int | None) -> None:
        self.path = path
        self._fd = fd

    @classmethod
    def open(cls, path: Path) -> RequestDir:
        """``path`` が symlink / junction でない本物の dir であることを lstat で確かめて掴む。違えば ``OSError``。"""
        st = os.lstat(path)
        if not _is_plain_dir(st) or is_link_stat(st):
            raise NotADirectoryError(f"{path} is not a plain directory")
        if not _owned_by_me(st):
            raise PermissionError(f"{path} is owned by uid {st.st_uid}, not {os.getuid()}")
        fd = os.open(path, os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW) if _HAS_DIR_FD else None
        return cls(path, fd)

    def close(self) -> None:
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None

    def _at(self, name: str) -> tuple[str, dict[str, Any]]:
        return (name, {"dir_fd": self._fd}) if self._fd is not None else (str(self.path / name), {})

    def names(self) -> list[str]:
        return sorted(os.listdir(self._fd if self._fd is not None else self.path))

    def lstat(self, name: str) -> os.stat_result | None:
        target, kw = self._at(name)
        try:
            return os.stat(target, follow_symlinks=False, **kw)
        except OSError:
            return None

    def exists(self, name: str) -> bool:
        return self.lstat(name) is not None

    def subdir(self, name: str) -> RequestDir:
        """``name`` が本物の dir なら掴む（symlink は ``OSError``）。"""
        target, kw = self._at(name)
        if self._fd is None:
            return RequestDir.open(Path(target))
        st = os.stat(target, follow_symlinks=False, **kw)
        if not _is_plain_dir(st):
            raise NotADirectoryError(f"{self.path / name} is not a plain directory")
        if not _owned_by_me(st):
            raise PermissionError(f"{self.path / name} is owned by another uid")
        return RequestDir(self.path / name, os.open(target, os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW, **kw))

    def read_json(self, name: str, *, limit: int = REQUEST_MAX_BYTES) -> Any:
        """regular file で ``limit`` 以下だけ読む。symlink・大きすぎ・壊れていれば ``OSError`` / ``ValueError``。"""
        target, kw = self._at(name)
        fd = os.open(target, os.O_RDONLY | _O_NOFOLLOW, **kw)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise OSError(f"{name} is not a regular file")
            if st.st_size > limit:
                raise OSError(f"{name} is larger than {limit} bytes")
            with os.fdopen(fd, "r", encoding="utf-8") as f:
                fd = -1
                return json.loads(f.read())
        finally:
            if fd >= 0:
                os.close(fd)

    def write_json(self, name: str, data: dict[str, Any]) -> None:
        """一時名に ``O_EXCL`` で作って書き、rename で ``name`` に置く。

        ``name`` に犬が symlink を置いていても辿らず、link そのものを置き換える。
        """
        tmp = f".{name}.tmp"
        self.unlink(tmp)
        target, kw = self._at(tmp)
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_NOFOLLOW, 0o600, **kw)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(data, ensure_ascii=False, indent=2))
        if self._fd is not None:
            os.rename(tmp, name, src_dir_fd=self._fd, dst_dir_fd=self._fd)
        else:
            os.replace(target, str(self.path / name))

    def copy_in(self, name: str, src: Path) -> None:
        """host の file ``src`` を ``name`` に写す。既にある名前（symlink を含む）には書かない。"""
        target, kw = self._at(name)
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_NOFOLLOW, 0o644, **kw)
        with os.fdopen(fd, "wb") as out, src.open("rb") as inp:
            shutil.copyfileobj(inp, out)

    def unlink(self, name: str) -> None:
        target, kw = self._at(name)
        try:
            os.unlink(target, **kw)
        except FileNotFoundError:
            pass

    def rmtree(self, name: str) -> None:
        """``name`` が本物の dir のときだけ消す。

        ``shutil.rmtree`` は symlink の dir を拒み、``dir_fd`` で途中の差し替えに乗らない。
        """
        st = self.lstat(name)
        if st is None or not _is_plain_dir(st):
            return
        if self._fd is not None:
            shutil.rmtree(name, ignore_errors=True, dir_fd=self._fd)
        else:
            shutil.rmtree(self.path / name, ignore_errors=True)


#: host 側で request を 1 つ処理する関数。``request_dir`` に結果か拒否を書く責務を持つ。
Runner = Callable[[RequestDir, dict[str, Any]], None]


class RelayServer:
    """host 側の待ち受け（``with`` で turn を囲む）。``runner(request_dir, request)`` は結果か拒否を書く責務を持つ。

    ``runner`` へ渡す ``request_dir`` は犬が書ける場所なので、host はそこへ ``write_result`` / ``write_refused`` 以外を
    書かず、道具は自分の一時 dir で動かす。``errors`` は request を拒否にした host 側の事故（表示用）。
    """

    def __init__(self, session_tmp: Path, *, runner: Runner) -> None:
        self.dir = relay_dir(session_tmp)
        self._runner = runner
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, name="doggies-tool-relay", daemon=True)
        self._root: RequestDir | None = None
        self.errors: list[str] = []

    def __enter__(self) -> RelayServer:
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.stop()

    def start(self) -> None:
        """目印を置いて待ち受けを始める。

        ``tools/`` が犬の置いた symlink・他の uid の物・誰でも書ける mode（o+w）なら ``RelayUnavailable``
        （session tmp は共有 ``/tmp`` の下にあり得るので、他の利用者が先に作った dir の request を host が動かさない）。
        """
        try:
            if not is_link(self.dir):
                self.dir.mkdir(parents=True, exist_ok=True)
            self._root = RequestDir.open(self.dir)
            for path in (self.dir.parent, self.dir):
                st = os.lstat(path)
                if not _owned_by_me(st) or _others_can_write(st):
                    raise PermissionError(
                        f"{path} は他の利用者が書ける（uid {st.st_uid}, mode {stat.filemode(st.st_mode)}）"
                    )
            # 前の host が落ちて残した目印を消してから置く（古い目印を見た犬が答えを待ち続けないように）。
            self._root.unlink(RELAY_MARKER)
            marker = {"pid": os.getpid(), "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
            self._root.write_json(RELAY_MARKER, marker)
        except OSError as exc:
            self._close()
            raise RelayUnavailable("relay_dir_not_trusted", f"{self.dir}: {exc}") from exc
        self._thread.start()

    def stop(self) -> None:
        """待ち受けを止め、目印を消し、答え済みの request の dir を片付ける（RunLog に写しがある）。"""
        if self._root is None:
            return
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=5)
        self._root.unlink(RELAY_MARKER)
        for name in self._root.names():
            if _ID_RE.match(name) and self._answered(name):
                self._root.rmtree(name)
        self._close()

    def _close(self) -> None:
        if self._root is not None:
            self._root.close()
            self._root = None

    def _answered(self, name: str) -> bool:
        try:
            sub = self._root.subdir(name)  # type: ignore[union-attr]
        except OSError:
            return False
        try:
            return sub.exists(RELAY_RESULT_FILE) or sub.exists(REFUSED_FILE)
        finally:
            sub.close()

    def _serve(self) -> None:
        seen: set[str] = set()
        while not self._stop.is_set():
            self._sweep(seen)
            self._stop.wait(POLL_SECONDS)
        self._sweep(seen)  # 停止直前に置かれた request を取りこぼさない

    def _sweep(self, seen: set[str]) -> None:
        assert self._root is not None
        try:
            names = self._root.names()
        except OSError:
            return
        for name in names:
            if name in seen or not _ID_RE.match(name):
                continue
            try:
                sub = self._root.subdir(name)
            except OSError:
                continue  # symlink や file。request ではない
            try:
                if not sub.exists(REQUEST_FILE):
                    continue  # 犬が mkdir したが request.json はまだ
                seen.add(name)
                if not (sub.exists(RELAY_RESULT_FILE) or sub.exists(REFUSED_FILE)):
                    self._handle(sub)
            finally:
                sub.close()

    def _handle(self, sub: RequestDir) -> None:
        request_id = sub.path.name
        try:
            request = sub.read_json(REQUEST_FILE)
            if not isinstance(request, dict) or request.get("id") != request_id:
                raise ValueError("request.json is not an object with this dir's id")
        except (OSError, ValueError) as exc:
            self.errors.append(f"{request_id}: {exc}")
            _write_answer(
                sub, REFUSED_FILE, _refusal(request_id, "request_invalid", f"request.json を読めません: {exc}")
            )
            return
        try:
            self._runner(sub, request)
        except Exception as exc:  # noqa: BLE001 — runner の例外で待ち受けを止めず、犬に拒否として返す
            self.errors.append(f"{request_id}: {type(exc).__name__}: {exc}")
            _write_answer(sub, REFUSED_FILE, _refusal(request_id, "relay_error", f"{type(exc).__name__}: {exc}"))


def _refusal(request_id: str, reason: str, message: str) -> dict[str, Any]:
    return {"id": request_id, "reason": reason, "message": message}


def _write_answer(sub: RequestDir, name: str, data: dict[str, Any]) -> None:
    try:
        sub.write_json(name, data)
    except OSError:
        pass  # 犬が dir を消した・差し替えた。答えは届かないが、host 側の RunLog には残っている


def write_refused(request_dir: RequestDir, request_id: str, reason: str, message: str) -> None:
    """``runner`` が拒否を書く口（犬が消した・差し替えたなら黙って諦める。host の RunLog には残っている）。"""
    _write_answer(request_dir, REFUSED_FILE, _refusal(request_id, reason, message))


def write_result(request_dir: RequestDir, result: dict[str, Any]) -> None:
    """``runner`` が結果を書く口（``write_refused`` と同じ作法）。"""
    _write_answer(request_dir, RELAY_RESULT_FILE, result)


def relay_marker(session_tmp: Path) -> dict[str, Any] | None:
    """犬側: 目印の中身（host の pid 等。RunLog に写す）。無ければ ``None``、読めなければ空 dict。"""
    path = relay_dir(session_tmp) / RELAY_MARKER
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _read_answer(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None  # host が書いている途中
    return data if isinstance(data, dict) else None


def request_via_relay(
    session_tmp: Path, request: dict[str, Any], *, timeout: float | None = None
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """檻の中から依頼を置き、host の答えを待つ。``(result, refused)`` のどちらか一方が入る。

    ``.relay`` が無ければ request を書かずに ``refused{reason: relay_not_available}``。答えが無ければ
    ``refused{reason: relay_timeout}``。
    """
    root = relay_dir(session_tmp)
    request_id = str(request["id"])
    if not (root / RELAY_MARKER).exists():
        return None, _refusal(request_id, "relay_not_available", "host が道具の依頼を待ち受けていません")
    request_dir = root / request_id
    request_dir.mkdir(parents=True, exist_ok=True)
    tmp = request_dir / f".{REQUEST_FILE}.tmp"
    tmp.write_text(json.dumps(request, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, request_dir / REQUEST_FILE)
    limit = timeout if timeout is not None else float(os.environ.get(TIMEOUT_ENV, DEFAULT_TIMEOUT_SECONDS))
    deadline = time.monotonic() + limit
    while True:
        result = _read_answer(request_dir / RELAY_RESULT_FILE)
        if result is not None:
            return result, None
        refused = _read_answer(request_dir / REFUSED_FILE)
        if refused is not None:
            return None, refused
        if time.monotonic() >= deadline:
            return None, _refusal(request_id, "relay_timeout", f"host の答えが {limit:.0f} 秒以内に無い")
        time.sleep(POLL_SECONDS)
