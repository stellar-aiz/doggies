"""Qwenの区間内救済。PCM・停止・保存・診断の外側の契約を検証する（#3306）。"""

from __future__ import annotations

import asyncio
import dataclasses
import time
import wave
from array import array
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from doggies.commands.shepherd import doctor_facts
from doggies.models.transcription import FileRun
from doggies.services import file_transcription as ft, transcribe_cpp
from tests.services._fake_transcribe_cpp import FakeTranscribeCpp, OutputRepetition, install
from tests.services.test_shepherd_transcription_in_process import (
    NEXT,
    TCPP,
    _audio,
    _events,
    _named,
    _next,
    _plan,
    _transcribe,
    _work,
)

QWEN = dataclasses.replace(TCPP, model="qwen3-asr-0.6b")


@pytest.fixture(autouse=True)
def quiet_host(monkeypatch):
    from doggies.services import shepherd_transcription as st

    monkeypatch.setattr(st.metrics, "running_transcribers", lambda: (0, "test"))


def _fail_first(number):
    if number == 1:
        raise OutputRepetition("output repetition (status 19)")


@pytest.mark.asyncio
async def test_recovery_keeps_original_checkpoint_counts_and_resume(tmp_path, monkeypatch):
    """AC-6/9/11: 救済はnativeの中だけ。保存と進捗は元の区間のまま。"""
    fake = FakeTranscribeCpp(on_run=_fail_first)
    install(monkeypatch, fake)
    _plan(monkeypatch, QWEN)
    audio = _audio(tmp_path / "session" / "audio.wav")
    result, runlog = await _transcribe(tmp_path, audio)
    assert result.complete
    assert result.text.splitlines()[:2] == ["本文2（8000）", "本文3（8000）"]
    assert len(fake.runs) == 5 and len(fake.loads) == 1
    events = _events(runlog)
    assert len(_named(events, "file_transcription_interval_done")) == 3
    assert not _named(events, "file_transcription_interval_failed")
    final = _named(events, "file_transcription_finalized")[0]
    assert (final["recognized"], final["failed"], final["intervals"]) == (3, 0, 3)
    assert len(list(_work(audio).glob("*.txt"))) == 4  # 親3区間とpartial.txt
    assert not list(_work(audio).glob("*.wav")) and not list(_work(audio).glob("*.started"))
    interval = _named(events, "file_transcription_interval_done")[0]
    assert "encode_ms" not in interval and "encode_ms" in interval["unavailable"]
    assert interval["child_usage_source"] == "in_process_process_time" and interval["child_cpu_s"] >= 0
    report = doctor_facts.render(tmp_path, limit=1, applog=None, repo=None)
    assert "0-16000、回収成功" in report and "OutputRepetition" in report
    assert "標本 0〜8000" in report and "標本 8000〜16000" in report
    assert "失敗した区間" not in report and "encode_ms" in report
    assert "本文2" not in report
    resumed, _ = await _transcribe(tmp_path, audio)
    assert resumed.text == result.text and len(fake.runs) == 5


@pytest.mark.asyncio
async def test_odd_pcm_and_each_half_are_cleaned_before_joining(tmp_path, monkeypatch):
    """AC-6: 奇数サンプルを全て使い、終端トークンの後を小区間ごとに捨てる。"""
    fake = FakeTranscribeCpp(on_run=_fail_first, text=lambda n: "前半<|endoftext|>discard" if n == 2 else "<|ja|>後半")
    install(monkeypatch, fake)
    path = tmp_path / "odd.wav"
    with wave.open(str(path), "wb") as out:
        out.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        out.writeframes(array("h", [1, 2, 3, 4, 5]).tobytes())
    result = await ft.run_file(path, recognizers=[QWEN])
    assert result.text == "前半\n後半"
    np.testing.assert_array_equal(np.concatenate(fake.pcms[1:]), fake.pcms[0])
    assert [len(p) for p in fake.pcms] == [5, 2, 3]
    assert fake.runs == ["ja"] * 3


