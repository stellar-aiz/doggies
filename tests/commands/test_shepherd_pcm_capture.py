"""OS共通PCM protocolの末尾・順序・サンプル数を検証する。"""

import asyncio
import json
import struct
import sys

import pytest

from doggies.commands.shepherd.pcm_capture import SystemPCMCapture
from doggies.services.runlog import RunLog


def _packet(seq, count, rate=48000, amplitude=0.5):
    header = b"PCM1" + struct.pack("<IIQd", rate, count, seq, 100.0 + seq)
    return header + struct.pack(f"<{count}f", *([amplitude] * count))


@pytest.mark.parametrize(
    ("samples", "peak", "state"),
    [
        ([0.0] * 4800, 0.0, "silent"),  # デジタル無音
        ([0.001] * 4800, 0.001, "silent"),  # 閾値未満の微小信号（全部 0 ではない）
        ([0.0] * 4799 + [0.5], 0.5, "active"),  # 間引きでは見えない位置の 1 サンプル（#3104: 全サンプルを見る）
        ([-0.25] * 4800, 0.25, "active"),
        ([], 0.0, "silent"),
    ],
)
def test_peak_level_sees_every_sample_and_shares_one_rule(samples, peak, state):
    """最大振幅は全サンプルから取り、active / silent の閾値は domain の 1 か所（#3104）。 # [LOGIC]"""
    from doggies.commands.shepherd.pcm_capture import peak_level
    from doggies.domain.shepherd.events import input_state_of

    pcm = struct.pack(f"<{len(samples)}f", *samples)
    assert peak_level(pcm) == pytest.approx(peak)
    assert input_state_of(peak_level(pcm)) == state
    assert peak_level(pcm + b"\x7f") == pytest.approx(peak)  # 端数のバイトは観測から外し、経路を止めない


@pytest.mark.asyncio
@pytest.mark.parametrize(("amplitude", "expected"), [(0.5, "active"), (0.0, "silent")])
async def test_pcm_input_status_reports_signal_independently_of_recognition(amplitude, expected):
    states: list[tuple[str, float]] = []

    async def on_status(state, peak):
        states.append((state, peak))

    reader = asyncio.StreamReader()
    reader.feed_data(_packet(0, 4800, amplitude=amplitude) + b"END1")
    reader.feed_eof()
    await SystemPCMCapture(on_status)._read(reader, asyncio.Queue())
    assert states == [(expected, pytest.approx(amplitude))]  # listen の音源も最大振幅を一緒に報告する（#3104）


@pytest.mark.asyncio
async def test_pcm_tail_and_stop_acknowledgement():
    reader = asyncio.StreamReader()
    reader.feed_data(_packet(0, 4800) + _packet(1, 1) + b"END1")
    reader.feed_eof()
    out = asyncio.Queue()
    capture = SystemPCMCapture()
    await capture._read(reader, out)
    assert capture.frames == 4801
    assert capture.started_at == 99.9
    assert len(out.get_nowait()) == 4800 * 4
    assert len(out.get_nowait()) == 4


@pytest.mark.asyncio
async def test_missing_stop_acknowledgement_is_not_complete():
    reader = asyncio.StreamReader()
    reader.feed_data(_packet(0, 1))
    reader.feed_eof()
    with pytest.raises(asyncio.IncompleteReadError):
        await SystemPCMCapture()._read(reader, asyncio.Queue())


@pytest.mark.asyncio
async def test_packet_loss_is_not_silence():
    reader = asyncio.StreamReader()
    reader.feed_data(_packet(1, 1))
    reader.feed_eof()
    with pytest.raises(ValueError, match="連番"):
        await SystemPCMCapture()._read(reader, asyncio.Queue())


@pytest.mark.asyncio
async def test_resampling_keeps_cumulative_frame_count():
    reader = asyncio.StreamReader()
    for seq in range(100):
        reader.feed_data(_packet(seq, 101, 44100))
    reader.feed_data(b"END1")
    reader.feed_eof()
    capture = SystemPCMCapture()
    await capture._read(reader, asyncio.Queue())
    assert capture.frames == 10100 * 48000 // 44100


