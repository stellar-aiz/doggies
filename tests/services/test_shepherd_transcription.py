"""全文転写の中断再開・入力同一性・既存稿保全。"""

import asyncio
import wave

import pytest

from doggies.services import shepherd_transcription as st
from doggies.models.transcription import FileRun


def _use(monkeypatch, transcribe, *, fixed_chunks=True):
    """区間の転写を差し替える。本文（str / None）を返す偽物は ONNX Runtime の結果として包む。"""

    async def run_file(audio, language="ja", *, recognizers=None, **_):
        result = await transcribe(audio)
        return result if isinstance(result, FileRun) else FileRun(result, "onnxruntime")

    monkeypatch.setattr(st.file_transcription, "run_file", run_file)
    if fixed_chunks and st.file_transcription.plan.__module__ == st.file_transcription.__name__:
        # 中断再開の試験は従来の固定20秒を使う。言語別の切り方は別途確認する。
        import dataclasses

        original = st.file_transcription.plan

        def fixed(language, selected=None):
            plan = original(language, selected)
            return dataclasses.replace(
                plan, candidates=tuple(dataclasses.replace(r, chunking=FIXED_20) for r in plan.candidates)
            )

        from doggies.models.transcription import FIXED_20

        monkeypatch.setattr(st.file_transcription, "plan", fixed)


def _audio(path, frames=45):
    with wave.open(str(path), "wb") as out:
        out.setparams((1, 2, 1, 0, "NONE", "not compressed"))
        out.writeframes(b"\x01\x00" * frames)


@pytest.mark.asyncio
async def test_resume_reuses_only_completed_intervals(tmp_path, monkeypatch):
    audio = tmp_path / "audio.wav"
    _audio(audio)
    calls = []

    async def transcribe(chunk):
        calls.append(chunk.name)
        if len(calls) == 2:
            raise asyncio.CancelledError()
        return chunk.stem

    _use(monkeypatch, transcribe)
    with pytest.raises(asyncio.CancelledError):
        await st.transcribe_session_audio(audio)
    assert not (tmp_path / "transcript.txt").exists()
    result = await st.transcribe_session_audio(audio)
    assert result.complete
    assert result.text.splitlines() == ["0-20", "20-40", "40-45"]
    assert calls == ["0-20.wav", "20-40.wav", "20-40.wav", "40-45.wav"]
    assert (tmp_path / "transcript.txt").read_text(encoding="utf-8") == result.text
    _audio(audio, frames=46)
    await st.transcribe_session_audio(audio)
    assert calls[-3:] == ["0-20.wav", "20-40.wav", "40-46.wav"]


@pytest.mark.asyncio
async def test_partial_failure_preserves_previous_final(tmp_path, monkeypatch):
    audio = tmp_path / "audio.wav"
    _audio(audio)
    final = tmp_path / "transcript.txt"
    final.write_text("既存稿", encoding="utf-8")

    async def transcribe(chunk):
        return None if chunk.stem == "20-40" else chunk.stem

    _use(monkeypatch, transcribe)
    result = await st.transcribe_session_audio(audio)
    assert not result.complete
    assert result.text == "0-20\n40-45"
    assert final.read_text(encoding="utf-8") == "既存稿"

    async def retry(chunk):
        assert chunk.stem == "20-40"
        return "再試行の発言"

    _use(monkeypatch, retry)
    result = await st.transcribe_session_audio(audio)
    assert result.complete
    assert result.text == "0-20\n再試行の発言\n40-45"
    assert [p.read_text(encoding="utf-8") for p in (tmp_path / "transcripts").glob("*.txt")] == ["既存稿"]


@pytest.mark.asyncio
async def test_changed_recognition_settings_do_not_reuse(tmp_path, monkeypatch):
    audio = tmp_path / "audio.wav"
    _audio(audio, frames=1)
    calls = []

    async def transcribe(chunk):
        calls.append(chunk)
        return "発言"

    _use(monkeypatch, transcribe)
    await st.transcribe_session_audio(audio)
    monkeypatch.setattr(st, "_identity", lambda *_: "different-model")
    await st.transcribe_session_audio(audio)
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_partial_capture_is_identified_in_final_transcript(tmp_path, monkeypatch):
    import json

    audio = tmp_path / "audio.wav"
    _audio(audio, frames=1)
    (tmp_path / "audio-capture.json").write_text(
        json.dumps({"remote": {"started_at": None, "incomplete": True}}), encoding="utf-8"
    )

    async def transcribe(chunk):
        return "取得できた発言"

    _use(monkeypatch, transcribe)
    result = await st.transcribe_session_audio(audio)
    assert result.complete
    assert "remote の音声は未取得または不完全" in result.text
    assert "取得できた発言" in (tmp_path / "transcript.txt").read_text(encoding="utf-8")


