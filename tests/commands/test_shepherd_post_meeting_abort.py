"""会議後処理の中断（``commands/shepherd/post_meeting_abort.py``、#2892）のテスト。

利用者が会議後処理を終わらせたとき、host と子は止まっていた箇所（スタック）を RunLog に残し、理由つきの
失敗として終わる。子は実プロセス（``sys.executable``）で起こす。spawn を stub すると、検証したい
「別 thread から子を止める」「子が自分で書いて終わる」経路が消える。
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from doggies.commands.shepherd import post_meeting_abort as pma
from doggies.commands.shepherd.listen_ipc import HOST_STOP_SENTINEL_FILENAME, POST_MEETING_ABORT_FILENAME
from doggies.services.confinement import child_stderr
from doggies.services.runlog import RunLog

FAST: dict[str, Any] = {"poll_s": 0.05, "child_exit_wait_s": 2.0, "child_stop_grace_s": 0.5}


def _events(runlog_dir: Path) -> list[dict]:
    path = runlog_dir / "events.jsonl"
    if not path.is_file():
        return []
    return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]


def _named(runlog_dir: Path, name: str) -> list[dict]:
    return [e for e in _events(runlog_dir) if e["event"] == name]


def _session(tmp_path: Path) -> Path:
    session = tmp_path / ".doggies" / "sessions" / "20261101-100000"
    session.mkdir(parents=True)
    return session


def _wait_for(predicate, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def _abort(session: Path) -> None:
    (session / POST_MEETING_ABORT_FILENAME).touch()


_CHILD = textwrap.dedent(
    """
    import sys, time
    from pathlib import Path
    from doggies.commands.shepherd.post_meeting_abort import ChildAbortWatch
    from doggies.services.runlog import RunLog
    project, session = Path(sys.argv[1]), Path(sys.argv[2])
    with RunLog(cwd=project, dog="shepherd", run_kind="post-meeting-minutes") as runlog:
        with ChildAbortWatch(runlog, session, role="minutes", poll_s=0.05):
            print(runlog.dir, flush=True)
            time.sleep(60)  # 議事録の LLM を待っている子の代わり
    """
)


def _spawn_child(project: Path, session: Path, holder: dict, *, responsive: bool) -> int:
    """``run_with_stderr_tee`` で子を起こす（to_thread の中で呼ぶ）。止まった子は起動直後に SIGSTOP する。"""
    slot = child_stderr.current_child_slot()
    assert slot is not None
    holder["slot"] = slot
    cmd = (
        [sys.executable, "-c", _CHILD, str(project), str(session)]
        if responsive
        else [sys.executable, "-c", "import time; time.sleep(60)"]
    )

    def stop_soon() -> None:
        assert _wait_for(lambda: slot.attached)
        if not responsive:
            os.kill(slot.pid, signal.SIGSTOP)  # type: ignore[arg-type]
        holder["started"] = True

    threading.Thread(target=stop_soon, daemon=True).start()
    return child_stderr.run_with_stderr_tee(cmd, cwd=project, env=dict(os.environ))


async def _host_with_child(tmp_path: Path, *, responsive: bool) -> tuple[RunLog, list[int], dict]:
    session = _session(tmp_path)
    exits: list[int] = []
    holder: dict = {}
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as runlog:
        with child_stderr.child_slot() as slot:
            with pma.HostAbortWatch(runlog, session, slot=slot, exit_process=exits.append, **FAST) as watch:
                watch.bind_loop(asyncio.get_running_loop())
                waiting = asyncio.ensure_future(
                    asyncio.to_thread(_spawn_child, tmp_path, session, holder, responsive=responsive)
                )
                await asyncio.to_thread(_wait_for, lambda: holder.get("started"))
                await asyncio.sleep(0.5)  # 子が中断ファイルを見張り始めるまで
                _abort(session)
                await asyncio.to_thread(_wait_for, lambda: exits)
                # 実際のプロセスはここで終わっている。差し替えた exit は戻るので、RunLog を閉じる前の記録を取る
                holder["summary"] = json.loads(runlog.summary_path.read_text(encoding="utf-8"))
                await asyncio.wait_for(waiting, timeout=10)  # 子が終わっている（孤児にしない）
    return runlog, exits, holder


@pytest.mark.skipif(sys.platform == "win32", reason="子の起動に POSIX の sys.executable -c を使う")
async def test_abort_dumps_host_and_child_stacks_and_fails_the_run(tmp_path: Path) -> None:
    """AC-1: 中断要求で host と子が stack_dumped を残し、子が終わり、host は失敗として閉じる。"""
    runlog, exits, holder = await _host_with_child(tmp_path, responsive=True)

    host_dump = _named(runlog.dir, pma.STACK_DUMPED_EVENT)[0]["payload"]
    aborted = _named(runlog.dir, pma.ABORTED_EVENT)[0]["payload"]
    failed = _named(runlog.dir, "run_failed")[0]["payload"]
    summary = holder["summary"]
    child_runs = [
        p for p in (tmp_path / ".doggies" / "logs" / "shepherd").iterdir() if p.name.endswith("post-meeting-minutes")
    ]
    child_dump = _named(child_runs[0], pma.STACK_DUMPED_EVENT)[0]["payload"]
    child_summary = json.loads((child_runs[0] / "summary.json").read_text(encoding="utf-8"))

    assert exits == [pma.EXIT_CODE]
    assert host_dump["role"] == "host" and host_dump["reason"] == "abort"
    assert any(t["thread"] == "MainThread" for t in host_dump["threads"])
    assert host_dump["tasks"], "loop の task の待ち箇所も残す"
    assert aborted["child"] == "exited"
    assert failed["kind"] == "PostMeetingAborted"
    assert summary["status"] == "failed" and summary["error_type"] == "PostMeetingAborted"
    assert child_dump["role"] == "minutes"
    # 子の MainThread は -c のスクリプトの sleep で待っている（止まっていた箇所）
    assert any(t["thread"] == "MainThread" and 'File "<string>"' in t["stack"] for t in child_dump["threads"])
    assert child_summary["status"] == "failed"
    assert _named(runlog.dir, pma.CHILD_STACK_UNAVAILABLE_EVENT) == []


@pytest.mark.skipif(sys.platform == "win32", reason="SIGSTOP は POSIX のみ")
async def test_stopped_child_is_stopped_by_host_before_it_exits(tmp_path: Path) -> None:
    """AC-3: 応答しない子は host が止めてから終わる（子を孤児にしない）。"""
    runlog, exits, holder = await _host_with_child(tmp_path, responsive=False)

    stopped = _named(runlog.dir, pma.CHILD_STOPPED_EVENT)[0]["payload"]
    assert exits == [pma.EXIT_CODE]
    assert _named(runlog.dir, pma.CHILD_STACK_UNAVAILABLE_EVENT)
    assert stopped["outcome"] in {"terminated", "killed"}
    assert not holder["slot"].alive()
    assert _named(runlog.dir, pma.ABORTED_EVENT)[0]["payload"]["child"] in {"terminated", "killed"}


async def test_abort_works_while_the_loop_is_blocked(tmp_path: Path) -> None:
    """AC-2: loop が同期処理で塞がっていても、記録して終わる（loop の協力を要らない）。"""
    session = _session(tmp_path)
    exits: list[int] = []
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as runlog:
        with pma.HostAbortWatch(runlog, session, exit_process=exits.append, **FAST) as watch:
            watch.bind_loop(asyncio.get_running_loop())
            threading.Timer(0.2, _abort, args=(session,)).start()
            time.sleep(1.0)  # 同期で loop を塞ぐ（パイプへの write で詰まった host の代わり）
            exited_while_blocked = list(exits)
            summary = json.loads(runlog.summary_path.read_text(encoding="utf-8"))

    assert exited_while_blocked == [pma.EXIT_CODE]
    assert summary["status"] == "failed"
    assert _named(runlog.dir, pma.ABORTED_EVENT)[0]["payload"]["child"] == "none"


async def test_no_abort_without_request(tmp_path: Path) -> None:
    """AC-4: 中断要求が無ければ何もしない。前回の要求は消してから見る。会議を畳む停止ファイルは中断ではない。"""
    session = _session(tmp_path)
    _abort(session)  # 前回の残り
    exits: list[int] = []
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as runlog:
        with pma.HostAbortWatch(runlog, session, exit_process=exits.append, **FAST):
            (session / HOST_STOP_SENTINEL_FILENAME).touch()
            await asyncio.sleep(0.5)
            (session / HOST_STOP_SENTINEL_FILENAME).touch()
            await asyncio.sleep(0.5)

    assert exits == []
    assert _named(runlog.dir, pma.ABORTED_EVENT) == []
    assert not (session / POST_MEETING_ABORT_FILENAME).exists()


def _fast_host_watch(monkeypatch) -> list[int]:
    """host の見張りを短い間隔にし、プロセスを終わらせる代わりに終了コードを記録させる。"""
    exits: list[int] = []
    original = pma.HostAbortWatch.__init__

    def init(self, *args, **kwargs):
        original(self, *args, **{**kwargs, **FAST, "exit_process": exits.append})

    monkeypatch.setattr(pma.HostAbortWatch, "__init__", init)
    return exits


@pytest.mark.skipif(sys.platform == "win32", reason="テストの偽コンテナ（sh -c）が Windows で動かないため")
def test_container_join_post_meeting_watches_for_abort(tmp_path: Path, monkeypatch) -> None:
    """#3368 AC-5: コンテナ参加の後の会議後処理も、中断要求で子を止めて記録して終わる（listen と同じ）。"""
    from unittest.mock import patch

    from doggies.commands.shepherd import container
    from doggies.commands.shepherd import listen
    from doggies.commands.shepherd import post_meeting as pm

    from .conftest import patch_fake_container_join

    session = patch_fake_container_join(monkeypatch, tmp_path, session_ts="20261101-100000")
    (session / "transcript.txt").write_text("[remote] hi\n", encoding="utf-8")
    exits = _fast_host_watch(monkeypatch)

    async def stuck_child(*_a, **_k):
        _abort(session)
        await asyncio.to_thread(_wait_for, lambda: exits)
        return 1, pm.PostMeetingResult()

    monkeypatch.setattr(pm, "generate_minutes_confined", stuck_child)
    monkeypatch.setattr(listen, "resolve_notification_plan", lambda _d: listen.NotificationPlan(None))
    with patch.object(pm, "console"):
        container.run_container_join(str(tmp_path), join_url="https://zoom.us/j/1")

    (run_dir,) = (tmp_path / ".doggies" / "logs" / "shepherd").glob("*-join")
    assert exits == [pma.EXIT_CODE]
    assert _named(run_dir, pma.STACK_DUMPED_EVENT)[0]["payload"]["role"] == "host"


