"""会議後の処理の観測器（#2954）: 段階・起動元・desktop への書き込みの失敗・doctor の集計。"""

import asyncio
import io
import json
import wave
from typing import Any

import pytest

from doggies.commands.shepherd import doctor_facts, event_handlers
from doggies.commands.shepherd.post_meeting import _record_parent, post_meeting_progress
from doggies.domain.shepherd import events as ev
from doggies.domain.shepherd.session import run_post_meeting_session
from doggies.services.runlog import RunLog
from tests.domain.shepherd.test_session import _FakeClaude, _patch_file_transcription, _rt

SESSION = "20260423-120000"


def _events(runlog):
    if not runlog.events_path.exists():
        return []
    return [json.loads(line) for line in runlog.events_path.read_text(encoding="utf-8").splitlines()]


def _names(runlog):
    return [e["event"] for e in _events(runlog)]


def _runtime(tmp_path, claude) -> Any:
    return _rt(tmp_path, claude=claude)


def _place_wav(tmp_path, frames=45):
    session = tmp_path / ".doggies" / "sessions" / SESSION
    session.mkdir(parents=True, exist_ok=True)
    with wave.open(str(session / "audio.wav"), "wb") as out:
        out.setparams((1, 2, 1, 0, "NONE", "not compressed"))
        out.writeframes(b"\x01\x00" * frames)


class _ClosingWire(io.StringIO):
    """``after`` 行を書いたあと、読み手（desktop）が消えたのと同じように書けなくなる wire。"""

    def __init__(self, after):
        super().__init__()
        self.after = after
        self.lines = 0

    def write(self, text):
        if self.lines >= self.after:
            raise BrokenPipeError(32, "Broken pipe")
        self.lines += text.count("\n")
        return super().write(text)


def test_progress_records_stage_once_and_sends_detail_only_to_the_wire(tmp_path):
    wire = io.StringIO()
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="post-meeting") as runlog:
        report = post_meeting_progress(wire)
        report("transcription")
        report("transcription", done=1, total=3, eta_s=40)
        report("minutes")
    stages = [e["payload"]["step"] for e in _events(runlog) if e["event"] == "post_meeting_stage"]
    assert stages == ["transcription", "minutes"]
    sent = [json.loads(line)["payload"] for line in wire.getvalue().splitlines()]
    assert sent == [
        {"step": "transcription"},
        {"step": "transcription", "done": 1, "total": 3, "eta_s": 40},
        {"step": "minutes"},
    ]


@pytest.mark.parametrize("env", [{"DOGGIES_DESKTOP_CHILD_ID": "child-1", "DOGGIES_DESKTOP_INSTANCE": "inst-1"}, {}])
def test_parent_identity_is_recorded_or_named_unavailable(tmp_path, monkeypatch, env):
    for name in ("DOGGIES_DESKTOP_CHILD_ID", "DOGGIES_DESKTOP_INSTANCE"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="post-meeting") as runlog:
        _record_parent()
    payload = next(e["payload"] for e in _events(runlog) if e["event"] == "post_meeting_parent")
    assert payload["parent_pid"] > 0 and payload["pid"] > 0
    if env:
        assert (payload["desktop_child_id"], payload["desktop_instance"]) == ("child-1", "inst-1")
        assert payload["unavailable"] == []
    else:
        assert payload["unavailable"] == ["desktop_child_id", "desktop_instance"]


def test_wire_failure_is_recorded_once_and_later_writes_are_skipped(tmp_path):
    wire = _ClosingWire(after=1)
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="post-meeting") as runlog:
        event_handlers.wire_emit(wire, "post_meeting_progress", {"step": "transcription"})
        event_handlers.wire_emit(wire, "post_meeting_progress", {"step": "transcription", "done": 1})
        event_handlers.wire_emit(wire, "minutes_written", {"minutes_path": "x"})
        runlog.event_sync("still_recording", stage="post_meeting")
    failures = [e["payload"] for e in _events(runlog) if e["event"] == "wire_write_failed"]
    assert failures == [{"wire_event": "post_meeting_progress", "error_type": "BrokenPipeError", "errno": 32}]
    assert _names(runlog)[-1] == "still_recording"


def _transcribe(fail=False):
    async def transcribe(chunk):
        return None if fail else f"発言{chunk.stem}"

    return transcribe


async def _post_meeting(tmp_path, monkeypatch, *, wire, claude, fail_transcription=False):
    _place_wav(tmp_path)
    _patch_file_transcription(monkeypatch, _transcribe(fail_transcription))
    events: asyncio.Queue = asyncio.Queue()
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="post-meeting") as runlog:
        await run_post_meeting_session(_runtime(tmp_path, claude), events=events, progress=post_meeting_progress(wire))
    collected = []
    while not events.empty():
        collected.append(events.get_nowait())
    return runlog, collected


@pytest.mark.asyncio
async def test_completed_post_meeting_records_stages_intervals_and_where_minutes_went(tmp_path, monkeypatch):
    """AC-5 (a): 正常に完了。"""
    runlog, collected = await _post_meeting(tmp_path, monkeypatch, wire=io.StringIO(), claude=_FakeClaude())
    names = _names(runlog)
    stages = [e["payload"]["step"] for e in _events(runlog) if e["event"] == "post_meeting_stage"]
    assert stages == ["transcription", "minutes"]
    assert names.count("file_transcription_interval_done") == 3 and "file_transcription_finalized" in names
    saved = next(e["payload"]["path"] for e in _events(runlog) if e["event"] == "post_meeting_minutes_saved")
    assert saved.startswith("1_Communication/Minutes/") and not saved.startswith(str(tmp_path))
    assert any(isinstance(e, ev.PostMeetingCompleted) for e in collected)


@pytest.mark.asyncio
async def test_all_intervals_failing_stops_at_transcription_with_reason(tmp_path, monkeypatch):
    """AC-5 (b): 文字起こしで全区間失敗。"""
    runlog, collected = await _post_meeting(
        tmp_path, monkeypatch, wire=io.StringIO(), claude=_FakeClaude(), fail_transcription=True
    )
    names = _names(runlog)
    assert names.count("file_transcription_interval_failed") == 3
    assert [e["payload"]["step"] for e in _events(runlog) if e["event"] == "post_meeting_stage"] == ["transcription"]
    assert "post_meeting_no_input" in names and "post_meeting_minutes_saved" not in names
    assert any(isinstance(e, ev.PostMeetingFailed) for e in collected)


