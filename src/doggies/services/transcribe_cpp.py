"""transcribe.cpp を doggies の処理の中に読み込んで、保存済み音声を文字起こしする（#3170）。

別のプロセスには包まない（CTO 判断、2026-11-13。プロセスを増やすと寿命・通信路・環境の引き継ぎ・OS ごとの
事情という、実機でしか出ない不具合の入口が増えるため）。落ちたときの備えは、呼び出し側が区間ごとに残す
「始めた印」で行う（``shepherd_transcription``）。

- CPU に限る。import の時点で native が全 backend を初期化するので、``TRANSCRIBE_BACKENDS=cpu`` を立てて
  から import する（macOS の実測で、GPU の初期化ログ 55 行と Metal のコンパイル最大 4 秒が消えた）。
  値は import の後に元へ戻し、子プロセスへ漏らさない。モデルも ``backend="cpu"`` で読む。
- 読み込み以降の native のログは、RunLog の debug ログ（``RunLog.debug_path``）へ全量を書く。
  native の worker thread からは ContextVar の ``current_runlog`` が見えないので、書き先は読み込むときに決める。
  faulthandler も同じファイルへ向ける（落ちた瞬間の Python のスタックを残す）。
- 16 bit で 16 kHz・mono でない WAV は、渡す前にメモリの上で 16 kHz・mono に直す（#3215）。録音ファイルは
  書き換えない。直した区間は呼び出し側が RunLog に残す。
- 利用者の操作を優先する（#2987）。スレッド数は呼び出し側が whisper-cli と同じ決まりで渡す。優先度は
  Windows だけ、モデルを持っている間プロセスの優先度クラスを「通常以下」に下げて、閉じるときに戻す。
  POSIX は権限なしでは nice を戻せず、下げるとその後の処理（議事録の子プロセス）まで下がったままになるので
  下げない（``not_lowered``）。
"""

from __future__ import annotations

import asyncio
import faulthandler
import importlib.util
import logging
import math
import os
import sys
import threading
import time
import wave
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from types import ModuleType
from typing import IO, Any

from doggies.services.runlog import current_runlog

log = logging.getLogger(__name__)

RUNTIME = "transcribe-cpp"
SAMPLE_RATE = 16_000
#: 直せるサンプルレートの上限。これより高い値は壊れた WAV とみなす（長さをそろえる詰め物が際限なく大きくならない）。
MAX_SOURCE_RATE = 384_000

_BACKENDS_ENV = "TRANSCRIBE_BACKENDS"
_BELOW_NORMAL_PRIORITY_CLASS = 0x4000
_LEVELS = {1: "INFO", 2: "WARN", 3: "ERROR", 4: "DEBUG"}

_module: ModuleType | None = None
_import_lock = threading.Lock()


class UnsupportedAudio(ValueError):
    """扱えない音声（16 bit の WAV でない、または WAV として読めない）。"""


def installed() -> bool:
    """配布物（API と native の両方）が入っているか。native は読み込まない（設定画面・取り込みからも呼ばれる）。"""
    return all(importlib.util.find_spec(name) is not None for name in ("transcribe_cpp", "transcribe_cpp_native"))


def _import_module() -> tuple[ModuleType, float]:
    """``transcribe_cpp`` を CPU だけで初期化して import し、かかった秒（2 回目以降は 0）を返す。"""
    global _module
    with _import_lock:
        if _module is not None:
            return _module, 0.0
        previous = os.environ.get(_BACKENDS_ENV)
        os.environ[_BACKENDS_ENV] = "cpu"
        started = time.monotonic()
        try:
            import transcribe_cpp
        finally:
            if previous is None:
                os.environ.pop(_BACKENDS_ENV, None)
            else:
                os.environ[_BACKENDS_ENV] = previous
        _module = transcribe_cpp
        return transcribe_cpp, round(time.monotonic() - started, 3)


def read_pcm(path: Path) -> tuple[Any, dict[str, Any] | None]:
    """16 bit の WAV を、16 kHz・mono の float32 の PCM（numpy の 1 次元配列）にする。それ以外は ``UnsupportedAudio``。

    2 つ目の値は直したときの元の形式（``rate``・``channels``）と直すのにかかった時間（``ms``）。16 kHz・mono の
    WAV は直さずに読み（``None``）、直す処理を通らない（#3215）。
    """
    try:
        with wave.open(str(path), "rb") as source:
            rate, channels, width = source.getframerate(), source.getnchannels(), source.getsampwidth()
            frames = source.readframes(source.getnframes())
    except (wave.Error, EOFError) as exc:
        raise UnsupportedAudio(f"WAV として読めません（{type(exc).__name__}: {exc}）") from exc
    if width != 2 or not 0 < rate <= MAX_SOURCE_RATE or channels <= 0:
        raise UnsupportedAudio(f"16 bit の WAV だけを扱います（この音声は {rate} Hz・{channels} ch・{width * 8} bit）")
    import numpy as np

    if (rate, channels) == (SAMPLE_RATE, 1):
        pcm = np.frombuffer(frames, dtype="<i2").astype(np.float32)
        pcm *= 1 / 32768.0
        return pcm, None
    started = time.monotonic()
    pcm = _to_16k_mono(frames, rate, channels)
    return pcm, {"rate": rate, "channels": channels, "ms": round((time.monotonic() - started) * 1000, 2)}


