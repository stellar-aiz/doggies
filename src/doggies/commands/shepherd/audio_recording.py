"""収音 callback を STT から独立させる、有限容量の PCM 保存 worker。

submit はディスク完了を待たない。close は収音停止後に呼び、受け付けた末尾まで
書いて WAV を確定する。保存不能は例外として返し、黙って正常録音にしない。
"""

from __future__ import annotations

import queue
import logging
import struct
import threading
import wave
from pathlib import Path
from doggies.services import shepherd_session_manifest
from doggies.services.runlog import current_runlog

log = logging.getLogger(__name__)


class RecordingFailed(RuntimeError):
    """原音を完全に保存できなかった。保存済みファイルは回収用に残す。"""


class PCMRecorder:
    """mono PCM16 を専用スレッドで順番に保存する。容量は音声の秒数で制限。"""

    def __init__(self, path: Path, *, sample_rate: int = 16_000, capacity_seconds: float = 5) -> None:
        if sample_rate <= 0 or capacity_seconds <= 0:
            raise ValueError("録音の周波数とバッファ容量は正である必要があります")
        self.path = path
        self.sample_rate = sample_rate
        self.frames_written = 0
        self.frames_received = 0
        self._capacity = int(sample_rate * capacity_seconds) * 2
        self._pending = 0
        self._queue: queue.Queue[bytes] = queue.Queue()
        self._lock = threading.Lock()
        self._closed = threading.Event()
        self._error: BaseException | None = None
        path.parent.mkdir(parents=True, exist_ok=True)
        # 既存成果物を上書きしない。ファイル作成失敗は収音開始前に呼び元へ返す。
        self._file = path.open("xb")
        self._thread = threading.Thread(target=self._write, name="shepherd-pcm-writer", daemon=True)
        self._thread.start()

    def submit(self, pcm: bytes) -> bool:
        """受付成功なら True。保存失敗後は False を返し、close が原因を送出する。"""
        with self._lock:
            if self._closed.is_set():
                raise RuntimeError("録音確定後の音声投入")
            self.frames_received += len(pcm) // 2
            if self._error is not None:
                return False
            if len(pcm) % 2:
                self._error = RecordingFailed("PCM16 のフレームが途中で切れています")
                return False
            if self._pending + len(pcm) > self._capacity:
                self._error = RecordingFailed("保存待ち音声が容量を超えました")
                return False
            self._pending += len(pcm)
            self._queue.put_nowait(pcm)
            return True

    def _write(self) -> None:
        try:
            with self._file, wave.open(self._file, "wb") as out:
                out.setnchannels(1)
                out.setsampwidth(2)
                out.setframerate(self.sample_rate)
                while not self._closed.is_set() or not self._queue.empty():
                    try:
                        pcm = self._queue.get(timeout=0.05)
                    except queue.Empty:
                        continue
                    out.writeframesraw(pcm)
                    self.frames_written += len(pcm) // 2
                    with self._lock:
                        self._pending -= len(pcm)
        except Exception as exc:
            with self._lock:
                self._error = exc

    def close(self) -> None:
        """producer 停止後、全受理区間の保存を待つ。async caller は to_thread で呼ぶ。"""
        self._closed.set()
        self._thread.join()
        if self._error is not None:
            raise RecordingFailed(str(self._error)) from self._error


class FloatWavWriter:
    """Float32 LE 48kHz mono の bytes を 16kHz / 16-bit WAV にストリーミング書き込みする。

    - 48kHz → 16kHz へ 3:1 ダウンサンプル（人の声は 8kHz 以下に集中、16kHz で十分）
    - ファイルサイズは 48kHz 保存の 1/3
    - チャンクが届くたびに即座にディスクに書き込む（メモリ効率・STT 独立）
    """

    _OUT_RATE = 16_000
    _RESAMPLE = 3  # 48000 / 16000

    def __init__(self, path: Path, *, readable: bool = False) -> None:
        self._path = path
        self._f = None
        self._raw_file = None
        self._total_frames = 0
        self._input_frames = 0
        self._readable = readable
        self.committed_frames = 0

    def write(self, chunk_bytes: bytes) -> None:
        if not chunk_bytes:
            return
        if self._f is None:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._raw_file = self._path.open("xb")
            self._f = wave.open(self._raw_file, "w")
            self._f.setnchannels(1)
            self._f.setsampwidth(2)
            self._f.setframerate(self._OUT_RATE)
        count = len(chunk_bytes) // 4
        floats_48k = struct.unpack(f"{count}f", chunk_bytes)
        # 3:1 decimation: 48kHz → 16kHz
        floats_16k = floats_48k[-self._input_frames % self._RESAMPLE :: self._RESAMPLE]
        self._input_frames += count
        int16s = [max(-32768, min(32767, int(s * 32767))) for s in floats_16k]
        self._f.writeframes(struct.pack(f"{len(int16s)}h", *int16s))
        self._total_frames += len(int16s)
        if self._readable:
            # PCMとヘッダが他プロセスから読めてから公開する。OFFの書き出し経路は変えない。
            assert self._raw_file is not None
            self._raw_file.flush()
            self.committed_frames = self._total_frames

    def close(self) -> None:
        if self._f is not None:
            try:
                self._f.close()
            finally:
                self._f = None
                if self._raw_file is not None:
                    self._raw_file.close()
            duration_sec = self._total_frames / self._OUT_RATE
            log.info("saved WAV: %s (%.1f sec, 16kHz)", self._path, duration_sec)
            runlog = current_runlog()
            assert runlog is not None  # listen は常に with RunLog(...) 内で動く
            runlog.event_sync(
                "audio_wav_saved",
                stage="listen",
                path=str(self._path),
                duration_sec=round(duration_sec, 1),
            )


def finish_capture_metadata(path, capture, completion) -> None:
    """joinの終了状態を後処理へ渡す。listenの2原音は統合側で記録する。

    終了時刻（``ended_at``。最後に音声が届いた時刻）は、収音が例外なく終わり、欠けも無いときだけ残す
    （#3237。議事録の所要時間になる）。不完全・失敗した録音には残さず、所要時間は空のままにする
    （推測で埋めない。欠けた音源の案内の文言も変えない）。残さなかった理由は RunLog
    ``audio_capture_finished`` の ``ended_at_omitted`` に残す。
    """
    if path is None or path.name != "audio.wav":
        return
    failed = not completion.done() or completion.cancelled()
    if not failed:
        failed = completion.exception() is not None
    incomplete = failed or bool(getattr(capture, "incomplete", False))
    started_at = getattr(capture, "started_at", None)
    ended_at = getattr(capture, "ended_at", None)
    omitted = "failed" if failed else "incomplete" if incomplete else "no_audio" if ended_at is None else None
    state: dict[str, object] = {"started_at": started_at, "incomplete": incomplete}
    if omitted is None:
        state["ended_at"] = ended_at
    error = None
    try:
        shepherd_session_manifest.update(path.parent, sources={"join": state})
    except OSError as exc:
        error = str(exc)
        log.warning("収音状態を保存できませんでした: %s", exc)
    runlog = current_runlog()
    if runlog is not None:
        runlog.event_sync(
            "audio_capture_finished",
            stage="listen",
            level="info" if omitted is None and error is None else "warn",
            source="join",
            started_at=started_at,
            ended_at=state.get("ended_at"),
            incomplete=incomplete,
            failed=failed,
            ended_at_omitted=omitted,
            saved=error is None,
            error=error,
        )