@pytest.mark.asyncio
async def test_minutes_failure_stops_at_minutes(tmp_path, monkeypatch):
    """AC-5 (c): 議事録生成で失敗。"""
    runlog, collected = await _post_meeting(
        tmp_path, monkeypatch, wire=io.StringIO(), claude=_FakeClaude(minutes_should_raise=True)
    )
    stages = [e["payload"]["step"] for e in _events(runlog) if e["event"] == "post_meeting_stage"]
    assert stages[-1] == "minutes" and "post_meeting_minutes_saved" not in _names(runlog)
    assert any(isinstance(e, ev.PostMeetingFailed) and "minutes boom" in e.error for e in collected)


@pytest.mark.asyncio
async def test_cancel_during_minutes_leaves_last_stage(tmp_path, monkeypatch):
    """AC-5 (d): 利用者が中止（議事録生成中の中止）。"""

    class _Slow(_FakeClaude):
        async def post_meeting_minutes(self, full_transcript):
            await asyncio.sleep(30)

    _place_wav(tmp_path)
    _patch_file_transcription(monkeypatch, _transcribe())
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="post-meeting") as runlog:
        task = asyncio.create_task(
            run_post_meeting_session(
                _runtime(tmp_path, _Slow()), events=asyncio.Queue(), progress=post_meeting_progress(None)
            )
        )
        while "minutes" not in [
            e["payload"].get("step") for e in _events(runlog) if e["event"] == "post_meeting_stage"
        ]:
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    stages = [e["payload"]["step"] for e in _events(runlog) if e["event"] == "post_meeting_stage"]
    assert stages[-1] == "minutes" and "post_meeting_minutes_saved" not in _names(runlog)


@pytest.mark.asyncio
async def test_closed_wire_mid_transcription_is_recorded_once_and_processing_continues(tmp_path, monkeypatch):
    """AC-5 (e): 途中で desktop が消えても、失敗を 1 回だけ残して議事録まで進む。"""
    runlog, collected = await _post_meeting(tmp_path, monkeypatch, wire=_ClosingWire(after=2), claude=_FakeClaude())
    events = _events(runlog)
    names = [e["event"] for e in events]
    assert names.count("wire_write_failed") == 1
    failed_at = names.index("wire_write_failed")
    assert "file_transcription_interval_done" in names[failed_at + 1 :]
    assert "post_meeting_minutes_saved" in names[failed_at + 1 :]
    assert any(isinstance(e, ev.PostMeetingCompleted) for e in collected)


# --- doctor の集計（LLM を使わない） ---------------------------------------------