def test_capture_gap_notice_names_missing_and_partial_sources(tmp_path):
    import json
    from datetime import datetime

    started = datetime(2026, 10, 19, 14, 37, 18).timestamp()
    (tmp_path / "audio-capture.json").write_text(
        json.dumps(
            {
                "onsite": {"started_at": started, "ended_at": started + 600, "frames": 600 * 48000, "incomplete": True},
                "remote": {"started_at": None, "ended_at": None, "frames": 0, "incomplete": True},
            }
        ),
        encoding="utf-8",
    )
    notice = st.capture_gap_notice(tmp_path)
    assert notice.startswith("【録音の制約】")
    assert "マイク: 一部欠落（取得できたのは 14:37:18〜14:47:18 の 600 秒）" in notice
    assert "PC音声: 取得できず（0 秒）" in notice


def test_capture_gap_notice_is_empty_without_metadata_or_gaps(tmp_path):
    assert st.capture_gap_notice(tmp_path) == ""
    (tmp_path / "audio-capture.json").write_text("{broken", encoding="utf-8")
    assert st.capture_gap_notice(tmp_path) == ""


# --- 区間ごとの観測（#2954） -------------------------------------------------


def _events(runlog):
    import json

    return [json.loads(line) for line in runlog.events_path.read_text(encoding="utf-8").splitlines()]


_TIMINGS = {"mel_ms": 1.52, "encode_ms": 192.76, "decode_ms": 1.05}


def _fake_recognizer(fail_stems=()):
    """ONNX Runtime と同じ観測値（スレッド数・時間の内訳）を返す偽の転写。"""

    async def transcribe(chunk):
        text = None if chunk.stem in fail_stems else f"発言{chunk.stem}"
        return FileRun(text, "onnxruntime", threads=4, priority="below_normal", timings_ms=dict(_TIMINGS))

    return transcribe


@pytest.mark.asyncio
async def test_each_interval_records_time_load_and_breakdown(tmp_path, monkeypatch):
    from doggies.services.runlog import RunLog

    audio = tmp_path / "20261102-140000" / "audio.wav"
    audio.parent.mkdir()
    _audio(audio)
    _use(monkeypatch, _fake_recognizer(fail_stems={"20-40"}))
    progress = []
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="post-meeting") as runlog:
        result = await st.transcribe_session_audio(audio, progress=progress.append)
    assert not result.complete
    events = _events(runlog)
    started = next(e["payload"] for e in events if e["event"] == "file_transcription_started")
    assert started["intervals"] == 3 and started["audio_s"] == 45.0 and started["already_done"] == 0
    assert started["session"] == "20261102-140000"
    assert started["logical_processors"] and "physical_cores_source" in started
    done = [e["payload"] for e in events if e["event"] == "file_transcription_interval_done"]
    failed = [e["payload"] for e in events if e["event"] == "file_transcription_interval_failed"]
    assert [(d["start_frame"], d["end_frame"]) for d in done] == [(0, 20), (40, 45)]
    assert [(f["start_frame"], f["ok"]) for f in failed] == [(20, False)]
    first = done[0]
    assert first["ok"] is True and first["engine"] == "onnxruntime" and first["threads"] == 4
    assert first["priority"] == "below_normal" and first["audio_s"] == 20.0
    # 失敗した区間にも、実際に使ったスレッド数と優先度が残る（#2987 AC-4）
    assert failed[0]["threads"] == 4 and failed[0]["priority"] == "below_normal"
    assert first["mel_ms"] == 1.52 and first["encode_ms"] == 192.76 and first["decode_ms"] == 1.05
    for key in ("elapsed_s", "awake_elapsed_s", "slept_s", "clock", "other_transcribers", "unavailable"):
        assert key in first
    final = next(e["payload"] for e in events if e["event"] == "file_transcription_finalized")
    assert final["intervals"] == 3 and final["recognized"] == 2 and final["failed"] == 1 and final["reused"] == 0
    # 言語を渡さなければ既定の日本語で認識し、そのことが開始と終了の両方に残る（#3095 AC-4）
    assert started["language"] == "ja" and final["language"] == "ja"
    assert final["complete"] is False and final["elapsed_s"] >= 0 and "slept_s" in final
    # 開始時 + 区間ごと。最後は全区間を数える。
    assert [p["done"] for p in progress] == [0, 1, 2, 3]
    assert progress[-1]["total"] == 3 and progress[-1]["audio_position_s"] == 45.0
    assert progress[-1]["audio_total_s"] == 45.0 and progress[-1]["eta_s"] == 0


@pytest.mark.asyncio
async def test_sleep_shows_as_gap_between_wall_and_awake_clock(tmp_path, monkeypatch):
    from doggies.services.runlog import RunLog

    audio = tmp_path / "audio.wav"
    _audio(audio, frames=5)

    async def transcribe(chunk):
        await asyncio.sleep(0.05)
        return "発言"

    # スリープ中は進まない時計を止めておく = 区間の間ずっとスリープしていたのと同じ。
    monkeypatch.setattr(st.metrics, "awake_clock", lambda: (100.0, "fake"))
    _use(monkeypatch, transcribe)
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="post-meeting") as runlog:
        await st.transcribe_session_audio(audio)
    events = _events(runlog)
    done = next(e["payload"] for e in events if e["event"] == "file_transcription_interval_done")
    assert done["awake_elapsed_s"] == 0 and done["slept_s"] >= 0.04 and done["clock"] == "fake"
    final = next(e["payload"] for e in events if e["event"] == "file_transcription_finalized")
    assert final["slept_s"] >= 0.04


