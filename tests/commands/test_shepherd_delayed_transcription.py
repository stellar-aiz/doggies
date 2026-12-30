"""先行認識の区間・書き出し・停止を、実ファイルと実プロセスで確かめる。"""

import asyncio
import json
import os
import subprocess
import sys
import wave

import numpy as np
import pytest

from doggies.services.runlog_paths import project_logs
from doggies.commands.shepherd import delayed_transcription as delayed
from doggies.commands.shepherd.audio_mix import mix_recordings
from doggies.commands.shepherd.audio_recording import FloatWavWriter
from doggies.models.transcription import Plan, Purpose, RECOGNIZERS
from doggies.models.transcription import FileRun
from doggies.services import shepherd_transcription_candidates as candidates
from doggies.services import shepherd_session_manifest as manifest
from doggies.services import shepherd_transcription as transcription
from doggies.services.shepherd_transcription import _bounds
from doggies.services.runlog import RunLog


def make_recording(directory, seconds=61, remote_from=0):
    directory.mkdir(exist_ok=True)
    rng = np.random.default_rng(3092)
    for name, hz in (("onsite", 193), ("remote", 277)):
        length = seconds - (remote_from if name == "remote" else 0)
        envelope = rng.choice([0, 0.2, 0.5, 1], length * 10)
        pcm = (np.sin(np.arange(length * 16000) * hz * 2 * np.pi / 16000) * np.repeat(envelope, 1600) * 4000).astype(
            "<i2"
        )
        with wave.open(str(directory / f"{name}.wav"), "wb") as out:
            out.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            out.writeframes(pcm.tobytes())
    timing = {
        name: {
            "started_at": 1000 + offset,
            "ended_at": 1000 + seconds,
            "frames": (seconds - offset) * 48000,
            "written_frames": (seconds - offset) * 16000,
            "incomplete": False,
        }
        for name, offset in (("onsite", 0), ("remote", remote_from))
    }
    manifest.update(directory, sources=timing, language="ja")
    return {"now": 1000 + seconds + 480, "sources": timing}


@pytest.mark.parametrize("recognizer", RECOGNIZERS)
def test_streaming_intervals_equal_final_bounds_and_waveform(tmp_path, recognizer):
    """部分読み取り・全体読み取りが同じ境界/PCM。端の平滑化・1秒音量窓も一致する。"""
    snapshot = make_recording(tmp_path)
    plan = Plan(Purpose.POST_MEETING, "ja", (recognizer,), (), ())
    audio = mix_recordings(tmp_path, snapshot["sources"])
    with wave.open(str(audio), "rb") as source:
        final = _bounds(source, plan, "test")
        start = 0
        seen = []
        while result := delayed.next_interval(tmp_path, snapshot, plan, start, 8):
            end, pcm, _, _ = result
            assert (start, end) == final[len(seen)]
            source.setpos(start)
            assert pcm == source.readframes(end - start)
            seen.append((start, end))
            start = end
        assert len(seen) >= 2
        assert start < 61 * 16000  # 未確定末尾を先行処理しない


def test_delay_includes_lookahead_and_written_extent(tmp_path):
    snapshot = make_recording(tmp_path)
    plan = Plan(Purpose.POST_MEETING, "ja", (RECOGNIZERS[1],), (), ())
    snapshot["now"] = 1000 + 480 + 25
    assert delayed.next_interval(tmp_path, snapshot, plan, 0, 8) is None
    snapshot["now"] = 1000 + 480 + 39
    assert delayed.next_interval(tmp_path, snapshot, plan, 0, 8) is None
    snapshot["now"] = 1000 + 480 + 40
    assert delayed.next_interval(tmp_path, snapshot, plan, 0, 8) is not None
    snapshot["sources"]["remote"]["written_frames"] = 39 * 16000
    assert delayed.next_interval(tmp_path, snapshot, plan, 0, 8) is None
    snapshot["now"] = 1000 + 480 + 39
    # まだ始まっていない音源は、その時点では無い音源として扱い、もう片方だけで進める（#3505）。
    snapshot["sources"]["remote"].update(started_at=None, incomplete=False)
    assert delayed.next_interval(tmp_path, snapshot, plan, 0, 8) is not None
    snapshot["sources"]["remote"]["incomplete"] = True
    assert delayed.next_interval(tmp_path, snapshot, plan, 0, 8) is not None


