"""確定済み音声だけが候補の採否を決めることと、拒否時の通常経路を検証する。"""

import json
import wave

import numpy as np
import pytest

from doggies.models.transcription import Plan, Purpose, RECOGNIZERS
from doggies.services import shepherd_session_manifest as manifest
from doggies.services import shepherd_transcription as transcription
from doggies.services import shepherd_transcription_candidates as candidates


@pytest.fixture
def recorded(tmp_path):
    pcm = (np.sin(np.arange(320000) * 0.1) * np.repeat(np.linspace(0.1, 1, 20), 16000) * 4000).astype("<i2").tobytes()
    for name in ("onsite", "remote", "audio"):
        with wave.open(str(tmp_path / f"{name}.wav"), "wb") as out:
            out.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            out.writeframes(pcm)
    timing = {
        name: {"started_at": 1000, "ended_at": 1020, "frames": 960000, "incomplete": False, "written_frames": 320000}
        for name in ("onsite", "remote")
    }
    plan = Plan(Purpose.POST_MEETING, "ja", (RECOGNIZERS[0],), (), ())
    assert plan.chosen is not None
    run_id = "a" * 32
    manifest.update(
        tmp_path,
        language="ja",
        sources=timing,
        delayed_transcription={"run_id": run_id, "reaped": True, "normal": True},
    )
    candidates.save(
        tmp_path,
        run_id,
        0,
        320000,
        pcm=pcm,
        text="決定事項です",
        signature=candidates.fingerprint(plan),
        sources=candidates.source_identity(tmp_path, timing),
        timing=timing,
        read_info={"origin": 1000, "ranges": [{"started_at": 1000, "first": 0, "last": 320000}] * 2},
        engine=plan.chosen.runtime,
        model=plan.model,
    )
    return tmp_path, pcm, plan, run_id


def test_accepts_only_final_interval_and_counts_reused_seconds(recorded):
    directory, pcm, plan, _ = recorded
    store = candidates.Candidates(directory, plan)
    assert store.match(0, 320000, pcm) == "決定事項です"
    assert store.reused_seconds == 20
    assert store.match(0, 319999, pcm[:-2]) is None


@pytest.mark.parametrize("normal", [True, False])
@pytest.mark.parametrize("change", ["unreaped", "run_id", "language", "corrupt", "source", "silence", "volume"])
def test_rejects_unproven_or_changed_candidate(recorded, change, normal):
    directory, pcm, plan, run_id = recorded
    info = {"run_id": run_id, "reaped": True, "normal": normal}
    if change in ("unreaped", "run_id"):
        info["run_id" if change == "run_id" else "reaped"] = "b" * 32 if change == "run_id" else False
    elif change == "language":
        plan = Plan(Purpose.POST_MEETING, "en", plan.candidates, (), ())
    elif change == "corrupt":
        (candidates.candidate_dir(directory, run_id) / "0-320000.json").write_text('{"partial":')
    elif change == "source":
        (directory / "onsite.wav").unlink()
    elif change == "silence":
        pcm = bytes(len(pcm))
    elif change == "volume":
        pcm = (np.frombuffer(pcm, dtype="<i2") // 2).astype("<i2").tobytes()
    manifest.update(directory, delayed_transcription=info)
    assert candidates.Candidates(directory, plan).match(0, 320000, pcm) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("normal", [True, False])
async def test_promotes_candidate_without_running_asr_and_resumes_checkpoint(recorded, monkeypatch, normal):
    directory, _, plan, run_id = recorded
    manifest.update(directory, delayed_transcription={"run_id": run_id, "reaped": True, "normal": normal})
    monkeypatch.setattr(transcription.file_transcription, "plan", lambda _, selected=None: plan)

    async def forbidden(*args, **kwargs):
        raise AssertionError("照合済みの区間を再認識した")

    monkeypatch.setattr(transcription, "_recognize", forbidden)
    result = await transcription.transcribe_session_audio(directory / "audio.wav")
    assert result.complete and "決定事項です" in result.text
    (candidates.candidate_dir(directory, run_id) / "0-320000.json").write_text(json.dumps({}))
    again = await transcription.transcribe_session_audio(directory / "audio.wav")
    assert again == result  # 既存の確定途中結果が優先される


@pytest.mark.parametrize("normal", [True, False])
@pytest.mark.parametrize(
    "field,value",
    [("timing", {"onsite": 1, "remote": None}), ("read_info", None), ("waveform", []), ("text", None), ("schema", 999)],
)
def test_malformed_complete_record_falls_back_without_raising(recorded, field, value, normal):
    directory, pcm, plan, run_id = recorded
    manifest.update(directory, delayed_transcription={"run_id": run_id, "reaped": True, "normal": normal})
    path = candidates.candidate_dir(directory, run_id) / "0-320000.json"
    row = json.loads(path.read_text(encoding="utf-8"))
    row[field] = value
    path.write_text(json.dumps(row), encoding="utf-8")
    assert candidates.Candidates(directory, plan).match(0, 320000, pcm) is None


def test_same_interval_with_shifted_loudness_is_not_reused(recorded):
    directory, pcm, plan, _ = recorded
    shifted = np.roll(np.frombuffer(pcm, dtype="<i2"), 10400)
    assert candidates.Candidates(directory, plan).match(0, 320000, shifted.tobytes()) is None
