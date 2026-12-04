"""原音保存の完全性・混雑・障害を STT 非依存で検証する。"""

import struct
import threading
import wave

import pytest

from doggies.commands.shepherd.audio_recording import PCMRecorder, RecordingFailed


def test_stop_drains_short_final_chunk(tmp_path):
    path = tmp_path / "onsite.wav"
    recorder = PCMRecorder(path)
    chunks = [struct.pack("<1600h", *([i] * 1600)) for i in range(20)] + [b"\x17\x00"]
    for chunk in chunks:
        assert recorder.submit(chunk)
    recorder.close()
    with wave.open(str(path)) as audio:
        assert audio.getnframes() == 32001
        assert audio.readframes(32001) == b"".join(chunks)
    assert recorder.frames_received == recorder.frames_written == 32001


def test_disk_stall_is_bounded_and_reported(tmp_path, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    original = wave.Wave_write.writeframesraw

    def stalled(self, data):
        entered.set()
        assert release.wait(5)
        return original(self, data)

    monkeypatch.setattr(wave.Wave_write, "writeframesraw", stalled)
    recorder = PCMRecorder(tmp_path / "onsite.wav", sample_rate=10, capacity_seconds=1)
    try:
        assert recorder.submit(b"\0" * 10)
        assert entered.wait(5)
        assert recorder.submit(b"\0" * 10)
        assert not recorder.submit(b"\0" * 2)
    finally:
        release.set()
    with pytest.raises(RecordingFailed, match="容量"):
        recorder.close()
    # 超過前に受理した末尾は残す。
    assert recorder.frames_written == 10


def test_existing_recording_is_not_overwritten(tmp_path):
    path = tmp_path / "audio.wav"
    path.write_bytes(b"original")
    with pytest.raises(FileExistsError):
        PCMRecorder(path)
    assert path.read_bytes() == b"original"


def test_disk_failure_is_not_success(tmp_path, monkeypatch):
    def fail(self, data):
        raise OSError("disk full")

    monkeypatch.setattr(wave.Wave_write, "writeframesraw", fail)
    recorder = PCMRecorder(tmp_path / "audio.wav")
    recorder.submit(b"\0\0")
    with pytest.raises(RecordingFailed, match="disk full"):
        recorder.close()


def test_float_writer_preserves_resample_phase_across_short_chunks(tmp_path):
    import struct
    import wave
    from doggies.commands.shepherd.audio_recording import FloatWavWriter
    from doggies.services.runlog import RunLog

    path = tmp_path / "audio.wav"
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
        writer = FloatWavWriter(path)
        for value in (0.1, 0.2, 0.3, 0.4):
            writer.write(struct.pack("<f", value))
        writer.close()
    with wave.open(str(path)) as recorded:
        assert recorded.getnframes() == 2
        samples = struct.unpack("<2h", recorded.readframes(2))
        assert samples[0] < samples[1]


def test_float_writer_does_not_replace_previous_audio(tmp_path):
    from doggies.commands.shepherd.audio_recording import FloatWavWriter

    path = tmp_path / "audio.wav"
    path.write_bytes(b"previous")
    writer = FloatWavWriter(path)
    with pytest.raises(FileExistsError):
        writer.write(bytes(4))
    assert path.read_bytes() == b"previous"


class _Capture:
    started_at = 100.0
    ended_at = 2800.0
    incomplete = False


class _Completed:
    """正常に終わった収音（``finish_capture_metadata`` が見る 3 つの問い合わせだけ持つ）。"""

    def done(self):
        return True

    def cancelled(self):
        return False

    def exception(self):
        return None


def test_join_capture_state_goes_into_the_manifest(tmp_path):
    """#3100-AC-1: join の終了時、収音の状態は manifest に入り、audio-capture.json は作られない。 # [LOGIC]"""
    from doggies.commands.shepherd.audio_recording import finish_capture_metadata
    from doggies.services import shepherd_session_manifest

    shepherd_session_manifest.record_language(tmp_path, "en")
    finish_capture_metadata(tmp_path / "audio.wav", _Capture(), _Completed())
    assert shepherd_session_manifest.read(tmp_path) == {
        "schema": 1,
        "language": "en",
        "sources": {"join": {"started_at": 100.0, "incomplete": False, "ended_at": 2800.0}},
    }
    assert not (tmp_path / "audio-capture.json").exists()


# ---------------------------------------------------------------------------
# join の録音の終了時刻と、議事録の所要時間（#3237）
# ---------------------------------------------------------------------------

_SESSION = "20261114-103000"
_MINUTES = "# 定例\n\n**参加者**: 山田\n\n---\n\n## 要点\n\n- 予算を承認\n"
_SECOND = 48_000 * 4  # Float32 48 kHz mono の 1 秒


class _JoinCapture:
    """join の収音（WebRTC / PulseAudio）を模す。音声を 3 秒流し、開始・終了の時刻と欠けの有無を持つ。"""

    def __init__(self, *, incomplete: bool = False, fail: bool = False, audio: bool = True) -> None:
        self._incomplete, self._fail, self._audio = incomplete, fail, audio
        self.started_at: float | None = None
        self.ended_at: float | None = None
        self.incomplete = False

    async def stream(self, queue, stop, ready_event=None):
        if self._audio:
            self.started_at = 1_000.0
            for _ in range(3):
                await queue.put(bytes(_SECOND))
            self.ended_at = 1_000.0 + 45 * 60
        self.incomplete = self._incomplete
        if self._fail:
            raise RuntimeError("browser crashed")


def _record_join(project, capture):
    """本物の ``AudioPipeline``（wav の保存と後始末の ``finish_capture_metadata``）を、会議に入らずに通す。"""
    import asyncio

    from doggies.commands.shepherd.adapters import AudioPipeline
    from doggies.commands.shepherd.listen_audio import RecordingOnlyEngine
    from doggies.paths import SESSIONS_DIR
    from doggies.services.runlog import RunLog

    session = project / SESSIONS_DIR / _SESSION
    session.mkdir(parents=True)
    pipeline = AudioPipeline(capture, RecordingOnlyEngine(), record_path=session / "audio.wav")
    with RunLog(cwd=project, dog="shepherd", run_kind="listen") as runlog:
        try:
            asyncio.run(pipeline.stream(asyncio.Queue()))
        except RuntimeError as exc:
            assert str(exc) == "browser crashed"
    return session, runlog


def _finished_event(runlog) -> dict:
    from .conftest import read_runlog_events

    (event,) = [e for e in read_runlog_events(runlog.dir) if e["event"] == "audio_capture_finished"]
    return event


def _save_minutes(project):
    """議事録を保存し、frontmatter と RunLog の所要時間の理由を返す。"""
    import yaml

    from doggies.domain.shepherd.minutes import frontmatter_end
    from doggies.domain.shepherd.parsers import parse_minutes_fields
    from doggies.domain.shepherd.session import _write_minutes_md
    from doggies.services.runlog import RunLog

    from .conftest import read_runlog_events

    with RunLog(cwd=project, dog="shepherd", run_kind="post-meeting") as runlog:
        path = _write_minutes_md(_MINUTES, project, _SESSION, parse_minutes_fields("{}"))
    assert path is not None
    text = path.read_text(encoding="utf-8")
    meta = yaml.safe_load(text[4 : frontmatter_end(text) - 4])
    (event,) = [e for e in read_runlog_events(runlog.dir) if e["event"] == "post_meeting_minutes_frontmatter"]
    return meta, event["payload"]["duration_reason"]


def test_ac1_ac2_join_recording_keeps_its_end_and_minutes_get_the_duration(tmp_path):
    """#3237-AC-1/AC-2: join の録音を正常に終える → manifest に開始と終了 → 所要時間は 45 分。 # [LOGIC]"""
    from doggies.services import shepherd_session_manifest

    session, runlog = _record_join(tmp_path, _JoinCapture())
    assert shepherd_session_manifest.read(session)["sources"] == {
        "join": {"started_at": 1_000.0, "incomplete": False, "ended_at": 1_000.0 + 45 * 60}
    }
    event = _finished_event(runlog)
    assert event["level"] == "info"
    assert event["payload"] == {
        "source": "join",
        "started_at": 1_000.0,
        "ended_at": 1_000.0 + 45 * 60,
        "incomplete": False,
        "failed": False,
        "ended_at_omitted": None,
        "saved": True,
        "error": None,
    }
    meta, reason = _save_minutes(tmp_path)
    assert meta["duration_minutes"] == 45 and reason is None


@pytest.mark.parametrize(
    ("capture", "omitted"),
    [
        (_JoinCapture(incomplete=True), "incomplete"),
        (_JoinCapture(fail=True), "failed"),
        (_JoinCapture(audio=False), "no_audio"),
    ],
)
def test_join_recording_without_a_trustworthy_end_keeps_no_end(tmp_path, capture, omitted):
    """#3237: 欠けた・失敗した・音の無い録音には終了時刻を残さず（推測で埋めない）、理由を RunLog に残す。 # [LOGIC]"""
    from doggies.services import shepherd_session_manifest

    session, runlog = _record_join(tmp_path, capture)
    assert "ended_at" not in shepherd_session_manifest.read(session)["sources"]["join"]
    event = _finished_event(runlog)
    assert event["level"] == "warn"
    assert event["payload"]["ended_at_omitted"] == omitted and event["payload"]["ended_at"] is None
    meta, reason = _save_minutes(tmp_path)
    assert meta["duration_minutes"] is None
    assert reason == ("no_sources" if omitted == "no_audio" else "no_end")


def test_ac3_existing_join_session_without_an_end_stays_empty(tmp_path):
    """#3237-AC-3: 終了時刻の無い既存の manifest → 所要時間は空、RunLog に理由 no_end（今までと同じ）。 # [LOGIC]"""
    from doggies.paths import SESSIONS_DIR
    from doggies.services import shepherd_session_manifest

    session = tmp_path / SESSIONS_DIR / _SESSION
    session.mkdir(parents=True)
    shepherd_session_manifest.update(session, sources={"join": {"started_at": 1_000.0, "incomplete": False}})
    meta, reason = _save_minutes(tmp_path)
    assert meta["duration_minutes"] is None and reason == "no_end"


def test_ac3_recording_killed_before_teardown_has_no_sources(tmp_path):
    """#3237: プロセスごと落ちた録音は後始末が走らず sources も無い → 所要時間は空（no_sources）。 # [LOGIC]"""
    from doggies.paths import SESSIONS_DIR
    from doggies.services import shepherd_session_manifest

    session = tmp_path / SESSIONS_DIR / _SESSION
    session.mkdir(parents=True)
    shepherd_session_manifest.record_language(session, "ja")
    shepherd_session_manifest.record_source_type(session, "live_meeting")
    meta, reason = _save_minutes(tmp_path)
    assert meta["duration_minutes"] is None and reason == "no_sources"


_PARTIAL = "【録音の制約】会議音声: 一部欠落。欠けた音源の発言は議事録に含まれていません。"


@pytest.mark.parametrize(
    ("capture", "before"),
    [
        (_JoinCapture(), ""),
        (_JoinCapture(incomplete=True), _PARTIAL),
        (_JoinCapture(fail=True), _PARTIAL),
        (
            _JoinCapture(audio=False),
            "【録音の制約】会議音声: 取得できず（0 秒）。欠けた音源の発言は議事録に含まれていません。",
        ),
    ],
)
def test_ac5_capture_gap_notice_is_unchanged(tmp_path, capture, before):
    """#3237-AC-5: 欠けた音源の案内の 1 行は、変更の前と同じ文字列（#3237 より前の出力で固定）。 # [LOGIC]"""
    from doggies.services.shepherd_transcription import capture_gap_notice

    session, _runlog = _record_join(tmp_path, capture)
    assert capture_gap_notice(session) == before