def test_recording_publishes_only_flushed_frames(tmp_path):
    writer = FloatWavWriter(tmp_path / "onsite.wav", readable=True)
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
        try:
            writer.write(np.full(48003, 0.25, dtype="<f4").tobytes())
            assert writer.committed_frames == 16001
            with wave.open(str(tmp_path / "onsite.wav"), "rb") as source:
                assert len(source.readframes(writer.committed_frames)) == writer.committed_frames * 2
        finally:
            writer.close()


@pytest.mark.asyncio
async def test_real_child_short_recording_does_not_load_recognizer(tmp_path):
    snapshot = make_recording(tmp_path, 1)
    snapshot["now"] = 1001  # 8分未満
    warnings = []
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
        child = delayed.DelayedProcess(tmp_path, 8, lambda: snapshot, warnings.append)
        await child.start()
        await asyncio.sleep(0.5)
        result = await child.stop()
    assert result["reaped"] and result["normal"]
    assert not warnings
    logs = list((project_logs(tmp_path) / "shepherd").glob("*-delayed-transcription/events.jsonl"))
    assert len(logs) == 1
    events = [json.loads(line)["event"] for line in logs[0].read_text().splitlines()]
    assert "delayed_child" in events
    assert "file_transcription_runtime_loaded" not in events
    assert not list((tmp_path / "transcription/delayed").rglob("*.json"))


@pytest.mark.asyncio
async def test_hung_child_is_forcibly_reaped_and_records_abnormal_exit(tmp_path, monkeypatch):
    monkeypatch.setattr(delayed, "worker_command", lambda: [sys.executable, "-c", "import time; time.sleep(60)"])
    monkeypatch.setattr(delayed, "GRACE_SECONDS", 0.1)
    monkeypatch.setattr(delayed, "REAP_SECONDS", 1)
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
        child = delayed.DelayedProcess(tmp_path, 8, lambda: {}, lambda _: None)
        await child.start()
        result = await child.stop()
    assert result["reaped"] is True
    assert result["normal"] is False
    assert child.process is not None
    assert child.process.returncode is not None
    if os.name != "nt":
        with pytest.raises(ProcessLookupError):
            os.killpg(child.process.pid, 0)