# Windows の systap（rust/doggies-systap）が出す行（#2493）。Rust 側の
# ``timeline::tests::golden_lines_shared_with_the_python_reader_test`` と同じ文字列で、変えるときは両方を変える。
# 取り込みが読み続けていたのに届かなかった音（buffer の溢れなど）は欠落、待っていた間（何も再生していない）は
# 欠落ではない（PR #2696 のレビュー）。
_SYSTAP_GAP_LINE = (
    "[systap] dropped: 0.018s of audio did not reach the capture loop before a packet, "
    "filled with 864 silent frames, waited_ms=0.0 device_skip_frames=864 "
    "(qpc_100ns=123456789 device_position=96000 frames=480 rate=48000 timestamp_flag=0 discontinuity=1)"
)
_SYSTAP_NO_AUDIO = (
    "[systap:idle] no audio for 1.500s before a packet, filled with 72000 silent frames, "
    "waited_ms=1500.0 device_skip_frames=480 "
    "(qpc_100ns=123456789 device_position=96000 frames=480 rate=48000 timestamp_flag=0 discontinuity=0)"
)
# 時刻を推定して直前の続きに置いた packet。音の中身は書かれているので欠落にしない。
_SYSTAP_TIMING_BEHIND = (
    "[systap:timing] packet time 1.020s behind the track, placed after the previous one "
    "(qpc_100ns=123456789 device_position=96000 frames=480 rate=48000 timestamp_flag=0 discontinuity=0)"
)
_SYSTAP_TIMELINE_STATS = (
    "[systap:stats] timeline real_frames=1 filled_frames=2 gaps=4 no_audio_gaps=7 timing_anomalies=5 lead_ms=6.2"
)
_SYSTAP_CALIBRATION_STATS = "[systap:stats] calibration width_ms=0.012"
# 書き出しは別スレッド（rust/doggies-systap/src/pcm_out.rs）。writer の行は Rust 側の
# ``pcm_out::tests::stats_line_is_a_stats_line`` と同じ文字列で、変えるときは両方を変える。
_SYSTAP_WRITE_STATS = "[systap:stats] write frames=5664000 bytes=22656000 write_ms=557.7 lag_ms=560.2"
_SYSTAP_WRITER_STATS = (
    "[systap:stats] writer finished=ended messages=4652 audio_frames=2263872 silence_frames=11181499 "
    "replaced_frames=0 unsent_frames=0 max_write_ms=557.7 max_lag_ms=560.2 max_backlog_frames=27360 "
    "backlog_at_stop_frames=0 max_queue_messages=57 stalls=0 max_deferred_frames=0 drain_ms=1.3"
)
# 書き出しの滞りの始まりと終わり（pcm_out.rs の stalled_line / resumed_lines）。無音だけの滞りは音を失っていない。
_SYSTAP_WRITER_STALLED = (
    "[systap:stats] writer stalled queued_messages=23999 backlog_frames=0 (limits 24000 messages, 5760000 frames); "
    "nothing more is queued until captured audio fits"
)
_SYSTAP_WRITER_RESUMED = "[systap:stats] writer resumed after_ms=61234 deferred_frames=2937600 replaced_frames=0"
_SYSTAP_CAPTURE_STATS = "[systap:stats] capture packets=4636 max_busy_ms=0.4"
# 待ちと読み出しの計測（capture.rs の WaitStats）。
_SYSTAP_RESUME_STATS = (
    "[systap:stats] resume device_position=3851520 qpc_100ns=28179953752 read_unix=1792563444.249 discontinuity=0 "
    "since_read_ms=18902.4 last_wait=timeout since_wait_ms=102.0 slept_ms=100.0"
)
_SYSTAP_WAITS_STATS = (
    "[systap:stats] waits signaled=23810 timeouts=101 failed=0 slept_ms=10100 max_read_gap_ms=117674.2"
)
# discontinuity の印だけでは欠落としない（最初の packet や、再生の再開にも付く）。欠落かどうかは gap の行が決める。
_SYSTAP_DISCONTINUITY = (
    "[systap:stats] discontinuity device_position=3852480 qpc_100ns=28180153926 read_unix=1792563444.250 "
    "since_read_ms=1.0 last_wait=none since_wait_ms=none slept_ms=none"
)
_SYSTAP_START_DISCONTINUITY = (
    "[systap:stats] discontinuity device_position=0 qpc_100ns=635549136369 read_unix=1792660243.522 "
    "since_read_ms=none last_wait=signaled since_wait_ms=0.1 slept_ms=0.0"
)
_SYSTAP_BACKLOG_OVER = (
    "[systap] dropped: writer backlog over 5760000 frames or 24000 messages; "
    "captured audio is sent as silence until it drains"
)
_SYSTAP_BACKLOG_DRAINED = "[systap] dropped: writer backlog drained; 9600 captured frames were sent as silence"
_SYSTAP_DRAIN_TIMEOUT = (
    "[systap] dropped: writer did not drain within 9s (backlog_frames=48000000 unsent_frames=40000000); END1 not sent"
)
_SYSTAP_READ_FAILURE = "[systap] dropped: capture read failed: 0x88890004"
_SYSTAP_PACKET_SIZE_FAILURE = "[systap] dropped: could not read packet size: 0x88890004"
_SYSTAP_BUFFER_STATS = (
    "[systap:stats] buffer requested_ms=100.0 actual_frames=4800 (100.0 ms) default_period_ms=10.0 "
    "min_period_ms=3.0 rate=48000 channels=2 encoding=F32"
)
# 100 ms の buffer を断られて 0 で開き直した（capture.rs の ``a_refused_buffer_is_a_stats_line`` と同じ文字列）。
_SYSTAP_BUFFER_FALLBACK = (
    "[systap:stats] buffer fallback requested_ms=100.0 retried_ms=0.0 reason=Windows error 0x88890019"
)
_SYSTAP_DEVICE_SELECTED = '[systap:device] selected follow=sessions reason=audible id="speaker-a" name="Speakers A"'
# 収音先を移した・移せなかった（follow.rs の ``the_switch_line_says_what_was_missed`` /
# ``a_failed_open_is_logged_once_and_retried_later`` と同じ文字列。#3509、#408）。
_SYSTAP_DEVICE_SWITCHED = (
    '[systap:device] switched follow=sessions old_id="speaker-a" new_id="headset-b" name="Jabra" '
    "rate=16000 stream_rate=48000 changed_at_unix=100.000 opened_at_unix=100.250 missed_secs=0.250"
)
# 録っていた機器が無くなった（follow.rs の ``only_an_invalidated_device_is_a_move`` と同じ形。#3520）。
_SYSTAP_DEVICE_INVALIDATED = (
    '[systap:device] invalidated id="headset-b" reason="could not read packet size: '
    'Windows returned an error: 0x88890004" at_unix=30.000'
)
_SYSTAP_DEVICE_SWITCH_FAILED = (
    '[systap:device] switch_failed follow=sessions current_id="speaker-a" target_id="headset-b" '
    'reason="0x88890004" at_unix=10.000'
)
_SYSTAP_DEVICE_CHANGED = (
    '[systap:device] default_changed role=Communications old_id="speaker-a" new_id="headset-b" at_unix=1793190000.000'
)
# 追う先を決めた・セッションを読めなかった（follow.rs の ``a_silent_device_is_left_at_once_for_one_that_plays``
# と同じ文字列。#408）。
_SYSTAP_FOLLOW_TARGET = (
    '[systap:device] follow_target follow=sessions reason=current_silent old_id="monitor-c" '
    'new_id="speaker-a" peak=0.500 old_peak=none at_unix=5.000'
)
_SYSTAP_FOLLOW_QUERY_FAILED = (
    '[systap:device] follow_query_failed reason="session enumeration failed on "speaker-a": '
    'Windows error 0x88890004" at_unix=5.000'
)


