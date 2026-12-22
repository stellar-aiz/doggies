"""会議中の録音（原音の保存・停止・統合）を通る結合試験。会議中は録音だけ（#3185）。"""

import asyncio
import struct
import sys
import wave

import pytest

from doggies.commands.shepherd import listen_audio as la
from doggies.services.runlog import RunLog

from .conftest import read_runlog_events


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

    async def post_chat(self, text, html=None):  # 参加の経路では会議チャットの口として受け取られる
        pass


def _event_names(run_dir) -> list[str]:
    return [e["event"] for e in read_runlog_events(run_dir)]


@pytest.mark.asyncio
async def test_listen_records_both_sources_without_starting_a_recognizer(tmp_path, monkeypatch):
    """#3185 AC-3 / #50 AC-6: listen は 2 原音を保存して統合し、音の活動を届ける。会議中のテキストは出ない。 # [LOGIC]

    記録の並びは、会議中の文字起こしの段を外す前と同じ（外した段が終了時に残していた記録だけが無い）。
    収音は偽物なので、収音側の記録はこの並びに含まれない。
    """
    from doggies.commands.shepherd import adapters

    _FiniteCapture.produced = []
    monkeypatch.setattr(la, "MicrophoneCapture", _FiniteCapture)
    monkeypatch.setattr(la, "SystemPCMCapture", _FiniteCapture)
    source, post_chat = adapters.build_audio_source(None, record_path=tmp_path / "audio.wav")
    assert isinstance(source, la.ListenAudioSource)
    assert post_chat is None
    peaks: list[float] = []
    text: asyncio.Queue = asyncio.Queue()
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        # 本番の listen は録音の前に開始の記録（listen_start など）を書くので、events.jsonl は既にある。
        # 空の RunLog のまま 2 本の WAV の確定の記録が別々のスレッドから同時に最初の 1 行を作ろうとすると、
        # macOS では dir fd に相対の O_CREAT が片方 ENOENT で失敗し、記録が 1 行欠ける（RunLog 側の既存の競合）。
        # 本番と同じく、記録の置き場を先に用意してから録音を始める。
        runlog.events_path.touch()
        task = asyncio.create_task(source.stream(text, on_audio=peaks.append))
        async with asyncio.timeout(2):
            while len(_FiniteCapture.produced) != 2:
                await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert _event_names(runlog.dir) == ["audio_wav_saved", "audio_wav_saved"]
    assert text.empty()
    for name in ("onsite.wav", "remote.wav"):
        with wave.open(str(tmp_path / name)) as recording:
            assert recording.getnframes() == 3201
    assert (tmp_path / "audio.wav").exists()
    assert pytest.approx(0.25) in peaks


@pytest.mark.asyncio
async def test_join_records_meeting_audio_without_starting_a_recognizer(tmp_path, monkeypatch):
    """#3185 AC-3 / #50 AC-6: Bot 参加は会議音声を保存し、音の活動（無音の自動退出の元）を届ける。 # [LOGIC]

    記録の並びは、会議中の文字起こしの段を外す前と同じ（外した段が終了時に残していた記録だけが無い）。
    収音は偽物なので、収音側の記録はこの並びに含まれない。
    """
    from doggies.commands.shepherd import adapters

    _FiniteCapture.produced = []
    monkeypatch.setattr(adapters, "WebRTCBrowserCapture", _FiniteCapture)
    record = tmp_path / "audio.wav"
    source, _post_chat = adapters.build_audio_source("https://teams.microsoft.com/meet/1", record_path=record)
    assert isinstance(source, adapters.AudioPipeline)
    peaks: list[float] = []
    ready = asyncio.Event()
    text: asyncio.Queue = asyncio.Queue()
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        task = asyncio.create_task(source.stream(text, ready_event=ready, on_audio=peaks.append))
        async with asyncio.timeout(2):
            while not _FiniteCapture.produced:
                await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert _event_names(runlog.dir) == ["audio_wav_saved", "audio_capture_finished"]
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
    source = la.ListenAudioSource(session, events=events)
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
    source = la.ListenAudioSource(tmp_path, events=events)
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
        source = la.ListenAudioSource(tmp_path)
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
    ("now", "silent_since", "mic_active_at", "expected"),
    [
        (130.0, 100.0, 125.0, 30.0),  # 30 秒届かず、マイクは 5 秒前に音あり
        (129.0, 100.0, 125.0, None),  # まだ 30 秒たっていない
        (130.0, 100.0, 99.0, None),  # マイクも 30 秒以上静か（会議が始まっていない）
        (130.0, 100.0, None, None),  # マイクに音があったことが無い
        (130.0, None, 125.0, None),  # 対象を名乗らない収音（macOS の systap）は見張らない
    ],
)
def test_remote_missing_needs_mic_audio_and_thirty_seconds_without_packets(now, silent_since, mic_active_at, expected):
    """#45 AC-5: マイクに音があり、PC 音声の packet が 30 秒以上来ないときだけ案内に当たる。 # [LOGIC]"""
    assert la.remote_missing_for(now, silent_since, mic_active_at) == expected


