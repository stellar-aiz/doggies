"""会議後の文字起こしで、doggies の処理の中に読み込む実行基盤（ONNX Runtime）を使う（#3170）。

ONNX Runtime の行と、その次に試す手段（OS 内蔵の認識。偽物）の Plan を差し込んで使う（モデルは
宣言済みのもので足りる）。実物の native とモデルは CI で動かせないので
``onnx_speech`` モジュールだけを偽物にし、差し込み・始めた印・観測は本物を通す。
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import subprocess
import sys
import textwrap
import wave
from array import array
from pathlib import Path

import pytest

from doggies.models.transcription import MODELS, Chunking, Plan, Purpose, Recognizer, Unready
from doggies.services import shepherd_transcription as st, speech_models, whisper
from doggies.services.runlog import RunLog
from doggies.commands.shepherd import doctor_facts
from tests.services._fake_onnx_speech import FakeOnnx, ModelLoadError, install
from tests.services.test_shepherd_transcription import _events

REPO = Path(__file__).resolve().parents[2]
_JA = frozenset({"ja"})
_POST = frozenset({Purpose.POST_MEETING})
ONE_SECOND = Chunking("fixed", 1)
_HAAS_ID = "haas-ja-v1.5-int8"


def tcpp() -> Recognizer:
    """ONNX Runtime の行。モデルの置き場は呼んだときの HOME で解決する（#576）。

    import 時に解決すると、HOME を隔離する前（収集時）の開発者の実 HOME を指す。モデルを入れた PC では、
    この行の資源と子プロセス（隔離した HOME）の資源が食い違い、途中結果の置き場が別になる。
    """
    return Recognizer("onnxruntime", _HAAS_ID, _JA, _POST, ONE_SECOND, resolved=speech_models.resolve_model(_HAAS_ID))


#: 次に試す手段（OS 内蔵の認識。#3176 で whisper-cli の行を外したので、表に残る次の手段の形で試す）。
NEXT = Recognizer("doggies-speech", None, None, _POST, ONE_SECOND)
INTERVALS = ["0-16000", "16000-32000", "32000-48000"]


def _plan(monkeypatch, *candidates: Recognizer, unready: tuple[Recognizer, ...] = ()) -> None:
    missing = tuple((rec, Unready("テストでそろっていないことにした", False)) for rec in unready)
    plan = Plan(Purpose.POST_MEETING, "ja", tuple(candidates), missing, ())
    monkeypatch.setattr(st.file_transcription, "plan", lambda language, selected=None: plan)


def _audio(path: Path, *, seconds: int = 3, rate: int = 16_000) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(array("h", [1000] * (rate * seconds)).tobytes())  # デジタル無音ではない
    return path


def _next(monkeypatch) -> list[str]:
    """次に試す手段（OS 内蔵の認識）の偽物。処理した区間の名前を返す。"""
    calls: list[str] = []

    async def transcribe_audio(path, locale="ja-JP", *, timeout=None):
        calls.append(path.stem)
        return f"cli{path.stem}"

    monkeypatch.setattr(st.file_transcription.speech_analyzer, "transcribe_audio", transcribe_audio)
    return calls


@pytest.fixture(autouse=True)
def _quiet_host(monkeypatch):
    # 区間ごとの観測で ps を起こさない（この試験の主題ではない）。
    monkeypatch.setattr(st.metrics, "running_transcribers", lambda: (0, "test"))


def _named(events: list[dict], name: str) -> list[dict]:
    return [e["payload"] for e in events if e["event"] == name]


def _work(audio: Path) -> Path:
    (work,) = (audio.parent / "transcription").iterdir()
    return work


async def _transcribe(tmp_path: Path, audio: Path):
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="post-meeting") as runlog:
        result = await st.transcribe_session_audio(audio)
    return result, runlog


@pytest.mark.asyncio
async def test_model_loads_once_and_each_interval_records_runtime_and_breakdown(tmp_path, monkeypatch):
    """AC-1: 区間 3 つでモデルの読み込みは 1 回。区間ごとに時間・内訳・実行基盤が残る。 # [LOGIC]"""
    fake = FakeOnnx()
    install(monkeypatch, fake)
    _plan(monkeypatch, tcpp(), NEXT)
    cli = _next(monkeypatch)
    audio = _audio(tmp_path / "20261113-120000" / "audio.wav")

    result, runlog = await _transcribe(tmp_path, audio)

    assert result.complete and cli == []
    assert fake.loads == [(Path(MODELS["haas-ja-v1.5-int8"].file).name, "haas")]
    assert len(fake.runs) == 3 and fake.sessions[0].n_threads == min(4, whisper.file_threads())
    assert fake.closed == 1, "録音が終わったらモデルを閉じる"
    events = _events(runlog)
    (loaded,) = _named(events, "file_transcription_runtime_loaded")
    assert loaded["runtime"] == "onnxruntime" and loaded["recognizer"] == "onnxruntime:haas-ja-v1.5-int8"
    assert loaded["backends"] == ["CPU"] and loaded["load_s"] >= 0
    intervals = _named(events, "file_transcription_interval_done")
    assert len(intervals) == 3
    for interval in intervals:
        assert interval["engine"] == "onnxruntime"
        assert interval["elapsed_s"] >= 0 and interval["skipped"] == []
        assert interval["total_ms"] >= 0
        assert interval["child_usage_source"] == "in_process_process_time"
        assert interval["threads"] == min(4, whisper.file_threads())