def _write_run(project, run_id, events, summary):
    run = project / ".doggies" / "logs" / "shepherd" / run_id
    run.mkdir(parents=True)
    (run / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    (run / "events.jsonl").write_text(
        "\n".join(json.dumps({"ts": ts, "event": name, "payload": payload}) for ts, name, payload in events),
        encoding="utf-8",
    )


def _interval(start, *, slept=0.0, ok=True, **extra):
    payload = {
        "ok": ok,
        "silent": False,
        "session": SESSION,
        "start_frame": start,
        "end_frame": start + 20,
        "audio_s": 20.0,
        "elapsed_s": 30.0 + slept,
        "awake_elapsed_s": 30.0,
        "slept_s": slept,
        "engine": "whisper-cli",
        "threads": 6,
        "priority": "below_normal",
        "cores_used": 5.8,
        "child_peak_memory_mb": 900.0,
        "system_cpu_percent": 97.0,
        "memory_available_mb_end": 2100,
        "other_transcribers": 0,
        "load_ms": 2500.0,
        "total_ms": 28000.0,
        "unavailable": [],
    }
    payload.update(extra)
    return payload


def test_doctor_facts_answer_progress_breakdown_load_outcome_and_desktop(tmp_path):
    started = {
        "session": SESSION,
        "intervals": 270,
        "audio_s": 5400.0,
        "already_done": 0,
        "identity_s": 3.2,
        "logical_processors": 6,
        "physical_cores": 6,
    }
    events = [
        ("2026-11-02T15:00:00.000", "post_meeting_parent", {"desktop_child_id": "child-1", "parent_pid": 10}),
        ("2026-11-02T15:00:00.100", "post_meeting_stage", {"step": "transcription"}),
        ("2026-11-02T15:00:03.300", "file_transcription_started", started),
        ("2026-11-02T15:00:33.000", "file_transcription_interval_done", _interval(0)),
        ("2026-11-02T15:22:03.000", "file_transcription_interval_done", _interval(20, slept=1290.0)),
        (
            "2026-11-02T15:22:20.000",
            "wire_write_failed",
            {"wire_event": "post_meeting_progress", "error_type": "OSError"},
        ),
        (
            "2026-11-02T15:22:33.000",
            "file_transcription_interval_failed",
            _interval(40, ok=False, priority="lower_failed"),
        ),
        (
            "2026-11-02T15:22:33.001",
            "file_transcription_progress",
            {
                "done": 3,
                "total": 270,
                "audio_position_s": 60.0,
                "audio_total_s": 5400.0,
                "seconds_per_audio_second": 1.5,
                "eta_s": 8010,
            },
        ),
    ]
    _write_run(
        tmp_path,
        "20261102-150000-listen",
        events,
        {
            "status": "running",
            "build": {"doggies": "0.20.0", "editable": True, "git": {"commit": "58a1127", "dirty": True}},
        },
    )
    applog = {
        "checked": True,
        "instances": [
            {
                "instance": "2056-1",
                "status": "exit_record_missing_or_running",
                "events": [
                    {
                        "event": "started",
                        "time_ms": int(
                            __import__("datetime").datetime.fromisoformat("2026-11-02T14:59:00").timestamp() * 1000
                        ),
                    },
                    {
                        "event": "child_close",
                        "child_id": "child-1",
                        "time_ms": int(
                            __import__("datetime").datetime.fromisoformat("2026-11-02T15:22:10").timestamp() * 1000
                        ),
                    },
                ],
            }
        ],
        "watcher_restarts": [],
    }
    text = doctor_facts.render(tmp_path, limit=5, applog=applog, repo=None)
    assert "### 20261102-150000-listen" in text
    assert "区間 3 / 270" in text and "途中（終了の記録なし）" in text
    assert "速さ（音声 1 秒あたりの処理秒、スリープを除く、直近 5 区間）: 1.5" in text
    assert "残り時間の見込み: 約 2 時間 13 分（目安）" in text
    assert "うちスリープしていた時間: 21 分 30 秒（5 秒以上スリープした区間 1 件）" in text
    assert "モデルの読み込み（load）" in text and "1 区間 中央値 2500.0 ms" in text
    assert (
        "論理プロセッサ 6・物理コア 6" in text
        and "文字起こしが使ったコア数（CPU 時間 ÷ 処理時間）: 中央値 5.8 コア" in text
    )
    assert "PC 全体の CPU 使用率: 中央値 97.0%" in text
    # 優先度は区間ごとの値を並べる（#2987 AC-5）
    assert "文字起こしのスレッド数 [6]、優先度 下げられなかった・通常以下、engine" in text
    assert "最後に通った段階: 録音全体を文字起こし" in text and "失敗した区間**: 1 件" in text
    assert "desktop への書き込みに失敗: 2026-11-02T15:22:20.000（OSError）" in text
    assert "desktop instance 2056-1" in text and "この処理の子の記録 child_close" in text
    assert "commit 58a1127、未コミットの変更 あり" in text and "main からの遅れ: 取れなかった" in text
    assert text.rstrip().endswith(doctor_facts.REPORT_HINT)


def test_doctor_facts_report_concurrent_transcriptions_and_saved_minutes(tmp_path):
    started = {"intervals": 1, "audio_s": 20.0}
    _write_run(
        tmp_path,
        "20261102-150000-listen",
        [
            ("2026-11-02T15:00:00.000", "post_meeting_stage", {"step": "minutes"}),
            ("2026-11-02T15:00:01.000", "file_transcription_started", started),
            ("2026-11-02T15:00:30.000", "file_transcription_finalized", {"complete": True, "elapsed_s": 31.0}),
            ("2026-11-02T15:02:00.000", "post_meeting_minutes_saved", {"path": "1_Communication/Minutes/a.md"}),
        ],
        {"status": "completed", "started_at": "2026-11-02T15:00:00", "ended_at": "2026-11-02T15:02:00"},
    )
    _write_run(
        tmp_path,
        "20261102-150100-regenerate-minutes",
        [
            ("2026-11-02T15:01:00.000", "file_transcription_started", started),
            ("2026-11-02T15:01:05.000", "post_meeting_aborted", {}),
        ],
        {"status": "failed", "started_at": "2026-11-02T15:01:00", "ended_at": "2026-11-02T15:01:05"},
    )
    text = doctor_facts.render(tmp_path, limit=5, applog=None, repo=None)
    assert "議事録の保存先: 1_Communication/Minutes/a.md" in text and "状態: 完了" in text
    assert "同じ時間帯の文字起こし（この project）**: 20261102-150100-regenerate-minutes" in text
    assert "利用者が中断した（`post_meeting_aborted`）" in text
    assert "desktop の applog: 読まなかった" in text
    assert "起動元: 記録なし" in text


def _teardown_run(tmp_path, *, done, stage_clock="QueryUnbiasedInterruptTime", stage=True):
    started = {"awake_clock_s": 1000.0, "clock": "QueryUnbiasedInterruptTime"}
    events = [
        ("2026-11-04T11:56:58.061", "listen_teardown_started", started),
        ("2026-11-04T12:40:09.757", "listen_teardown_done", done),
    ]
    if stage:
        # 停止確定から 43 分 20 秒後。スリープを除く時計は 2 分しか進んでいない。
        stage_payload = {"step": "transcription", "awake_clock_s": 1120.0, "clock": stage_clock}
        events.append(("2026-11-04T12:40:18.061", "post_meeting_stage", stage_payload))
    _write_run(tmp_path, "20261104-111245-listen", events, {"status": "completed"})
    return doctor_facts.render(tmp_path, limit=5, applog=None, repo=None)


def test_doctor_facts_separate_sleep_after_stop(tmp_path):
    """[AC-2][AC-5] 停止確定のあとの片付けと会議後処理までの区間に、スリープしていた時間が出る（#2986）。"""
    done = {
        "since_stop_ms": 2591703,
        "awake_since_stop_ms": 63000,
        "slept_ms": 2528703,
        "clock": "QueryUnbiasedInterruptTime",
    }
    text = _teardown_run(tmp_path, done=done)
    assert (
        "片付け（録音を止める）: 実時間 43 分 12 秒、スリープを除く 1 分 3 秒、うちスリープ 42 分 9 秒"
        "（時計 QueryUnbiasedInterruptTime）" in text
    )
    assert (
        "会議後処理の最初の段階の記録まで（worker の片付けと録音の確定を含む）: 実時間 43 分 20 秒、"
        "スリープを除く 2 分 0 秒、うちスリープ 41 分 20 秒（時計 QueryUnbiasedInterruptTime）" in text
    )


def test_doctor_facts_name_what_is_missing_instead_of_zero_sleep(tmp_path):
    """[AC-3][AC-5] 時計が取れない・両端で違う・終点が無いときは、0 でなく「取れなかった」と名前を出す（#2986）。"""
    done = {"since_stop_ms": 2591703, "awake_since_stop_ms": None, "slept_ms": None, "clock": "monotonic_fallback"}
    text = _teardown_run(tmp_path, done=done, stage_clock="monotonic_fallback")
    assert "片付け（録音を止める）: 実時間 43 分 12 秒。スリープは取れなかった（時計 monotonic_fallback）" in text
    assert (
        "記録まで（worker の片付けと録音の確定を含む）: 実時間 43 分 20 秒。スリープは取れなかった"
        "（時計 QueryUnbiasedInterruptTime / monotonic_fallback）" in text
    )
    assert "うちスリープ 0 秒" not in text


def test_doctor_facts_teardown_without_post_meeting_stage_or_new_fields():
    """[AC-5] 会議後処理の段階の記録が無い run・古い版の片付けの記録でも、足りないものの名前を出す（#2986）。"""
    run = doctor_facts.RunFacts(
        "20261104-111245-listen",
        {},
        [
            {"ts": "2026-11-04T11:56:58.061", "event": "listen_teardown_started", "payload": {}},
            {"ts": "2026-11-04T12:40:09.757", "event": "listen_teardown_done", "payload": {"since_stop_ms": 2591703}},
        ],
    )
    lines = "\n".join(doctor_facts.teardown_lines(run))
    assert "片付け（録音を止める）: 実時間 43 分 12 秒。スリープは取れなかった（時計 古い版）" in lines
    assert "取れなかった（`post_meeting_stage` の記録なし）" in lines


def test_doctor_facts_are_empty_without_post_meeting_runs(tmp_path):
    _write_run(tmp_path, "20261102-150000-join", [("2026-11-02T15:00:00", "session_started", {})], {})
    assert doctor_facts.render(tmp_path, limit=5, applog=None, repo=None) == ""


def test_main_lag_counts_commits_and_related_prs(tmp_path):
    import subprocess

    def git(*args):
        return subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True, text=True).stdout

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    git("commit", "-q", "--allow-empty", "-m", "base")
    base = git("rev-parse", "--short", "HEAD").strip()
    (tmp_path / "desktop").mkdir()
    (tmp_path / "desktop" / "a.txt").write_text("x")
    git("add", ".")
    git("commit", "-q", "-m", "Merge pull request #2937 from x/y")
    git("commit", "-q", "--allow-empty", "-m", "unrelated #1")
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    lag = doctor_facts.main_lag(tmp_path, base)
    assert lag is not None and lag["behind"] == 2 and lag["related"] == ["#2937"]
    assert doctor_facts.main_lag(tmp_path, "deadbeef") is None


