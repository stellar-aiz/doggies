"""listen の2原音と、その寿命に従属する任意の先行文字起こし（#3092）。"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

from doggies.commands.shepherd.adapters import AudioPipeline, _wait_task_shielded
from doggies.commands.shepherd.audio_mix import mix_recordings
from doggies.commands.shepherd.delayed_transcription import DelayedProcess
from doggies.models.settings import Settings
from doggies.services.shepherd_transcription_candidates import event as delayed_event
from doggies.services import shepherd_session_manifest
from doggies.commands.shepherd.pcm_capture import MicrophoneCapture, SystemPCMCapture
from doggies.services.runlog import current_runlog
from doggies.domain.shepherd.events import (
    AudioCaptureFailed,
    AudioCaptureMode,
    AudioCaptureTarget,
    AudioInputState,
    AudioInputStatus,
    AudioLiveFailed,
    RemoteAudioMissing,
    ShepherdEvent,
    Warning,
)

#: PC 音声の packet がこの秒数届かず、マイクにはこの秒数以内に音があったら案内する（#45）。
REMOTE_MISSING_AFTER_S = 30.0


def remote_missing_for(
    now: float,
    target_at: float | None,
    last_packet_at: float | None,
    mic_active_at: float | None,
    *,
    after_s: float = REMOTE_MISSING_AFTER_S,
) -> float | None:
    """PC 音声が届いていない秒数。案内に当たらなければ ``None``（#45）。

    ``target_at`` は systap が録っている対象を名乗った時刻で、名乗らない収音（macOS の systap）は
    監視しない。数え始めは名乗った時刻か最後の packet の遅い方。マイクに直近 ``after_s`` 秒の
    音が無ければ、会議がまだ始まっていない・誰も話していないだけとみなして案内しない。
    時刻はすべて ``time.monotonic()``。
    """
    if target_at is None or mic_active_at is None or now - mic_active_at > after_s:
        return None
    silent_for = now - max(target_at, last_packet_at if last_packet_at is not None else target_at)
    return silent_for if silent_for >= after_s else None


class RecordingOnlyEngine:
    """文字起こしのモデルを起動せず、録音の経路が渡す音声のコピーを読み捨てる（会議中は録音だけ。#3185）。"""

    async def transcribe(self, audio, text, stop):
        while await audio.get() != b"":
            pass


