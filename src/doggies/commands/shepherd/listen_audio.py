"""listen の2原音と、その寿命に従属する任意の先行文字起こし（#3092）。会議中は録音だけを行う。"""

from __future__ import annotations

import asyncio
import hashlib
import time
from pathlib import Path

from doggies.commands.shepherd.adapters import AudioPipeline, _wait_task_shielded
from doggies.commands.shepherd.audio_mix import mix_recordings
from doggies.commands.shepherd.delayed_transcription import DelayedProcess
from doggies.models.settings import Settings
from doggies.services.shepherd_transcription_candidates import event as delayed_event
from doggies.services import shepherd_session_manifest
from doggies.commands.shepherd.pcm_capture import MicrophoneCapture, SystemPCMCapture, capture_error_reason
from doggies.services.runlog import current_runlog
from doggies.domain.shepherd.events import (
    AudioCaptureFailed,
    AudioDeviceSelected,
    AudioCaptureMode,
    AudioCaptureTarget,
    AudioInputState,
    AudioInputStatus,
    AudioInputsSilent,
    RemoteAudioMissing,
    ShepherdEvent,
    Warning,
    input_state_of,
)

#: PC 音声の packet がこの秒数届かず、マイクにはこの秒数以内に音があったら案内する（#45）。
REMOTE_MISSING_AFTER_S = 30.0
#: マイクにも PC 音声にもこの秒数続けて音が無ければ案内する（#345）。
INPUTS_SILENT_AFTER_S = 60.0


def inputs_silent_for(
    now: float, started_at: float, active_at: float | None, *, after_s: float = INPUTS_SILENT_AFTER_S
) -> float | None:
    """どの音源にも音が無い秒数が ``after_s`` 以上ならその秒数、そうでなければ ``None``（#345）。

    数え始めは、最後にどれかの音源に音があった時刻。まだ一度も無ければ録音を始めた時刻。
    時刻はすべて ``time.monotonic()``。
    """
    silent_for = now - (active_at if active_at is not None else started_at)
    return silent_for if silent_for >= after_s else None


def remote_missing_for(
    now: float,
    silent_since: float | None,
    mic_active_at: float | None,
    *,
    after_s: float = REMOTE_MISSING_AFTER_S,
) -> float | None:
    """PC 音声が届いていない秒数。案内に当たらなければ ``None``（#45）。

    ``silent_since`` は ``SystemPCMCapture.silent_since()``。対象を名乗らない収音（macOS の systap）は
    ``None`` で、監視しない。マイクに直近 ``after_s`` 秒の音が無ければ、会議がまだ始まっていない・
    誰も話していないだけとみなして案内しない。時刻はすべて ``time.monotonic()``。
    """
    if silent_since is None or mic_active_at is None or now - mic_active_at > after_s:
        return None
    silent_for = now - silent_since
    return silent_for if silent_for >= after_s else None


class _SelectableCapture:
    """1 本の WAV の内側で、前の機器の排出を待ってから最後の指定だけを開く。"""

    def __init__(self, owner: ListenAudioSource, source: str, device_id: str | None):
        self.owner = owner
        self.source = source
        self.device_id = device_id
        self.changed = asyncio.Event()

    def select(self, device_id: str | None) -> None:
        self.device_id = device_id or None
        self.changed.set()

    async def _stop(self, stop: asyncio.Event) -> None:
        await stop.wait()
        self.changed.set()

    async def stream(self, queue, stop, ready_event=None):
        capture = self.owner._captures[self.source]
        stopping = asyncio.create_task(self._stop(stop))
        try:
            while not stop.is_set() and not self.owner._startup_failed:
                selected = self.changed.is_set() or self.device_id is not None
                self.changed.clear()
                capture.device_id = self.device_id
                if selected:
                    await self.owner._selected(self.source, self.device_id)
                try:
                    await capture.stream(queue, self.changed, ready_event=ready_event)
                except Exception as exc:
                    if stop.is_set() or not self.owner._selection_enabled:
                        # 停止・再指定不能時は保存側に失敗を伝えて残量を記録させる。
                        raise
                    await self.owner._capture_failed(self.source, exc)
                    # 切断後、他の機器には移らない。再指定または会議終了まで待機する。
                    await self.changed.wait()
                if not self.changed.is_set():
                    return
        finally:
            stopping.cancel()
            await asyncio.gather(stopping, return_exceptions=True)