# ---------------------------------------------------------------------------
# 議事録の子の run を親から辿る（#2985）
# ---------------------------------------------------------------------------


def _confined_minutes(tmp_path, monkeypatch, spawn):
    from doggies.commands.shepherd import post_meeting

    monkeypatch.setattr(post_meeting, "install_user_skills", lambda *a, **k: None)
    monkeypatch.setattr(post_meeting, "resolve_project_type", lambda *a, **k: "strategy")
    monkeypatch.setattr(post_meeting.confinement, "run_confined", spawn)
    session_dir = tmp_path / ".doggies" / "sessions" / SESSION
    session_dir.mkdir(parents=True, exist_ok=True)
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as runlog:
        try:
            asyncio.run(
                post_meeting.generate_minutes_confined(
                    tmp_path, session_ts=SESSION, agent="shepherd", backend_name="claude"
                )
            )
        except RuntimeError:
            pass
    return session_dir, [e for e in _events(runlog) if e["event"] == "post_meeting_minutes_child"]


def test_host_records_child_run_id_after_confined_minutes(tmp_path, monkeypatch):
    """[AC-1][LOGIC] 子が返した run_id と終了コードが、親の RunLog に残る。"""
    from doggies.commands.shepherd.post_meeting_child import write_minutes_run_id

    def spawn(argv, **kwargs):
        write_minutes_run_id(tmp_path / ".doggies" / "sessions" / SESSION, "20261104-134323-post-meeting-minutes")
        return 0

    _, linked = _confined_minutes(tmp_path, monkeypatch, spawn)
    assert [e["payload"] for e in linked] == [{"child_run_id": "20261104-134323-post-meeting-minutes", "exit_code": 0}]


def test_host_does_not_take_previous_child_run_id(tmp_path, monkeypatch):
    """[AC-1][LOGIC] 前回の子の run_id が残っていても、今回の子が返さなければ「返らなかった」と残す。"""
    from doggies.commands.shepherd.post_meeting_child import write_minutes_run_id

    write_minutes_run_id(tmp_path / ".doggies" / "sessions" / SESSION, "20261104-100000-post-meeting-minutes")
    _, linked = _confined_minutes(tmp_path, monkeypatch, lambda argv, **kwargs: 1)
    assert [(e["level"], e["payload"]) for e in linked] == [
        ("warn", {"exit_code": 1, "reason": "child_run_id_not_written"})
    ]


def test_host_records_child_link_when_spawn_raises(tmp_path, monkeypatch):
    """[AC-1][LOGIC] 子の起動が例外で終わっても、終了コード不明として記録が残る。"""

    def spawn(argv, **kwargs):
        raise RuntimeError("spawn failed")

    _, linked = _confined_minutes(tmp_path, monkeypatch, spawn)
    assert [e["payload"] for e in linked] == [{"exit_code": None, "reason": "child_run_id_not_written"}]


def _host_run_with_child_link(tmp_path, link):
    _write_run(
        tmp_path,
        "20261104-111245-listen",
        [
            ("2026-11-04T13:43:18.000", "post_meeting_stage", {"step": "minutes"}),
            ("2026-11-04T13:44:50.000", "post_meeting_minutes_child", link),
        ],
        {"status": "completed", "started_at": "2026-11-04T11:12:45", "ended_at": "2026-11-04T13:44:51"},
    )


def test_doctor_facts_follow_child_run_for_saved_minutes(tmp_path):
    """[AC-2][LOGIC] 親に保存の記録が無く子にあれば、子の保存先を出す。"""
    child = "20261104-134323-post-meeting-minutes"
    _host_run_with_child_link(tmp_path, {"child_run_id": child, "exit_code": 0})
    _write_run(
        tmp_path,
        child,
        [("2026-11-04T13:44:47.000", "post_meeting_minutes_saved", {"path": "1_Communication/Minutes/b.md"})],
        {"status": "completed"},
    )
    text = doctor_facts.render(tmp_path, limit=5, applog=None, repo=None)
    assert f"議事録の保存先: 1_Communication/Minutes/b.md（子 {child} の記録）" in text
    assert f"### {child}" not in text  # 子の run は会議後の処理の run として別に数えない


@pytest.mark.parametrize(
    ("link", "expected"),
    [
        (
            {"child_run_id": "20261104-134323-post-meeting-minutes", "exit_code": 0},
            "子の記録を読めなかった（20261104-134323-post-meeting-minutes）",
        ),
        ({"child_run_id": "../../x", "exit_code": 0}, "子の記録を読めなかった（../../x）"),
        (
            {"exit_code": 1, "reason": "child_run_id_not_written"},
            "取れなかった（議事録の子の run_id が返らなかった: child_run_id_not_written、子の終了コード 1）",
        ),
    ],
)
def test_doctor_facts_tell_unreadable_child_from_no_record(tmp_path, link, expected):
    """[AC-3][LOGIC] 子の記録が無い・読めないときは「保存の記録なし」と区別して出す。"""
    _host_run_with_child_link(tmp_path, link)
    text = doctor_facts.render(tmp_path, limit=5, applog=None, repo=None)
    assert f"議事録の保存先: {expected}" in text
    assert "議事録の保存先: 保存の記録なし" not in text


