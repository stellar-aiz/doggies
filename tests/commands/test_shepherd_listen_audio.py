"""会議中の録音（原音の保存・停止・統合）を通る結合試験。会議中は録音だけ（#3185）。"""

import asyncio
import struct
import sys
import wave

import pytest

from doggies.commands.shepherd import listen_audio as la
from doggies.services.runlog import RunLog


class _FiniteCapture:
    """20 チャンクを渡したあと停止を待つ取り込み口（停止時に端数 3 フレームを足す）。"""

    produced: list = []

    def __init__(self, *_args, **_kwargs):
        self.started_at = 100.0
        self.ended_at = 100.0 + 9603 / 48000
        self.frames = 9603
        self.incomplete = False

    async def stream(self, queue, stop, ready_event=None):
        if ready_event:
            ready_event.set()
        for _ in range(20):
            await queue.put(struct.pack("<480f", *([0.25] * 480)))
        type(self).produced.append(True)
        await stop.wait()
        await queue.put(struct.pack("<3f", 0.1, 0.2, 0.3))


def _forbid_live_engines(monkeypatch):
    """会議中に文字起こしのエンジンを作ったら落とす（#3185: 会議中は録音だけ）。"""
    from doggies.commands.shepherd import adapters, engines

    def forbidden(*_args, **_kwargs):
        raise AssertionError("会議中に文字起こしのエンジンを起動した")

    for module in (engines, adapters, la):
        for name in ("FasterWhisperEngine", "SpeechAnalyzerEngine", "FileSTTEngine", "StdioBridgeEngine"):
            if hasattr(module, name):
                monkeypatch.setattr(module, name, forbidden)


@pytest.mark.asyncio
async def test_listen_records_both_sources_without_starting_a_recognizer(tmp_path, monkeypatch):
    """#3185 AC-3: listen は 2 原音を保存して統合し、音の活動を届け、文字起こしのエンジンを起動しない。 # [LOGIC]"""
    from doggies.commands.shepherd import adapters

    _forbid_live_engines(monkeypatch)
    _FiniteCapture.produced = []
    monkeypatch.setattr(la, "MicrophoneCapture", _FiniteCapture)
    monkeypatch.setattr(la, "SystemPCMCapture", _FiniteCapture)
    source = adapters.build_audio_source(None, "whisper", language="ja", record_path=tmp_path / "audio.wav")
    assert isinstance(source, la.ListenAudioSource)
    peaks: list[float] = []
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
        task = asyncio.create_task(source.stream(asyncio.Queue(), on_audio=peaks.append))
        async with asyncio.timeout(2):
            while len(_FiniteCapture.produced) != 2:
                await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    for pipeline in source._pipelines.values():
        assert isinstance(pipeline._engine, la.RecordingOnlyEngine)
    for name in ("onsite.wav", "remote.wav"):
        with wave.open(str(tmp_path / name)) as recording:
            assert recording.getnframes() == 3201
    assert (tmp_path / "audio.wav").exists()
    assert pytest.approx(0.25) in peaks


@pytest.mark.asyncio
async def test_join_records_meeting_audio_without_starting_a_recognizer(tmp_path, monkeypatch):
    """#3185 AC-3: Bot 参加は会議音声を保存し、音の活動（無音の自動退出の元）を届け、エンジンを起動しない。 # [LOGIC]"""
    from doggies.commands.shepherd import adapters

    _forbid_live_engines(monkeypatch)
    _FiniteCapture.produced = []
    monkeypatch.delenv("PULSE_SINK", raising=False)
    monkeypatch.setattr(adapters, "WebRTCBrowserCapture", _FiniteCapture)
    record = tmp_path / "audio.wav"
    source = adapters.build_audio_source("https://teams.microsoft.com/meet/1", None, record_path=record)
    assert isinstance(source, adapters.AudioPipeline)
    assert isinstance(source._engine, la.RecordingOnlyEngine)
    peaks: list[float] = []
    ready = asyncio.Event()
    text: asyncio.Queue = asyncio.Queue()
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
        task = asyncio.create_task(source.stream(text, ready_event=ready, on_audio=peaks.append))
        async with asyncio.timeout(2):
            while not _FiniteCapture.produced:
                await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert ready.is_set()
    assert pytest.approx(0.25) in peaks
    assert text.empty()  # 会議中の文字起こしの行は出ない
    with wave.open(str(record)) as recording:
        assert recording.getnframes() >= 20 * 480 // 3


def test_old_opt_out_is_not_silently_ignored():
    from doggies.commands.shepherd.listen import _listen_capture_setting

    with pytest.raises(ValueError, match="両方を保存"):
        _listen_capture_setting(None, False)