@pytest.mark.parametrize(
    "line",
    [
        _SYSTAP_TIMELINE_STATS,
        _SYSTAP_BUFFER_STATS,
        _SYSTAP_BUFFER_FALLBACK,
        _SYSTAP_CALIBRATION_STATS,
        _SYSTAP_WRITE_STATS,
        _SYSTAP_WRITER_STATS,
        _SYSTAP_WRITER_STALLED,
        _SYSTAP_WRITER_RESUMED,
        _SYSTAP_CAPTURE_STATS,
        _SYSTAP_RESUME_STATS,
        _SYSTAP_WAITS_STATS,
        _SYSTAP_NO_AUDIO,
        _SYSTAP_TIMING_BEHIND,
        _SYSTAP_DISCONTINUITY,
        _SYSTAP_START_DISCONTINUITY,
    ],
)
def test_systap_stats_lines_do_not_mark_the_capture_incomplete(line):
    """統計の行は、項目名に何が含まれても不完全の印を立てず、失敗理由も書き換えない（#2493）。"""
    capture = SystemPCMCapture()
    capture._diagnostic(line, None)
    assert capture.incomplete is False
    assert capture.last_error is None


@pytest.mark.parametrize(
    "line",
    [
        _SYSTAP_GAP_LINE,
        _SYSTAP_READ_FAILURE,
        _SYSTAP_PACKET_SIZE_FAILURE,
        _SYSTAP_BACKLOG_OVER,
        _SYSTAP_BACKLOG_DRAINED,
        _SYSTAP_DRAIN_TIMEOUT,
    ],
)
def test_systap_dropped_lines_mark_the_capture_incomplete_without_becoming_the_failure_reason(line):
    """空白を無音で埋めた通知・取得失敗は不完全の印を立てるが、利用者に見せる失敗理由にはしない（#2493）。

    取得失敗は、後ろに付く例外の文言に関係なく不完全になる（固定部分に ``dropped`` を含める）。
    """
    capture = SystemPCMCapture()
    capture._diagnostic(line, None)
    assert capture.incomplete is True
    assert capture.last_error is None


def _fake_systap(tmp_path, message="[systap] error: invalid --stt-backend: pcm (expected: whisper|native)"):
    """起動直後に stderr へ 1 行出して終了する、古い systap 相当のスクリプト（#2570）。"""
    if sys.platform == "win32":
        script = tmp_path / "doggies-systap.cmd"
        script.write_text(f"@echo off\necho {message.replace('|', '^|')} 1>&2\nexit /b 1\n")
        return script
    script = tmp_path / "doggies-systap"
    script.write_text(f"#!/bin/sh\necho '{message}' >&2\nexit 1\n")
    script.chmod(0o755)
    return script