def test_doctor_facts_child_without_saved_record(tmp_path):
    """[AC-3][LOGIC] 子は読めたが保存の記録が無い場合は、子の run_id 付きで「保存の記録なし」。"""
    child = "20261104-134323-post-meeting-minutes"
    _host_run_with_child_link(tmp_path, {"child_run_id": child, "exit_code": 0})
    _write_run(tmp_path, child, [("2026-11-04T13:44:47.000", "post_meeting_no_minutes", {})], {})
    text = doctor_facts.render(tmp_path, limit=5, applog=None, repo=None)
    assert f"議事録の保存先: 保存の記録なし（子 {child}）" in text


def test_doctor_facts_say_the_child_exited_before_priority_was_lowered(tmp_path):
    """下げる前に終わっていた区間は「下げられなかった」と区別して出す（#3045 AC-3）。"""
    events = [
        (
            "2026-11-02T15:00:03.300",
            "file_transcription_started",
            {"session": SESSION, "intervals": 1, "audio_s": 20.0},
        ),
        ("2026-11-02T15:00:33.000", "file_transcription_interval_done", _interval(0, priority="already_exited")),
    ]
    _write_run(tmp_path, "20261102-150000-listen", events, {"status": "completed"})
    text = doctor_facts.render(tmp_path, limit=5, applog=None, repo=None)
    assert "文字起こしのスレッド数 [6]、優先度 下げる前に終了、engine" in text
    assert "下げられなかった" not in text


def test_doctor_facts_say_priority_was_not_recorded_for_old_runs(tmp_path):
    """優先度を記録していない古い RunLog では、優先度を「取れなかった」と出す（#2987 AC-5）。"""
    interval = _interval(0)
    del interval["priority"]
    events = [
        (
            "2026-11-02T15:00:03.300",
            "file_transcription_started",
            {"session": SESSION, "intervals": 1, "audio_s": 20.0},
        ),
        ("2026-11-02T15:00:33.000", "file_transcription_interval_done", interval),
    ]
    _write_run(tmp_path, "20261102-150000-listen", events, {"status": "completed"})
    text = doctor_facts.render(tmp_path, limit=5, applog=None, repo=None)
    assert f"文字起こしのスレッド数 [6]、優先度 {doctor_facts.NA}、engine" in text
    # モデルを記録していない古い版は、そうと分かるように出す（#2993）
    assert f"文字起こしのモデル: {doctor_facts.NA}（記録なし。古い版）" in text
    # 言語を記録していない古い版も同じ（#3095）
    assert f"文字起こしの言語: {doctor_facts.NA}（記録なし。古い版）" in text


def test_doctor_facts_show_the_transcription_model_beside_load(tmp_path):
    """#2993-AC-4: 使ったモデルを、CPU・メモリの値と同じ「負荷」の節に出す。 # [LOGIC]"""
    started = {"session": SESSION, "intervals": 1, "audio_s": 20.0}
    started |= {"model": "medium-q5_0", "model_file": "ggml-medium-q5_0.bin"}
    events = [
        ("2026-11-05T10:00:03.300", "file_transcription_started", started),
        ("2026-11-05T10:00:33.000", "file_transcription_interval_done", _interval(0, model="medium-q5_0")),
    ]
    _write_run(tmp_path, "20261105-100000-listen", events, {"status": "completed"})
    text = doctor_facts.render(tmp_path, limit=5, applog=None, repo=None)
    load = text[text.index("- **負荷**:") :]
    assert load.startswith("- **負荷**:\n  - 文字起こしのモデル: medium-q5_0（ggml-medium-q5_0.bin）")
    assert "文字起こしの最大メモリ" in load


def test_doctor_facts_show_the_transcription_language(tmp_path):
    """#3095-AC-4: 会議後の文字起こしに使った言語を出す（録音時の言語との食い違いをログだけで追える）。 # [LOGIC]"""
    started = {"session": SESSION, "intervals": 1, "audio_s": 20.0, "language": "en"}
    events = [
        ("2026-11-10T10:00:03.300", "file_transcription_started", started),
        ("2026-11-10T10:00:33.000", "file_transcription_interval_done", _interval(0)),
    ]
    _write_run(tmp_path, "20261110-100000-listen", events, {"status": "completed"})
    text = doctor_facts.render(tmp_path, limit=5, applog=None, repo=None)
    assert "  - 文字起こしの言語: en\n" in text


@pytest.mark.parametrize(
    ("resolved", "shown"),
    [
        ({"language": "en", "source": "manifest"}, "en（session の manifest の記録）"),
        (
            {"language": "ja", "source": "default", "reason": "no_manifest"},
            "ja（既定の言語を使用。session に manifest が無い（古い録音か、#3202 より前に取り込んだ音声））",
        ),
    ],
)
def test_doctor_facts_show_where_the_meeting_language_came_from(tmp_path, resolved, shown):
    """#3098-AC-4: 会議の言語を session の記録から読んだのか、既定に倒したのかを出す。 # [LOGIC]"""
    started = {"session": SESSION, "intervals": 1, "audio_s": 20.0, "language": resolved["language"]}
    events = [
        ("2026-11-10T10:00:03.000", "session_language", resolved),
        ("2026-11-10T10:00:03.300", "file_transcription_started", started),
        ("2026-11-10T10:00:33.000", "file_transcription_interval_done", _interval(0)),
    ]
    _write_run(tmp_path, "20261110-100000-listen", events, {"status": "completed"})
    text = doctor_facts.render(tmp_path, limit=5, applog=None, repo=None)
    assert f"  - 文字起こしの言語: {shown}\n" in text