class _HealthyMic:
    def __init__(self, on_status=None, **_kwargs):
        self._on_status = on_status
        self.started_at = None
        self.ended_at = None
        self.frames = 0
        self.incomplete = False

    async def stream(self, queue, stop, ready_event=None):
        if ready_event:
            ready_event.set()
        self.started_at = 100.0
        while not stop.is_set():
            self.frames += 480
            self.ended_at = self.started_at + self.frames / 48000
            await queue.put(struct.pack("<480f", *([0.25] * 480)))
            if self._on_status is not None:
                await self._on_status("active")
            await asyncio.sleep(0.01)


async def _collect_until(events, predicate, seconds=3.0):
    seen = []
    async with asyncio.timeout(seconds):
        while not any(predicate(event) for event in seen):
            seen.append(await events.get())
    return seen


@pytest.mark.asyncio
async def test_remote_startup_failure_is_reported_once_with_reason_and_recording_continues(tmp_path, monkeypatch):
    """#2570 AC-1 / AC-2: 古い systap が起動直後に落ちても、理由つきで 1 回知らせてマイクで続ける。"""
    import json

    from doggies.commands.shepherd import pcm_capture
    from doggies.domain.shepherd import events as ev

    if sys.platform == "win32":
        # Windows は sh スクリプトを起動できない。CreateProcess が直接起動できる .cmd で同じ失敗を出す。
        script = tmp_path / "doggies-systap.cmd"
        script.write_text(
            "@echo [systap] error: invalid --stt-backend: pcm (expected: whisper^|native) 1>&2\r\n@exit /b 1\r\n"
        )
    else:
        script = tmp_path / "doggies-systap"
        script.write_text(
            "#!/bin/sh\necho '[systap] error: invalid --stt-backend: pcm (expected: whisper|native)' >&2\nexit 1\n"
        )
        script.chmod(0o755)
    monkeypatch.setattr(pcm_capture.systap, "binary_path", lambda: script)
    monkeypatch.setattr(la, "MicrophoneCapture", _HealthyMic)
    events: asyncio.Queue = asyncio.Queue()
    session = tmp_path / "session"
    session.mkdir()
    source = la.ListenAudioSource(session, language="ja", events=events)
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
        task = asyncio.create_task(source.stream(asyncio.Queue()))
        seen = await _collect_until(events, lambda e: isinstance(e, ev.AudioCaptureFailed))
        # 失敗の後もマイクの入力状態が届き続ける＝ listen は止まっていない。
        await _collect_until(events, lambda e: isinstance(e, ev.AudioInputStatus) and e.source == "onsite")
        assert not task.done()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    while not events.empty():
        seen.append(events.get_nowait())
    failures = [e for e in seen if isinstance(e, ev.AudioCaptureFailed)]
    assert len(failures) == 1
    assert failures[0].source == "remote"
    assert "invalid --stt-backend: pcm" in failures[0].reason
    assert failures[0].at_startup is True
    assert ev.AudioInputStatus("remote", "failed") in seen
    capture = json.loads((session / "manifest.json").read_text())["sources"]
    assert capture["remote"]["incomplete"] is True
    assert capture["onsite"]["frames"] > 0