@pytest.mark.asyncio
async def test_systap_error_line_is_kept_as_failure_reason(tmp_path, monkeypatch):
    from doggies.commands.shepherd import pcm_capture

    monkeypatch.setattr(pcm_capture.systap, "binary_path", lambda: _fake_systap(tmp_path))
    capture = SystemPCMCapture()
    with pytest.raises((asyncio.IncompleteReadError, RuntimeError)):
        await capture.stream(asyncio.Queue(), asyncio.Event())
    assert capture.incomplete
    assert capture.last_error == "[systap] error: invalid --stt-backend: pcm (expected: whisper|native)"


# systap（Windows の Rust 版・Mac の Swift 版）が stderr に出す行の例。
_OVERRAN = "[systap] the capture buffer overran; some audio was dropped by the engine"
_DROPPED = "[systap] dropped: capture read failed: 0x88890004"
_ERROR = "[systap] error: stopCapture timeout"
_INFO = "[systap] waiting for audio event: Handle wait timed out"
_STATS = "[systap:stats] capture packets=4636 max_busy_ms=0.4"


@pytest.mark.parametrize(
    ("line", "level"),
    [(_ERROR, "error"), (_OVERRAN, "warn"), (_DROPPED, "warn"), (_INFO, "info"), (_STATS, "info")],
)
def test_systap_lines_get_the_level_of_other_loss_events(tmp_path, line, level):
    """欠落・失敗の行は他の欠落イベントと同じく info にしない。それ以外の行は info のまま（#2493）。"""
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as runlog:
        SystemPCMCapture()._diagnostic(line, None)
    (event,) = [json.loads(raw) for raw in runlog.events_path.read_text(encoding="utf-8").splitlines()]
    assert event["event"] == "audio_capture_diagnostic"
    assert event["level"] == level
    assert event["payload"]["detail"] == line


@pytest.mark.parametrize(
    "line",
    [
        _SYSTAP_DEVICE_SELECTED,
        _SYSTAP_DEVICE_CHANGED,
        _SYSTAP_DEVICE_SWITCHED,
        _SYSTAP_DEVICE_SWITCH_FAILED,
        _SYSTAP_DEVICE_INVALIDATED,
        _SYSTAP_FOLLOW_TARGET,
        _SYSTAP_FOLLOW_QUERY_FAILED,
    ],
)
def test_device_diagnostics_use_existing_remote_runlog_event(tmp_path, line):
    capture = SystemPCMCapture()
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as runlog:
        capture._diagnostic(line, None)
    (event,) = [json.loads(raw) for raw in runlog.events_path.read_text(encoding="utf-8").splitlines()]
    assert event["event"] == "audio_capture_diagnostic"
    assert event["level"] == "info"
    assert event["stage"] == "listen"
    assert event["payload"] == {"source": "remote", "detail": line}
    assert capture.incomplete is False
    assert capture.last_error is None


def test_remote_capture_ends_with_the_same_summary_as_the_microphone(tmp_path):
    """PC 音声もマイクと同じ ``audio_capture_finished`` を残し、不完全にした行を語ごとに数える（#2493）。"""
    capture = SystemPCMCapture()
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as runlog:
        for line in (_DROPPED, _DROPPED, _OVERRAN, _INFO):
            capture._diagnostic(line, None)
        capture.frames, capture.started_at, capture.ended_at = 4800, 99.9, 100.0
        capture._finished()
    events = [json.loads(raw) for raw in runlog.events_path.read_text(encoding="utf-8").splitlines()]
    finished = events[-1]
    assert finished["event"] == "audio_capture_finished"
    assert finished["payload"] == {
        "source": "remote",
        "frames": 4800,
        "started_at": 99.9,
        "ended_at": 100.0,
        "problems": ["dropped", "overran"],
        "problem_lines": {"dropped": 2, "overran": 1},
        "incomplete": True,
    }


# #45 / #408: Windows の systap が録っている対象を名乗る行（rust/doggies-systap/src/follow.rs の target_line と
# 同じ文字列）。#408 からは ``mode=device follow=sessions``。process と ``role=Communications`` は #45〜#408 の systap。
_TARGET_SESSIONS = '[systap:target] mode=device follow=sessions name="Speakers (Realtek(R) Audio)"'
_TARGET_PROCESS = "[systap:target] mode=process scope=all_apps exclude_pid=4242"
_TARGET_FALLBACK = (
    '[systap:target] mode=device role=Communications name="LG ULTRAWIDE" '
    'fallback_reason="process loopback activation failed: 0x80004001"'
)


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (_TARGET_SESSIONS, ("device", "Speakers (Realtek(R) Audio)")),
        ('[systap:target] mode=device follow=sessions name_error="not found"', ("device", None)),
        (_TARGET_PROCESS, ("process", None)),
        (_TARGET_FALLBACK, ("device", "LG ULTRAWIDE")),
        (
            '[systap:target] mode=device role=Communications name="スピーカー (2- \\"Cirrus\\")"',
            ("device", 'スピーカー (2- "Cirrus")'),
        ),
        ('[systap:target] mode=device role=Communications name_error="not found"', ("device", None)),
        ("[systap:target] mode=unknown", None),
        ('[systap:device] selected role=Communications name="LG"', None),
        ('[systap:device] selected follow=sessions reason=console_default name="LG"', None),
    ],
)
def test_target_line_is_read_for_mode_and_name(line, expected):
    """#45 AC-3/AC-4: 対象の行から収音方式と機器名を読む。ほかの行は読まない。 # [LOGIC]"""
    from doggies.commands.shepherd.pcm_capture import parse_target_line

    assert parse_target_line(line) == expected