def _to_16k_mono(frames: bytes, rate: int, channels: int) -> Any:
    """16 bit の PCM を、チャンネルの平均を取り、16 kHz に直す（#3215）。

    サンプルレートは周波数の上で直す（8 kHz より上の成分を捨てる、低いレートなら 0 で埋めてから長さを変える）。
    48 kHz・44.1 kHz・8 kHz を同じ式で扱える。帯域を切らない間引きや線形補間は、高い音が別の高さに化けて残るので
    使わない。末尾を 0 で詰めて長さをレートの比の倍数（44.1 kHz なら 441 標本）にそろえ、時間がずれないようにする。
    区間（数十秒）ごとに呼ぶので、録音全体をメモリに載せない。
    """
    import numpy as np

    samples = np.frombuffer(frames, dtype="<i2")
    samples = samples[: len(samples) // channels * channels].reshape(-1, channels)
    mono = samples.mean(axis=1, dtype=np.float64) / 32768.0
    count = len(mono) * SAMPLE_RATE // rate
    if count == 0:
        return np.zeros(0, dtype=np.float32)
    step = rate // math.gcd(rate, SAMPLE_RATE)
    padded = np.concatenate([mono, np.zeros(-len(mono) % step)])
    length = len(padded) * SAMPLE_RATE // rate
    spectrum = np.fft.rfft(padded)
    kept = np.zeros(length // 2 + 1, dtype=spectrum.dtype)
    width = min(len(kept), len(spectrum))
    kept[:width] = spectrum[:width]
    out = np.fft.irfft(kept, length) * (length / len(padded))
    return out[:count].astype(np.float32)


class _LogSink:
    """native のログの書き先。RunLog があればその debug ログ、無ければ ``logging`` の debug。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.file: IO[str] | None = None
        self.path: Path | None = None
        runlog = current_runlog()
        if runlog is None:
            return
        try:
            runlog.ensure_dir()
            self.path = runlog.debug_path
            self.file = self.path.open("a", encoding="utf-8")
        except OSError as exc:
            log.debug("transcribe.cpp のログの書き先を開けませんでした: %s", exc)
            self.path, self.file = None, None

    def write(self, level: int, message: str) -> None:
        stamp = datetime.now().isoformat(timespec="milliseconds")
        line = f"{stamp} [transcribe-cpp] {_LEVELS.get(level, level)} {message.rstrip()}"
        with self._lock:
            if self.file is not None:
                try:
                    self.file.write(line + "\n")
                    self.file.flush()
                    return
                except (OSError, ValueError):
                    pass
            log.debug("%s", line)  # 書き先が無い・閉じた後（閉じた後の native のログもここへ）

    def close(self) -> None:
        with self._lock:
            # 閉じるのに失敗しても、以降の native のログを閉じたファイルへ書かないよう先に外す。
            file, self.file = self.file, None
            if file is not None:
                file.close()


def _lower_priority() -> tuple[str, Callable[[], None]]:
    """Windows はプロセスの優先度クラスを「通常以下」へ下げ、戻す関数を返す。POSIX は下げない。"""
    if sys.platform != "win32":
        return "not_lowered", lambda: None
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # pyright: ignore[reportAttributeAccessIssue]
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    kernel32.GetPriorityClass.argtypes = [ctypes.c_void_p]
    kernel32.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    process = kernel32.GetCurrentProcess()
    previous = kernel32.GetPriorityClass(process)
    if not previous or not kernel32.SetPriorityClass(process, _BELOW_NORMAL_PRIORITY_CLASS):
        # 結果は呼び出し側が RunLog の priority に残す。stderr（利用者の画面）には出さない。
        log.debug("transcribe.cpp の優先度を下げられませんでした: %s", ctypes.get_last_error())  # pyright: ignore[reportAttributeAccessIssue]
        return "lower_failed", lambda: None
    return "below_normal", lambda: kernel32.SetPriorityClass(process, previous)


def _clean_up(target: str, action: Callable[[], object]) -> None:
    """後片付けを 1 つ行う。失敗は上げずに RunLog に残す（例外の文面はパスを含みうるので残さない）。"""
    try:
        action()
    except Exception as exc:  # noqa: BLE001 — 後片付けの失敗で、できあがった本文を捨てない
        runlog = current_runlog()
        if runlog is None:
            log.warning("transcribe.cpp の後片付けに失敗しました（%s）: %s", target, type(exc).__name__)
            return
        runlog.event_sync(
            "file_transcription_cleanup_failed",
            stage="post_meeting",
            level="warn",
            target=target,
            error_type=type(exc).__name__,
            errno=getattr(exc, "errno", None),
        )


class Loaded:
    """録音 1 本の間、読み込んだまま持つモデルとセッション。作るのも閉じるのも呼び出し側。"""

    def __init__(self, model_path: Path, *, threads: int) -> None:
        self.threads = threads
        self.priority = "default"
        self._restore_priority: Callable[[], None] = lambda: None
        self._model: Any = None
        self._session: Any = None
        self._fault = False
        self._load_reported = False
        self._sink = _LogSink()
        try:
            module, self.import_s = _import_module()
            self.repetition_error: type[Exception] = module.errors.OutputRepetition
            module.set_log_callback(self._sink.write)
            if self._sink.file is not None and not faulthandler.is_enabled():
                faulthandler.enable(file=self._sink.file, all_threads=True)
                self._fault = True
            self.priority, self._restore_priority = _lower_priority()
            started = time.monotonic()
            self._model = module.Model(str(model_path), backend="cpu")
            self._session = self._model.session(n_threads=threads)
            self.load_s = round(time.monotonic() - started, 3)
            self.version: str = module.native_version()
            self.provider: str | None = module.native_provider()
            self.backends: list[str] = [device.name for device in module.backends()]
            self.arch: str = self._model.arch
            self.variant: str = self._model.variant
        except BaseException:
            self.close()
            raise

    @property
    def log_path(self) -> Path | None:
        return self._sink.path

    def run(self, pcm: Any, language: str) -> tuple[str, dict[str, float], float]:
        """ブロックする。本文、計算時間の内訳（ms）、プロセスの CPU 時間（秒）を返す。

        ``load_ms`` はモデルの読み込みの時間で、native は毎回同じ値を付ける。読み込んだのは 1 回なので、
        最初の 1 回にだけ載せる（doctor は区間の値を足し合わせる）。
        """
        before = time.process_time()
        result = self._session.run(pcm, language=language, timestamps="none")
        cpu_s = round(time.process_time() - before, 3)
        timings = result.timings
        values = {
            "mel_ms": round(timings.mel_ms, 2),
            "encode_ms": round(timings.encode_ms, 2),
            "decode_ms": round(timings.decode_ms, 2),
        }
        if not self._load_reported:
            values["load_ms"] = round(timings.load_ms, 2)
            self._load_reported = True
        return result.text, values, cpu_s

    def cancel(self) -> None:
        if self._session is not None:
            self._session.cancel()

    def close(self) -> None:
        """セッションとモデルを閉じ、優先度・ログの書き先・faulthandler を元に戻す。2 回呼んでもよい。

        1 つの失敗で残りの後片付けを止めず、例外も上げない。呼び出し側は ``finally`` で呼ぶので、ここで上げると
        できあがった本文が捨てられる（同期フォルダのログを閉じるときの時間切れで起きた。Issue #504）。
        """
        if self._session is not None:
            _clean_up("session", self._session.close)
        if self._model is not None:
            _clean_up("model", self._model.close)
        self._session = self._model = None
        _clean_up("priority", self._restore_priority)
        self._restore_priority = lambda: None
        if self._fault:
            _clean_up("faulthandler", faulthandler.disable)
            self._fault = False
        _clean_up("log", self._sink.close)


async def transcribe(loaded: Loaded, pcm: Any, language: str, *, timeout: float) -> tuple[str, dict[str, float], float]:
    """``Loaded.run`` を別 thread で待つ。止める合図・時間切れでは ``cancel`` を呼び、計算が止まるのを待ってから上げる。

    計算中のモデルを閉じないため、止まるまで待つ（native は encode 1 回の途中では止まらない）。
    """
    work = asyncio.ensure_future(asyncio.to_thread(loaded.run, pcm, language))
    try:
        return await asyncio.wait_for(asyncio.shield(work), timeout)
    except (asyncio.CancelledError, TimeoutError):
        loaded.cancel()
        await asyncio.wait({work})
        if not work.cancelled():
            work.exception()  # 止めたことで上がる Aborted は、ここで受け取ったことにする
        raise
