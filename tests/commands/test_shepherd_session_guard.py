"""録音セッション単位の排他（``commands/shepherd/session_guard``、#2893）のテスト。

同じセッションの会議後処理を同時に 2 本走らせない。後から来た方は待たずに理由を言って断られる。
持ち主は OS のロックを開いているプロセスなので、「生きている持ち主」には実プロセスを使う。
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from doggies.commands.shepherd import session_guard as sg
from doggies.commands.shepherd.recordings import run_regenerate_minutes
from tests.commands.conftest import read_runlog_events

TS = "20261101-100000"
LOCK_DIR = Path(".doggies/shepherd/session-locks")


def _session(project: Path, ts: str = TS) -> Path:
    session = project / ".doggies" / "sessions" / ts
    session.mkdir(parents=True, exist_ok=True)
    (session / "transcript.txt").write_text("[onsite] 予算の話。\n", encoding="utf-8")
    return session


def _last_run(project: Path) -> Path:
    return sorted((project / ".doggies" / "logs" / "shepherd").iterdir())[-1]


def _wire(buf: io.StringIO) -> list[dict]:
    return [json.loads(ln) for ln in buf.getvalue().splitlines() if ln.strip()]


# 別プロセスでセッションを取り、stdin が閉じるまで持つ。取れなければ "busy" と言って終わる。
_HOLD = textwrap.dedent(
    """
    import sys
    from pathlib import Path
    from doggies.commands.shepherd.session_guard import SessionBusy, acquire_session
    try:
        held = acquire_session(Path(sys.argv[1]), sys.argv[2])
    except SessionBusy:
        print("busy", flush=True)
        sys.exit(0)
    print("held", flush=True)
    with held:
        sys.stdin.read()
    """
)


def _start_holder(project: Path, ts: str = TS) -> subprocess.Popen[str]:
    proc = subprocess.Popen(
        [sys.executable, "-c", _HOLD, str(project), ts], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    )
    assert proc.stdout is not None and proc.stdout.readline().strip() == "held"
    return proc


def _held_by_someone(project: Path, ts: str = TS) -> bool:
    """別プロセスから見て、そのセッションが取られているか（取れたらすぐ返す）。"""
    probe = subprocess.run(
        [sys.executable, "-c", _HOLD, str(project), ts],
        input="",
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return probe.stdout.strip() == "busy"


def _free_in_process(project: Path, ts: str = TS) -> bool:
    """このプロセスから取れるか（返されたロックは誰からでも取れるので、解放の確認はこれで足りる）。"""
    try:
        held = sg.acquire_session(project, ts)
    except sg.SessionBusy:
        return False
    held.release()
    return True


@pytest.fixture
def live_holder(tmp_path: Path):
    """別の生きているプロセスが同じセッションを持っている状態（listen の会議後処理の代わり）。"""
    proc = _start_holder(tmp_path)
    try:
        yield proc
    finally:
        proc.kill()
        proc.wait()


def _stub_post_meeting(monkeypatch, calls: list, on_run=None) -> None:
    async def fake_confined(config, **kwargs):
        calls.append(config.session_ts)
        if on_run is not None:
            on_run()

    monkeypatch.setattr("doggies.commands.shepherd.post_meeting._run_post_meeting_confined", fake_confined)


# ---------------------------------------------------------------------------
# AC-1: 処理中のセッションへの作り直しは待たずに断られる
# ---------------------------------------------------------------------------


def test_regenerate_is_refused_while_another_process_holds_the_session(
    tmp_path: Path, monkeypatch, live_holder
) -> None:
    session = _session(tmp_path)
    before = sorted(p.name for p in session.iterdir())
    calls: list = []
    _stub_post_meeting(monkeypatch, calls)
    wire = io.StringIO()
    started = time.monotonic()

    code = run_regenerate_minutes(str(tmp_path), session_ts=TS, wire_out=wire)

    assert code == 1
    assert time.monotonic() - started < 5  # 待たない
    assert calls == []  # 会議後処理に入っていない
    assert sorted(p.name for p in session.iterdir()) == before  # 録音・成果物に触っていない
    failed = [e for e in _wire(wire) if e["event"] == "post_meeting_failed"]
    assert len(failed) == 1
    assert failed[0]["payload"]["reason"] == sg.SessionBusy.reason
    assert "cause" not in failed[0]["payload"]
    assert "処理中" in failed[0]["payload"]["error"]
    run = _last_run(tmp_path)
    refused = [e for e in read_runlog_events(run) if e["event"] == "post_meeting_refused"]
    assert refused and refused[0]["payload"]["reason"] == sg.SessionBusy.reason
    assert json.loads((run / "summary.json").read_text(encoding="utf-8"))["status"] == "failed"
    assert live_holder.poll() is None and not _free_in_process(tmp_path)  # 相手のロックは残っている


def test_regenerate_holds_and_releases_the_session(tmp_path: Path, monkeypatch) -> None:
    _session(tmp_path)
    seen: dict = {}
    _stub_post_meeting(monkeypatch, [], on_run=lambda: seen.update(held_during_run=_held_by_someone(tmp_path)))

    assert run_regenerate_minutes(str(tmp_path), session_ts=TS, wire_out=io.StringIO()) == 0
    assert seen["held_during_run"] is True
    assert _free_in_process(tmp_path)  # 終わったら返す


# ---------------------------------------------------------------------------
# AC-2: 2 つの独立プロセスが同時に始めても 1 本だけ。別セッションは並行する
# ---------------------------------------------------------------------------


def _race(project: Path, sessions: list[str]) -> list[str]:
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", _HOLD, str(project), ts], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
        )
        for ts in sessions
    ]
    # 両方が取りに行った結果を聞いてから、持っている方を放す（時間に依らない）
    results = []
    for p in procs:
        assert p.stdout is not None
        results.append(p.stdout.readline().strip())
    for p in procs:
        p.communicate(input="", timeout=30)
    return sorted(results)


def test_two_processes_on_the_same_session_run_only_one(tmp_path: Path) -> None:
    _session(tmp_path)
    assert _race(tmp_path, [TS, TS]) == ["busy", "held"]


def test_different_sessions_run_in_parallel(tmp_path: Path) -> None:
    _session(tmp_path)
    _session(tmp_path, "20261101-110000")
    assert _race(tmp_path, [TS, "20261101-110000"]) == ["held", "held"]


# ---------------------------------------------------------------------------
# AC-3: ロックを取れなければ処理を始めず、処理中とは区別して断る
# ---------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="書き込み禁止の再現は POSIX の非 root で")
def test_unwritable_lock_dir_refuses_with_a_distinct_reason(tmp_path: Path, monkeypatch) -> None:
    _session(tmp_path)
    lock_dir = tmp_path / LOCK_DIR
    lock_dir.mkdir(parents=True)
    lock_dir.chmod(0o500)
    calls: list = []
    _stub_post_meeting(monkeypatch, calls)
    wire = io.StringIO()
    try:
        code = run_regenerate_minutes(str(tmp_path), session_ts=TS, wire_out=wire)
    finally:
        lock_dir.chmod(0o700)

    assert code == 1 and calls == []
    failed = [e for e in _wire(wire) if e["event"] == "post_meeting_failed"][0]["payload"]
    assert failed["reason"] == sg.SessionLockUnavailable.reason
    assert failed["cause"].startswith("lock_io_failure:")
    refused = [
        e["payload"]["reason"] for e in read_runlog_events(_last_run(tmp_path)) if e["event"] == "post_meeting_refused"
    ]
    assert refused == [sg.SessionLockUnavailable.reason]


def test_malformed_session_ts_is_refused_without_touching_the_lock_dir(tmp_path: Path) -> None:
    with pytest.raises(sg.SessionLockUnavailable) as exc:
        sg.acquire_session(tmp_path, "../escape")
    assert exc.value.cause == "invalid_session_key"
    assert not (tmp_path / LOCK_DIR).exists()


# ---------------------------------------------------------------------------
# AC-4: 持ち主が死ねば再試行できる。生きている間は断られる
# ---------------------------------------------------------------------------


def test_killed_holder_releases_the_session_and_checkpoints_survive(tmp_path: Path, monkeypatch) -> None:
    session = _session(tmp_path)
    checkpoint_dir = session / "transcription" / "abc"
    checkpoint_dir.mkdir(parents=True)
    (checkpoint_dir / "0-20.txt").write_text("保存済み区間", encoding="utf-8")
    holder = _start_holder(tmp_path)
    holder.kill()  # SIGKILL: release を通らない
    holder.wait()
    # Windows は終了したプロセスのロックを少し遅れて外す（負荷時に約 0.1 秒、#3039）。外れるまで待つ。
    # 上限を過ぎても外れなければ、死んだ持ち主のロックが残る不具合なので落とす。
    deadline = time.monotonic() + 5
    while not _free_in_process(tmp_path):
        assert time.monotonic() < deadline, "強制終了した持ち主のロックが 5 秒たっても外れない"
        time.sleep(0.01)
    calls: list = []
    _stub_post_meeting(monkeypatch, calls)

    assert run_regenerate_minutes(str(tmp_path), session_ts=TS, wire_out=io.StringIO()) == 0
    assert calls == [TS]
    assert (checkpoint_dir / "0-20.txt").read_text(encoding="utf-8") == "保存済み区間"  # 正常保存済み区間は消さない


# ---------------------------------------------------------------------------
# AC-5: listen の host は録音開始時に取り、終わりに返す。コンテナ前段は取らない。取れなければ録音を始めない
# ---------------------------------------------------------------------------


def _stub_listen(monkeypatch, fake_listen) -> None:
    from doggies.commands.shepherd import listen

    monkeypatch.setattr(listen, "_listen", fake_listen)
    monkeypatch.setattr(listen, "doctor_env_snapshot", lambda **k: {})
    monkeypatch.setattr(listen, "long_lived_token_warning", lambda **k: None)
    monkeypatch.setattr(listen, "sounddevice_available", lambda: True)


def _run_listen_with_stub(tmp_path: Path, monkeypatch, *, post_meeting: bool, seen: dict) -> None:
    from doggies.commands.shepherd import listen

    async def fake_listen(abs_dir, agent, verbose, **kwargs):
        # run_listen が session dir を作り host ならロックを取った後に呼ばれる。中から見えるのはその状態だけ
        seen["locked_during_run"] = _held_by_someone(abs_dir, kwargs["session_ts"])
        return None

    _stub_listen(monkeypatch, fake_listen)
    listen.run_listen(str(tmp_path), session_ts=TS, post_meeting=post_meeting, wire_out=io.StringIO())


def test_listen_host_holds_the_session_and_releases_at_exit(tmp_path: Path, monkeypatch) -> None:
    seen: dict = {}
    _run_listen_with_stub(tmp_path, monkeypatch, post_meeting=True, seen=seen)
    assert seen["locked_during_run"] is True
    assert _free_in_process(tmp_path)


def test_container_pre_stage_does_not_take_the_session(tmp_path: Path, monkeypatch) -> None:
    seen: dict = {}
    _run_listen_with_stub(tmp_path, monkeypatch, post_meeting=False, seen=seen)
    assert seen["locked_during_run"] is False


def test_listen_refuses_when_the_session_is_held(tmp_path: Path, monkeypatch, live_holder) -> None:
    from doggies.commands.shepherd import listen

    async def fake_listen(abs_dir, agent, verbose, **kwargs):
        raise AssertionError("録音を始めてはいけない")

    _stub_listen(monkeypatch, fake_listen)
    wire = io.StringIO()
    with pytest.raises(SystemExit) as exc:
        listen.run_listen(str(tmp_path), session_ts=TS, wire_out=wire)

    assert exc.value.code == 1
    events = _wire(wire)
    error = [e for e in events if e["event"] == "error"][0]["payload"]
    assert error["reason"] == sg.SessionBusy.reason
    assert [e["payload"]["reason"] for e in events if e["event"] == "session_ended"] == ["error"]
    run = _last_run(tmp_path)
    failed = [e for e in read_runlog_events(run) if e["event"] == "listen_failed"]
    assert failed and failed[0]["payload"]["reason"] == sg.SessionBusy.reason
    assert json.loads((run / "summary.json").read_text(encoding="utf-8"))["status"] == "failed"
    assert live_holder.poll() is None and not _free_in_process(tmp_path)  # 相手のロックは残っている


# ---------------------------------------------------------------------------
# AC-6: 語彙は doctor の正典に載っている
# ---------------------------------------------------------------------------


def test_doctor_persona_knows_the_refusal_vocabulary() -> None:
    doctor = (Path(__file__).resolve().parents[2] / "core" / "doctor" / "shepherd" / "session-lock.md").read_text(
        encoding="utf-8"
    )
    for name in (sg.SessionBusy.reason, sg.SessionLockUnavailable.reason, "post_meeting_refused", LOCK_DIR.as_posix()):
        assert name in doctor, name
