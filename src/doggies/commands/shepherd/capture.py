"""PulseAudio null-sink monitor からの音声キャプチャ (AudioCapture Strategy)。

Linux container 想定で、MeetingJoiner（Teams/Zoom の browser 自動操作）とは独立して
動作する。joiner と分離できない WebRTC 経路（``WebRTCBrowserCapture``）は browser.py 側に
残してある（その docstring の「技術的な例外」参照）。本モジュールは joiner に一切依存せず、
PulseAudio から Float32 PCM を読むことだけに責務を閉じる。
"""

from __future__ import annotations

import asyncio
import logging
import os
import time

from doggies.services.runlog import current_runlog

log = logging.getLogger(__name__)

_CHUNK_SAMPLES = 4800  # 100ms @ 48kHz
_SAMPLE_RATE = 48_000


class _DropTracker:
    """queue 満杯で捨てたチャンク数を集計し、warning を throttle して RunLog に残す (#602)。

    consumer（転写）が producer（音声投入 100ms 間隔）に追いつかず queue が満杯になると、
    以前は破棄ごとに ``log.warning`` を出していたためログが per-chunk で溢れていた。本クラスは
    最初の 1 件と以降 ``_LOG_EVERY`` 件ごとにのみ warning を出し、stream 終了時に累積件数を
    RunLog ``audio_chunk_dropped`` イベントへ記録する。これにより「モデルロード起因の一過性
    flood か、恒常的な追従不足か」をログのタイムスタンプと総数から切り分けられる。
    """

    _LOG_EVERY = 50  # 50 ドロップ ≒ 5 秒分ごとに 1 行だけ warning を出す

    def __init__(self) -> None:
        self.dropped = 0

    def record(self) -> None:
        self.dropped += 1
        if self.dropped == 1 or self.dropped % self._LOG_EVERY == 0:
            log.warning("pulseaudio: queue full, chunk dropped (total=%d)", self.dropped)

    def flush(self) -> None:
        if self.dropped == 0:
            return
        log.warning("pulseaudio: dropped %d chunk(s) total due to full queue", self.dropped)
        runlog = current_runlog()
        if runlog is not None:
            runlog.event_sync("audio_chunk_dropped", stage="listen", level="warning", dropped=self.dropped)


class PulseAudioCapture:
    """PulseAudio null-sink monitor から Float32 PCM を取得する (AudioCapture Strategy)。

    Linux container 想定。MeetingJoiner と独立して動作する。
    """

    async def stream(
        self,
        queue: asyncio.Queue[bytes],
        stop: asyncio.Event,
        ready_event: asyncio.Event | None = None,
    ) -> None:
        try:
            import sounddevice as sd  # type: ignore[import-not-found]
        except ImportError as e:
            raise RuntimeError(
                "PulseAudioCapture には sounddevice が必要です。`uv sync --extra faster-whisper` を実行してください。"
            ) from e

        self.started_at = None
        self.ended_at = None
        self.incomplete = False
        loop = asyncio.get_running_loop()
        first_chunk = True
        drops = _DropTracker()
        pending = set()

        def _callback(indata, frames, time_info, status) -> None:
            nonlocal first_chunk
            if status:
                log.debug("pulseaudio status: %s", status)
            data = bytes(indata)
            now = time.time()
            # 最後に音声が届いた時刻。録音の終了時刻として manifest に残す（#3237）。
            self.ended_at = now
            if first_chunk:
                first_chunk = False
                self.started_at = now - frames / _SAMPLE_RATE
                if ready_event is not None:
                    loop.call_soon_threadsafe(ready_event.set)
            future = asyncio.run_coroutine_threadsafe(_enqueue(data), loop)
            pending.add(future)
            future.add_done_callback(pending.discard)

        async def _enqueue(data: bytes) -> None:
            if queue.full():
                drops.record()
                return
            await queue.put(data)

        pulse_sink = os.environ.get("PULSE_SINK", "")
        device = self._resolve_device(sd, pulse_sink)

        try:
            with sd.RawInputStream(
                device=device,
                samplerate=_SAMPLE_RATE,
                channels=1,
                dtype="float32",
                blocksize=_CHUNK_SAMPLES,
                callback=_callback,
            ):
                log.info("PulseAudioCapture: started (device=%s)", device or "default")
                await stop.wait()
        finally:
            # PortAudio停止前に受け取ったcallbackの転送を完了してからEOSへ進む。
            await asyncio.gather(*(asyncio.wrap_future(future) for future in list(pending)))
            self.incomplete = drops.dropped > 0
            drops.flush()  # 停止・キャンセルどちらでも累積ドロップ件数を RunLog に残す

        log.info("PulseAudioCapture: stopped")

    @staticmethod
    def _resolve_device(sd, pulse_sink: str) -> str | None:  # noqa: ANN001
        """sounddevice に渡す入力デバイス名を解決する。

        - portaudio が PulseAudio host API を持つ場合: ``{sink}.monitor`` が見える
        - debian の libportaudio2 は ALSA backend のみのため、ALSA の ``pulse``
          ブリッジを使う。読み元は entrypoint が export する ``PULSE_SOURCE``
          （``{sink}.monitor``）が決める (#556)
        """
        if not pulse_sink:
            return None
        monitor = f"{pulse_sink}.monitor"
        names = [d["name"] for d in sd.query_devices()]
        if monitor in names:
            return monitor
        if "pulse" in names:
            log.info("PulseAudioCapture: '%s' not visible, falling back to ALSA 'pulse' bridge", monitor)
            return "pulse"
        return monitor  # 見つからなくても従来挙動を維持（RawInputStream がエラーを報告する）