def test_failed_child_with_open_stdin_exits_without_abort(tmp_path):
    """Issue #511 AC-5: 親が標準入力を開いたまま子の処理が失敗で終わっても、Python は強制終了しない。"""
    script = """
import sys
from pathlib import Path
from doggies.commands.shepherd import delayed_transcription as delayed

async def fail(*_args):
    raise RuntimeError('recognizer down')

delayed._work = fail
delayed.run_child(Path(sys.argv[1]), 'a' * 32, 8, 'parent-1')
"""
    process = subprocess.Popen(
        [sys.executable, "-c", script, str(tmp_path)],
        cwd=tmp_path,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        assert process.stderr is not None
        returncode = process.wait(timeout=30)  # 標準入力は開いたまま
        stderr = process.stderr.read().decode("utf-8", errors="replace")
    finally:
        process.kill()
        process.communicate()
    assert "recognizer down" in stderr
    assert returncode == 1, stderr  # 強制終了なら POSIX は -6（SIGABRT）、Windows は 0xC0000005 など
    assert "Fatal Python error" not in stderr


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["forced", "abnormal"])
async def test_interrupted_child_keeps_completed_interval_and_recognizes_only_the_rest(tmp_path, monkeypatch, ending):
    """実際の子を2区間目で止める。認識だけを代替し、保存・回収・照合・全文確定は製品の処理を使う。"""
    snapshot = make_recording(tmp_path, 49)
    plan = Plan(Purpose.POST_MEETING, "ja", (RECOGNIZERS[-1],), (), ())
    script = """
import os, sys, time
from pathlib import Path
from doggies.commands.shepherd import delayed_transcription as delayed
from doggies.models.transcription import FileRun, Plan, Purpose, RECOGNIZERS

ending = sys.argv[1]
args = dict(zip(sys.argv[2::2], sys.argv[3::2]))
directory = Path(args['--session-dir'])
delayed.file_transcription.plan = lambda _, selected=None: Plan(Purpose.POST_MEETING, 'ja', (RECOGNIZERS[-1],), (), ())

async def recognize(path, **kwargs):
    if path.stem == '0-320000':
        return FileRun('先行結果です', 'doggies-speech')
    (directory / 'second-interval-started').touch()
    if ending == 'abnormal':
        os._exit(17)
    time.sleep(60)  # nativeの停止待ちを模擬し、親からの強制終了を待つ。

delayed.file_transcription.run_file = recognize
delayed.run_child(directory, args['--run-id'], int(args['--minutes']), args['--parent-run-id'])
"""
    monkeypatch.setattr(delayed, "worker_command", lambda: [sys.executable, "-c", script, ending])
    monkeypatch.setattr(delayed, "GRACE_SECONDS", 0.1)
    monkeypatch.setattr(delayed, "REAP_SECONDS", 2)
    monkeypatch.setattr(transcription.file_transcription, "plan", lambda _, selected=None: plan)
    recognized = []

    async def recognize(chunk, *_args, **_kwargs):
        assert not (tmp_path / "transcript.txt").exists()
        recognized.append(chunk.name)
        return FileRun(f"会議後 {chunk.stem}", "doggies-speech")

    monkeypatch.setattr(transcription, "_recognize", recognize)
    raw = {name: (tmp_path / f"{name}.wav").read_bytes() for name in ("onsite", "remote")}
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        child = delayed.DelayedProcess(tmp_path, 8, lambda: snapshot["sources"], lambda _: None)
        await child.start()
        try:
            # 子（Python と doggies の読み込み）の起動は、並列で回すと 10 秒を超えることがある（#576）。
            async with asyncio.timeout(60):
                while not (tmp_path / "second-interval-started").exists():
                    await asyncio.sleep(0.02)
                if ending == "abnormal":
                    assert child.process is not None
                    await child.process.wait()
        finally:
            stopped = await child.stop()
        assert stopped["reaped"] is True and stopped["normal"] is False
        manifest.update(tmp_path, delayed_transcription=stopped)
        work = candidates.candidate_dir(tmp_path, child.run_id)
        assert [path.name for path in work.glob("*.json")] == ["0-320000.json"]
        assert not list(work.glob("*.wav"))
        audio = mix_recordings(tmp_path, snapshot["sources"])
        assert audio is not None
        result = await transcription.transcribe_session_audio(audio)
    assert result.complete
    assert result.text.splitlines() == ["先行結果です", "会議後 320000-640000", "会議後 640000-784000"]
    assert recognized == ["320000-640000.wav", "640000-784000.wav"]
    assert (tmp_path / "transcript.txt").read_text(encoding="utf-8") == result.text
    for name, content in raw.items():
        assert (tmp_path / f"{name}.wav").read_bytes() == content
    events = [json.loads(line) for line in (runlog.dir / "events.jsonl").read_text().splitlines()]
    ended = next(event["payload"] for event in events if event["event"] == "delayed_stopped")
    assert ended["forced"] is (ending == "forced")
    checked = [event["payload"]["reason"] for event in events if event["event"] == "delayed_candidate_checked"]
    assert checked == ["matched", "no_matching_interval", "no_matching_interval"]