@pytest.mark.asyncio
async def test_stop_cancels_the_run_keeps_finished_intervals_and_resumes(tmp_path, monkeypatch):
    """AC-2: 止めると計算を止め、済んだ区間は残る。再実行で済んだ区間を使い回して残りだけ処理する。 # [LOGIC]"""
    fake = FakeOnnx(block_on=2)
    install(monkeypatch, fake)
    _plan(monkeypatch, tcpp(), NEXT)
    _next(monkeypatch)
    audio = _audio(tmp_path / "20261113-121000" / "audio.wav")

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="post-meeting"):
        task = asyncio.create_task(st.transcribe_session_audio(audio))
        while not (fake.sessions and fake.sessions[0].running.is_set()):
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert fake.sessions[0].cancelled.is_set(), "中断したセッションを解放する"
    assert fake.closed == 1
    work = _work(audio)
    assert (work / "0-16000.txt").exists() and not (work / "16000-32000.txt").exists()
    assert not list(work.glob("*.started")), "Python の範囲で止めたので印は残さない"

    again = FakeOnnx()
    install(monkeypatch, again)
    result, runlog = await _transcribe(tmp_path, audio)
    assert result.complete
    assert len(again.runs) == 2
    assert len(_named(_events(runlog), "file_transcription_resumed")) == 1


_HARD_EXIT = textwrap.dedent(
    """
    import asyncio, os, sys
    from pathlib import Path
    from doggies.models.transcription import MODELS, Chunking, Plan, Purpose, Recognizer, Unready
    from doggies.services import shepherd_transcription as st, onnx_speech, speech_models
    from doggies.services.runlog import RunLog
    from tests.services._fake_onnx_speech import FakeOnnx

    fake = FakeOnnx(on_run=lambda number: os._exit(3) if number == 2 else None)
    onnx_speech.Loaded = fake.load
    st.file_transcription._onnx_speech_unready = lambda *_:None
    post = frozenset({Purpose.POST_MEETING})
    ONE_SECOND = Chunking("fixed", 1)
    rows = (
        Recognizer("onnxruntime", "haas-ja-v1.5-int8", frozenset({"ja"}), post, ONE_SECOND,
                   resolved=speech_models.resolve_model("haas-ja-v1.5-int8")),
        Recognizer("doggies-speech", None, None, post, ONE_SECOND),
    )
    plan = Plan(Purpose.POST_MEETING, "ja", rows, (), ())
    st.file_transcription.plan = lambda language, selected=None: plan
    st.metrics.running_transcribers = lambda: (0, "test")
    with RunLog(cwd=Path(sys.argv[2]), dog="shepherd", run_kind="post-meeting") as runlog:
        print(runlog.run_id, flush=True)
        asyncio.run(st.transcribe_session_audio(Path(sys.argv[1])))
    """
)


