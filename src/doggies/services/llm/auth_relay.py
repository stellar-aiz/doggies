"""通常ログインを host が更新し、子へ refresh token の無い写しを配る骨格と、その上の再試行（#2876）。

provider（Claude・Codex）と OS の組み合わせごとに別々に持っていた配送（#2872 / #3061）を 1 つにする。

- 骨格（ここ）: 見張り・配送・取り下げ・更新の試行回数・記録。run / worker と同じ寿命で、常駐しない。
- provider の差し込み口（``Provider``）: 正本の読み方・写しの作り方・更新器・子の側での写しの判定。
  実装は ``claude_credentials`` / ``codex_credentials``。
- OS の差し込み口（``delivery``）: 書き込み方だけ。POSIX は dir fd を固定し、Windows は dir fd が
  無いので書く前後に設定ホームを検査する。

更新の成否は更新器の応答ではなく、正本を読み直して新しい世代が保存されたかで判定する
（更新器の出力はアカウント情報を含み得るので読まない）。記録は RunLog の ``auth_relay`` 1 つで、
``provider`` と ``outcome`` で読み分ける。値は記録しない。

再試行（子の側。``with_auth_retry``）: 配り直しより前に送った要求が認証エラーになったとき、20 秒待って
最大 3 回、依頼を送り直さずに続きから再開する。対象は、子が自分の設定ホームに配送された写しを
持っている経路だけ（env の印は使わない）。待ち方と回数は provider 共通で、再開の仕方だけを
backend が渡す（Claude は同じ接続へ空の入力、Codex は同じ thread で入力の無い turn。どちらも実測）。
記録は RunLog の ``auth_retry``。
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import logging
import os
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TypeVar

from doggies.services import runlog as runlog_module

log = logging.getLogger(__name__)
EVENT = "auth_relay"
ROUTE = "host_subscription"
POLL_SECONDS = 15.0
REFRESH_MARGIN = 300.0
REFRESH_TIMEOUT = 60.0
REFRESH_BACKOFF_SECONDS = 60.0
REFRESH_MAX_ATTEMPTS = 3
# 更新器を止めた直後は、Windows が作業ディレクトリをまだ掴んでいることがある（#576）。
CLEANUP_ATTEMPTS = 20
CLEANUP_INTERVAL_SECONDS = 0.1
_REPARSE_POINT = 0x400

RETRY_EVENT = "auth_retry"
RETRY_WAIT_SECONDS = 20.0
RETRY_LIMIT = 3

Reader = Callable[[], "str | None"]
T = TypeVar("T")


class CredentialError(Exception):
    """秘密を含まない固定分類のみを運ぶ。"""


class StartFailed(CredentialError):
    """ログインはあるのに子へ配れない。``label`` は provider の表示名、``outcome`` は理由の名前。"""

    def __init__(self, label: str, outcome: str):
        super().__init__(outcome)
        self.label = label
        self.outcome = outcome


@dataclass(frozen=True)
class Updater:
    """更新器の起動方法。stdin に ``requests`` を書き、LLM への依頼は送らない。"""

    argv: list[str]
    env: dict[str, str]
    requests: bytes


@dataclass(frozen=True)
class Provider:
    """provider ごとの差し込み口。

    - ``read``: 正本を読む。未ログインは ``None``、読めないときは ``CredentialError``
    - ``project``: refresh token を含まない写しと access token の期限（epoch 秒）を作る
    - ``updater``: 更新器の起動方法。CLI が無ければ ``None``
    - ``is_copy``: 子の側で、認証ファイルの中身が配送された写し（refresh token が無い）かを判定する
    - ``home_env``: 子の設定ホームを指す env の名前
    - ``key_envs``: 子へ明示の鍵（API キー・長命トークン）を渡す env。どれかがあれば配らない
    - ``label``: 利用者向けの表示名
    """

    name: str
    filename: str
    home_env: str
    key_envs: tuple[str, ...]
    label: str
    read: Reader
    project: Callable[[str], tuple[str, float]]
    updater: Callable[[Path], Updater | None]
    is_copy: Callable[[dict], bool]


def _event(runlog, name: str, **fields) -> None:
    """ログと RunLog に同じ名前・項目で残す。値（秘密）は渡さない。"""
    log.info("%s: %s", name, " ".join(f"{key}={value}" for key, value in fields.items()))
    if runlog is not None:
        runlog.event_sync(name, **fields)


def emit(provider: str, outcome: str) -> None:
    """``CredentialRelay`` の外（起動前の失敗・更新器の後片付け）から同じ名前で記録する。"""
    _event(runlog_module.current_runlog(), EVENT, provider=provider, outcome=outcome, route=ROUTE)


def delivered_copy(provider: Provider, config: Path) -> bool:
    """子の側の判定。設定ホームの認証ファイルが、host から配送された写しなら真。

    無い・読めない・形が違う（API キー・長命トークン・利用者が置いた正本）は偽。値は返さない。
    """
    try:
        data = json.loads((config / provider.filename).read_text(encoding="utf-8"))
        return isinstance(data, dict) and provider.is_copy(data)
    except (OSError, UnicodeError, ValueError):
        return False


class _AtomicDelivery:
    """子の設定ホームへ原子的に書く。最終ファイルはランダム名 O_EXCL/0600 から置き換え、symlink を辿らない。

    OS ごとに違うのはホームの押さえ方（``_check_directory``）と、名前の解決のしかた（``_open`` /
    ``_replace`` / ``_unlink``）だけ。
    """

    config: Path
    filename: str

    def _check_directory(self) -> None:
        raise NotImplementedError

    def _open(self, name: str) -> int:
        raise NotImplementedError

    def _replace(self, name: str) -> None:
        raise NotImplementedError

    def _unlink(self, name: str) -> None:
        raise NotImplementedError

    def write(self, value: str) -> None:
        self._check_directory()
        name = ".auth-" + uuid.uuid4().hex
        try:
            with os.fdopen(self._open(name), "w", encoding="utf-8") as stream:
                stream.write(value)
                stream.flush()
                os.fsync(stream.fileno())
            self._replace(name)
            self._check_directory()
        finally:
            with contextlib.suppress(FileNotFoundError):
                self._unlink(name)

    def clear(self) -> None:
        with contextlib.suppress(FileNotFoundError):
            self._unlink(self.filename)

    def close(self) -> None:
        pass


class PinnedDelivery(_AtomicDelivery):
    """POSIX: directory fd を固定し、子が path を交換しても別の場所へ書かない（#2851）。

    親 session tmp 自体も O_NOFOLLOW で開き、その fd から設定ホームを開く。
    """

    def __init__(self, config: Path, filename: str):
        self.config = config
        self.filename = filename
        parent = os.open(config.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            self.fd = os.open(config.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        finally:
            os.close(parent)
        self._closed = False

    def _pinned(self) -> int:
        if self._closed:
            raise OSError("credential delivery closed")
        return self.fd

    def _check_directory(self) -> None:
        current = os.stat(self.config, follow_symlinks=False)
        pinned = os.fstat(self._pinned())
        if (current.st_dev, current.st_ino) != (pinned.st_dev, pinned.st_ino):
            raise OSError("credential directory replaced")

    def _open(self, name: str) -> int:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        return os.open(name, flags, 0o600, dir_fd=self._pinned())

    def _replace(self, name: str) -> None:
        os.replace(name, self.filename, src_dir_fd=self._pinned(), dst_dir_fd=self._pinned())

    def _unlink(self, name: str) -> None:
        os.unlink(name, dir_fd=self._pinned())

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            os.close(self.fd)


class CheckedDelivery(_AtomicDelivery):
    """Windows: dir fd が無いので、書く前後に設定ホームを検査する（#2831）。

    ホームが symlink・reparse point に差し替わっていたら書かない（``backend/codex.py`` の
    scoped MCP ホームと同じ判定）。
    """

    def __init__(self, config: Path, filename: str):
        self.config = config
        self.filename = filename
        self._check_directory()

    def _check_directory(self) -> None:
        info = os.lstat(self.config)
        if (
            not stat.S_ISDIR(info.st_mode)
            or stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & _REPARSE_POINT
        ):
            raise OSError("credential directory replaced")

    def _open(self, name: str) -> int:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        return os.open(self.config / name, flags, 0o600)

    def _replace(self, name: str) -> None:
        os.replace(self.config / name, self.config / self.filename)

    def _unlink(self, name: str) -> None:
        os.unlink(self.config / name)


Delivery = CheckedDelivery if os.name == "nt" else PinnedDelivery


def _saved_new_token(provider: Provider, before: str) -> bool:
    raw = provider.read()
    if raw is None:
        return False
    projected, expiry = provider.project(raw)
    return projected != before and expiry > time.time() + REFRESH_MARGIN


def refresh(provider: Provider, before: str, stop: threading.Event) -> str:
    """更新器を空の作業ディレクトリで起動し、正本に新しい世代が保存されるのを待つ。

    stdout/stderr はアカウント・資格情報を含み得るので保持しない。固定の outcome を返す。
    """
    work = Path(tempfile.mkdtemp(prefix=f"doggies-{provider.name}-refresh-"))
    try:
        return _run_updater(provider, before, stop, work)
    finally:
        _remove_work(provider, work)


def _run_updater(provider: Provider, before: str, stop: threading.Event, work: Path) -> str:
    """``refresh`` の本体。``work`` の後片付けは呼び出し側が持つ。"""
    updater = provider.updater(work)
    if updater is None:
        return "cli_missing"
    try:
        proc = subprocess.Popen(  # noqa: S603  同梱の固定実行ファイルと固定引数のみ
            updater.argv,
            cwd=work,
            env=updater.env,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=os.name != "nt",
        )
    except OSError:
        return "cli_start_failed"
    try:
        assert proc.stdin is not None
        proc.stdin.write(updater.requests)
        proc.stdin.flush()
        deadline = time.monotonic() + REFRESH_TIMEOUT
        while not stop.wait(0.25):
            if _saved_new_token(provider, before):
                return "saved"
            if proc.poll() is not None:
                log.info("auth_relay: provider=%s updater_returncode=%s", provider.name, proc.returncode)
                return "cli_exited_without_save"
            if time.monotonic() >= deadline:
                return "save_unconfirmed"
        return "cancelled"
    except CredentialError as exc:
        return str(exc)
    except OSError:
        return "cli_io_failed"
    finally:
        _stop_updater(proc)


def _remove_work(provider: Provider, work: Path) -> None:
    """更新器の作業ディレクトリを消す。更新器が書いたものが残らないよう、すぐには諦めない。

    Windows では更新器を止めた直後もしばらくディレクトリが掴まれていることがあるので、間をおいてやり直す。
    それでも消せなければ例外にせず ``work_cleanup_failed`` を残す（更新の outcome は変えない）。
    """
    for attempt in range(CLEANUP_ATTEMPTS):
        try:
            shutil.rmtree(work)
            return
        except FileNotFoundError:
            return
        except OSError:
            if attempt == CLEANUP_ATTEMPTS - 1:
                emit(provider.name, "work_cleanup_failed")
                return
            time.sleep(CLEANUP_INTERVAL_SECONDS)


def _stop_updater(proc: subprocess.Popen[bytes]) -> None:
    """POSIX は専用 process group ごと、Windows はプロセスを止める。"""
    if proc.stdin:
        with contextlib.suppress(OSError):
            proc.stdin.close()

    def send(sig: int) -> None:
        with contextlib.suppress(ProcessLookupError):
            if os.name == "nt":
                proc.kill() if sig == getattr(signal, "SIGKILL", None) else proc.terminate()
            else:
                os.killpg(proc.pid, sig)

    send(signal.SIGTERM)
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        send(getattr(signal, "SIGKILL", signal.SIGTERM))
        proc.wait()


class CredentialRelay:
    """host の通常ログインを見張って子へ配る。run/worker の finally から必ず close する。"""

    def __init__(
        self,
        config: Path,
        provider: Provider,
        refresher: Callable[[Provider, str, threading.Event], str] | None = None,
    ):
        self.provider = provider
        self.delivery = Delivery(config, provider.filename)
        self.refresher = refresher or refresh
        self.stop = threading.Event()
        self.thread: threading.Thread | None = None
        self.runlog = runlog_module.current_runlog()
        self.last: str | None = None
        self.next_refresh = 0.0
        self.last_status: str | None = None
        self.attempted: str | None = None
        self.attempts = 0

    def event(self, outcome: str, *, force: bool = False) -> None:
        if outcome == self.last_status and not force:
            return
        self.last_status = outcome
        _event(self.runlog, EVENT, provider=self.provider.name, outcome=outcome, route=ROUTE)

    def _withdraw(self, outcome: str) -> None:
        self.delivery.clear()
        self.last = None
        self.event(outcome)

    def _read(self, raw: str | None = None) -> tuple[str, float] | None:
        """正本を読み直す（``raw`` があればそれを使う）。未ログインなら子の写しを取り下げて ``None``。"""
        raw = self.provider.read() if raw is None else raw
        if raw is None:
            self._withdraw("credentials_missing")
            return None
        return self.provider.project(raw)

    def tick(self, raw: str | None = None) -> None:
        current = self._read(raw)
        if current is None:
            return
        projected, expiry = current
        if projected != self.attempted:
            self.attempted, self.attempts = projected, 0
        due = time.time() + REFRESH_MARGIN
        if expiry <= due and time.monotonic() >= self.next_refresh and self.attempts < REFRESH_MAX_ATTEMPTS:
            self.attempts += 1
            self.event("refresh_started")
            self.event(self.refresher(self.provider, projected, self.stop))
            self.next_refresh = time.monotonic() + REFRESH_BACKOFF_SECONDS
            # 正本以外から配送しない。失敗後も、利用者の CLI が保存した最新世代を読み直す。
            current = self._read()
            if current is None:
                return
            projected, expiry = current
            if self.attempts >= REFRESH_MAX_ATTEMPTS and expiry <= due:
                self.event("refresh_exhausted")
        if self.stop.is_set():
            return
        if expiry <= time.time():
            self._withdraw("expired_reauthenticate")
        elif projected != self.last:
            self.delivery.write(projected)
            self.last = projected
            self.event("delivered", force=True)

    def _loop(self) -> None:
        while not self.stop.wait(POLL_SECONDS):
            try:
                self.tick()
            except CredentialError as exc:
                self.event(str(exc))
            except OSError:
                self.event("delivery_failed")

    def start(self, raw: str | None = None) -> None:
        """初回の配送は同期で行い、失敗は呼び出し側へ上げる（子を起動しない）。以後は見張りを続ける。

        ``raw`` は呼び出し側が読んだばかりの正本（同じものを読み直さない）。
        """
        try:
            self.tick(raw)
        except BaseException:
            self.delivery.close()
            raise
        # 見張りの中（更新器の後片付け）からも同じ RunLog に残せるよう、呼び出し側の文脈を引き継ぐ。
        self.thread = threading.Thread(
            target=contextvars.copy_context().run,
            args=(self._loop,),
            name=f"{self.provider.name}-auth-relay",
            daemon=True,
        )
        self.thread.start()

    def close(self) -> None:
        self.stop.set()
        if self.thread is not None:
            self.thread.join()
        self.delivery.close()
        self.event("stopped")


def clear_stale(config: Path, provider: Provider) -> None:
    """配らない経路で、会話の設定ホームに前の run の認証ファイルが残っていたら消す。

    会話の session tmp は run をまたいで残る。以前の版が refresh token ごと写した ``auth.json`` や、
    ログアウト前に配った写しを、配らないと決めた run の子に読ませない。
    """
    if not config.is_dir():
        return
    delivery = Delivery(config, provider.filename)
    try:
        delivery.clear()
    finally:
        delivery.close()


def start_relay(config: Path, provider: Provider) -> CredentialRelay | None:
    """初回の配送を済ませた見張りを返す（#2872 / #3061 の形）。

    - host が未ログイン → 配らず ``None``。子の CLI の通常の案内に任せる
    - ログインはあるのに配れない（形式不正・期限切れ・書き込み失敗など）→ ``StartFailed`` に
      理由の名前を載せる。記録は済ませてあり、呼び出し側は子を起動せずに止める
    """
    relay = None
    try:
        raw = provider.read()
        if raw is None:
            clear_stale(config, provider)
            return None
        relay = CredentialRelay(config, provider)
        relay.start(raw)
        if relay.last is None:  # 期限切れ等で、子へは何も渡していない
            raise CredentialError(relay.last_status or "not_delivered")
        return relay
    except (CredentialError, OSError) as exc:
        outcome = str(exc) if isinstance(exc, CredentialError) else "delivery_failed"
        if relay is None:
            emit(provider.name, outcome)
        else:
            relay.event(outcome)
            relay.close()
        raise StartFailed(provider.label, outcome) from None


def _providers() -> dict[str, Provider]:
    from doggies.services.llm import claude_credentials, codex_credentials  # 差し込み口は骨格を import する

    return {plug.PROVIDER.name: plug.PROVIDER for plug in (claude_credentials, codex_credentials)}


def start_for_child(env: dict[str, str], backend_name: str, *, backends: tuple[str, ...]) -> CredentialRelay | None:
    """隔離方式の入口。子へ渡す env から配送の対象かを決めて始める。

    ``backends`` は隔離方式が配る provider（Windows の Claude は env で渡すので含めない。#2827）。
    子へ明示の鍵が渡る経路と、設定ホームを持たない経路では配らない。配らない経路でも、会話の設定ホームに
    残った前の run の認証ファイルは消す。
    """
    provider = _providers().get(backend_name) if backend_name in backends else None
    home = env.get(provider.home_env) if provider is not None else None
    if provider is None or not home:
        return None
    if any(env.get(key) for key in provider.key_envs):
        clear_stale(Path(home), provider)
        return None
    return start_relay(Path(home), provider)


def retry_enabled(provider: Provider) -> bool:
    """子の側で、この経路が再試行の対象かを決める（#2876 意思決定 #7）。

    隔離されていて、設定ホームの認証ファイルが host から配送された写しのときだけ真。API キー・
    長命トークン・非隔離・利用者自身の正本は偽になる。
    """
    from doggies.services.confinement import is_confined

    home = os.environ.get(provider.home_env)
    return bool(home) and is_confined() and delivered_copy(provider, Path(home))


class RetryGate:
    """1 turn 分の再試行の待機。利用者の停止で待機を解き、待機中かを backend に教える。"""

    def __init__(self) -> None:
        self.stop = asyncio.Event()
        self.waiting = False

    def reset(self) -> None:
        self.stop.clear()
        self.waiting = False

    def request_stop(self) -> bool:
        """待機を解く。待機中だったら真（CLI へ止める要求を送る相手がいない）。"""
        self.stop.set()
        return self.waiting


def _record_retry(provider: str, stage: str, outcome: str, attempt: int) -> None:
    _event(
        runlog_module.current_runlog(),
        RETRY_EVENT,
        provider=provider,
        stage=stage,
        outcome=outcome,
        attempt=attempt,
        max_retries=RETRY_LIMIT,
        interval_seconds=RETRY_WAIT_SECONDS,
    )


async def with_auth_retry(
    provider: Provider,
    *,
    stage: str,
    first: Callable[[], Awaitable[T]],
    resume: Callable[[], Awaitable[T]],
    auth_error: type[BaseException],
    gate: RetryGate,
    stopped: Callable[[], T],
) -> T:
    """``first`` が認証エラーなら、配り直しを待って ``resume`` で続きから再開する。

    - 認証エラーのときだけ、20 秒待ってから追加で最大 3 回試す（初回を含めて最大 4 回）
    - 成功すれば返す。認証エラー以外は記録してそのまま上げる（既存のエラー処理へ戻す）
    - 待機中に ``gate`` へ停止が来れば満了を待たずに ``stopped()`` を返す。キャンセルはそのまま伝える
    - 追加 3 回でも認証エラーなら、最後の認証エラーを上げる（復旧の案内は既存の終了経路が出す）

    ``attempt`` は doggies の追加試行の番号で、CLI 内部の短い再試行とは別に数える。
    """
    try:
        return await first()
    except auth_error as exc:
        if not retry_enabled(provider):
            raise
        pending = exc
    for attempt in range(1, RETRY_LIMIT + 1):
        _record_retry(provider.name, stage, "waiting", attempt)
        gate.waiting = True
        try:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(gate.stop.wait(), RETRY_WAIT_SECONDS)
        except asyncio.CancelledError:
            _record_retry(provider.name, stage, "cancelled", attempt)
            raise
        finally:
            gate.waiting = False
        if gate.stop.is_set():
            _record_retry(provider.name, stage, "stopped", attempt)
            return stopped()
        if not retry_enabled(provider):  # host が写しを取り下げた（期限切れ・ログアウト）
            _record_retry(provider.name, stage, "copy_withdrawn", attempt)
            break
        _record_retry(provider.name, stage, "retrying", attempt)
        try:
            result = await resume()
        except auth_error as exc:
            pending = exc
            continue
        except BaseException:
            _record_retry(provider.name, stage, "failed", attempt)
            raise
        _record_retry(provider.name, stage, "recovered", attempt)
        return result
    else:
        _record_retry(provider.name, stage, "exhausted", RETRY_LIMIT)
    raise pending