class ListenAudioSource:
    def __init__(
        self,
        directory: Path,
        *,
        language: str,
        events: asyncio.Queue[ShepherdEvent] | None = None,
    ):
        self._directory = directory
        self._events = events
        try:
            settings = Settings.load_user()
            self._delayed_minutes = settings.delayed_transcription_minutes
            self._delayed_invalid = settings.delayed_transcription_invalid
        except (OSError, ValueError) as exc:
            self._delayed_minutes, self._delayed_invalid = 0, type(exc).__name__

        self._mic_active_at: float | None = None

        async def report(source: str, state: AudioInputState, peak: float | None = None) -> None:
            if source == "onsite" and state == "active":
                self._mic_active_at = time.monotonic()
            if self._events is not None:
                await self._events.put(AudioInputStatus(source=source, state=state, peak=peak))
            runlog = current_runlog()
            if runlog is not None:
                runlog.event_sync("audio_input_status", stage="listen", source=source, state=state, peak=peak)

        self._report = report
        self._captures = {
            "onsite": MicrophoneCapture(lambda state, peak=None: report("onsite", state, peak)),
            "remote": SystemPCMCapture(
                lambda state, peak=None: report("remote", state, peak), on_target=self._target_changed
            ),
        }
        self._pipelines = {}
        for name, capture in self._captures.items():
            self._pipelines[name] = AudioPipeline(
                capture,
                RecordingOnlyEngine(),
                record_path=directory / f"{name}.wav",
                language=language,
                on_live_failure=(lambda source=name: events.put_nowait(AudioLiveFailed(source))) if events else None,
            )
            self._pipelines[name].readable_recording = self._delayed_minutes > 0

    def _target_changed(self, mode: AudioCaptureMode, name: str | None) -> None:
        """systap が録っている対象を名乗った（開始時と機器を移ったとき、#45）。行そのものは RunLog の
        ``audio_capture_diagnostic`` に残るので、ここでは画面へ渡すだけ。"""
        if self._events is not None:
            self._events.put_nowait(AudioCaptureTarget(source="remote", mode=mode, name=name))

    async def _watch_remote(self, interval_s: float = 1.0) -> None:
        """PC 音声が届かないまま、マイクには音がある状態を見張り、案内を出す（#45）。

        同じ「届かない間」には 1 回だけ出し、packet が届いたら次の間に備える。
        """
        remote = self._captures["remote"]
        reported_since: float | None = None
        while True:
            await asyncio.sleep(interval_s)
            if not isinstance(remote, SystemPCMCapture) or remote.target is None:
                continue
            since = remote.last_packet_at if remote.last_packet_at is not None else remote.target_at
            if since == reported_since:
                continue
            now = time.monotonic()
            silent_for = remote_missing_for(now, remote.target_at, remote.last_packet_at, self._mic_active_at)
            if silent_for is None:
                continue
            reported_since = since
            mode, name = remote.target
            if self._events is not None:
                await self._events.put(
                    RemoteAudioMissing(source="remote", mode=mode, name=name, silent_for_s=silent_for)
                )
            runlog = current_runlog()
            if runlog is not None:
                mic_ago = now - self._mic_active_at if self._mic_active_at is not None else None
                runlog.event_sync(
                    "remote_audio_missing",
                    stage="listen",
                    level="warn",
                    source="remote",
                    mode=mode,
                    name=name,
                    silent_for_s=round(silent_for, 1),
                    mic_active_ago_s=round(mic_ago, 1) if mic_ago is not None else None,
                    threshold_s=REMOTE_MISSING_AFTER_S,
                )

    def _snapshot(self):
        timing = {}
        for name, capture in self._captures.items():
            written = self._pipelines[name].committed_frames
            start, end = capture.started_at, capture.ended_at
            if start is not None and end is not None and capture.frames:
                # 取得時計の補正率を、別途公開した書き出し済み範囲へ適用する。
                end = start + (end - start) * min(1, written * 3 / capture.frames)
            timing[name] = {
                "started_at": start,
                "ended_at": end,
                "written_frames": written,
                "frames": capture.frames,
                "incomplete": capture.incomplete,
            }
        return timing

    def _warn(self, message):
        if self._events is not None:
            self._events.put_nowait(Warning(message))

    def _delayed(self):
        delayed = None
        if self._delayed_minutes or self._delayed_invalid:
            delayed_event(
                "delayed_setting",
                minutes=self._delayed_minutes,
                reason=self._delayed_invalid,
                session=self._directory.name,
            )
        if self._delayed_minutes:
            delayed = DelayedProcess(self._directory, self._delayed_minutes, self._snapshot, self._warn)
        return delayed

    async def stream(self, queue, ready_event=None, on_audio=None):
        failures = []
        delayed = self._delayed()

        class SourceTextQueue:
            def __init__(self, name):
                self.name = name

            async def put(self, line):
                await queue.put(f"[{self.name}] {line}")

        async def run(name, pipeline):
            try:
                await pipeline.stream(SourceTextQueue(name), ready_event=ready_event, on_audio=on_audio)
            except Exception as exc:
                capture = self._captures[name]
                capture.incomplete = True
                failures.append(name)
                # 片方だけの失敗では止めずに続ける（#2570 の決定）。代わりに理由つきで 1 回知らせる。
                reason = capture.last_error or f"{type(exc).__name__}: {exc}".rstrip(": ")
                at_startup = capture.started_at is None
                await self._report(name, "failed")
                if self._events is not None:
                    await self._events.put(AudioCaptureFailed(source=name, reason=reason, at_startup=at_startup))
                runlog = current_runlog()
                if runlog is not None:
                    runlog.event_sync(
                        "audio_recording_incomplete",
                        stage="listen",
                        level="error",
                        source=name,
                        error_type=type(exc).__name__,
                        reason=reason,
                        at_startup=at_startup,
                    )

        tasks = []
        watcher = asyncio.create_task(self._watch_remote())
        try:
            if delayed is not None:
                await delayed.start()
            tasks = [asyncio.create_task(run(name, pipeline)) for name, pipeline in self._pipelines.items()]
            await asyncio.gather(*tasks)
            if len(failures) == len(tasks):
                raise RuntimeError("マイクとシステム音声の両方を取得できませんでした")
        finally:
            # 見張りは待たずに止める（ここで待つと、二度目の取消で下の回収を飛ばしてしまう）。
            watcher.cancel()
            # 子の受付停止・回収と、原音の書き切りを同時に開始する。二度の取消でも最後まで回収する。
            cleanup = asyncio.create_task(self._finish(tasks, delayed))
            await _wait_task_shielded(cleanup)
            cleanup.result()

    async def _finish(self, tasks, delayed):
        stop = asyncio.create_task(delayed.stop()) if delayed is not None else None
        try:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            timing = {
                name: {
                    "started_at": capture.started_at,
                    "ended_at": capture.ended_at,
                    "frames": capture.frames,
                    "incomplete": capture.incomplete,
                }
                for name, capture in self._captures.items()
            }
            # 欠測を既知の無音と取り違えないよう、収音の状態を session の manifest に残してから統合する。
            await asyncio.to_thread(shepherd_session_manifest.update, self._directory, sources=timing)
            if stop is not None:
                result = await stop
                await asyncio.to_thread(shepherd_session_manifest.update, self._directory, delayed_transcription=result)
                if not result["reaped"]:
                    raise RuntimeError(
                        "先行文字起こしの子の回収を確認できません。原音は保存済みです。doctorで確認してください"
                    )
            await asyncio.to_thread(mix_recordings, self._directory, timing)
        finally:
            if stop is not None:
                await stop