@pytest.mark.asyncio
async def test_remote_missing_is_reported_once_per_silent_stretch_and_logged(tmp_path, monkeypatch):
    """#45 AC-5: 案内は届かない間ごとに 1 回出て RunLog に 1 件残る。packet が届くと次に備える。 # [LOGIC]"""
    import json

    from doggies.domain.shepherd import events as ev

    events: asyncio.Queue = asyncio.Queue()
    source = la.ListenAudioSource(tmp_path, events=events)
    remote = source._captures["remote"]
    clock = {"now": 1000.0}
    monkeypatch.setattr(la.time, "monotonic", lambda: clock["now"])
    remote._diagnostic('[systap:target] mode=device follow=sessions name="LG ULTRAWIDE"', None)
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


class _BackloggedRemote:
    """送り待ちを残したまま止まる PC 音声（#86）。止めるまで送り続け、停止では末尾を送らずに
    エラーで終わる（systap が送り待ちを読み切れずに時間切れになった場合と同じ終わり方）。"""

    def __init__(self, *_args, **_kwargs):
        self.started_at = 100.0
        self.ended_at = None
        self.frames = 0
        self.incomplete = False
        self.last_error = None
        self.target = None

    def silent_since(self):
        return None

    async def stream(self, queue, stop, ready_event=None):
        while not stop.is_set():
            await queue.put(struct.pack("<480f", *([0.25] * 480)))
            self.frames += 480
            self.ended_at = self.started_at + self.frames / 48000
        self.incomplete = True
        raise RuntimeError("送り待ちを読み切れませんでした")


@pytest.mark.asyncio
async def test_listen_stop_with_remote_backlog_marks_remote_incomplete_and_mixes(tmp_path, monkeypatch):
    """#86 AC-4: PC 音声に送り待ちを残したまま listen を止めても、後始末が終わる。manifest の PC 音声は
    欠け（``incomplete``）として残り、録音の統合まで進む。捨てた数は ``audio_queue_dropped`` に残る。 # [LOGIC]"""
    import time

    from doggies.commands.shepherd import adapters
    from doggies.services import shepherd_session_manifest

    original = adapters._WavWriter.write

    def slow(self, chunk):
        time.sleep(0.02)
        return original(self, chunk)

    monkeypatch.setattr(adapters._WavWriter, "write", slow)
    monkeypatch.setattr(la, "MicrophoneCapture", _HealthyMic)
    monkeypatch.setattr(la, "SystemPCMCapture", _BackloggedRemote)
    source = la.ListenAudioSource(tmp_path)
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        runlog.events_path.touch()
        task = asyncio.create_task(source.stream(asyncio.Queue(), on_audio=lambda _peak: None))
        async with asyncio.timeout(5):
            while source._captures["remote"].frames < 300 * 480:
                await asyncio.sleep(0.01)
        task.cancel()
        # 待つ側から cancel しない（止まった書き出しがその合図を捨て、テストごと止まりうる）。
        await asyncio.wait({task}, timeout=10)
        if not task.done():
            pytest.fail("listen の後始末が 10 秒以内に終わらない")
        with pytest.raises(asyncio.CancelledError):
            await task
    sources = shepherd_session_manifest.read(tmp_path)["sources"]
    assert sources["remote"]["incomplete"] is True
    assert sources["onsite"]["incomplete"] is False
    assert (tmp_path / "audio.wav").exists()
    events = read_runlog_events(runlog.dir)
    assert [e["event"] for e in events].count("audio_wav_saved") == 2
    (dropped,) = [e["payload"] for e in events if e["event"] == "audio_queue_dropped"]
    assert dropped["path"] == str(tmp_path / "remote.wav")
    assert dropped["dropped"] > 0