@pytest.mark.asyncio
async def test_resumed_intervals_are_counted_with_their_audio_length(tmp_path, monkeypatch):
    from doggies.services.runlog import RunLog

    audio = tmp_path / "audio.wav"
    _audio(audio)
    _use(monkeypatch, _fake_recognizer(fail_stems={"40-45"}))
    await st.transcribe_session_audio(audio)
    _use(monkeypatch, _fake_recognizer())
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="post-meeting") as runlog:
        result = await st.transcribe_session_audio(audio)
    assert result.complete
    events = _events(runlog)
    started = next(e["payload"] for e in events if e["event"] == "file_transcription_started")
    assert started["already_done"] == 2
    resumed = [e["payload"] for e in events if e["event"] == "file_transcription_resumed"]
    assert [r["audio_s"] for r in resumed] == [20.0, 20.0]
    final = next(e["payload"] for e in events if e["event"] == "file_transcription_finalized")
    assert (final["reused"], final["recognized"], final["failed"]) == (2, 1, 0)


def _haas_row(post):
    from doggies.models.transcription import FIXED_20, Recognizer
    from doggies.services import speech_models

    model_id = "haas-ja-v1.5-int8"
    return Recognizer(
        "onnxruntime", model_id, frozenset({"ja"}), post, FIXED_20, resolved=speech_models.resolve_model(model_id)
    )


def _fixed_row_plan(*rows, unready=()):
    from doggies.models.transcription import Plan, Purpose, Unready

    missing = tuple((rec, Unready("テストでそろっていないことにした", False)) for rec in unready)
    return Plan(Purpose.POST_MEETING, "ja", tuple(rows), missing, ())


@pytest.mark.asyncio
async def test_model_is_fixed_when_transcription_starts(tmp_path, monkeypatch):
    """#2993-AC-3/AC-4: 録音 1 本の手段は始めた時点で決め、記録にそのモデルを残す。 # [LOGIC]

    #3217 AC-1: 先頭の行（OS 内蔵の認識）が使えない PC では、記録するモデルは実際に区間を処理した行のモデル。
    """
    from doggies.models.transcription import FIXED_20, Purpose, Recognizer
    from doggies.services.runlog import RunLog

    post = frozenset({Purpose.POST_MEETING})
    speech = Recognizer("doggies-speech", None, None, post, FIXED_20)
    haas = _haas_row(post)
    plans = iter([_fixed_row_plan(speech, haas, unready=(speech,))])
    monkeypatch.setattr(
        st.file_transcription, "plan", lambda language, selected=None: next(plans)
    )  # 2 回目を読めば落ちる
    used: list[list[str]] = []

    async def run_file(audio, language="ja", *, recognizers, **_):
        used.append([rec.id for rec in recognizers])
        return FileRun(f"発言{audio.stem}", "onnxruntime", model="haas-ja-v1.5-int8")

    monkeypatch.setattr(st.file_transcription, "run_file", run_file)

    audio = tmp_path / "20261105-100000" / "audio.wav"
    audio.parent.mkdir()
    _audio(audio)
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="post-meeting") as runlog:
        assert (await st.transcribe_session_audio(audio)).complete
    events = _events(runlog)
    assert used == [[speech.id, haas.id]] * 3
    recognizers = next(e["payload"] for e in events if e["event"] == "file_transcription_recognizers")
    started = next(e["payload"] for e in events if e["event"] == "file_transcription_started")
    finalized = next(e["payload"] for e in events if e["event"] == "file_transcription_finalized")
    assert recognizers["chosen"] == haas.id and recognizers["model"] == "haas-ja-v1.5-int8"
    for payload in (started, finalized):
        assert payload["model"] == "haas-ja-v1.5-int8" and payload["model_file"] == "haas-ja-v1.5-int8/encoder.onnx"
    done = [e["payload"]["model"] for e in events if e["event"] == "file_transcription_interval_done"]
    assert done == ["haas-ja-v1.5-int8"] * 3


