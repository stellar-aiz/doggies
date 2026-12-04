"""Windows で asyncio の signal handler が使えない環境の停止経路（#1699）のテスト。

``loop.add_signal_handler`` は Windows（Proactor loop）では無条件に ``NotImplementedError`` を
送出する。実 Windows を使わず、同じ例外を投げる loop を注入して OS 非依存に固定する:

- ``_install_stop_signal_handlers`` が例外を漏らさない（AC-1）
- broker teardown 後も host の SIGINT/SIGTERM handler が SIG_DFL に戻らない（#1728 AC-6）
- ``run_listen`` の error wire / summary.json が空メッセージ例外でも失敗種別を残す（AC-5）
- host 停止センチネル: ``shepherd stop``（``request_listen_stop``）が host 専用ファイルを書き、
  worker 用センチネル（``listen-worker.stop``）では host の watch が発火しない（AC-6）
- post-meeting は confined プロセスを起動できなくても in-process へ降格せず、OS を問わず失敗で終わる（#3352）
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import signal
import sys

import click
import pytest

from doggies.commands.shepherd import listen, post_meeting
from doggies.commands.shepherd.listen_ipc import (
    HOST_STOP_SENTINEL_FILENAME,
    request_listen_stop,
    watch_stop_sentinel,
)
from doggies.domain.shepherd.types import ListenSessionConfig
from doggies.paths import SESSIONS_DIR
from doggies.services import confinement


def _raise_not_implemented(*_args, **_kwargs):
    raise NotImplementedError


async def test_install_stop_signal_handlers_swallows_not_implemented(monkeypatch):
    loop = asyncio.get_running_loop()
    monkeypatch.setattr(loop, "add_signal_handler", _raise_not_implemented)
    stop = asyncio.Event()
    listen._install_stop_signal_handlers(stop)  # 例外が伝播しないこと（AC-1）
    assert not stop.is_set()


def test_run_listen_error_message_falls_back_to_exception_type(tmp_path, monkeypatch):
    """str() が空の例外で落ちても、wire の error と summary.json に例外種別が残る（AC-5）。"""

    async def boom(*_args, **_kwargs):
        raise NotImplementedError

    monkeypatch.setattr(listen, "_listen", boom)
    wire = io.StringIO()
    with pytest.raises(NotImplementedError):
        listen.run_listen(str(tmp_path), wire_out=wire)

    envelopes = [json.loads(line) for line in wire.getvalue().splitlines()]
    error = next(e for e in envelopes if e["event"] == "error")
    assert error["payload"]["message"] == "NotImplementedError"

    run_dir = next((tmp_path / ".doggies" / "logs" / "shepherd").iterdir())
    summary = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
    assert summary["status"] == "failed"
    assert summary["error_type"] == "NotImplementedError"
    assert summary["error_message"] == "NotImplementedError"


def test_host_sentinel_name_differs_from_worker():
    """host / worker のセンチネルは同じ session_dir に置かれるため別名が必須（AC-6）。"""
    assert HOST_STOP_SENTINEL_FILENAME != confinement.STOP_SENTINEL_FILENAME


async def test_host_sentinel_watch_ignores_worker_sentinel(tmp_path):
    """worker 停止（WindowsWorker.astop 相当の touch）では host の stop が立たない（AC-6）。"""
    stop = asyncio.Event()
    task = asyncio.create_task(
        watch_stop_sentinel(tmp_path, stop, sentinel_name=HOST_STOP_SENTINEL_FILENAME, poll_s=0.01)
    )
    (tmp_path / confinement.STOP_SENTINEL_FILENAME).touch()
    await asyncio.sleep(0.05)
    assert not stop.is_set()

    (tmp_path / HOST_STOP_SENTINEL_FILENAME).touch()
    await asyncio.wait_for(stop.wait(), timeout=2.0)
    await asyncio.wait_for(task, timeout=2.0)


def test_request_listen_stop_touches_host_sentinel(tmp_path):
    session_ts = "20260810-132306"
    session_dir = tmp_path / SESSIONS_DIR / session_ts
    session_dir.mkdir(parents=True)

    sentinel = request_listen_stop(str(tmp_path), session_ts)

    assert sentinel == session_dir / HOST_STOP_SENTINEL_FILENAME
    assert sentinel.is_file()


def test_request_listen_stop_rejects_unknown_session(tmp_path):
    with pytest.raises(click.ClickException):
        request_listen_stop(str(tmp_path), "20260810-999999")


def test_request_listen_stop_rejects_escaping_session_ts(tmp_path):
    (tmp_path / "outside").mkdir()
    with pytest.raises(click.ClickException):
        request_listen_stop(str(tmp_path), "../../outside")


def _default_handler(sig: signal.Signals):
    """``loop.remove_signal_handler`` が戻す既定 handler（SIGINT だけ SIG_DFL ではない）。"""
    return signal.default_int_handler if sig is signal.SIGINT else signal.SIG_DFL


class _FakeWorker:
    """``_kill_worker_on_second_signal`` が触るのは ``kill`` だけなので最小の代役。"""

    def __init__(self) -> None:
        self.killed = False

    async def kill(self) -> None:
        self.killed = True


async def _drive_kill_waiter_teardown() -> None:
    """``_kill_worker_on_second_signal`` を「signal 無しで cancel」＝ worker が猶予内に
    graceful exit した通常経路（``_teardown_confined_worker``）と同じ形で走らせる。
    """
    task = asyncio.create_task(listen._kill_worker_on_second_signal(_FakeWorker()))  # type: ignore[arg-type]
    await asyncio.sleep(0)  # handler 設置まで進める
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


_POSIX_SIGNAL_HANDLERS = pytest.mark.skipif(
    sys.platform == "win32",
    reason="asyncio の signal handler は Windows では使えない（停止は listen_ipc のセンチネルで行う）",
)


@_POSIX_SIGNAL_HANDLERS
async def test_kill_waiter_teardown_restores_host_stop_handler(monkeypatch):
    """broker teardown 後も SIGINT/SIGTERM が SIG_DFL に戻らず、host の ``stop`` に合流する（#1728 AC-6）。

    ここが SIG_DFL に戻ると、post-meeting（議事録生成）中に着弾した SIGTERM が host を即死させ、
    Slack 投稿・``summary.json`` の確定・confined 一時領域の掃除が失われる。
    """
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    monkeypatch.setattr(listen, "_host_stop_event", None)
    try:
        listen._install_stop_signal_handlers(stop)
        await _drive_kill_waiter_teardown()

        for sig in (signal.SIGINT, signal.SIGTERM):
            assert signal.getsignal(sig) is not _default_handler(sig), f"{sig.name} の handler が消えている"

        # SIG_DFL でないことを確かめた上で、実際に届けて host の stop に合流することまで見る。
        assert not stop.is_set()
        signal.raise_signal(signal.SIGTERM)
        await asyncio.wait_for(stop.wait(), timeout=2.0)
    finally:
        for sig in (signal.SIGINT, signal.SIGTERM):
            with contextlib.suppress(NotImplementedError, ValueError, RuntimeError):
                loop.remove_signal_handler(sig)


@_POSIX_SIGNAL_HANDLERS
async def test_kill_waiter_teardown_removes_handler_without_host_stop(monkeypatch):
    """host handler を貼っていないプロセス（``run_container_join``）は従来どおり remove する（#1728）。"""
    monkeypatch.setattr(listen, "_host_stop_event", None)
    await _drive_kill_waiter_teardown()

    for sig in (signal.SIGINT, signal.SIGTERM):
        assert signal.getsignal(sig) is _default_handler(sig)