@pytest.mark.parametrize(
    ("now", "active_at", "expected"),
    [
        (1060.0, None, 60.0),  # 録音を始めてから 60 秒、どの音源にも音が無い
        (1059.0, None, None),  # まだ 60 秒たっていない
        (1100.0, 1050.0, None),  # 50 秒前にどれかの音源に音があった
        (1110.0, 1050.0, 60.0),  # 最後に音があってから 60 秒
    ],
)
def test_inputs_silent_counts_from_the_last_audio_or_the_start(now, active_at, expected):
    """#345 AC-6: どの音源にも 60 秒続けて音が無いときだけ案内に当たる。 # [LOGIC]"""
    assert la.inputs_silent_for(now, 1000.0, active_at) == expected


@pytest.mark.asyncio
async def test_inputs_silent_is_reported_once_per_silent_stretch_and_logged(tmp_path, monkeypatch):
    """#345 AC-6: 両方の無音の案内は無音の間ごとに 1 回出て RunLog に 1 件残る。音が戻ると次に備える。 # [LOGIC]"""
    import json

    from doggies.domain.shepherd import events as ev

    events: asyncio.Queue = asyncio.Queue()
    source = la.ListenAudioSource(tmp_path, events=events)
    clock = {"now": 1000.0}
    monkeypatch.setattr(la.time, "monotonic", lambda: clock["now"])

    async def settle():
        for _ in range(20):
            await asyncio.sleep(0)

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as runlog:
        watcher = asyncio.create_task(source._watch_silence(1000.0, interval_s=0))
        try:
            clock["now"] = 1030.0
            await source._report("onsite", "silent", 0.0)
            await settle()
            clock["now"] = 1061.0
            await settle()
            clock["now"] = 1090.0  # 同じ無音の間なので 2 回目は出ない
            await settle()
            await source._report("remote", "active", 0.3)  # PC 音声に音が戻った
            await settle()
            clock["now"] = 1120.0  # 戻ってから 30 秒は出ない
            await settle()
            clock["now"] = 1150.0
            await settle()
        finally:
            watcher.cancel()
    seen = []
    while not events.empty():
        seen.append(events.get_nowait())
    assert [e for e in seen if isinstance(e, ev.AudioInputsSilent)] == [
        ev.AudioInputsSilent(silent_for_s=61.0),
        ev.AudioInputsSilent(silent_for_s=60.0),
    ]
    logged = [
        json.loads(raw)
        for raw in runlog.events_path.read_text(encoding="utf-8").splitlines()
        if json.loads(raw)["event"] == "audio_inputs_silent"
    ]
    assert [e["level"] for e in logged] == ["warn", "warn"]
    assert logged[0]["payload"] == {"silent_for_s": 61.0, "threshold_s": 60.0, "ever_active": False, "failed": []}
    assert logged[1]["payload"]["ever_active"] is True


class _PeakCapture:
    def __init__(self, max_peak, frames=48000, incomplete=False):
        self.max_peak = max_peak
        self.frames = frames
        self.incomplete = incomplete


