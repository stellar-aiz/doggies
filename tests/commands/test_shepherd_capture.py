"""PulseAudioCapture の音声ドロップ集計 (_DropTracker) のテスト (#602)。

検証する不変則:
- queue 満杯ドロップ時、warning は per-chunk で垂れ流さず最初の 1 件と
  ``_LOG_EVERY`` 件ごとにのみ出す（ログ汚染の防止）。
- stream 終了時に累積件数を RunLog ``audio_chunk_dropped`` イベントへ記録する
  （「ロード起因の一過性 flood か恒常的な追従不足か」を観測可能にする）。
- 1 件も落ちていなければ flush は何も記録しない。

capture.py は playwright に依存しないため、本ファイルは importorskip 不要で常に走る。
"""

from __future__ import annotations

from doggies.commands.shepherd import capture as capture_mod
from doggies.commands.shepherd.capture import _DropTracker


def test_drop_tracker_throttles_warnings(monkeypatch):
    """per-chunk で warning を垂れ流さず、1 件目と _LOG_EVERY 件ごとにのみ出す。"""
    calls: list[tuple] = []
    monkeypatch.setattr(capture_mod.log, "warning", lambda *a, **k: calls.append(a))

    tracker = _DropTracker()
    for _ in range(120):
        tracker.record()

    assert tracker.dropped == 120
    # _LOG_EVERY=50 → dropped が 1 / 50 / 100 のときだけ warning（120 件中 3 回）。
    assert len(calls) == 3


def test_drop_tracker_flush_records_total_to_runlog(monkeypatch):
    """stream 終了時に累積件数を RunLog `audio_chunk_dropped` へ記録する。"""
    events: list[tuple[str, dict]] = []

    class _FakeRunLog:
        def event_sync(self, event: str, **payload) -> None:
            events.append((event, payload))

    monkeypatch.setattr(capture_mod, "current_runlog", lambda: _FakeRunLog())
    monkeypatch.setattr(capture_mod.log, "warning", lambda *a, **k: None)

    tracker = _DropTracker()
    for _ in range(7):
        tracker.record()
    tracker.flush()

    assert events == [("audio_chunk_dropped", {"stage": "listen", "level": "warning", "dropped": 7})]


def test_drop_tracker_flush_noop_when_no_drops(monkeypatch):
    """1 件も落ちていなければ flush は何も記録しない。"""
    events: list[tuple[str, dict]] = []

    class _FakeRunLog:
        def event_sync(self, event: str, **payload) -> None:
            events.append((event, payload))

    monkeypatch.setattr(capture_mod, "current_runlog", lambda: _FakeRunLog())

    _DropTracker().flush()

    assert events == []


def test_pulseaudio_capture_ends_at_the_last_chunk(monkeypatch):
    """#3237: PulseAudioCapture は最後に音声が届いた時刻を ended_at に持つ（偽の sounddevice で駆動）。 # [LOGIC]"""
    import asyncio
    import sys
    import types

    now = [1_000.0]
    monkeypatch.setattr(capture_mod.time, "time", lambda: now[0])
    monkeypatch.delenv("PULSE_SINK", raising=False)

    class _Stream:
        def __init__(self, *, callback, **_kwargs):
            self._callback = callback

        def __enter__(self):
            for at in (1_000.0, 1_060.0, 3_700.0):
                now[0] = at
                self._callback(bytes(4800 * 4), 4800, None, None)
            now[0] = 9_999.0  # 届いた後の時刻は終了時刻にしない
            return self

        def __exit__(self, *_exc):
            return False

    monkeypatch.setitem(sys.modules, "sounddevice", types.SimpleNamespace(RawInputStream=_Stream))
    capture = capture_mod.PulseAudioCapture()

    async def run() -> asyncio.Queue[bytes]:
        queue: asyncio.Queue[bytes] = asyncio.Queue()
        stop = asyncio.Event()
        stop.set()
        await capture.stream(queue, stop)
        return queue

    assert asyncio.run(run()).qsize() == 3
    assert capture.started_at == 1_000.0 - 0.1 and capture.ended_at == 3_700.0
    assert capture.incomplete is False