@pytest.mark.asyncio
async def test_healthy_sources_emit_no_capture_failure(tmp_path, monkeypatch):
    """#2570 AC-6: 両方正常なら AudioCaptureFailed は出ない（誤警報なし）。"""
    from doggies.domain.shepherd import events as ev

    monkeypatch.setattr(la, "MicrophoneCapture", _HealthyMic)
    monkeypatch.setattr(la, "SystemPCMCapture", _HealthyMic)
    events: asyncio.Queue = asyncio.Queue()
    source = la.ListenAudioSource(tmp_path, language="ja", events=events)
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
        task = asyncio.create_task(source.stream(asyncio.Queue()))
        await asyncio.sleep(0.3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    seen = []
    while not events.empty():
        seen.append(events.get_nowait())
    assert not any(isinstance(e, ev.AudioCaptureFailed) for e in seen)


@pytest.mark.asyncio
@pytest.mark.parametrize("reaped,normal", [(True, True), (True, False), (False, False)])
async def test_recording_closes_while_child_reaps_and_unreaped_child_prevents_mix(
    tmp_path, monkeypatch, reaped, normal
):
    """二度キャンセルしても原音は閉じる。回収不明で混合へ進めず、停止待ちは録音の確定を妨げない。"""
    from doggies.models.settings import Settings

    gate, stopping = asyncio.Event(), asyncio.Event()

    class Child:
        def __init__(self, *_args, **_kwargs):
            pass

        async def start(self):
            pass

        async def stop(self):
            stopping.set()
            await gate.wait()
            return {"run_id": "a" * 32, "normal": normal, "reaped": reaped, "minutes": 8}

    monkeypatch.setattr(la, "DelayedProcess", Child)
    monkeypatch.setattr(Settings, "load_user", lambda: Settings(delayed_transcription_minutes=8))
    monkeypatch.setattr(la, "MicrophoneCapture", _HealthyMic)
    monkeypatch.setattr(la, "SystemPCMCapture", _HealthyMic)
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
        source = la.ListenAudioSource(tmp_path, language="ja")
        task = asyncio.create_task(source.stream(asyncio.Queue()))
        await asyncio.sleep(0.1)
        task.cancel()
        await stopping.wait()
        task.cancel()
        async with asyncio.timeout(2):
            while not (tmp_path / "manifest.json").exists():
                await asyncio.sleep(0.01)
        assert not (tmp_path / "audio.wav").exists()
        for name in ("onsite", "remote"):
            with wave.open(str(tmp_path / f"{name}.wav")) as raw:
                assert raw.getnframes() > 0
        gate.set()
        with pytest.raises(asyncio.CancelledError if reaped else RuntimeError):
            await task
    assert (tmp_path / "audio.wav").exists() is reaped


@pytest.mark.parametrize(
    ("now", "target_at", "last_packet_at", "mic_active_at", "expected"),
    [
        (130.0, 100.0, None, 125.0, 30.0),  # 名乗ってから 30 秒届かず、マイクは 5 秒前に音あり
        (129.0, 100.0, None, 125.0, None),  # まだ 30 秒たっていない
        (140.0, 100.0, 120.0, 135.0, None),  # 最後の packet から 20 秒
        (150.0, 100.0, 120.0, 145.0, 30.0),  # 最後の packet から 30 秒
        (130.0, 100.0, None, 99.0, None),  # マイクも 30 秒以上静か（会議が始まっていない）
        (130.0, 100.0, None, None, None),  # マイクに音があったことが無い
        (130.0, None, None, 125.0, None),  # 対象を名乗らない収音（macOS の systap）は見張らない
    ],
)
def test_remote_missing_needs_mic_audio_and_thirty_seconds_without_packets(
    now, target_at, last_packet_at, mic_active_at, expected
):
    """#45 AC-5: マイクに音があり、PC 音声の packet が 30 秒以上来ないときだけ案内に当たる。 # [LOGIC]"""
    assert la.remote_missing_for(now, target_at, last_packet_at, mic_active_at) == expected


@pytest.mark.asyncio
async def test_remote_missing_is_reported_once_per_silent_stretch_and_logged(tmp_path, monkeypatch):
    """#45 AC-5: 案内は届かない間ごとに 1 回出て RunLog に 1 件残る。packet が届くと次に備える。 # [LOGIC]"""
    import json

    from doggies.domain.shepherd import events as ev

    events: asyncio.Queue = asyncio.Queue()
    source = la.ListenAudioSource(tmp_path, language="ja", events=events)
    remote = source._captures["remote"]
    clock = {"now": 1000.0}
    monkeypatch.setattr(la.time, "monotonic", lambda: clock["now"])
    remote._diagnostic('[systap:target] mode=device role=Communications name="LG ULTRAWIDE"', None)
    target = events.get_nowait()
    assert target == ev.AudioCaptureTarget(source="remote", mode="device", name="LG ULTRAWIDE")
    remote.target_at = 1000.0
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as runlog:
        watcher = asyncio.create_task(source._watch_remote(interval_s=0))
        try:
            clock["now"] = 1029.0
            await source._report("onsite", "active", 0.5)
            for _ in range(5):
                await asyncio.sleep(0)
            clock["now"] = 1031.0
            await source._report("onsite", "active", 0.5)
            for _ in range(20):
                await asyncio.sleep(0)
            clock["now"] = 1040.0
            for _ in range(20):
                await asyncio.sleep(0)
            remote.last_packet_at = 1041.0  # packet が届き、また途絶えた
            clock["now"] = 1071.0
            await source._report("onsite", "active", 0.5)
            for _ in range(20):
                await asyncio.sleep(0)
        finally:
            watcher.cancel()
    seen = []
    while not events.empty():
        seen.append(events.get_nowait())
    missing = [e for e in seen if isinstance(e, ev.RemoteAudioMissing)]
    assert missing == [
        ev.RemoteAudioMissing(source="remote", mode="device", name="LG ULTRAWIDE", silent_for_s=31.0),
        ev.RemoteAudioMissing(source="remote", mode="device", name="LG ULTRAWIDE", silent_for_s=30.0),
    ]
    logged = [
        json.loads(raw)
        for raw in runlog.events_path.read_text(encoding="utf-8").splitlines()
        if json.loads(raw)["event"] == "remote_audio_missing"
    ]
    assert len(logged) == 2
    assert logged[0]["level"] == "warn"
    assert logged[0]["payload"] == {
        "source": "remote",
        "mode": "device",
        "name": "LG ULTRAWIDE",
        "silent_for_s": 31.0,
        "mic_active_ago_s": 0.0,
        "threshold_s": 30.0,
    }