@pytest.mark.asyncio
async def test_os_speech_chosen_records_no_model_and_doctor_renders_it(tmp_path, monkeypatch):
    """#3217: OS 内蔵の認識が代表の行なら ``model``・``model_file`` は ``null``。doctor も読める。 # [LOGIC]"""
    from doggies.commands.shepherd import doctor_facts
    from doggies.models.transcription import FIXED_20, Purpose, Recognizer
    from doggies.services.runlog import RunLog

    post = frozenset({Purpose.POST_MEETING})
    speech = Recognizer("doggies-speech", None, None, post, FIXED_20)
    haas = _haas_row(post)
    monkeypatch.setattr(st.file_transcription, "plan", lambda language, selected=None: _fixed_row_plan(speech, haas))
    _use(monkeypatch, lambda chunk: _text(chunk.stem))
    audio = tmp_path / "20261105-110000" / "audio.wav"
    audio.parent.mkdir()
    _audio(audio)
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="post-meeting") as runlog:
        assert (await st.transcribe_session_audio(audio)).complete
    events = _events(runlog)
    for name in ("file_transcription_recognizers", "file_transcription_started", "file_transcription_finalized"):
        payload = next(e["payload"] for e in events if e["event"] == name)
        assert payload["model"] is None, name
    for name in ("file_transcription_started", "file_transcription_finalized"):
        assert next(e["payload"] for e in events if e["event"] == name)["model_file"] is None
    assert {e["payload"]["model"] for e in events if e["event"] == "file_transcription_interval_done"} == {None}
    report = doctor_facts.render(tmp_path, limit=1, applog=None, repo=None)
    assert "先頭 doggies-speech" in report
    assert "文字起こしのモデル: なし（モデルのファイルを持たない手段。OS 内蔵の認識）" in report


@pytest.mark.asyncio
async def test_interval_record_names_the_model_of_the_recognizer_that_processed_it(tmp_path, monkeypatch):
    """#3217: OS 内蔵の認識が代表の行で、1 区間だけ Haas-ja が処理した → その区間の記録は Haas-ja のモデル。

    開始・終了の記録は代表の行（``null``）のまま。doctor は両方を出す（どちらかに丸めない）。本物の
    ``file_transcription.run_file`` を通し、実行基盤の差し込みだけを偽物にする。 # [LOGIC]
    """
    import dataclasses

    from doggies.commands.shepherd import doctor_facts
    from doggies.models.transcription import FIXED_20, Purpose, Recognizer
    from doggies.services import file_transcription as ft
    from doggies.services.runlog import RunLog

    post = frozenset({Purpose.POST_MEETING})
    speech = Recognizer("doggies-speech", None, None, post, FIXED_20)
    haas = _haas_row(post)
    monkeypatch.setattr(ft, "plan", lambda language, selected=None: _fixed_row_plan(speech, haas))

    async def os_speech(path, locale="ja-JP", *, timeout=None):
        return None if path.stem == "20-40" else f"内蔵{path.stem}"  # 2 区間目だけ空 → 次の手段へ

    async def qwen_run(path, language, rec, held):
        return FileRun(f"qwen{path.stem}", "onnxruntime")

    monkeypatch.setattr(ft.speech_analyzer, "transcribe_audio", os_speech)
    monkeypatch.setitem(ft._RUNTIMES, "onnxruntime", dataclasses.replace(ft._RUNTIMES["onnxruntime"], run=qwen_run))
    audio = tmp_path / "20261105-120000" / "audio.wav"
    audio.parent.mkdir()
    _audio(audio)
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="post-meeting") as runlog:
        result = await st.transcribe_session_audio(audio)
    assert result.complete and result.text.splitlines() == ["内蔵0-20", "qwen20-40", "内蔵40-45"]
    events = _events(runlog)
    done = [e["payload"] for e in events if e["event"] == "file_transcription_interval_done"]
    assert [(d["engine"], d["model"]) for d in done] == [
        ("doggies-speech", None),
        ("onnxruntime", "haas-ja-v1.5-int8"),
        ("doggies-speech", None),
    ]
    started = next(e["payload"] for e in events if e["event"] == "file_transcription_started")
    assert started["model"] is None
    report = doctor_facts.render(tmp_path, limit=1, applog=None, repo=None)
    assert (
        "文字起こしのモデル: なし（モデルのファイルを持たない手段。OS 内蔵の認識）。"
        "予備の手段が処理した区間のモデル: haas-ja-v1.5-int8"
    ) in report


@pytest.mark.asyncio
async def test_recognition_reads_the_meeting_language_from_the_session(tmp_path, monkeypatch):
    """#3098-AC-2: 認識は、session の manifest に残した会議の言語で行う（呼び出し元は言語を渡さない）。 # [LOGIC]"""
    from doggies.services import shepherd_session_manifest
    from doggies.services.runlog import RunLog

    audio = tmp_path / "20261110-090011" / "audio.wav"
    audio.parent.mkdir()
    _audio(audio)
    shepherd_session_manifest.record_language(audio.parent, "en")
    languages = []

    async def run_file(audio, language="ja", *, recognizers=None, **_):
        languages.append(language)
        return FileRun("spoken", "onnxruntime")

    monkeypatch.setattr(st.file_transcription, "run_file", run_file)

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="post-meeting") as runlog:
        assert (await st.transcribe_session_audio(audio)).complete
    events = _events(runlog)
    assert set(languages) == {"en"}
    assert [e["payload"] for e in events if e["event"] == "session_language"] == [
        {"language": "en", "source": "manifest"}
    ]
    assert next(e["payload"] for e in events if e["event"] == "file_transcription_started")["language"] == "en"