class ListenAudioSource:
    def __init__(
        self,
        directory: Path,
        *,
        events: asyncio.Queue[ShepherdEvent] | None = None,
        devices: dict[str, str] | None = None,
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
        # どれかの音源に最後に音があった時刻（#345。両方の無音の案内に使う）と、取得に失敗した音源。
        self._any_active_at: float | None = None
        self._failed: set[str] = set()
        self._startup_failed = False
        self._selection_enabled = False

        async def report(source: str, state: AudioInputState, peak: float | None = None) -> None:
            if state == "active":
                self._any_active_at = time.monotonic()
            if source == "onsite" and state == "active":
                self._mic_active_at = time.monotonic()
            if self._events is not None:
                await self._events.put(AudioInputStatus(source=source, state=state, peak=peak))
            runlog = current_runlog()
            if runlog is not None:
                runlog.event_sync("audio_input_status", stage="listen", source=source, state=state, peak=peak)

        self._report = report
        self._remote = SystemPCMCapture(
            lambda state, peak=None: report("remote", state, peak), on_target=self._target_changed
        )
        self._captures = {
            "onsite": MicrophoneCapture(
                lambda state, peak=None: report("onsite", state, peak),
                on_target=lambda mode, name: self._target_changed(mode, name, source="onsite"),
            ),
            "remote": self._remote,
        }
        self._pipelines = {}
        self._choices = {
            name: _SelectableCapture(self, name, (devices or {}).get(name) or None) for name in self._captures
        }
        for name, capture in self._choices.items():
            self._pipelines[name] = AudioPipeline(capture, directory / f"{name}.wav")
            self._pipelines[name].readable_recording = self._delayed_minutes > 0

    def enable_device_selection(self) -> None:
        """再指定できる画面が接続されたときに限り、切断時に再指定を待つ。"""
        self._selection_enabled = True

    def select_device(self, source: str, device_id: str | None) -> None:
        """指定した音源だけを開き直す。同じ指定でも切断後に再試行できる。"""
        self._choices[source].select(device_id)

    async def _selected(self, source: str, device_id: str | None) -> None:
        self._failed.discard(source)
        if self._events is not None:
            await self._events.put(AudioDeviceSelected(source, device_id))
        runlog = current_runlog()
        if runlog is not None:
            runlog.event_sync(
                "audio_device_selected",
                stage="listen",
                source=source,
                mode="manual" if device_id else "auto",
                reason="user_selection" if device_id else "auto_restored",
                device_hash=hashlib.sha256(device_id.encode()).hexdigest()[:12] if device_id else None,
            )
        await self._report(source, "waiting")

    async def _capture_failed(self, name: str, exc: Exception) -> None:
        capture = self._captures[name]
        capture.incomplete = True
        self._failed.add(name)
        # 片方だけの失敗では止めずに続ける（#2570 の決定）。代わりに理由つきで 1 回知らせる。
        reason = capture.last_error or capture_error_reason(exc)
        if self._selection_enabled and capture.device_id:
            reason += "。機器を選び直すか、自動に戻してください。"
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

        # 初期状態で両方とも起動不能なら旧来どおり終了。片方の失敗は再指定で復旧できる。
        if len(self._failed) == len(self._captures) and all(c.started_at is None for c in self._captures.values()):
            self._startup_failed = True
            for choice in self._choices.values():
                choice.changed.set()

    def _target_changed(self, mode: AudioCaptureMode, name: str | None, *, source: str = "remote") -> None:
        """マイクの開始時と PC 音声の取得先が決まった時に表示を更新する。"""
        if self._events is not None:
            self._events.put_nowait(AudioCaptureTarget(source=source, mode=mode, name=name))

    async def _watch_remote(self, interval_s: float = 1.0) -> None:
        """PC 音声が届かないまま、マイクには音がある状態を見張り、案内を出す（#45）。

        同じ「届かない間」には 1 回だけ出し、packet が届いたら次の間に備える。
        """
        remote = self._remote
        reported_since: float | None = None
        while True:
            await asyncio.sleep(interval_s)
            since = remote.silent_since()
            if "remote" in self._failed or since is None or remote.target is None or since == reported_since:
                continue
            now = time.monotonic()
            silent_for = remote_missing_for(now, since, self._mic_active_at)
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

    async def _watch_silence(self, started_at: float, interval_s: float = 1.0) -> None:
        """マイクにも PC 音声にも音が続けて無い状態を見張り、案内を出す（#345）。

        同じ無音の間（最後に音があった時刻が同じ間）には 1 回だけ出す。音が戻れば次の間に備える。
        """
        reported_since: float | None = None
        while True:
            await asyncio.sleep(interval_s)
            since = self._any_active_at if self._any_active_at is not None else started_at
            if since == reported_since:
                continue
            silent_for = inputs_silent_for(time.monotonic(), started_at, self._any_active_at)
            if silent_for is None:
                continue
            reported_since = since
            if self._events is not None:
                await self._events.put(AudioInputsSilent(silent_for_s=silent_for))
            runlog = current_runlog()
            if runlog is not None:
                runlog.event_sync(
                    "audio_inputs_silent",
                    stage="listen",
                    level="warn",
                    silent_for_s=round(silent_for, 1),
                    threshold_s=INPUTS_SILENT_AFTER_S,
                    ever_active=self._any_active_at is not None,
                    failed=sorted(self._failed),
                )

    def _record_all_silent(self) -> None:
        """録音全体を通して、どの音源にも音が無かったら警告を 1 件残す（#345）。議事録はそのまま作る。

        音源ごとに最大振幅・フレーム数・不完全・取得失敗を添え、「無音で録れた」と「録れなかった」を見分けられる
        ようにする。最大振幅を持たない取り込み口（テストの偽物など）は判定から外す。
        """
        sources = {}
        for name, capture in self._captures.items():
            peak = getattr(capture, "max_peak", None)
            if not isinstance(peak, float):
                return
            sources[name] = {
                "max_peak": float(f"{peak:.3g}"),
                "frames": capture.frames,
                "incomplete": capture.incomplete,
                "failed": name in self._failed,
            }
        if any(input_state_of(info["max_peak"]) == "active" for info in sources.values()):
            return
        runlog = current_runlog()
        if runlog is not None:
            runlog.event_sync("audio_recording_all_silent", stage="listen", level="warn", sources=sources)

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
        delayed = self._delayed()

        async def run(name, pipeline):
            try:
                await pipeline.stream(queue, ready_event=ready_event, on_audio=on_audio)
            except Exception as exc:
                await self._capture_failed(name, exc)

        tasks = []
        watcher = asyncio.create_task(self._watch_remote())
        silence = asyncio.create_task(self._watch_silence(time.monotonic()))
        try:
            if delayed is not None:
                await delayed.start()
            tasks = [asyncio.create_task(run(name, pipeline)) for name, pipeline in self._pipelines.items()]
            await asyncio.gather(*tasks)
            if len(self._failed) == len(tasks):
                raise RuntimeError("マイクとシステム音声の両方を取得できませんでした")
        finally:
            # 見張りは待たずに止める（ここで待つと、二度目の取消で下の回収を飛ばしてしまう）。
            watcher.cancel()
            silence.cancel()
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
            self._record_all_silent()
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