def test_doctor_facts_say_a_session_record_came_from_a_legacy_file(tmp_path):
    """#3100: session の記録を旧ファイルから読んだ run は、doctor がそう出す。 # [LOGIC]"""
    events = [
        ("2026-11-10T10:00:03.000", "session_record_legacy", {"section": "sources", "file": "audio-capture.json"}),
        ("2026-11-10T10:00:03.300", "file_transcription_started", {"session": SESSION, "intervals": 1}),
        ("2026-11-10T10:00:33.000", "file_transcription_interval_done", _interval(0)),
    ]
    _write_run(tmp_path, "20261110-100000-listen", events, {"status": "completed"})
    text = doctor_facts.render(tmp_path, limit=5, applog=None, repo=None)
    assert "- session の記録を旧ファイルから読んだ（manifest より前の録音）: audio-capture.json" in text


def test_doctor_facts_show_which_recognizer_was_used_and_what_was_left_out(tmp_path):
    """#3169-AC-4: 試した手段と、外した手段・そろっていない手段とその理由を、RunLog の記録どおりに出す。 # [LOGIC]"""
    recognizers = {
        "purpose": "post_meeting",
        "language": "en",
        "model": "large-v3-turbo",
        "chunk_seconds": 20,
        "chosen": "whisper-cli:large-v3-turbo",
        "candidates": ["doggies-speech", "whisper-cli:large-v3-turbo"],
        "unready": [
            {"id": "doggies-speech", "reason": "doggies-speech（OS 内蔵の認識）が見つかりません", "fetchable": False}
        ],
        "dropped": [
            {"id": "whisper-cli:kotoba-v2", "reason": "language"},
            {"id": "whisper-cli:kotoba-v2-full", "reason": "language"},
            {"id": "whisper-cli:small", "reason": "not_selected"},
        ],
    }
    events = [
        ("2026-11-13T10:00:03.000", "file_transcription_recognizers", recognizers),
        (
            "2026-11-13T10:00:03.300",
            "file_transcription_started",
            {"session": SESSION, "intervals": 1, "audio_s": 20.0},
        ),
        ("2026-11-13T10:00:33.000", "file_transcription_interval_done", _interval(0)),
    ]
    _write_run(tmp_path, "20261113-100000-listen", events, {"status": "completed"})
    text = doctor_facts.render(tmp_path, limit=5, applog=None, repo=None)
    assert (
        "- 文字起こしの手段: 先頭 whisper-cli:large-v3-turbo"
        "（試す順: doggies-speech → whisper-cli:large-v3-turbo、区間 20 秒）\n"
        "  - そろっていない: doggies-speech（doggies-speech（OS 内蔵の認識）が見つかりません）\n"
        "  - 外した（会議の言語を扱えない）: whisper-cli:kotoba-v2, whisper-cli:kotoba-v2-full\n"
        "  - 外した（設定で選べるモデルのうち、設定と言語別の既定で選ばれていない）: whisper-cli:small"
    ) in text
    assert "指定で先に出したモデル" not in text


def test_doctor_facts_show_the_model_the_setting_put_first(tmp_path):
    """#3172 AC-4: 設定の指定で Qwen3-ASR より前に出したモデルを、記録どおりに出す。 # [LOGIC]"""
    recognizers = {
        "purpose": "post_meeting",
        "language": "ja",
        "model": "medium-q5_0",
        "chunk_seconds": 20,
        "chosen": "whisper-cli:medium-q5_0",
        "requested": "medium-q5_0",
        "candidates": ["doggies-speech", "whisper-cli:medium-q5_0", "transcribe-cpp:qwen3-asr-0.6b"],
        "unready": [],
        "dropped": [],
    }
    events = [
        ("2026-11-13T10:00:03.000", "file_transcription_recognizers", recognizers),
        ("2026-11-13T10:00:03.300", "file_transcription_started", {"session": SESSION, "intervals": 1}),
    ]
    _write_run(tmp_path, "20261113-100000-listen", events, {"status": "completed"})
    text = doctor_facts.render(tmp_path, limit=5, applog=None, repo=None)
    assert "  - 設定（whisper.model）の指定で先に出したモデル: medium-q5_0" in text


def test_doctor_facts_say_the_recognizer_was_not_recorded_for_old_runs(tmp_path):
    """#3169-AC-4: 記録の無い古い run では、手段を「記録なし」と出す（推測で埋めない）。 # [LOGIC]"""
    events = [("2026-11-13T10:00:03.300", "file_transcription_started", {"session": SESSION, "intervals": 1})]
    _write_run(tmp_path, "20261113-100000-listen", events, {"status": "completed"})
    text = doctor_facts.render(tmp_path, limit=5, applog=None, repo=None)
    assert "- 文字起こしの手段: 取れなかった（記録なし。古い版）" in text


def test_doctor_facts_show_the_in_process_runtime_and_its_breakdown(tmp_path):
    """#3170: 処理の中に読み込んだ実行基盤と、その計算時間の内訳（読み込みは 1 区間だけ）。"""
    tcpp = _interval(
        0, engine="transcribe-cpp", priority="not_lowered", load_ms=250.0, mel_ms=4.0, encode_ms=2000.0, decode_ms=96.0
    )
    del tcpp["total_ms"]
    later = _interval(20, engine="transcribe-cpp", priority="not_lowered", mel_ms=4.0, encode_ms=2000.0, decode_ms=0.0)
    del later["total_ms"], later["load_ms"]
    loaded = {
        "runtime": "transcribe-cpp",
        "version": "0.4.2",
        "recognizer": "transcribe-cpp:kotoba-v2",
        "model_file": "ggml-kotoba-whisper-v2.0-q5_0.bin",
        "backends": ["CPU"],
        "threads": 6,
        "priority": "not_lowered",
        "import_s": 0.03,
        "load_s": 0.3,
        "arch": "whisper",
        "variant": "whisper-large-v3",
        "log_file": "claude-debug.log",
    }
    events = [
        (
            "2026-11-13T11:00:00.000",
            "file_transcription_started",
            {"session": SESSION, "intervals": 2, "audio_s": 40.0},
        ),
        ("2026-11-13T11:00:01.000", "file_transcription_runtime_loaded", loaded),
        ("2026-11-13T11:00:30.000", "file_transcription_interval_done", tcpp),
        ("2026-11-13T11:01:00.000", "file_transcription_interval_done", later),
    ]
    _write_run(tmp_path, "20261113-110000-post-meeting", events, {"status": "completed"})
    text = doctor_facts.render(tmp_path, limit=1, applog=None, repo=None)
    assert "処理の中で読み込んだ実行基盤: transcribe-cpp 0.4.2（transcribe-cpp:kotoba-v2" in text
    assert "優先度 下げていない（処理の中で動かすため。POSIX では戻せない）" in text
    # 計算 = mel + encode + decode の和（4104 ms）、読み込みは 1 区間だけ
    assert "計算（whisper-cli は total − load、transcribe.cpp は mel + encode + decode）: 4 秒" in text
    assert "モデルの読み込み（load）: 0 秒（1 区間 中央値 250.0 ms" in text