def _gap_sources():
    return {"remote": {"started_at": None, "ended_at": None, "frames": 0, "incomplete": True}}


def test_capture_gaps_are_read_from_the_manifest(tmp_path):
    """#3100-AC-2: 欠けた音源は session の manifest（``sources``）から読む。 # [LOGIC]"""
    from doggies.services import shepherd_session_manifest

    shepherd_session_manifest.update(tmp_path, sources=_gap_sources())
    assert not (tmp_path / "audio-capture.json").exists()
    assert st.capture_gap_notice(tmp_path) == (
        "【録音の制約】PC音声: 取得できず（0 秒）。欠けた音源の発言は議事録に含まれていません。"
    )


def test_old_sessions_read_capture_gaps_from_the_legacy_file_and_say_so(tmp_path):
    """#3100-AC-7: manifest より前の録音は旧ファイルから同じ結果になり、旧ファイルを読んだことが残る。 # [LOGIC]"""
    import json

    from doggies.services import shepherd_session_manifest
    from doggies.services.runlog import RunLog

    manifest_dir, legacy_dir = tmp_path / "new", tmp_path / "old"
    manifest_dir.mkdir()
    legacy_dir.mkdir()
    shepherd_session_manifest.update(manifest_dir, sources=_gap_sources())
    legacy = legacy_dir / "audio-capture.json"
    legacy.write_text(json.dumps(_gap_sources()), encoding="utf-8")
    before = legacy.read_bytes()
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="post-meeting") as runlog:
        assert st.capture_gap_notice(legacy_dir) == st.capture_gap_notice(manifest_dir) != ""
    events = [e["payload"] for e in _events(runlog) if e["event"] == "session_record_legacy"]
    assert events == [{"section": "sources", "file": "audio-capture.json"}]
    # 旧ファイルは書き換えず、manifest も作らない
    assert legacy.read_bytes() == before and not (legacy_dir / "manifest.json").exists()


def test_sources_are_written_beside_the_meeting_language(tmp_path):
    """#3100-AC-8: 音源の状態を書いても、会議の言語の節は消えない。 # [LOGIC]"""
    from doggies.services import shepherd_session_manifest

    shepherd_session_manifest.record_language(tmp_path, "en")
    shepherd_session_manifest.update(tmp_path, sources=_gap_sources())
    assert shepherd_session_manifest.read(tmp_path) == {"schema": 1, "language": "en", "sources": _gap_sources()}
    assert shepherd_session_manifest.session_language(tmp_path) == ("en", None)


# --- 手段の表（#3169） --------------------------------------------------------


def _identity_before_3176(audio, plan):
    """#3176・#3217 より前の ``_identity`` の式（``model`` は候補のうちモデルを持つ先頭）。比較用。"""
    import hashlib
    import json

    model = "qwen3-asr-0.6b"
    paths = [path for rec in plan.candidates for path in st.file_transcription.required_paths(rec)]
    resources = []
    for path in paths:
        if path is not None and path.is_file():
            stat = path.stat()
            resources.append((str(path), stat.st_size, stat.st_mtime_ns))
    spec = {
        "schema": 1,
        "audio": st._hash_file(audio),
        "language": plan.language,
        "chunk_seconds": plan.chunking.seconds,
        "model": model,
        "resources": resources,
    }
    if plan.chunking.kind != "fixed":
        spec["chunking"] = {"kind": plan.chunking.kind, "seconds": plan.chunking.seconds, "rule": st.QUIET_RULE}
    return hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()


def _resources(monkeypatch, tmp_path, *, speech: bool, qwen: bool):
    """doggies-speech と Haas-ja のモデルの有無を作る（実在するものだけが identity に入る）。"""
    from doggies.models import transcription as transcription_models
    from doggies.services import speech_analyzer, onnx_speech

    bins = tmp_path / "bin"
    bins.mkdir(exist_ok=True)
    speech_bin = bins / "doggies-speech"
    if speech:
        speech_bin.write_bytes(b"bin")
    monkeypatch.setattr(speech_analyzer, "find_binary", lambda: speech_bin if speech else None)
    monkeypatch.setattr(speech_analyzer, "is_available", lambda: speech)
    monkeypatch.setattr(onnx_speech, "installed", lambda: True)
    monkeypatch.setattr(transcription_models, "model_dir", lambda: tmp_path / "models")
    if qwen:
        monkeypatch.setattr(transcription_models, "model_state", lambda *args: transcription_models.ModelState.READY)


@pytest.mark.parametrize("speech", [True, False])
def test_identity_follows_the_representative_row(tmp_path, monkeypatch, speech):
    """#3217: 照合値の ``model`` は区間の切り方と同じ行から決まり、変更前の式と値が変わる。 # [LOGIC]"""
    _resources(monkeypatch, tmp_path, speech=speech, qwen=True)
    audio = tmp_path / "audio.wav"
    _audio(audio)
    plan = st.file_transcription.plan("ja")
    assert plan.chosen and plan.chosen.runtime == "onnxruntime"
    assert plan.model == "haas-ja-v1.5-int8"
    assert st._identity(audio, plan) != _identity_before_3176(audio, plan)