@pytest.mark.parametrize("line", [_TARGET_PROCESS, _TARGET_FALLBACK])
def test_target_line_is_logged_and_handed_on_without_marking_a_loss(tmp_path, line):
    """#45 AC-3: 対象の行（戻した理由つき）は RunLog に 1 行残り、録音を不完全にしない。 # [LOGIC]"""
    from doggies.commands.shepherd.pcm_capture import parse_target_line

    seen = []
    capture = SystemPCMCapture(on_target=lambda mode, name: seen.append((mode, name)))
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as runlog:
        capture._diagnostic(line, None)
    (event,) = [json.loads(raw) for raw in runlog.events_path.read_text(encoding="utf-8").splitlines()]
    assert event["event"] == "audio_capture_diagnostic"
    assert event["level"] == "info"
    assert event["payload"] == {"source": "remote", "detail": line}
    assert seen == [parse_target_line(line)]
    assert capture.target == parse_target_line(line)
    assert capture.target_at is not None
    assert capture.incomplete is False


@pytest.mark.asyncio
async def test_packet_arrival_time_is_kept_for_the_missing_audio_watch():
    """#45 AC-5: packet が届いた時刻を持つ（届かない間の長さを測る元）。 # [LOGIC]"""
    capture = SystemPCMCapture()
    assert capture.last_packet_at is None
    reader = asyncio.StreamReader()
    reader.feed_data(_packet(0, 480) + b"END1")
    reader.feed_eof()
    await capture._read(reader, asyncio.Queue())
    assert capture.last_packet_at is not None


def test_silence_is_counted_from_the_target_line_or_the_last_packet():
    """#45 AC-5: 届かない間の始まりは、対象を名乗った時刻と最後の packet の遅い方。名乗らなければ数えない。 # [LOGIC]"""
    capture = SystemPCMCapture()
    assert capture.silent_since() is None
    capture.target_at = 100.0
    assert capture.silent_since() == 100.0
    capture.last_packet_at = 120.0
    assert capture.silent_since() == 120.0


# #101: audio_captured は音源ごとに、受け取った時刻で約 1 秒 1 行にまとめる。


def _captured_events(runlog):
    events = [json.loads(raw) for raw in runlog.events_path.read_text(encoding="utf-8").splitlines()]
    return [e["payload"] for e in events if e["event"] == "audio_captured"], events


def _clock_by_received(monkeypatch, out, per_chunk_s):
    """受け取った時刻を、出力キューに入ったかたまりの数 × かたまりの長さにする（実時間を待たない）。"""
    import time as real_time
    from types import SimpleNamespace

    from doggies.commands.shepherd import pcm_capture

    clock = SimpleNamespace(monotonic=lambda: out.qsize() * per_chunk_s, time=real_time.time)
    monkeypatch.setattr(pcm_capture, "time", clock)


@pytest.mark.asyncio
async def test_slow_log_writes_do_not_slow_down_receiving_remote_audio(tmp_path, monkeypatch):
    """#101 AC-1: 1 行の書き込みに 50 ms かかっても、1 秒 100 個の PC 音声を 5 秒分すべて受け取る。 # [LOGIC]"""
    import time

    original = RunLog._write_event_line

    def slow(self, record):
        time.sleep(0.05)
        original(self, record)

    monkeypatch.setattr(RunLog, "_write_event_line", slow)
    reader = asyncio.StreamReader()
    out = asyncio.Queue()

    async def feed():
        # 別プロセスの systap と同じく、受け取りが止まっても送る速さは落とさない（予定時刻に追いつく）
        start = time.monotonic()
        for seq in range(500):
            await asyncio.sleep(max(0.0, start + seq * 0.01 - time.monotonic()))
            reader.feed_data(_packet(seq, 480))
        reader.feed_data(b"END1")
        reader.feed_eof()

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen"):
        feeder = asyncio.create_task(feed())
        try:
            await asyncio.wait_for(SystemPCMCapture()._read(reader, out), timeout=6)
        finally:
            feeder.cancel()
    assert out.qsize() == 500