async def test_regenerate_path_watches_for_abort(tmp_path: Path, monkeypatch) -> None:
    """AC-5: 作り直しの会議後処理（confined 子を待つ host）も中断要求で記録して終わる（#3352）。"""
    from unittest.mock import patch

    from doggies.commands.shepherd import post_meeting as pm
    from doggies.domain.shepherd.types import ListenSessionConfig

    session = _session(tmp_path)
    exits = _fast_host_watch(monkeypatch)

    async def begin(*_a, **_k):
        return frozenset({"minutes"})

    async def stuck_child(*_a, **_k):
        _abort(session)
        await asyncio.to_thread(_wait_for, lambda: exits)
        return 1, pm.PostMeetingResult()

    monkeypatch.setattr(pm, "_begin_post_meeting", begin)
    monkeypatch.setattr(pm, "generate_minutes_confined", stuck_child)
    config = ListenSessionConfig(
        abs_dir=tmp_path,
        session_ts=session.name,
        agent="shepherd",
        slack_enabled=False,
        backend_name="claude",
        join_url=None,
    )
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="regenerate-minutes") as runlog, patch.object(pm, "console"):
        await pm._run_post_meeting_confined(
            config,
            broadcast=None,
            transcript=None,
            interactive=False,
        )

    assert exits == [pma.EXIT_CODE]
    assert _named(runlog.dir, pma.STACK_DUMPED_EVENT)[0]["payload"]["role"] == "host"


