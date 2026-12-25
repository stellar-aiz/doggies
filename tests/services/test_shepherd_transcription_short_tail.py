"""#3290: 最終境界の補正・規則更新で、異なる途中結果や先行候補を再利用しない。"""

import json
import wave

import numpy as np
import pytest

from doggies.commands.shepherd import doctor_facts
from doggies.models.transcription import (
    QUIET_RULE,
    RECOGNIZERS,
    SNAP_25,
    FileRun,
    Plan,
    Purpose,
    frame_loudness,
    quiet_frame_samples,
    quietest_bounds,
    quietest_cut,
    smooth_loudness,
)
from doggies.services import shepherd_session_manifest as manifest
from doggies.services import shepherd_transcription as transcription
from doggies.services import shepherd_transcription_candidates as candidates
from doggies.services.runlog import RunLog


def prepare(directory):
    frames = 800001
    pcm = np.full(frames, 1000, dtype="<i2").tobytes()
    for name in ("onsite", "remote", "audio"):
        with wave.open(str(directory / f"{name}.wav"), "wb") as out:
            out.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            out.writeframes(pcm)
    plan = Plan(Purpose.POST_MEETING, "ja", (RECOGNIZERS[0],), (), ())
    timing = {
        name: {
            "started_at": 1000,
            "ended_at": 1000 + frames / 16000,
            "frames": frames * 3,
            "incomplete": False,
            "written_frames": frames,
        }
        for name in ("onsite", "remote")
    }
    run_id = "a" * 32
    manifest.update(
        directory,
        language="ja",
        sources=timing,
        delayed_transcription={"run_id": run_id, "reaped": True, "normal": True},
    )
    loudness = frame_loudness(pcm, 1, quiet_frame_samples(16000))
    final = quietest_bounds(frames, 16000, SNAP_25, loudness)
    smoothed = smooth_loudness(loudness)
    # 先行処理が使う quietest_cut は最終の末尾長を知らない（規則は変更しない）。
    prefix, start = [], 0
    while frames - start > 400000:
        cut = quietest_cut(start, 16000, SNAP_25, smoothed)
        prefix.append((start, cut))
        start = cut
    assert prefix[0] == final[0] and prefix[-1] != final[-2]
    return pcm, plan, timing, run_id, prefix, final


def save_prefix(directory, pcm, plan, timing, run_id, prefix):
    for start, end in prefix:
        candidates.save(
            directory,
            run_id,
            start,
            end,
            pcm=pcm[start * 2 : end * 2],
            text="先行結果",
            signature=candidates.fingerprint(plan),
            sources=candidates.source_identity(directory, timing),
            timing=timing,
            read_info={"origin": 1000, "ranges": [{"started_at": 1000, "first": start, "last": end} for _ in timing]},
            engine="onnxruntime",
            model=plan.model,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("old_rule", [False, True])
async def test_final_intervals_only_reuse_matching_candidates_and_current_checkpoints(tmp_path, monkeypatch, old_rule):
    pcm, plan, timing, run_id, prefix, final = prepare(tmp_path)
    audio = tmp_path / "audio.wav"
    monkeypatch.setattr(transcription.file_transcription, "plan", lambda _, selected=None: plan)
    # 古い版の途中結果は、境界が同じ先頭部分でも使わない。
    with monkeypatch.context() as old:
        old.setattr(transcription, "QUIET_RULE", "quietest-int-v1")
        identity = transcription._identity(audio, plan)
    stale = tmp_path / "transcription" / identity
    stale.mkdir(parents=True)
    (stale / f"{final[0][0]}-{final[0][1]}.txt").write_text("旧版の途中結果", encoding="utf-8")
    with monkeypatch.context() as version:
        if old_rule:
            version.setattr(candidates, "QUIET_RULE", "quietest-int-v1")
        save_prefix(tmp_path, pcm, plan, timing, run_id, prefix)
    assert QUIET_RULE == "quietest-int-v2" and transcription._identity(audio, plan) != identity
    called = []

    async def recognize(chunk, *_args, **_kwargs):
        called.append(tuple(map(int, chunk.stem.split("-"))))
        return FileRun("最終認識", "onnxruntime", model=plan.model)

    monkeypatch.setattr(transcription, "_recognize", recognize)
    with RunLog(tmp_path, dog="shepherd", run_kind="short-tail") as log:
        result = await transcription.transcribe_session_audio(audio)
    assert result.complete and "旧版" not in result.text
    assert called == (final if old_rule else final[1:])
    events = [json.loads(line) for line in log.events_path.read_text().splitlines()]
    reasons = [e["payload"]["reason"] for e in events if e["event"] == "delayed_candidate_checked"]
    assert reasons == ["recognition_changed" if old_rule else "matched", "no_matching_interval", "no_matching_interval"]
    bounds = next(e["payload"] for e in events if e["event"] == "file_transcription_bounds")
    assert bounds["length_s"]["min"] == 0.3 and bounds["length_s"]["max"] <= 25
    observed = doctor_facts.render(tmp_path, limit=10, applog=None, repo=None)
    assert "最小 0.3" in observed and "同じ境界の候補なし 2区間" in observed
    assert ("認識条件不一致 1区間" if old_rule else "採用 1区間") in observed
    called.clear()
    with RunLog(tmp_path, dog="shepherd", run_kind="short-tail-resume"):
        again = await transcription.transcribe_session_audio(audio)
    assert again == result and called == []  # 同じ版の確定途中結果は引き続き使える。