def test_doctor_facts_show_unfinished_intervals_and_whether_the_run_was_aborted(tmp_path):
    """#3170: 前回終わらなかった手段と区間、始めた run が利用者の中断で終わったか、印の読み書きの失敗。"""
    _write_run(
        tmp_path,
        "20261113-100000-post-meeting",
        [("2026-11-13T10:00:01.000", "post_meeting_aborted", {"role": "host"})],
        {"status": "failed"},
    )
    unfinished = {
        "recognizer": "transcribe-cpp:kotoba-v2",
        "decision": "skipped",
        "run_id": "20261113-100000-post-meeting",
    }
    events = [
        (
            "2026-11-13T11:00:00.000",
            "file_transcription_started",
            {"session": SESSION, "intervals": 3, "audio_s": 60.0},
        ),
        ("2026-11-13T11:00:00.100", "file_transcription_unfinished", {"interval": "20-40", **unfinished}),
        ("2026-11-13T11:00:00.200", "file_transcription_unfinished", {"interval": "40-60", **unfinished}),
        (
            "2026-11-13T11:00:00.250",
            "file_transcription_unfinished",
            {"interval": "60-80", **unfinished, "decision": "retried"},
        ),
        (
            "2026-11-13T11:00:00.300",
            "file_transcription_unfinished",
            {"interval": "0-20", "file": "0-20.old.started", "decision": "not_candidate", "run_id": "../../etc"},
        ),
        ("2026-11-13T11:01:00.100", "file_transcription_mark_failed", {"action": "clear"}),
    ]
    _write_run(tmp_path, "20261113-110000-post-meeting", events, {"status": "completed"})
    text = doctor_facts.render(tmp_path, limit=1, applog=None, repo=None)
    assert "前回終わらなかった手段**: transcribe-cpp:kotoba-v2（区間 20-40" in text
    assert "前回終わらなかった手段**: transcribe-cpp:kotoba-v2（区間 40-60" in text
    assert text.count("始めた run は利用者の中断で終わった") == 3
    assert "（区間 60-80" in text
    assert "代わりの手段がそろっていないので、飛ばさずにその手段をもう一度試した" in text
    assert text.count("この run ではその区間だけその手段を飛ばした") == 2
    assert "前回終わらなかった手段**: 不明（印 0-20.old.started を読めなかった）（区間 0-20" in text
    assert "いまの候補に無い手段の印なので、飛ばす判断には使わなかった" in text
    assert "どの run で始めたか分からない" in text, "run_id の形でない名前のディレクトリは読まない"
    assert "始めた印の読み書きの失敗: 1 件（clear）" in text


def test_doctor_facts_count_removed_special_tokens(tmp_path):
    """#3172: transcribe.cpp の本文から取り除いた特殊トークンの区間数と、捨てた文字数の合計を出す。 # [LOGIC]"""
    events = [
        ("2026-11-14T09:00:03.300", "file_transcription_started", {"session": SESSION, "intervals": 2}),
        (
            "2026-11-14T09:00:10.000",
            "file_transcription_done",
            {"engine": "transcribe-cpp", "chars": 7, "removed_tokens": ["endoftext"], "dropped_chars": 29},
        ),
        (
            "2026-11-14T09:00:20.000",
            "file_transcription_done",
            {"engine": "transcribe-cpp", "chars": 9, "removed_tokens": [], "dropped_chars": 0},
        ),
    ]
    _write_run(tmp_path, "20261114-090000-listen", events, {"status": "completed"})
    text = doctor_facts.render(tmp_path, limit=5, applog=None, repo=None)
    assert "- 本文から取り除いた特殊トークン: 1 区間（endoftext）、終わりの目印の後ろで捨てた文字 29 字" in text


def test_doctor_facts_count_converted_intervals(tmp_path):
    """#3215 AC-3: Qwen3-ASR に渡す前に 16 kHz・mono に直した区間の数と、元の形式・かかった時間を出す。 # [LOGIC]"""
    converted = {"rate": 48_000, "channels": 2, "ms": 12.5}
    events = [
        ("2026-11-14T10:00:03.300", "file_transcription_started", {"session": SESSION, "intervals": 3}),
        (
            "2026-11-14T10:00:10.000",
            "file_transcription_done",
            {
                "engine": "transcribe-cpp",
                "chars": 7,
                "removed_tokens": [],
                "dropped_chars": 0,
                "converted_from": converted,
            },
        ),
        (
            "2026-11-14T10:00:20.000",
            "file_transcription_failed",
            {
                "engine": "transcribe-cpp",
                "phase": "run",
                "removed_tokens": [],
                "dropped_chars": 0,
                "converted_from": converted,
            },
        ),
        (
            "2026-11-14T10:00:30.000",
            "file_transcription_done",
            {"engine": "transcribe-cpp", "chars": 9, "removed_tokens": [], "dropped_chars": 0, "converted_from": None},
        ),
    ]
    _write_run(tmp_path, "20261114-100000-listen", events, {"status": "completed"})
    text = doctor_facts.render(tmp_path, limit=5, applog=None, repo=None)
    assert (
        "- Qwen3-ASR に渡す前に 16 kHz・mono に直した: 2 区間（元は 48000 Hz・2 ch。直すのにかかった時間 合計 0.03 秒）"
        in text
    )


def test_doctor_facts_say_nothing_when_nothing_was_converted(tmp_path):
    """#3215 AC-4: 直した区間が無ければ（16 kHz・mono の録音・古い版の記録）行を出さない。 # [LOGIC]"""
    events = [
        ("2026-11-14T10:00:03.300", "file_transcription_started", {"session": SESSION, "intervals": 1}),
        (
            "2026-11-14T10:00:10.000",
            "file_transcription_done",
            {"engine": "transcribe-cpp", "chars": 7, "converted_from": None},
        ),
    ]
    _write_run(tmp_path, "20261114-100000-listen", events, {"status": "completed"})
    assert "16 kHz・mono に直した" not in doctor_facts.render(tmp_path, limit=5, applog=None, repo=None)