@pytest.mark.asyncio
async def test_session_started_before_this_change_is_redone_once_without_mixing(tmp_path, monkeypatch):
    """#3217 AC-2: 変更前の照合値で途中まで処理した録音を再実行 → 途中結果を取り違えず、全区間をやり直す。

    抜けも重複も無く、変更前の途中結果のフォルダには触らない。 # [LOGIC]
    """
    from doggies.services.runlog import RunLog

    _resources(monkeypatch, tmp_path, speech=True, qwen=True)
    audio = tmp_path / "20261113-100000" / "audio.wav"
    audio.parent.mkdir()
    _audio(audio)
    old = audio.parent / "transcription" / _identity_before_3176(audio, st.file_transcription.plan("ja"))
    old.mkdir(parents=True)
    (old / "0-20.txt").write_text("変更前に済んだ区間", encoding="utf-8")
    calls = []

    async def transcribe(chunk):
        calls.append(chunk.stem)
        return chunk.stem

    _use(monkeypatch, transcribe)
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="post-meeting") as runlog:
        result = await st.transcribe_session_audio(audio)
    assert result.complete and result.text.splitlines() == ["0-20", "20-40", "40-45"]
    assert calls == ["0-20", "20-40", "40-45"]
    events = _events(runlog)
    started = next(e["payload"] for e in events if e["event"] == "file_transcription_started")
    final = next(e["payload"] for e in events if e["event"] == "file_transcription_finalized")
    assert started["already_done"] == 0 and (final["reused"], final["recognized"]) == (0, 3)
    assert started["identity"] != old.name
    assert (old / "0-20.txt").read_text(encoding="utf-8") == "変更前に済んだ区間"


@pytest.mark.asyncio
async def test_recognizers_are_recorded_with_what_was_left_out_and_why(tmp_path, monkeypatch):
    """AC-4: 会議後の文字起こしの開始時に、試す手段と、そろっていない手段とその理由を残す。 # [LOGIC]"""
    from doggies.services.runlog import RunLog

    _resources(monkeypatch, tmp_path, speech=False, qwen=False)
    audio = tmp_path / "20261113-110000" / "audio.wav"
    audio.parent.mkdir()
    _audio(audio, frames=1)
    _use(monkeypatch, _fake_recognizer(), fixed_chunks=False)
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="post-meeting") as runlog:
        await st.transcribe_session_audio(audio)
    events = _events(runlog)
    names = [e["event"] for e in events]
    assert names.index("session_language") < names.index("file_transcription_recognizers")
    assert names.index("file_transcription_recognizers") < names.index("file_transcription_started")
    payload = next(e["payload"] for e in events if e["event"] == "file_transcription_recognizers")
    assert payload["purpose"] == "post_meeting" and payload["language"] == "ja"
    assert payload["candidates"] == ["onnxruntime:haas-ja-v1.5-int8", "doggies-speech"]
    # 1 つもそろっていない（Haas-ja のモデルは未取得。#3172 AC-3）。代表の行は候補の先頭（#3217）。
    assert payload["chosen"] is None and payload["model"] == "haas-ja-v1.5-int8"
    assert (payload["chunking"], payload["chunk_seconds"]) == ("snap_to_silence", 25)
    assert [(u["id"], u["fetchable"]) for u in payload["unready"]] == [
        ("onnxruntime:haas-ja-v1.5-int8", True),
        ("doggies-speech", False),
    ]
    assert "doggies deps ensure --stt-models" in payload["unready"][0]["reason"]
    assert len(payload["dropped"]) == 1 and "requested" not in payload


# ---- #3175: 切る位置をいちばん静かな所に寄せる切り方 ----------------------------------------


def _snap_plan(seconds=4):
    """そろっている先頭の行が、静かな所に寄せる（上限 ``seconds`` 秒）計画。

    音声は 1 Hz なので 1 秒 = 1 標本 = 1 枠。
    """
    from doggies.models.transcription import Chunking, Plan, Purpose, Recognizer

    post = frozenset({Purpose.POST_MEETING})
    row = Recognizer("onnxruntime", "haas-ja-v1.5-int8", frozenset({"ja"}), post, Chunking("snap_to_silence", seconds))
    return Plan(Purpose.POST_MEETING, "ja", (row,), (), ())


def _fixed_plan():
    from doggies.models.transcription import FIXED_20, Plan, Purpose, Recognizer

    row = Recognizer("onnxruntime", "haas-ja-v1.5-int8", frozenset({"ja"}), frozenset({Purpose.POST_MEETING}), FIXED_20)
    return Plan(Purpose.POST_MEETING, "ja", (row,), (), ())


def _use_plan(monkeypatch, plan):
    monkeypatch.setattr(st.file_transcription, "plan", lambda language, selected=None: plan)


def _samples(path, values, *, width=2):
    """1 Hz・mono の WAV に ``values`` をそのまま書く。"""
    import array

    with wave.open(str(path), "wb") as out:
        out.setparams((1, width, 1, 0, "NONE", "not compressed"))
        out.writeframes(array.array("h", values).tobytes() if width == 2 else bytes(values))