@pytest.mark.asyncio
async def test_remote_audio_captured_is_one_line_per_second(tmp_path, monkeypatch):
    """#101 AC-2: 3.5 秒分は 4 行以下で、chunks と frames の合計が受け取った数と終わりの要約に一致する。 # [LOGIC]"""
    reader = asyncio.StreamReader()
    for seq in range(350):
        reader.feed_data(_packet(seq, 480))
    reader.feed_data(b"END1")
    reader.feed_eof()
    out = asyncio.Queue()
    _clock_by_received(monkeypatch, out, 0.01)
    capture = SystemPCMCapture()
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as runlog:
        await capture._read(reader, out)
        capture._finished()
    captured, events = _captured_events(runlog)
    assert 1 < len(captured) <= 4
    assert sum(c["chunks"] for c in captured) == 350
    assert sum(c["frames"] for c in captured) == events[-1]["payload"]["frames"] == 350 * 480
    assert events[-1]["event"] == "audio_capture_finished"
    first = captured[0]
    assert first["start_frame"] == 0
    assert first["captured_from"] == 100.0
    assert first["sequence"] == first["chunks"] - 1
    assert first["sample_rate"] == 48000
    assert captured[1]["start_frame"] == first["frames"]


@pytest.mark.asyncio
async def test_microphone_audio_captured_is_one_line_per_second(tmp_path, monkeypatch):
    """#101 AC-3: マイクを 3.5 秒分流して止めると 4 行以下で、停止時に書きかけの区間が書かれてから終わる。 # [LOGIC]"""
    from types import SimpleNamespace

    from doggies.commands.shepherd.pcm_capture import MicrophoneCapture

    class _Stream:
        def __init__(self, *, callback, **_):
            self._callback = callback

        def __enter__(self):
            timing = SimpleNamespace(inputBufferAdcTime=0.0, currentTime=0.0)
            for _ in range(35):
                self._callback(struct.pack("<4800f", *([0.5] * 4800)), 4800, timing, None)
            return self

        def __exit__(self, *_):
            return False

    monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace(RawInputStream=_Stream))
    out = asyncio.Queue()
    _clock_by_received(monkeypatch, out, 0.1)
    stop = asyncio.Event()
    stop.set()
    capture = MicrophoneCapture()
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as runlog:
        await capture.stream(out, stop)
    captured, events = _captured_events(runlog)
    assert out.qsize() == 35
    assert 1 < len(captured) <= 4
    assert sum(c["chunks"] for c in captured) == 35
    assert sum(c["frames"] for c in captured) == events[-1]["payload"]["frames"] == 35 * 4800
    assert events[-1]["event"] == "audio_capture_finished"
    assert all(
        set(c) == {"source", "start_frame", "frames", "chunks", "captured_from", "captured_at"} for c in captured
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["bad_packet", "eof", "cancel"])
async def test_remote_partial_interval_is_written_when_capture_ends_with_error(tmp_path, ending):
    """#101 AC-4: 収音がエラー・取り消しで終わっても、書きかけの区間を書いてから終わる。 # [LOGIC]"""
    reader = asyncio.StreamReader()
    for seq in range(30):
        reader.feed_data(_packet(seq, 480))
    if ending == "bad_packet":
        reader.feed_data(_packet(99, 480))
    elif ending == "eof":
        reader.feed_eof()
    out = asyncio.Queue()
    capture = SystemPCMCapture()
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as runlog:
        task = asyncio.create_task(capture._read(reader, out))
        if ending == "cancel":
            while out.qsize() < 30:
                await asyncio.sleep(0.001)
            task.cancel()
        expected = {"bad_packet": ValueError, "eof": asyncio.IncompleteReadError, "cancel": asyncio.CancelledError}
        with pytest.raises(expected[ending]):
            await task
    captured, _ = _captured_events(runlog)
    assert sum(c["chunks"] for c in captured) == out.qsize() == 30
    assert sum(c["frames"] for c in captured) == capture.frames


@pytest.mark.asyncio
async def test_remote_audio_captured_counts_frames_after_resampling(tmp_path):
    """#101: PC 音声の frames は 48kHz に直した後の数で、合計が収音の frames と一致する。 # [LOGIC]"""
    reader = asyncio.StreamReader()
    for seq in range(100):
        reader.feed_data(_packet(seq, 101, 44100))
    reader.feed_data(b"END1")
    reader.feed_eof()
    capture = SystemPCMCapture()
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as runlog:
        await capture._read(reader, asyncio.Queue())
    captured, _ = _captured_events(runlog)
    assert sum(c["frames"] for c in captured) == capture.frames == 10100 * 48000 // 44100
    assert captured[-1]["sample_rate"] == 44100


@pytest.mark.asyncio
async def test_signal_meter_reports_the_loudest_chunk_between_reports(monkeypatch):
    """#345 AC-1: 報告の間の塊だけに音があっても active になり、録音全体の最大振幅にも入る。 # [LOGIC]"""
    from doggies.commands.shepherd import pcm_capture

    clock = [100.0]
    monkeypatch.setattr(pcm_capture.time, "monotonic", lambda: clock[0])
    states: list[tuple[str, float]] = []

    async def on_status(state, peak):
        states.append((state, peak))

    meter = pcm_capture._SignalMeter(on_status)
    quiet = struct.pack("<480f", *([0.0] * 480))
    loud = struct.pack("<480f", *([0.0] * 479 + [0.5]))
    await meter.add(quiet)  # 最初の塊はすぐ報告する
    clock[0] = 100.5
    await meter.add(loud)  # 1 秒たっていないので報告しないが、窓には入る
    clock[0] = 101.1
    await meter.add(quiet)
    assert states == [("silent", 0.0), ("active", pytest.approx(0.5))]
    assert meter.max_peak == pytest.approx(0.5)