@pytest.mark.asyncio
@pytest.mark.parametrize("failed_half", [2, 3])
@pytest.mark.parametrize("failure", ["repeat", "empty", "other"])
async def test_one_half_feeds_the_material_but_the_interval_stays_failed(tmp_path, monkeypatch, failed_half, failure):
    """#3507 AC-1〜4: 片側が失敗してももう片側を試し、成功した側だけを材料に入れる。保存はせず、録音は未完。"""

    def on_run(number):
        if number == 1 or (number == failed_half and failure == "repeat"):
            exc = OutputRepetition("repeating")
            exc.partial_result = SimpleNamespace(text="採用してはいけない断片")
            raise exc
        if number == failed_half and failure == "other":
            raise RuntimeError("backend failure")

    fake = FakeTranscribeCpp(on_run=on_run, text=lambda n: "<|endoftext|>" if n == failed_half else "片側の本文")
    install(monkeypatch, fake)
    _plan(monkeypatch, QWEN)
    audio = _audio(tmp_path / "session" / "audio.wav", seconds=1)
    result, runlog = await _transcribe(tmp_path, audio)
    assert not result.complete
    assert "片側の本文" in result.text and "採用してはいけない断片" not in result.text
    assert len(fake.runs) == 3  # 前半が失敗しても後半を試し、さらに分けない
    assert not (_work(audio) / "0-16000.txt").exists()
    assert "片側の本文" in (_work(audio) / "partial.txt").read_text(encoding="utf-8")
    assert not (audio.parent / "transcript.txt").exists()
    events = _events(runlog)
    attempts = {e["attempt"]: e for e in _named(events, "file_transcription_attempt")}
    succeeded = 5 - failed_half
    assert attempts[succeeded]["chars"] == len("片側の本文") and "chars" not in attempts[failed_half]
    failed = _named(events, "file_transcription_failed")[0]
    assert failed["partial"] == ("first_half" if failed_half == 3 else "second_half")
    assert failed["partial_chars"] == len("片側の本文") and not failed.get("recovered")
    assert (
        failed["error_type"] == {"repeat": "OutputRepetition", "empty": "ValueError", "other": "RuntimeError"}[failure]
    )
    assert _named(events, "file_transcription_interval_failed")[0]["partial_chars"] == len("片側の本文")
    report = doctor_facts.render(tmp_path, limit=1, applog=None, repo=None)
    side = "前半" if failed_half == 3 else "後半"
    assert f"{side}だけ回収" in report and "失敗した区間**: 1 件" in report
    assert "片側の本文" not in report and "採用してはいけない断片" not in report
    # やり直しでは区間全体を認識し直す（偽の認識器は 2 回目に区間全体を認識できる）。
    again, _ = await _transcribe(tmp_path, audio)
    assert len(fake.runs) == 4 and again.complete and (_work(audio) / "0-16000.txt").exists()


@pytest.mark.asyncio
async def test_both_halves_failing_keeps_the_interval_failed(tmp_path, monkeypatch):
    """#3507 AC-5: 両側とも失敗したら、従来どおり本文なしの失敗。"""

    def fail(_):
        raise OutputRepetition("repeating")

    fake = FakeTranscribeCpp(on_run=fail)
    install(monkeypatch, fake)
    _plan(monkeypatch, QWEN)
    audio = _audio(tmp_path / "session" / "audio.wav", seconds=1)
    result, runlog = await _transcribe(tmp_path, audio)
    assert not result.complete and not result.text and len(fake.runs) == 3
    failed = _named(_events(runlog), "file_transcription_failed")[0]
    assert "partial" not in failed and failed["error_type"] == "OutputRepetition"
    report = doctor_facts.render(tmp_path, limit=1, applog=None, repo=None)
    assert "回収失敗" in report and "失敗した区間**: 1 件" in report


@pytest.mark.asyncio
async def test_run_file_keeps_text_for_whole_intervals_only(tmp_path, monkeypatch):
    """#3507: 片側だけの本文は ``partial`` にだけ入り、``text`` を読む所には失敗に見える。"""

    def on_run(number):
        if number in (1, 3):
            raise OutputRepetition("repeating")

    install(monkeypatch, FakeTranscribeCpp(on_run=on_run, text=lambda n: "前半"))
    result = await ft.run_file(_audio(tmp_path / "audio.wav", seconds=1), recognizers=[QWEN])
    assert result.text is None and result.partial == "前半"


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [RuntimeError("backend"), TimeoutError("timeout"), ValueError("bad input")])
async def test_non_repetition_never_retries(tmp_path, monkeypatch, error):
    """AC-5: 反復以外には既存の失敗経路だけを使う。"""

    def fail(_):
        raise error

    fake = FakeTranscribeCpp(on_run=fail)
    install(monkeypatch, fake)
    result = await ft.run_file(_audio(tmp_path / "audio.wav", seconds=1), recognizers=[QWEN])
    assert result.text is None and len(fake.runs) == 1


@pytest.mark.asyncio
async def test_other_model_does_not_get_qwen_recovery_and_next_recognizer_still_runs(tmp_path, monkeypatch):
    """AC-10: 同じ実行基盤の別モデルへ方策を広げず、候補順も保つ。"""
    fake = FakeTranscribeCpp(on_run=_fail_first)
    install(monkeypatch, fake)
    following = _next(monkeypatch)
    result = await ft.run_file(_audio(tmp_path / "audio.wav", seconds=1), recognizers=[TCPP, NEXT])
    assert len(fake.runs) == 1 and following == ["audio"]
    assert result.engine == "doggies-speech"