async def _text(stem):
    return stem


#: 40 標本。10・20・30 番目の前後が静か（上限 4 秒では使い切れない長さの録音で、静かな所が何度も現れる）。
_VALUES = [
    50 if i % 10 in (9, 0, 1) else 20000 for i in range(40)
]  # 静かな所も 0 にしない（デジタル無音の区間は本文が空になる）


@pytest.mark.asyncio
async def test_snapped_bounds_cover_the_recording_and_are_recorded(tmp_path, monkeypatch):
    """AC-2・AC-6: 区間が録音の全体を覆い、上限以内で、区間の数・長さ・決めた時間が RunLog に残る。 # [LOGIC]"""
    from doggies.services.runlog import RunLog

    audio = tmp_path / "audio.wav"
    _samples(audio, _VALUES)
    _use_plan(monkeypatch, _snap_plan())
    _use(monkeypatch, lambda chunk: _text(chunk.stem))
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="post-meeting") as runlog:
        result = await st.transcribe_session_audio(audio)
    assert result.complete
    bounds = [tuple(map(int, stem.split("-"))) for stem in result.text.splitlines()]
    assert bounds[0][0] == 0 and bounds[-1][1] == 40
    assert all(a[1] == b[0] for a, b in zip(bounds, bounds[1:], strict=False))
    assert all(0 < end - start <= 4 for start, end in bounds)
    events = _events(runlog)
    names = [e["event"] for e in events]
    assert names.index("file_transcription_recognizers") < names.index("file_transcription_bounds")
    assert names.index("file_transcription_bounds") < names.index("file_transcription_started")
    payload = next(e["payload"] for e in events if e["event"] == "file_transcription_bounds")
    assert (payload["chunking"], payload["max_seconds"], payload["intervals"]) == ("snap_to_silence", 4, len(bounds))
    assert (payload["measured"], payload["frame_samples"], payload["loudness_frames"]) == ("loudness", 1, 40)
    assert payload["length_s"]["max"] <= 4 and payload["decide_s"] >= 0
    recognizers = next(e["payload"] for e in events if e["event"] == "file_transcription_recognizers")
    assert (recognizers["chunking"], recognizers["chunk_seconds"]) == ("snap_to_silence", 4)


@pytest.mark.asyncio
async def test_resume_decides_the_same_bounds_and_reuses_finished_intervals(tmp_path, monkeypatch):
    """AC-5: 途中で止めて再実行 → 同じ境界が決まり、済んだ区間を使い回し、抜け・重複が無い。 # [LOGIC]"""
    from doggies.services.runlog import RunLog

    audio = tmp_path / "audio.wav"
    _samples(audio, _VALUES)
    _use_plan(monkeypatch, _snap_plan())
    calls = []

    async def stop_on_third(chunk):
        calls.append(chunk.stem)
        if len(calls) == 3:
            raise asyncio.CancelledError()
        return chunk.stem

    _use(monkeypatch, stop_on_third)
    with pytest.raises(asyncio.CancelledError):
        await st.transcribe_session_audio(audio)
    _use(monkeypatch, lambda chunk: _text(chunk.stem))
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="post-meeting") as runlog:
        result = await st.transcribe_session_audio(audio)
    stems = result.text.splitlines()
    assert result.complete and stems[:2] == calls[:2] and len(stems) == len(set(stems))
    assert [int(s.split("-")[0]) for s in stems[1:]] == [int(s.split("-")[1]) for s in stems[:-1]]
    resumed = [e["payload"] for e in _events(runlog) if e["event"] == "file_transcription_resumed"]
    assert [f"{r['start_frame']}-{r['end_frame']}" for r in resumed] == calls[:2]
    assert not list((tmp_path / "transcription").glob("*/bounds*"))  # 境界は保存しない


@pytest.mark.asyncio
async def test_non_16bit_audio_cuts_at_the_cap_and_says_so(tmp_path, monkeypatch):
    """16 bit でない WAV → 音の大きさを測らず上限で切って続け、warn で残す。 # [LOGIC]"""
    from doggies.services.runlog import RunLog

    audio = tmp_path / "audio.wav"
    _samples(audio, [128] * 10, width=1)
    _use_plan(monkeypatch, _snap_plan())
    _use(monkeypatch, lambda chunk: _text(chunk.stem))
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="post-meeting") as runlog:
        result = await st.transcribe_session_audio(audio)
    assert result.text.splitlines() == ["0-4", "4-8", "8-10"]
    event = next(e for e in _events(runlog) if e["event"] == "file_transcription_bounds")
    assert event["level"] == "warn"
    assert (event["payload"]["measured"], event["payload"]["sample_width"]) == ("unsupported_sample_width", 1)