@pytest.mark.asyncio
async def test_management_setup_failure_does_not_send_start_or_load_asr(tmp_path, monkeypatch):
    """WindowsのJob割当失敗を模擬。実際の子へ開始通知を渡さず回収する。"""

    def fail_attach(self):
        raise OSError("Job割当失敗")

    monkeypatch.setattr(delayed.DelayedProcess, "_attach_job", fail_attach)
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
        child = delayed.DelayedProcess(tmp_path, 8, lambda: pytest.fail("開始通知を送った"), lambda _: None)
        await child.start()
        result = await child.stop()
    assert result["reaped"] and not result["normal"]
    assert child.sender is None


@pytest.mark.asyncio
async def test_worker_retains_one_model_and_persists_complete_candidates(tmp_path, monkeypatch):
    snapshot = make_recording(tmp_path)
    plan = Plan(Purpose.POST_MEETING, "ja", (RECOGNIZERS[-1],), (), ())
    monkeypatch.setattr(delayed.file_transcription, "plan", lambda _, selected=None: plan)
    stop = asyncio.Event()
    calls, loads, closed = [], [], []

    class Model:
        def __init__(self):
            loads.append(True)

        def close(self):
            closed.append(True)

    async def recognize(path, *, held, **_kwargs):
        calls.append(await held.get("model", Model))
        if len(calls) == 2:
            stop.set()
        return FileRun("確認しました", "doggies-speech")

    monkeypatch.setattr(delayed.file_transcription, "run_file", recognize)
    before = {n: (tmp_path / f"{n}.wav").read_bytes() for n in ("onsite", "remote")}
    inbox = asyncio.Queue(maxsize=1)
    inbox.put_nowait(snapshot)
    run_id = "c" * 32
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
        await delayed._work(tmp_path, run_id, 8, inbox, stop)
    assert len(loads) == len(closed) == 1
    assert calls[0] is calls[1]
    assert len(list(candidates.candidate_dir(tmp_path, run_id).glob("*.json"))) == 2
    assert not list(candidates.candidate_dir(tmp_path, run_id).glob("*.wav"))
    assert not (tmp_path / "transcript.txt").exists()
    assert not (tmp_path / "audio.wav").exists()
    for name, content in before.items():
        assert (tmp_path / f"{name}.wav").read_bytes() == content
    mix_recordings(tmp_path, snapshot["sources"])
    manifest.update(tmp_path, delayed_transcription={"run_id": run_id, "normal": True, "reaped": True})
    with wave.open(str(tmp_path / "audio.wav")) as audio:
        assert candidates.Candidates(tmp_path, plan).match(0, 320000, audio.readframes(320000)) == "確認しました"


@pytest.mark.asyncio
async def test_a_partly_recognized_interval_is_not_a_candidate(tmp_path, monkeypatch):
    """#3507 AC-6: 救済で片側だけ認識できた区間（``text`` なし、``partial`` あり）は候補にしない。"""
    snapshot = make_recording(tmp_path)
    plan = Plan(Purpose.POST_MEETING, "ja", (RECOGNIZERS[-1],), (), ())
    monkeypatch.setattr(delayed.file_transcription, "plan", lambda _, selected=None: plan)
    stop = asyncio.Event()

    async def recognize(path, **_kwargs):
        stop.set()
        return FileRun(None, "transcribe-cpp", partial="片側の本文")

    monkeypatch.setattr(delayed.file_transcription, "run_file", recognize)
    inbox = asyncio.Queue(maxsize=1)
    inbox.put_nowait(snapshot)
    run_id = "d" * 32
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
        await delayed._work(tmp_path, run_id, 8, inbox, stop)
    assert not list(candidates.candidate_dir(tmp_path, run_id).glob("*.json"))


def _save_draft(directory, plan, run_id, interval, timing, text):
    start, end, pcm, sources, read_info = interval
    candidates.save(
        directory,
        run_id,
        start,
        end,
        pcm=pcm,
        text=text,
        signature=candidates.fingerprint(plan),
        sources=sources,
        timing=timing,
        read_info=read_info,
        engine=plan.candidates[0].runtime,
        model=plan.candidates[0].model,
    )