@pytest.mark.parametrize(
    ("onsite", "remote", "logged"),
    [
        (0.00009, 0.0, True),  # 両方とも全編で無音（今回の PC A の形）
        (0.3, 0.0, False),  # マイクには音がある
        (0.0, 0.01, False),  # PC 音声には音がある
    ],
)
def test_recording_all_silent_is_logged_only_when_no_source_ever_had_audio(tmp_path, onsite, remote, logged):
    """#345 AC-6: 全編を通してどの音源にも音が無いときだけ警告を 1 件残す。音源ごとの状態を添える。 # [LOGIC]"""
    import json

    source = la.ListenAudioSource(tmp_path)
    source._captures = {"onsite": _PeakCapture(onsite), "remote": _PeakCapture(remote, incomplete=True)}
    source._failed.add("remote")
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as runlog:
        source._record_all_silent()
    path = runlog.events_path
    records = [json.loads(raw) for raw in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []
    silent = [e for e in records if e["event"] == "audio_recording_all_silent"]
    if not logged:
        assert silent == []
        return
    [event] = silent
    assert event["level"] == "warn"
    assert event["payload"]["sources"] == {
        "onsite": {"max_peak": 9e-05, "frames": 48000, "incomplete": False, "failed": False},
        "remote": {"max_peak": 0.0, "frames": 48000, "incomplete": True, "failed": True},
    }


@pytest.mark.asyncio
async def test_select_during_listen_keeps_wav_and_waits_after_disconnect(tmp_path, monkeypatch):
    """#441 AC-1: 固定先を失っても、自動復帰の明示まで機器を開かない。# [LOGIC]"""
    from doggies.domain.shepherd import events as ev

    opened = []
    disconnect = asyncio.Event()

    async def capture(self, queue, stop, ready_event=None):
        opened.append(self.device_id)
        self.started_at = 100.0
        self.frames += 4800
        self.ended_at = 100.0 + self.frames / 48000
        self._diagnostic(f'[systap:target] mode=device name="{self.device_id or "既定"}"', None)
        packet = struct.pack("<4800f", *([0.25] * 4800))
        await queue.put(packet)
        self._meter.reset_window()
        await self._meter.add(packet)
        if self.device_id:
            await disconnect.wait()
            self.last_error = "[systap] error: fixed_device_lost"
            raise RuntimeError
        await stop.wait()

    monkeypatch.setattr(la.SystemPCMCapture, "stream", capture)
    monkeypatch.setattr(la, "MicrophoneCapture", _FiniteCapture)
    _FiniteCapture.produced = []
    events = asyncio.Queue()
    source = la.ListenAudioSource(tmp_path, events=events, devices={"onsite": "mic"})
    source.enable_device_selection()

    def active(event):
        return isinstance(event, ev.AudioInputStatus) and event.source == "remote" and event.state == "active"

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        task = asyncio.create_task(source.stream(asyncio.Queue()))
        try:
            await _collect_until(events, active)
            source.select_device("remote", "古い指定")
            source.select_device("remote", "外部")
            seen = await _collect_until(events, active)
            assert seen[:3] == [
                ev.AudioDeviceSelected("remote", "外部"),
                ev.AudioInputStatus("remote", "waiting"),
                ev.AudioCaptureTarget("remote", "device", "外部"),
            ]
            disconnect.set()
            failure = (await _collect_until(events, lambda e: isinstance(e, ev.AudioCaptureFailed)))[-1]
            assert "fixed_device_lost" in failure.reason and "自動" in failure.reason
            assert opened == [None, "外部"]
            source.select_device("remote", None)
            seen = await _collect_until(events, active)
            assert seen[0] == ev.AudioDeviceSelected("remote", None)
            assert opened == [None, "外部", None]
            assert _FiniteCapture.produced == [True]
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
    with wave.open(str(tmp_path / "remote.wav")) as recording:
        assert recording.getnframes() == 4800
    log = read_runlog_events(runlog.dir)
    assert [
        e["payload"]["reason"]
        for e in log
        if e["event"] == "audio_device_selected" and e["payload"]["source"] == "remote"
    ] == ["user_selection", "auto_restored"]
    assert sum(e["event"] == "audio_recording_incomplete" for e in log) == 1


@pytest.mark.parametrize(("selectable", "started"), [(True, False), (False, True)])
async def test_both_sources_failing_without_recovery_never_wait_for_a_device_change(
    tmp_path, monkeypatch, selectable, started
):
    async def unavailable(self, *args, **kwargs):
        if started:
            self.started_at = 100.0
        raise RuntimeError("収音先なし")

    monkeypatch.setattr(la.SystemPCMCapture, "stream", unavailable)
    monkeypatch.setattr(la.MicrophoneCapture, "stream", unavailable)
    source = la.ListenAudioSource(tmp_path)
    if selectable:
        source.enable_device_selection()
    async with asyncio.timeout(3):
        with pytest.raises(RuntimeError, match="両方"):
            await source.stream(asyncio.Queue())


async def test_device_signal_does_not_hide_silent_recording(tmp_path):
    """#442 AC-1 再生側に信号があっても、録音側の全編無音を確認できる。"""
    source = la.ListenAudioSource(tmp_path)
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as log:
        source._remote._diagnostic('[systap:sessions] session device="A" peak=0.4 audible=true', None)
        await source._remote._meter.add(bytes(400))
        await source._captures["onsite"]._meter.add(bytes(400))
        source._record_all_silent()
    silent = read_runlog_events(log.dir)
    assert any("audible=true" in row["payload"].get("detail", "") for row in silent)
    assert [row["payload"]["state"] for row in silent if row["event"] == "audio_input_status"] == ["silent", "silent"]
    assert any(row["event"] == "audio_recording_all_silent" for row in silent)


async def test_diagnose_recording_after_selection_and_failure(tmp_path):
    """#442 AC-3 外部例外の本文や指定値を残さずに、復帰を記録する。"""
    device_id = "private-mic-id"
    secret = "https://example.invalid/meeting?token=private-token"
    source = la.ListenAudioSource(tmp_path)
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as log:
        await source._selected("onsite", device_id)
        await source._capture_failed("onsite", OSError(13, secret))
        await source._selected("onsite", None)
        await source._captures["onsite"]._meter.add(struct.pack("<f", 0.25))
        source._record_all_silent()
    records = read_runlog_events(log.dir)
    status = [e["payload"] for e in records if e["event"] == "audio_input_status"]
    assert [p["state"] for p in status] == ["waiting", "failed", "waiting", "active"]
    assert status[-1]["peak"] == 0.25
    selected = [e["payload"] for e in records if e["event"] == "audio_device_selected"]
    assert [p["reason"] for p in selected] == ["user_selection", "auto_restored"]
    assert selected[0]["device_hash"] and selected[1]["device_hash"] is None
    [failure] = [e["payload"] for e in records if e["event"] == "audio_recording_incomplete"]
    assert "code=13" in failure["reason"]
    assert not any(e["event"] == "audio_recording_all_silent" for e in records)
    assert not any(value in str(records) for value in (device_id, "example.invalid", "private-token"))


async def test_fixed_device_error_keeps_reason_without_private_text(tmp_path):
    from doggies.domain.shepherd.events import AudioCaptureFailed

    events = asyncio.Queue()
    source = la.ListenAudioSource(tmp_path, events=events)
    source._remote.device_id = "speaker"
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as log:
        source._remote._diagnostic(
            "[systap] error: capture setup failed: fixed_device_lost: https://invalid/?token=abc", None
        )
        source._remote._diagnostic("[systap:stats] authorization: Bearer secret", None)
        await source._capture_failed("remote", RuntimeError("private"))
    seen = await _collect_until(events, lambda e: isinstance(e, AudioCaptureFailed))
    records = read_runlog_events(log.dir)
    [failure] = [e["payload"] for e in records if e["event"] == "audio_recording_incomplete"]
    assert "fixed_device_lost" in failure["reason"] == seen[-1].reason
    assert not any(text in str(records) for text in ("https://", "token=abc", "secret", "private"))