@pytest.mark.asyncio
@pytest.mark.parametrize(("frames", "expected"), [(0, []), (4, ["0-4"])])
async def test_short_or_empty_recordings_are_not_measured(tmp_path, monkeypatch, frames, expected):
    """修正提案 6: 上限以下（長さ 0 を含む）の録音は、測らずに 0 個か 1 個の区間にする。 # [LOGIC]"""
    from doggies.services.runlog import RunLog

    audio = tmp_path / "audio.wav"
    _samples(audio, [1000] * frames)
    _use_plan(monkeypatch, _snap_plan())
    _use(monkeypatch, lambda chunk: _text(chunk.stem))
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="post-meeting") as runlog:
        result = await st.transcribe_session_audio(audio)
    assert result.text.splitlines() == expected
    payload = next(e["payload"] for e in _events(runlog) if e["event"] == "file_transcription_bounds")
    assert (payload["measured"], payload["intervals"]) == ("not_needed", len(expected))


@pytest.mark.asyncio
async def test_fixed_rows_keep_twenty_seconds(tmp_path, monkeypatch):
    """AC-7: 固定の行は 20 秒ごと。音の大きさは測らない。 # [LOGIC]"""
    from doggies.services.runlog import RunLog

    audio = tmp_path / "audio.wav"
    _audio(audio)
    _use_plan(monkeypatch, _fixed_plan())
    monkeypatch.setattr(st, "_loudness", lambda *a: pytest.fail("固定の行で音の大きさを測った"))
    _use(monkeypatch, lambda chunk: _text(chunk.stem))
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="post-meeting") as runlog:
        result = await st.transcribe_session_audio(audio)
    assert result.text.splitlines() == ["0-20", "20-40", "40-45"]
    payload = next(e["payload"] for e in _events(runlog) if e["event"] == "file_transcription_bounds")
    assert (payload["chunking"], payload["intervals"]) == ("fixed", 3) and "measured" not in payload


def test_fixed_and_snapped_rows_do_not_share_partial_results(tmp_path):
    """AC-4: 同じ録音でも、固定の行と静かな所に寄せる行は途中結果の置き場が違う。固定の行の値は変えない。 # [LOGIC]"""
    import hashlib
    import json

    audio = tmp_path / "audio.wav"
    _audio(audio)
    fixed, snapped = _fixed_plan(), _snap_plan(seconds=20)
    assert st._identity(audio, fixed) != st._identity(audio, snapped)
    spec = {
        "schema": 1,
        "audio": st._hash_file(audio),
        "language": "ja",
        "chunk_seconds": 20,
        "model": "haas-ja-v1.5-int8",
        "resources": [
            (str(p), p.stat().st_size, p.stat().st_mtime_ns)
            for p in st.file_transcription.required_paths(fixed.candidates[0])
            if p is not None and p.is_file()
        ],
    }
    assert st._identity(audio, fixed) == hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()


def test_identity_follows_the_rule_version(tmp_path, monkeypatch):
    """切る位置の規則の版を変えると、途中結果を使い回さない。 # [LOGIC]"""
    audio = tmp_path / "audio.wav"
    _audio(audio)
    plan = _snap_plan(seconds=20)
    before = st._identity(audio, plan)
    monkeypatch.setattr(st, "QUIET_RULE", "quietest-test-next")
    assert st._identity(audio, plan) != before


@pytest.mark.asyncio
async def test_loudness_failure_cuts_at_the_cap_and_says_why(tmp_path, monkeypatch):
    """音の大きさを測る途中で失敗 → 上限で切って最後まで進み、理由を warn で残す（全体を落とさない）。 # [LOGIC]"""
    from doggies.services.runlog import RunLog

    audio = tmp_path / "audio.wav"
    _samples(audio, [1000] * 10)
    _use_plan(monkeypatch, _snap_plan())

    def broken(source, frame):
        source.rewind()
        raise OSError("読み込みに失敗しました")

    monkeypatch.setattr(st, "_loudness", broken)
    _use(monkeypatch, lambda chunk: _text(chunk.stem))
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="post-meeting") as runlog:
        result = await st.transcribe_session_audio(audio)
    assert result.complete and result.text.splitlines() == ["0-4", "4-8", "8-10"]
    event = next(e for e in _events(runlog) if e["event"] == "file_transcription_bounds")
    assert event["level"] == "warn"
    payload = event["payload"]
    assert (payload["measured"], payload["error_type"], payload["error"]) == (
        "loudness_failed",
        "OSError",
        "読み込みに失敗しました",
    )


@pytest.mark.asyncio
async def test_interrupt_while_measuring_is_not_swallowed(tmp_path, monkeypatch):
    """``KeyboardInterrupt`` などは握らない。 # [LOGIC]"""
    audio = tmp_path / "audio.wav"
    _samples(audio, [1000] * 10)
    _use_plan(monkeypatch, _snap_plan())

    def interrupted(source, frame):
        raise KeyboardInterrupt

    monkeypatch.setattr(st, "_loudness", interrupted)
    _use(monkeypatch, lambda chunk: _text(chunk.stem))
    with pytest.raises(KeyboardInterrupt):
        await st.transcribe_session_audio(audio)