def _draft_while_remote_silent(directory, plan, run_id, upto):
    """PC 音声がまだ始まっていない間に、マイクだけで先行結果を作って保存する（会議中の子と同じ経路）。"""
    final = manifest.read(directory)["sources"]
    live = {name: dict(info) for name, info in final.items()}
    live["remote"].update(started_at=None, ended_at=None, frames=0, written_frames=0)
    snapshot = {"now": 1000 + 61 + 480, "sources": live}
    start, saved = 0, []
    while start < upto and (result := delayed.next_interval(directory, snapshot, plan, start, 8)):
        end, pcm, sources, read_info = result
        assert sources["remote"] == {"not_started": True}
        _save_draft(directory, plan, run_id, (start, end, pcm, sources, read_info), live, f"先行 {start}-{end}")
        saved.append((start, end))
        start = end
    return saved


def _checked(directory, plan, bounds):
    with RunLog(cwd=directory, dog="shepherd", run_kind="test") as runlog:
        store = candidates.Candidates(directory, plan)
        with wave.open(str(directory / "audio.wav"), "rb") as audio:
            texts = []
            for start, end in bounds:
                audio.setpos(start)
                texts.append(store.match(start, end, audio.readframes(end - start)))
    events = [json.loads(line) for line in (runlog.dir / "events.jsonl").read_text().splitlines()]
    reasons = [e["payload"]["reason"] for e in events if e["event"] == "delayed_candidate_checked"]
    return texts, reasons


@pytest.mark.parametrize("remote_from", [None, 40])
def test_drafts_made_before_the_pc_audio_started_are_reused(tmp_path, remote_from):
    """#3505 AC-1〜3: PC 音声が最後まで始まらなかった録音でも、途中から始まった録音でも、
    始まる前に終わる区間のマイクだけの先行結果は採用する。"""
    make_recording(tmp_path, remote_from=remote_from or 0)
    if remote_from is None:
        manifest.update(
            tmp_path,
            sources={**manifest.read(tmp_path)["sources"], "remote": {"started_at": None, "incomplete": False}},
        )
    plan = Plan(Purpose.POST_MEETING, "ja", (RECOGNIZERS[-1],), (), ())
    run_id = "e" * 32
    saved = _draft_while_remote_silent(tmp_path, plan, run_id, upto=40 * 16000)
    assert saved == [(0, 320000), (320000, 640000)]
    manifest.update(tmp_path, delayed_transcription={"run_id": run_id, "reaped": True, "normal": True})
    assert mix_recordings(tmp_path, manifest.read(tmp_path)["sources"]) is not None
    texts, reasons = _checked(tmp_path, plan, saved)
    assert reasons == ["matched", "matched"]
    assert texts == ["先行 0-320000", "先行 320000-640000"]


def test_a_draft_that_ends_after_the_pc_audio_started_is_not_reused(tmp_path):
    """#3505 AC-3: PC 音声を未開始として作った区間が、確定後の開始時刻より後に終わるなら採用しない。"""
    make_recording(tmp_path, remote_from=30)
    plan = Plan(Purpose.POST_MEETING, "ja", (RECOGNIZERS[-1],), (), ())
    run_id = "f" * 32
    saved = _draft_while_remote_silent(tmp_path, plan, run_id, upto=40 * 16000)
    manifest.update(tmp_path, delayed_transcription={"run_id": run_id, "reaped": True, "normal": True})
    assert mix_recordings(tmp_path, manifest.read(tmp_path)["sources"]) is not None
    texts, reasons = _checked(tmp_path, plan, saved)
    assert reasons == ["matched", "sources_changed"]
    assert texts == ["先行 0-320000", None]