def test_doctor_facts_show_how_the_recording_was_cut(tmp_path):
    """#3175 AC-6: 切り方・区間の数・長さの分布・決めるのにかかった時間を、記録どおりに出す。 # [LOGIC]"""
    recognizers = {
        "purpose": "post_meeting",
        "language": "ja",
        "model": "qwen3-asr-0.6b",
        "chunking": "snap_to_silence",
        "chunk_seconds": 25,
        "chosen": "transcribe-cpp:qwen3-asr-0.6b",
        "candidates": ["doggies-speech", "transcribe-cpp:qwen3-asr-0.6b"],
        "unready": [],
        "dropped": [],
    }
    bounds = {
        "identity": "abc",
        "chunking": "snap_to_silence",
        "max_seconds": 25,
        "intervals": 160,
        "length_s": {"min": 12.6, "median": 23.1, "max": 25.0},
        "decide_s": 1.2,
        "measured": "loudness",
        "frame_samples": 512,
        "loudness_frames": 114375,
    }
    events = [
        ("2026-11-14T10:00:03.000", "file_transcription_recognizers", recognizers),
        ("2026-11-14T10:00:05.000", "file_transcription_bounds", bounds),
        ("2026-11-14T10:00:05.300", "file_transcription_started", {"session": SESSION, "intervals": 160}),
    ]
    _write_run(tmp_path, "20261114-100000-listen", events, {"status": "completed"})
    text = doctor_facts.render(tmp_path, limit=5, applog=None, repo=None)
    assert "区間 いちばん静かな所で切る・上限 25 秒）" in text
    assert (
        "- 区間の境界（いちばん静かな所で切る・上限 25 秒）: 160 区間、長さ 最小 12.6・中央値 23.1・最大 25.0 秒、"
        "決めるのに 1.2 秒\n"
        "  - 切る位置: 音の大きさを測って決めた"
    ) in text


def test_doctor_facts_say_the_audio_could_not_be_measured(tmp_path):
    """#3175: 16 bit でない WAV で音の大きさを測れず上限で切ったことを出す。 # [LOGIC]"""
    bounds = {"identity": "abc", "chunking": "snap_to_silence", "max_seconds": 25, "intervals": 3, "decide_s": 0.0}
    bounds |= {"length_s": {"min": 5.0, "median": 25.0, "max": 25.0}}
    bounds |= {"measured": "unsupported_sample_width", "sample_width": 3}
    events = [
        ("2026-11-14T10:00:03.200", "file_transcription_bounds", bounds),
        ("2026-11-14T10:00:03.300", "file_transcription_started", {"session": SESSION, "intervals": 3}),
    ]
    _write_run(tmp_path, "20261114-100000-listen", events, {"status": "completed"})
    text = doctor_facts.render(tmp_path, limit=5, applog=None, repo=None)
    assert (
        "  - 切る位置: **16 bit でない WAV なので音の大きさを測れず、上限に基づいて切った"
        "（短い末尾は必要に応じて補正）**（3 バイト）" in text
    )


def test_doctor_facts_show_the_fixed_chunk_for_new_and_old_runs(tmp_path):
    """#3175: 固定の切り方は「固定 20 秒」、切り方の記録が無い古い版は長さだけを出す。 # [LOGIC]"""
    base = {"purpose": "post_meeting", "language": "ja", "model": "kotoba-v2", "chunk_seconds": 20}
    base |= {"chosen": "doggies-speech", "candidates": ["doggies-speech"], "unready": [], "dropped": []}
    bounds = {"identity": "abc", "chunking": "fixed", "max_seconds": 20, "intervals": 3, "decide_s": 0.0}
    bounds |= {"length_s": {"min": 5.0, "median": 20.0, "max": 20.0}}
    runs = (
        (
            "20261114-100000-listen",
            {**base, "chunking": "fixed"},
            [("2026-11-14T10:00:03.200", "file_transcription_bounds", bounds)],
        ),
        ("20261113-100000-listen", base, []),
    )
    for run_id, recognizers, extra in runs:
        events = [
            ("2026-11-14T10:00:03.000", "file_transcription_recognizers", recognizers),
            *extra,
            ("2026-11-14T10:00:03.300", "file_transcription_started", {"session": SESSION, "intervals": 3}),
        ]
        _write_run(tmp_path, run_id, events, {"status": "completed"})
    text = doctor_facts.render(tmp_path, limit=5, applog=None, repo=None)
    assert "（試す順: doggies-speech、区間 固定 20 秒）" in text
    assert "- 区間の境界（固定 20 秒）: 3 区間、長さ 最小 5.0・中央値 20.0・最大 20.0 秒、決めるのに 0.0 秒" in text
    assert "（試す順: doggies-speech、区間 20 秒）" in text
    assert "切る位置:" not in text


def test_doctor_facts_say_measuring_failed(tmp_path):
    """#3175: 音の大きさを測る途中で失敗し、上限で切ったことを理由つきで出す。 # [LOGIC]"""
    bounds = {"identity": "abc", "chunking": "snap_to_silence", "max_seconds": 25, "intervals": 3, "decide_s": 0.1}
    bounds |= {"length_s": {"min": 5.0, "median": 25.0, "max": 25.0}}
    bounds |= {"measured": "loudness_failed", "error_type": "OSError", "error": "読み込みに失敗しました"}
    events = [
        ("2026-11-14T10:00:03.200", "file_transcription_bounds", bounds),
        ("2026-11-14T10:00:03.300", "file_transcription_started", {"session": SESSION, "intervals": 3}),
    ]
    _write_run(tmp_path, "20261114-100000-listen", events, {"status": "completed"})
    text = doctor_facts.render(tmp_path, limit=5, applog=None, repo=None)
    assert (
        "  - 切る位置: **音の大きさを測る途中で失敗し、上限に基づいて切った"
        "（短い末尾は必要に応じて補正）**（OSError: 読み込みに失敗しました）"
    ) in text