def test_abort_command_writes_the_abort_request(tmp_path: Path) -> None:
    from doggies.cli import cli

    session = _session(tmp_path)
    result = CliRunner().invoke(cli, ["shepherd", "abort", str(tmp_path), "--session-ts", session.name])

    assert result.exit_code == 0, result.output
    assert (session / POST_MEETING_ABORT_FILENAME).is_file()
    assert not (session / HOST_STOP_SENTINEL_FILENAME).exists()


def test_doctor_persona_knows_the_abort_vocabulary() -> None:
    """AC-7: 足した語彙は doctor の正典に載っている。"""
    doctor = (Path(__file__).resolve().parents[2] / "core" / "doctor" / "shepherd" / "postmeeting-abort.md").read_text(
        encoding="utf-8"
    )
    for name in (
        pma.ABORTED_EVENT,
        pma.STACK_DUMPED_EVENT,
        pma.CHILD_STACK_UNAVAILABLE_EVENT,
        pma.CHILD_STOPPED_EVENT,
        POST_MEETING_ABORT_FILENAME,
        "PostMeetingAborted",
        "shepherd abort",
    ):
        assert name in doctor, name


def test_child_script_is_importable() -> None:
    """子のテスト用スクリプトが今の環境で動く（上のテストの前提）。"""
    out = subprocess.run(
        [sys.executable, "-c", "import doggies.commands.shepherd.post_meeting_abort"], capture_output=True
    )
    assert out.returncode == 0, out.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="symlink の作成に権限が要る")
def test_abort_command_does_not_follow_symlinks_in_session_dir(tmp_path: Path) -> None:
    """session は檻の子が書ける場所。host の CLI は目印を symlink 越しに作らない。"""
    from doggies.cli import cli

    session = _session(tmp_path)
    victim = tmp_path / "host-file.txt"
    (session / POST_MEETING_ABORT_FILENAME).symlink_to(victim)
    result = CliRunner().invoke(cli, ["shepherd", "abort", str(tmp_path), "--session-ts", session.name])

    assert result.exit_code != 0
    assert not victim.exists()