def test_drafts_with_a_dropped_pc_audio_are_reused_when_they_match(tmp_path):
    """#413 AC-1: 開始済みの PC 音声が途中で欠けても会議中の処理は進み、照合に通る先行結果は採用する。"""
    snapshot = make_recording(tmp_path)
    snapshot["sources"]["remote"]["incomplete"] = True
    manifest.update(tmp_path, sources=snapshot["sources"])
    plan = Plan(Purpose.POST_MEETING, "ja", (RECOGNIZERS[-1],), (), ())
    run_id = "7" * 32
    interval = delayed.next_interval(tmp_path, snapshot, plan, 0, 8)
    assert interval is not None
    _save_draft(tmp_path, plan, run_id, (0, *interval), snapshot["sources"], "先行")
    manifest.update(tmp_path, delayed_transcription={"run_id": run_id, "reaped": True, "normal": True})
    assert mix_recordings(tmp_path, snapshot["sources"]) is not None
    texts, reasons = _checked(tmp_path, plan, [(0, interval[0])])
    assert texts == ["先行"] and reasons == ["matched"]


@pytest.mark.parametrize(
    ("change", "reason"),
    [({"desktop": {"started_at": 1000, "incomplete": False}}, "unknown_source")],
)
def test_broken_sources_stay_rejected_with_a_named_reason(tmp_path, change, reason):
    """#3505 AC-4/5: 未知の音源は従来どおり進めず採用しない。理由は名前で残る。"""
    snapshot = make_recording(tmp_path)
    plan = Plan(Purpose.POST_MEETING, "ja", (RECOGNIZERS[-1],), (), ())
    broken = {**snapshot["sources"], **{k: {**snapshot["sources"].get(k, {}), **v} for k, v in change.items()}}
    with pytest.raises(candidates.SourceStateError) as raised:
        delayed.next_interval(tmp_path, {**snapshot, "sources": broken}, plan, 0, 8)
    assert raised.value.reason == reason
    run_id = "9" * 32
    interval = delayed.next_interval(tmp_path, snapshot, plan, 0, 8)
    assert interval is not None
    _save_draft(tmp_path, plan, run_id, (0, *interval), snapshot["sources"], "先行")
    manifest.update(tmp_path, delayed_transcription={"run_id": run_id, "reaped": True, "normal": True})
    assert mix_recordings(tmp_path, snapshot["sources"]) is not None
    manifest.update(tmp_path, sources=broken)
    texts, reasons = _checked(tmp_path, plan, [(0, 320000)])
    assert texts == [None] and reasons == [reason]


@pytest.mark.asyncio
async def test_waiting_on_an_unknown_source_names_the_state(tmp_path, monkeypatch):
    """#3505 AC-5: 子が音源の状態で待つとき、例外の型名ではなく状態の名前を残す。"""
    snapshot = make_recording(tmp_path)
    snapshot["sources"]["desktop"] = {"started_at": 1000, "incomplete": False}
    plan = Plan(Purpose.POST_MEETING, "ja", (RECOGNIZERS[-1],), (), ())
    monkeypatch.setattr(delayed.file_transcription, "plan", lambda _, selected=None: plan)
    stop = asyncio.Event()
    inbox = asyncio.Queue(maxsize=1)
    inbox.put_nowait(snapshot)
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        task = asyncio.create_task(delayed._work(tmp_path, "8" * 32, 8, inbox, stop))
        for _ in range(100):
            if (runlog.dir / "events.jsonl").exists() and "delayed_waiting" in (
                runlog.dir / "events.jsonl"
            ).read_text():
                break
            await asyncio.sleep(0.01)
        stop.set()
        inbox.put_nowait(snapshot)
        await asyncio.wait_for(task, 5)
    events = [json.loads(line) for line in (runlog.dir / "events.jsonl").read_text().splitlines()]
    waiting = [e["payload"]["reason"] for e in events if e["event"] == "delayed_waiting"]
    assert waiting and set(waiting) == {"unknown_source"}