@pytest.mark.asyncio
async def test_interval_left_by_a_hard_exit_goes_to_the_next_recognizer(tmp_path, monkeypatch):
    """AC-2・AC-3: 2 区間目の途中で doggies ごと終わる（``os._exit``）→ 印だけが残る。再実行すると、その区間は
    落ちた手段を飛ばして次の手段で処理し、ほかの区間は使い回すか ONNX Runtime で処理して最後まで終わる。
    落ちた区間と手段が RunLog に残り、doctor が表示する。 # [LOGIC]
    """
    from doggies.commands.shepherd import doctor_facts

    audio = _audio(tmp_path / "20261113-122000" / "audio.wav")
    crashed = subprocess.run(
        [sys.executable, "-c", _HARD_EXIT, str(audio), str(tmp_path)],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert crashed.returncode == 3, crashed.stderr
    crashed_run = crashed.stdout.strip()
    work = _work(audio)
    assert (work / "0-16000.txt").exists()
    (mark,) = work.glob("*.started")
    assert mark.name == "16000-32000.onnxruntime_haas-ja-v1.5-int8.started"

    fake = FakeOnnx()
    install(monkeypatch, fake)
    _plan(monkeypatch, tcpp(), NEXT)
    cli = _next(monkeypatch)
    result, runlog = await _transcribe(tmp_path, audio)

    assert result.complete
    assert cli == ["16000-32000"], "落ちた区間だけを次の手段で処理する"
    assert len(fake.runs) == 1, "ほかの区間は ONNX Runtime のまま（3 区間目）"
    assert not list(work.glob("*.started")), "区間の結果を保存したら印を消す"
    events = _events(runlog)
    (unfinished,) = _named(events, "file_transcription_unfinished")
    assert unfinished["interval"] == "16000-32000"
    assert unfinished["recognizer"] == "onnxruntime:haas-ja-v1.5-int8"
    assert unfinished["run_id"] == crashed_run
    by_interval = {
        f"{i['start_frame']}-{i['end_frame']}": i for i in _named(events, "file_transcription_interval_done")
    }
    assert by_interval["16000-32000"]["skipped"] == ["onnxruntime:haas-ja-v1.5-int8"]
    assert by_interval["16000-32000"]["engine"] == "doggies-speech"
    assert by_interval["32000-48000"]["skipped"] == []

    report = doctor_facts.render(tmp_path, limit=1, applog=None, repo=None)
    assert "前回終わらなかった手段**: onnxruntime:haas-ja-v1.5-int8（区間 16000-32000" in report
    assert "始めた run に中断の記録は無い" in report


def _marked_work(audio: Path) -> Path:
    work = audio.parent / "transcription" / st._identity(audio, st.file_transcription.plan("ja"))
    work.mkdir(parents=True)
    return work


@pytest.mark.asyncio
async def test_unreadable_mark_with_a_candidate_name_still_skips_that_recognizer(tmp_path, monkeypatch):
    """飛ばす手段は印のファイル名で決める。中身が読めなくても飛ばし、読めなかったことを残す。 # [LOGIC]"""
    fake = FakeOnnx()
    install(monkeypatch, fake)
    _plan(monkeypatch, tcpp(), NEXT)
    cli = _next(monkeypatch)
    audio = _audio(tmp_path / "20261113-123000" / "audio.wav")
    (_marked_work(audio) / "0-16000.onnxruntime_haas-ja-v1.5-int8.started").write_bytes(b"\xff not json")

    result, runlog = await _transcribe(tmp_path, audio)

    assert result.complete and cli == ["0-16000"] and len(fake.runs) == 2
    events = _events(runlog)
    (unfinished,) = _named(events, "file_transcription_unfinished")
    assert unfinished["recognizer"] == "onnxruntime:haas-ja-v1.5-int8" and unfinished["decision"] == "skipped"
    assert unfinished["run_id"] is None
    assert [f["action"] for f in _named(events, "file_transcription_mark_failed")] == ["read"]
    assert not list(_work(audio).glob("*.started"))


@pytest.mark.asyncio
async def test_mark_of_a_recognizer_outside_the_candidates_does_not_skip_anything(tmp_path, monkeypatch):
    """候補に無い手段の印（古い印など）は飛ばす判断に使わない。記録には残り、区間の結果を保存したら消す。 # [LOGIC]"""
    fake = FakeOnnx()
    install(monkeypatch, fake)
    _plan(monkeypatch, tcpp(), NEXT)
    cli = _next(monkeypatch)
    audio = _audio(tmp_path / "20261113-123500" / "audio.wav")
    work = _marked_work(audio)
    (work / "0-16000.broken.started").write_bytes(b"\xff not json")

    result, runlog = await _transcribe(tmp_path, audio)

    assert result.complete and cli == [] and len(fake.runs) == 3
    events = _events(runlog)
    (unfinished,) = _named(events, "file_transcription_unfinished")
    assert unfinished["recognizer"] is None and unfinished["decision"] == "not_candidate"
    assert unfinished["file"] == "0-16000.broken.started"
    assert [f["action"] for f in _named(events, "file_transcription_mark_failed")] == ["read"]
    assert all(i["skipped"] == [] for i in _named(events, "file_transcription_interval_done"))
    assert not list(work.glob("*.started"))


@pytest.mark.asyncio
@pytest.mark.parametrize("others", [(), (NEXT,)], ids=["no_other_candidate", "other_candidate_unready"])
async def test_marked_recognizer_is_retried_when_no_ready_alternative_remains(tmp_path, monkeypatch, others):
    """AC-10: 印だけが残り結果が無い区間で、代わりの手段が 1 つもそろっていない → 印のある手段をもう一度試し、
    処理できれば印が消えて最後まで終わる。飛ばさなかったことが RunLog と doctor から読める。 # [LOGIC]
    """
    from doggies.commands.shepherd import doctor_facts

    fake = FakeOnnx()
    install(monkeypatch, fake)
    _plan(monkeypatch, tcpp(), *others, unready=others)
    cli = _next(monkeypatch)
    audio = _audio(tmp_path / "20261113-124000" / "audio.wav")
    mark = _marked_work(audio) / "16000-32000.onnxruntime_haas-ja-v1.5-int8.started"
    mark.write_text(json.dumps({"recognizer": "onnxruntime:haas-ja-v1.5-int8"}), encoding="utf-8")

    result, runlog = await _transcribe(tmp_path, audio)

    assert result.complete and cli == [] and len(fake.runs) == 3, "印のある区間も ONNX Runtime で処理する"
    assert not mark.exists()
    events = _events(runlog)
    (unfinished,) = _named(events, "file_transcription_unfinished")
    assert unfinished["interval"] == "16000-32000" and unfinished["decision"] == "retried"
    assert all(i["skipped"] == [] for i in _named(events, "file_transcription_interval_done"))
    report = doctor_facts.render(tmp_path, limit=1, applog=None, repo=None)
    assert "代わりの手段がそろっていないので、飛ばさずにその手段をもう一度試した" in report


@pytest.mark.asyncio
async def test_normal_run_leaves_no_mark_and_starts_no_process(tmp_path, monkeypatch):
    """AC-8: 正常に終えると印は 1 つも残らず、ONNX Runtime の区間で新しいプロセスを起動しない。 # [LOGIC]"""
    import asyncio as aio
    import subprocess as sp

    fake = FakeOnnx()
    install(monkeypatch, fake)
    _plan(monkeypatch, tcpp())
    marks_seen: list[list[str]] = []
    in_runtime = False
    runtime = st.file_transcription._RUNTIMES["onnxruntime"]

    async def watched(audio, language, rec, held):
        nonlocal in_runtime
        in_runtime = True
        try:
            marks_seen.append([p.name for p in audio.parent.glob("*.started")])
            return await runtime.run(audio, language, rec, held)
        finally:
            in_runtime = False

    real_popen, real_exec = sp.Popen, aio.create_subprocess_exec

    def popen(*args, **kwargs):
        assert not in_runtime, f"ONNX Runtime の区間でプロセスを起動した: {args}"
        return real_popen(*args, **kwargs)

    async def create_subprocess_exec(*args, **kwargs):
        assert not in_runtime, f"ONNX Runtime の区間でプロセスを起動した: {args}"
        return await real_exec(*args, **kwargs)

    monkeypatch.setitem(st.file_transcription._RUNTIMES, "onnxruntime", dataclasses.replace(runtime, run=watched))
    monkeypatch.setattr(sp, "Popen", popen)
    monkeypatch.setattr(aio, "create_subprocess_exec", create_subprocess_exec)
    audio = _audio(tmp_path / "20261113-125000" / "audio.wav")

    result, runlog = await _transcribe(tmp_path, audio)

    assert result.complete and len(fake.runs) == 3
    assert marks_seen == [[f"{i}.onnxruntime_haas-ja-v1.5-int8.started"] for i in INTERVALS], "試す間は印がある"
    assert not list(_work(audio).glob("*.started"))
    assert {i["child_usage_source"] for i in _named(_events(runlog), "file_transcription_interval_done")} == {
        "in_process_process_time"
    }


@pytest.mark.asyncio
async def test_load_error_requires_setup_and_is_not_retried(tmp_path, monkeypatch):
    """AC-9: 読み込めない（例外）→ doggies は落ちず、理由が残り、準備が必要なままにする。読み直さない。 # [LOGIC]"""
    fake = FakeOnnx(load_error=ModelLoadError("onnx load error (status 4)"))
    install(monkeypatch, fake)
    _plan(monkeypatch, tcpp(), NEXT)
    cli = _next(monkeypatch)
    audio = _audio(tmp_path / "20261113-130000" / "audio.wav")

    result, runlog = await _transcribe(tmp_path, audio)

    assert not result.complete and cli == []
    assert len(fake.loads) == 1, "読み込みの失敗を覚え、区間ごとに読み直さない"
    events = _events(runlog)
    failed = [f for f in _named(events, "file_transcription_failed") if f.get("engine") == "onnxruntime"]
    assert [(f["phase"], f["error_type"]) for f in failed] == [("load", "ModelLoadError")] * 3
    assert "error" not in failed[0]
    assert not _named(events, "file_transcription_runtime_loaded")
    assert not list(_work(audio).glob("*.started"))


@pytest.mark.asyncio
async def test_audio_other_than_16bit_requires_conversion(tmp_path, monkeypatch):
    """AC-9: 16 bit でない音声は読み込みもせず、理由を残して次の手段へ（16 bit なら直して渡す。#3215）。 # [LOGIC]"""
    fake = FakeOnnx()
    install(monkeypatch, fake)
    _plan(monkeypatch, tcpp(), NEXT)
    cli = _next(monkeypatch)
    audio = tmp_path / "20261113-131000" / "audio.wav"
    audio.parent.mkdir(parents=True)
    with wave.open(str(audio), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(3)
        out.setframerate(16_000)
        out.writeframes(b"\x00\x10\x00" * 16_000)

    result, runlog = await _transcribe(tmp_path, audio)

    assert not result.complete and cli == [] and fake.loads == []


@pytest.mark.asyncio
async def test_whole_file_path_marks_and_skips_like_an_interval(tmp_path, monkeypatch):
    """WAV でない音声（区間に切らずに 1 回で渡す経路）でも、残った印の手段を飛ばす。 # [LOGIC]"""
    fake = FakeOnnx()
    install(monkeypatch, fake)
    _plan(monkeypatch, tcpp(), NEXT)
    cli = _next(monkeypatch)
    audio = tmp_path / "20261113-132000" / "audio.wav"
    audio.parent.mkdir()
    audio.write_bytes(b"not a wav")
    work = audio.parent / "transcription" / st._identity(audio, st.file_transcription.plan("ja"))
    work.mkdir(parents=True)
    (work / "whole.onnxruntime_haas-ja-v1.5-int8.started").write_text(
        json.dumps({"recognizer": "onnxruntime:haas-ja-v1.5-int8"}), encoding="utf-8"
    )

    result, runlog = await _transcribe(tmp_path, audio)

    assert result.complete and cli == ["audio"] and fake.loads == []
    assert not list(work.glob("*.started"))
    assert _named(_events(runlog), "file_transcription_unfinished")[0]["interval"] == "whole"


@pytest.mark.asyncio
@pytest.mark.parametrize("wav", [True, False])
async def test_reused_interval_clears_a_mark_left_after_its_result_was_saved(tmp_path, monkeypatch, wav):
    """結果を保存した直後、印を消す前に止められた区間: 結果を使い回し、残っていた印を消す。 # [LOGIC]

    消さないと、以後の実行のたびに ``file_transcription_unfinished`` が出続ける。
    """
    fake = FakeOnnx()
    install(monkeypatch, fake)
    _plan(monkeypatch, tcpp(), NEXT)
    cli = _next(monkeypatch)
    audio = tmp_path / "20261113-133000" / "audio.wav"
    if wav:
        _audio(audio, seconds=1)
    else:
        audio.parent.mkdir()
        audio.write_bytes(b"not a wav")
    interval = "0-16000" if wav else "whole"
    work = audio.parent / "transcription" / st._identity(audio, st.file_transcription.plan("ja"))
    work.mkdir(parents=True)
    (work / (f"{interval}.txt" if wav else "whole.txt")).write_text("保存済みの結果", encoding="utf-8")
    mark = work / f"{interval}.onnxruntime_haas-ja-v1.5-int8.started"
    mark.write_text(json.dumps({"recognizer": "onnxruntime:haas-ja-v1.5-int8"}), encoding="utf-8")

    result, runlog = await _transcribe(tmp_path, audio)

    assert result.complete and "保存済みの結果" in result.text
    assert cli == [] and fake.runs == [], "結果を使い回し、認識し直さない"
    assert not mark.exists()
    (unfinished,) = _named(_events(runlog), "file_transcription_unfinished")
    assert unfinished["decision"] == "result_saved"

    _, again = await _transcribe(tmp_path, audio)
    assert not _named(_events(again), "file_transcription_unfinished"), "次の実行では印の記録が出ない"


def _stereo_48k(path: Path, *, seconds: int = 3) -> Path:
    """48 kHz・ステレオ・16 bit の録音（外で録った録音。#3215）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as out:
        out.setnchannels(2)
        out.setsampwidth(2)
        out.setframerate(48_000)
        out.writeframes(array("h", [1000, -500] * (48_000 * seconds)).tobytes())
    return path


@pytest.mark.asyncio
async def test_48khz_stereo_is_converted_and_transcribed_without_falling_back(tmp_path, monkeypatch):
    """#3215 AC-1・AC-3: 48 kHz・ステレオは 16 kHz・mono に直して渡し、次の手段に回らない。 # [LOGIC]"""
    fake = FakeOnnx()
    install(monkeypatch, fake)
    _plan(monkeypatch, tcpp(), NEXT)
    cli = _next(monkeypatch)
    audio = _stereo_48k(tmp_path / "20261114-100000" / "audio.wav")

    result, runlog = await _transcribe(tmp_path, audio)

    assert result.complete and cli == []
    assert [len(pcm) for pcm in fake.pcms] == [16_000] * 3, "区間ごとに 16 kHz・mono の長さで渡す"
    assert sorted(p.name for p in _work(audio).iterdir() if p.suffix == ".txt" and "-" in p.stem) == [
        "0-48000.txt",
        "48000-96000.txt",
        "96000-144000.txt",
    ], "区間の名前は元の録音の標本の位置のまま"
    done = [p for p in _named(_events(runlog), "file_transcription_done") if p["engine"] == "onnxruntime"]
    assert len(done) == 3
    for payload in done:
        converted = payload["converted_from"]
        assert (converted["rate"], converted["channels"]) == (48_000, 2) and converted["ms"] >= 0


@pytest.mark.asyncio
async def test_16khz_mono_is_passed_as_before(tmp_path, monkeypatch):
    """#3215 AC-4: 16 kHz・mono・16 bit の録音は今と同じ PCM を渡し、直したことは残らない（null）。 # [LOGIC]"""
    import numpy as np

    fake = FakeOnnx()
    install(monkeypatch, fake)
    _plan(monkeypatch, tcpp(), NEXT)
    _next(monkeypatch)
    audio = _audio(tmp_path / "20261114-101000" / "audio.wav")

    _, runlog = await _transcribe(tmp_path, audio)

    expected = np.full(16_000, 1000 / 32768.0, dtype=np.float32)
    assert len(fake.pcms) == 3 and all(np.array_equal(pcm, expected) for pcm in fake.pcms)
    done = [p for p in _named(_events(runlog), "file_transcription_done") if p["engine"] == "onnxruntime"]
    assert [p["converted_from"] for p in done] == [None, None, None]


_QWEN_RETRY_CRASH = textwrap.dedent(
    """
    import asyncio, os, sys
    from pathlib import Path
    from doggies.models.transcription import Chunking, Plan, Purpose, Recognizer
    from doggies.services import shepherd_transcription as st, onnx_speech, speech_models
    from doggies.services.runlog import RunLog
    from tests.services._fake_onnx_speech import FakeOnnx
    fake = FakeOnnx(on_run=lambda n: os._exit(3) if n == int(sys.argv[3]) else None)
    onnx_speech.Loaded = fake.load
    st.file_transcription._onnx_speech_unready = lambda *_:None
    post = frozenset({Purpose.POST_MEETING})
    chunk = Chunking("fixed", 1)
    rows = (
        Recognizer("doggies-speech", None, None, post, chunk),
        Recognizer("onnxruntime", "haas-ja-v1.5-int8", frozenset({"ja"}), post, chunk,
                   resolved=speech_models.resolve_model("haas-ja-v1.5-int8")),
    )
    st.file_transcription.plan = lambda language, selected=None: Plan(Purpose.POST_MEETING, "ja", rows, (), ())
    st.metrics.running_transcribers = lambda: (0, "test")
    async def empty(*args, **kwargs): return ""
    st.file_transcription.speech_analyzer.transcribe_audio = empty
    with RunLog(cwd=Path(sys.argv[2]), dog="shepherd", run_kind="post-meeting"):
        asyncio.run(st.transcribe_session_audio(Path(sys.argv[1])))
    """
)


def _qwen_crash(audio: Path, project: Path, number: int) -> None:
    result = subprocess.run(
        [sys.executable, "-c", _QWEN_RETRY_CRASH, str(audio), str(project), str(number)],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 3, result.stderr


def _empty_speech(monkeypatch) -> list[str]:
    calls: list[str] = []

    async def empty(path, locale="ja-JP", **kwargs):
        calls.append(path.stem)
        return ""

    monkeypatch.setattr(st.file_transcription.speech_analyzer, "transcribe_audio", empty)
    return calls


@pytest.mark.asyncio
async def test_failed_alternative_releases_only_skipped_mark_for_next_run(tmp_path, monkeypatch):
    """#3292 AC-1/3: native強制終了の印→代替空→解除→次回成功。成功済み区間は再利用。"""
    qwen = dataclasses.replace(tcpp(), model="haas-ja-v1.5-int8")
    audio = _audio(tmp_path / "20261117-120000" / "audio.wav")
    _qwen_crash(audio, tmp_path, 2)
    _plan(monkeypatch, NEXT, qwen)
    fake = FakeOnnx()
    install(monkeypatch, fake)
    speech = _empty_speech(monkeypatch)
    work = _work(audio)
    mark = st._mark_path(work, "16000-32000", qwen)
    assert mark.exists()
    other = st._mark_path(work, "outside", qwen)
    other.write_text("{}")
    unknown = work / "16000-32000.unknown.started"
    unknown.write_text("{}")

    failed, runlog = await _transcribe(tmp_path, audio)
    assert not failed.complete and not mark.exists()
    assert other.exists() and unknown.exists()
    assert len(fake.runs) == 1, "その実行では3区間目だけ。失敗した2区間目は再試行しない"
    decisions = _named(_events(runlog), "file_transcription_unfinished")
    assert any(p["decision"] == "retry_enabled" and p["interval"] == "16000-32000" for p in decisions)
    assert "飛ばした印を解除した。次の実行で通常の順位で試す" in doctor_facts.render(
        tmp_path, limit=1, applog=None, repo=None
    )
    speech.clear()
    done, again = await _transcribe(tmp_path, audio)
    assert done.complete and len(fake.runs) == 2
    assert speech == ["16000-32000"]
    assert len(_named(_events(again), "file_transcription_resumed")) == 2
    assert other.exists(), "別区間の印は削除しない"


@pytest.mark.asyncio
async def test_persistent_native_crash_alternates_with_failed_alternative(tmp_path, monkeypatch):
    """#3292 AC-2: 強制終了→Qwenを飛ばして失敗・解除→次回強制終了。同一実行のループなし。"""
    qwen = dataclasses.replace(tcpp(), model="haas-ja-v1.5-int8")
    audio = _audio(tmp_path / "20261117-121000" / "audio.wav", seconds=1)
    _qwen_crash(audio, tmp_path, 1)
    work = _work(audio)
    mark = st._mark_path(work, "0-16000", qwen)
    assert mark.exists()
    _plan(monkeypatch, NEXT, qwen)
    fake = FakeOnnx()
    install(monkeypatch, fake)
    calls = _empty_speech(monkeypatch)
    failed, _ = await _transcribe(tmp_path, audio)
    assert not failed.complete and calls == ["0-16000"] and fake.runs == []
    assert not mark.exists()
    _qwen_crash(audio, tmp_path, 1)
    assert mark.exists()


def test_retry_mark_clear_failure_is_logged_without_claiming_release(tmp_path, monkeypatch):
    """#3292: 削除が拒否されたら既存の失敗記録へ残し、解除済みと記録しない。"""
    qwen = dataclasses.replace(tcpp(), model="haas-ja-v1.5-int8")
    plan = Plan(Purpose.POST_MEETING, "ja", (NEXT, qwen), (), ())
    mark = st._mark_path(tmp_path, "0-16000", qwen)
    mark.write_text("{}")
    unlink = Path.unlink

    def deny(path, *args, **kwargs):
        if path == mark:
            raise PermissionError("fixture")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", deny)
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="post-meeting") as runlog:
        st._release_skipped_marks(tmp_path, "0-16000", plan, [qwen.id], "fixture")
    assert mark.exists()
    assert _named(_events(runlog), "file_transcription_mark_failed")[0]["action"] == "clear"
    assert not _named(_events(runlog), "file_transcription_unfinished")
