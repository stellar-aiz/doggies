"""#519 日英の失敗区間の再試行、欠落の明示と再開。"""

import os
import wave

import numpy as np
import pytest

from doggies.services import file_transcription as ft, shepherd_transcription as st
from tests.services._fake_onnx_speech import FakeOnnx, install
from tests.services.test_shepherd_transcription_in_process import _audio, _plan, tcpp


@pytest.mark.parametrize("error", ["", RuntimeError("発言を含む可能性のある例外")])
@pytest.mark.parametrize("rescue", [True, False])
async def test_split_only_once_then_rescue_missing_half(tmp_path, monkeypatch, error, rescue):
    answers = iter([error, "first", ""])

    def answer(_):
        value = next(answers)
        if isinstance(value, Exception):
            raise value
        return value

    fake = FakeOnnx(text=answer)
    install(monkeypatch, fake)
    calls = []

    async def apple(path, locale, **kwargs):
        with wave.open(str(path)) as audio:
            calls.append((locale, audio.getnframes()))
        return "second"

    monkeypatch.setattr(ft.speech_analyzer, "is_available", lambda: rescue)
    monkeypatch.setattr(ft.speech_analyzer, "transcribe_audio", apple)
    events = []
    monkeypatch.setattr(ft, "_record", lambda name, **kwargs: events.append((name, kwargs)))
    pcm = np.arange(1601, dtype=np.float32) / 1601
    result = await ft._recognize_pcm(tmp_path / "0-1601.wav", "en", fake.load(tmp_path, 4, loader="parakeet"), pcm)
    assert [len(p) for p in fake.pcms] == [1601, 800, 801]
    assert np.array_equal(np.concatenate(fake.pcms[1:]), pcm)
    assert calls == ([("en-US", 801)] if rescue else [])
    assert result == (("first second", None) if rescue else (None, "first"))
    assert not list(tmp_path.iterdir())
    assert "first" not in repr(events) and "発言" not in repr(events)
    gaps = [p for name, p in events if name == "file_transcription_gap"]
    if not rescue:
        assert [(p["start_sample"], p["end_sample"]) for p in gaps] == [(800, 1601)]
    else:
        assert not gaps


async def test_silent_half_needs_no_retry(tmp_path):
    fake = FakeOnnx(text=lambda n: "" if n == 1 else "発言")
    model = fake.load(tmp_path, 4, loader="haas")
    assert await ft._recognize_pcm(tmp_path / "audio.wav", "ja", model, np.zeros(1000)) == ("", None)
    assert fake.runs == []
    assert await ft._recognize_pcm(tmp_path / "audio.wav", "ja", model, np.r_[np.ones(500), np.zeros(500)]) == (
        "発言",
        None,
    )
    assert len(fake.runs) == 2


async def test_partial_not_published_or_duplicated_on_resume(tmp_path, monkeypatch):
    audio = _audio(tmp_path / "audio.wav", seconds=2)
    original = audio.read_bytes()
    _plan(monkeypatch, tcpp())
    first = FakeOnnx(text=lambda n: ["完了", "", "前半", ""][n - 1])
    install(monkeypatch, first)
    partial = await st.transcribe_session_audio(audio)
    assert partial.text == "完了\n前半" and not partial.complete
    assert partial.incomplete_ranges == ("1.00〜2.00秒",)
    assert not (tmp_path / "transcript.txt").exists()
    again = FakeOnnx(text=lambda n: "前半後半")
    install(monkeypatch, again)
    full = await st.transcribe_session_audio(audio)
    assert full.complete and full.text == "完了\n前半後半"
    assert len(again.runs) == 1 and audio.read_bytes() == original


def test_same_size_corruption_is_detected(tmp_path):
    from doggies.models.transcription import ModelState, MODELS, model_state
    from dataclasses import replace
    from hashlib import sha256

    path = tmp_path / "encoder.onnx"
    model = replace(MODELS["haas-ja-v1.5-int8"], size=4, sha256=sha256(b"1234").hexdigest())
    assert model_state(model, path) == ModelState.MISSING
    path.write_bytes(b"1234")
    assert model_state(model, path) == ModelState.READY
    ready = path.stat()
    path.write_bytes(b"4321")
    # 照合の結果は (inode, 時刻, 大きさ) で覚えている。Windows の時刻は時計の刻み（約 15.6 ms）でしか進まず、
    # 続けて書くと同じ時刻になりうる。実際の破損は確かめた後に起きるので、時刻を進めてそれを表す（#576）。
    os.utime(path, ns=(ready.st_atime_ns, ready.st_mtime_ns + 1_000_000_000))
    assert model_state(model, path) == ModelState.INCOMPLETE