@pytest.mark.parametrize("platform", ["win32", "darwin"])
async def test_post_meeting_fails_without_degrading_when_confinement_cannot_start(tmp_path, monkeypatch, platform):
    """confined プロセスを起動できなければ、OS を問わず理由つきの失敗で終わる（#3352 AC-4）。

    以前は Windows だけ in-process（檻の外）へ降格していた。今は檻の外で議事録を作る経路が無い。
    """
    session_ts = "20260101-120000"
    session_dir = tmp_path / SESSIONS_DIR / session_ts
    session_dir.mkdir(parents=True)
    (session_dir / "transcript.txt").write_text("こんにちは", encoding="utf-8")

    def cannot_start(*_args, **_kwargs):
        raise click.ClickException("未知の confinement 方式です: bogus")

    marked: list[str] = []
    monkeypatch.setattr("doggies.services.confinement.run_confined", cannot_start)
    monkeypatch.setattr(post_meeting, "_mark_post_meeting_failed", marked.append)
    monkeypatch.setattr(sys, "platform", platform)
    wire = io.StringIO()
    await post_meeting._run_post_meeting_confined(
        ListenSessionConfig(abs_dir=tmp_path, session_ts=session_ts),
        broadcast=None,
        transcript=listen._FileTranscriptStore(session_dir / "transcript.txt"),
        interactive=False,
        wire_out=wire,
    )

    events = [json.loads(line) for line in wire.getvalue().splitlines()]
    failed = [e for e in events if e["event"] == "post_meeting_failed"]
    assert len(failed) == 1
    assert "未知の confinement 方式です: bogus" in failed[0]["payload"]["error"]
    assert "regenerate-minutes" in failed[0]["payload"]["error"]
    assert marked and "bogus" in marked[0]
    assert not any(e["event"] == "minutes_written" for e in events)
    assert not hasattr(post_meeting, "_run_post_meeting_console")