@pytest.mark.asyncio
async def test_qwen_recovery_failure_can_fall_back_to_next_recognizer(tmp_path, monkeypatch):
    """AC-10: 救済失敗も、外側には従来どおり1区間の失敗を返す。"""

    def fail(_):
        raise OutputRepetition("repeating")

    fake = FakeTranscribeCpp(on_run=fail)
    install(monkeypatch, fake)
    following = _next(monkeypatch)
    result = await ft.run_file(_audio(tmp_path / "audio.wav", seconds=1), recognizers=[QWEN, NEXT])
    assert len(fake.runs) == 3 and following == ["audio"] and result.engine == "doggies-speech"


@pytest.mark.asyncio
async def test_cancel_during_recovery_stops_native_before_close(tmp_path, monkeypatch):
    """AC-8: 救済中でもnativeを止めてから取消を上げ、後半を始めない。"""
    fake = FakeTranscribeCpp(on_run=_fail_first, block_on=2)
    install(monkeypatch, fake)
    task = asyncio.create_task(ft.run_file(_audio(tmp_path / "audio.wav", seconds=1), recognizers=[QWEN]))
    for _ in range(100):
        if fake.sessions and fake.sessions[0].running.is_set():
            break
        await asyncio.sleep(0.01)
    assert fake.sessions and fake.sessions[0].running.is_set()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert fake.sessions[0].cancelled.is_set() and fake.closed == 1 and len(fake.runs) == 2


@pytest.mark.asyncio
async def test_timeout_budget_is_shared_and_no_native_starts_after_expiry(monkeypatch):
    """AC-8: 時計だけを差し替えて残予算と上限超過を決定論的に調べる。"""
    now, timeouts = [0.0], []
    monkeypatch.setattr(ft, "time", SimpleNamespace(monotonic=lambda: now[0], process_time=time.process_time))
    monkeypatch.setattr(ft, "FILE_TRANSCRIBE_TIMEOUT_SEC", 10)

    async def transcribe(loaded, pcm, language, *, timeout):
        timeouts.append(timeout)
        if len(timeouts) == 1:
            now[0] = 4.0
            raise OutputRepetition("repeating")
        now[0] = 10.0
        return "先頭", {}, 0.1

    monkeypatch.setattr(transcribe_cpp, "transcribe", transcribe)
    install(monkeypatch, FakeTranscribeCpp())
    loaded = transcribe_cpp.Loaded(Path("unused.gguf"), threads=1)
    try:
        # 前半で予算を使い切ると、後半は認識器を呼ばずに時間切れになる（#3507 で前半の本文は持ち帰る）。
        result = await ft._transcribe_cpp_interval(
            loaded, np.arange(5), "ja", QWEN, "parent", {"removed_tokens": [], "dropped_chars": 0}
        )
    finally:
        loaded.close()
    assert timeouts == [10, 6]
    assert result.body is None and result.partial == "先頭" and isinstance(result.cause, TimeoutError)


@pytest.mark.asyncio
async def test_too_short_to_split_keeps_failure(tmp_path, monkeypatch):
    """AC-7: サンプルが足りなければ、空の小区間を作らない。"""
    fake = FakeTranscribeCpp(on_run=_fail_first)
    install(monkeypatch, fake)
    path = tmp_path / "one.wav"
    with wave.open(str(path), "wb") as out:
        out.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        out.writeframes(b"\x01\x00")
    result = await ft.run_file(path, recognizers=[QWEN])
    assert isinstance(result, FileRun) and result.text is None and len(fake.runs) == 1


@pytest.mark.asyncio
async def test_doctor_distinguishes_cancelled_recovery_from_failed_interval(tmp_path, monkeypatch):
    """AC-11: 救済中の中断は、結果なしとして表示し、欠落の確定と混同しない。"""
    fake = FakeTranscribeCpp(on_run=_fail_first, block_on=2)
    install(monkeypatch, fake)
    _plan(monkeypatch, QWEN)
    audio = _audio(tmp_path / "session" / "audio.wav", seconds=1)
    task = asyncio.create_task(_transcribe(tmp_path, audio))
    for _ in range(100):
        if fake.sessions and fake.sessions[0].running.is_set():
            break
        await asyncio.sleep(0.01)
    assert fake.sessions[0].running.is_set()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    report = doctor_facts.render(tmp_path, limit=1, applog=None, repo=None)
    assert "回収結果なし（中断等）" in report and "CancelledError" in report
    assert "回収失敗" not in report and "失敗した区間" not in report