class _FakeSoundDevice:
    def query_devices(self, kind=None):
        assert kind == "input"
        return {
            "name": "マイク配列 (Realtek)",
            "index": 1,
            "hostapi": 0,
            "default_samplerate": 44100.0,
            "max_input_channels": 2,
        }

    def query_hostapis(self, index):
        return {"name": "MME"}


class _BrokenSoundDevice:
    def query_devices(self, kind=None):
        raise RuntimeError("Error querying device -1")


def _runlog_events(run_dir, name):
    return [
        json.loads(line)
        for line in (run_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()
        if json.loads(line)["event"] == name
    ]


@pytest.mark.parametrize(
    ("sd", "expected"),
    [
        (
            _FakeSoundDevice(),
            {
                "name": "マイク配列 (Realtek)",
                "index": 1,
                "hostapi": "MME",
                "default_samplerate": 44100.0,
                "max_input_channels": 2,
            },
        ),
        (_BrokenSoundDevice(), {"error": "RuntimeError"}),
    ],
)
def test_input_device_is_recorded_or_why_it_could_not_be(tmp_path, monkeypatch, sd, expected):
    """#345 AC-2: マイクとして開く機器の名前・番号・ホスト API を残す。取れなければ理由を残す。 # [LOGIC]"""
    from doggies.commands.shepherd import pcm_capture

    consent = [{"hive": "HKCU", "key": "k", "value": "Allow"}]
    monkeypatch.setattr(pcm_capture, "microphone_consent", lambda: consent)
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        pcm_capture._record_input_device(sd)
    [event] = _runlog_events(runlog.dir, "audio_input_device")
    assert event["payload"] == {"source": "onsite", "device": expected, "microphone_consent": consent}


class _FakeKey:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class _FakeWinreg:
    HKEY_LOCAL_MACHINE = "HKLM"
    HKEY_CURRENT_USER = "HKCU"

    def __init__(self, values):
        self._values = values

    def OpenKey(self, hive, key):  # noqa: N802 - winreg と同じ名前
        if (hive, key) not in self._values:
            raise FileNotFoundError(key)
        self._current = (hive, key)
        return _FakeKey()

    def QueryValueEx(self, _handle, name):  # noqa: N802 - winreg と同じ名前
        assert name == "Value"
        return self._values[self._current], 1


def test_microphone_consent_keeps_each_value_and_source_or_why_it_was_unreadable(monkeypatch):
    """#345 AC-3: Windows のマイク許可の値を取得元ごとに残し、読めない取得元は理由を残す。判定はしない。 # [LOGIC]"""
    from doggies.commands.shepherd import pcm_capture

    key = pcm_capture._CONSENT_KEY
    fake = _FakeWinreg({("HKLM", key): "Allow", ("HKCU", key + r"\NonPackaged"): "Deny"})
    monkeypatch.setattr(pcm_capture.sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "winreg", fake)
    assert pcm_capture.microphone_consent() == [
        {"hive": "HKLM", "key": key, "value": "Allow"},
        {"hive": "HKCU", "key": key, "error": "FileNotFoundError"},
        {"hive": "HKCU", "key": key + r"\NonPackaged", "value": "Deny"},
    ]


def test_microphone_consent_is_not_read_off_windows(monkeypatch):
    from doggies.commands.shepherd import pcm_capture

    monkeypatch.setattr(pcm_capture.sys, "platform", "darwin")
    assert pcm_capture.microphone_consent() is None


@pytest.mark.asyncio
async def test_diagnose_selection_loss_and_recovery(tmp_path):
    """自動選択と録音信号は別々に記録し、再選択後の回復を時系列で追える。"""
    from doggies.commands.shepherd.listen_audio import ListenAudioSource

    source = ListenAudioSource(tmp_path)
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as runlog:
        source._remote._diagnostic(_SYSTAP_DEVICE_SELECTED, None)
        await source._report("remote", "silent", 0.0)
        source._remote._diagnostic(_SYSTAP_DEVICE_INVALIDATED, None)
        source._remote._diagnostic(_SYSTAP_DEVICE_SWITCHED, None)
        await source._report("remote", "active", 0.1)
        await source._report("onsite", "failed")
    records = [json.loads(line) for line in runlog.events_path.read_text().splitlines()]
    timeline = [r["payload"] for r in records if r["event"] in {"audio_capture_diagnostic", "audio_input_status"}]
    assert [p.get("state", p.get("detail")) for p in timeline] == [
        _SYSTAP_DEVICE_SELECTED,
        "silent",
        _SYSTAP_DEVICE_INVALIDATED,
        _SYSTAP_DEVICE_SWITCHED,
        "active",
        "failed",
    ]
    assert timeline[1] == {"source": "remote", "state": "silent", "peak": 0.0}
    assert timeline[4] == {"source": "remote", "state": "active", "peak": 0.1}
    assert timeline[5]["source"] == "onsite"


async def test_switch_padding_preserves_timeline_without_counting_as_input():
    """#441: 切替の空白を同じ時間軸に置き、再開する収音の連番は 0 から受け取る。"""
    capture = SystemPCMCapture()
    out = asyncio.Queue()
    for end in (100.0, 101.1):
        reader = asyncio.StreamReader()
        reader.feed_data(
            b"PCM1" + struct.pack("<IIQd", 48000, 4800, 0, end) + struct.pack("<4800f", *([0.25] * 4800)) + b"END1"
        )
        await capture._read(reader, out)
    assert capture.started_at == 99.9 and capture.ended_at == 101.1
    assert capture.frames == 57600
    assert len(out.get_nowait()) == 4800 * 4
    assert out.get_nowait() == bytes(48000 * 4)
    assert len(out.get_nowait()) == 4800 * 4


async def test_mic_selection_checks_device_identity_and_detects_disconnect(monkeypatch):
    from types import SimpleNamespace
    from contextlib import nullcontext
    from doggies.commands.shepherd import audio_devices, pcm_capture

    info = dict(index=4, hostapi=0, name="外部", default_samplerate=48000, max_input_channels=1)
    opened = []

    def stream(**kwargs):
        opened.append(kwargs["device"])
        return nullcontext(SimpleNamespace(active=False))

    sd = SimpleNamespace(
        default=SimpleNamespace(device=(2, 1)),
        query_devices=lambda index=None, kind=None: [info] if index is None else info,
        query_hostapis=lambda index=None: [dict(name="WASAPI")] if index is None else dict(name="WASAPI"),
        RawInputStream=stream,
    )
    monkeypatch.setitem(sys.modules, "sounddevice", sd)
    mic = pcm_capture.MicrophoneCapture()
    mic.device_id = audio_devices._microphones()[0]["id"]
    with pytest.raises(RuntimeError, match="停止"):
        await mic.stream(asyncio.Queue(), asyncio.Event())
    info["name"] = "別の機器"
    with pytest.raises(RuntimeError, match="見つかりません"):
        await mic.stream(asyncio.Queue(), asyncio.Event())
    assert opened == [4]


@pytest.mark.parametrize("device_id", [None, "spk-1"])
async def test_system_only_passes_device_id_when_fixed(monkeypatch, device_id):
    from doggies.commands.shepherd import pcm_capture

    async def launch(*args, **kwargs):
        assert args[1:] == (
            "--stt-backend",
            "pcm",
            "--source",
            "system",
            *(["--device-id", "spk-1"] if device_id else []),
        )
        raise RuntimeError("起動を確認")

    monkeypatch.setattr(pcm_capture.systap, "binary_path", lambda: "test")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    capture = SystemPCMCapture()
    capture.device_id = device_id
    with pytest.raises(RuntimeError, match="起動を確認"):
        await capture.stream(asyncio.Queue(), asyncio.Event())


async def test_follow_resets_peak_on_same_name_different_id():
    """#441: 自動追従で同名の別機器に移っても前の発声を次の機器で報告しない。"""
    states = []

    async def report(state, peak):
        states.append((state, peak))

    pc = SystemPCMCapture(report)
    target = '[systap:target] mode=device follow=sessions name="出力"'
    pc._diagnostic(target + ' id="one"', None)
    await pc._meter.add(bytes(4))
    await pc._meter.add(struct.pack("<f", 0.5))
    pc._diagnostic(target + ' id="two"', None)
    await pc._meter.add(bytes(4))
    assert states == [("silent", 0.0), ("silent", 0.0)]
    assert pc.max_peak == 0.5


async def test_switch_never_fills_clock_jump_over_three_hours(tmp_path):
    from doggies.commands.shepherd.pcm_capture import _pad_switch

    out = asyncio.Queue(maxsize=1)
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as log:
        async with asyncio.timeout(1):
            assert await _pad_switch(out, "remote", 100, 100 + 10801) == 0
    assert out.empty()
    assert _runlog_events(log.dir, "audio_switch_gap")[0]["payload"]["too_long"] is True


def test_private_target_replaces_the_previous_label_and_id(tmp_path):
    capture = SystemPCMCapture()
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as log:
        capture._diagnostic('[systap:target] mode=device name="A" id="a"', None)
        capture._diagnostic('[systap:target] mode=device name="https://invalid/?token=secret" id="b"', None)
    assert capture.target == ("device", None)
    assert capture.target_id is None
    assert "secret" not in log.events_path.read_text(encoding="utf-8")
