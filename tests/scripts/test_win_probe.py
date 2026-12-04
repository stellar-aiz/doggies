"""``scripts/win_probe.py`` の launch 失敗 degrade 経路テスト（#2024）。

実マイク・SAPI 音声合成・実 confined worker 起動は使わない（$0 契約・コスト回避）。
``stage_listen_e2e`` が実際に spawn する ``doggies shepherd listen --json`` 部分は
検証対象から外し、#2024 で追加した「degrade 検知後の後始末」ロジック
（``_stop_and_await_exit`` / ``_finish_after_launch_failure``）と、
``_clean_child_env`` の環境変数処理を合成データで検証する。
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
from pathlib import Path


_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "win_probe.py"

# scripts/ は package ではないので spec 経由で load する（tests/scripts/test_check_pyright_baseline.py
# と同じ手法）。``_WireObservation`` は dataclass のため、``sys.modules`` に登録してから
# exec_module しないと dataclasses が ``cls.__module__`` を解決できず AttributeError になる。
_spec = importlib.util.spec_from_file_location("win_probe", _SCRIPT)
assert _spec is not None and _spec.loader is not None
win_probe = importlib.util.module_from_spec(_spec)
sys.modules["win_probe"] = win_probe
_spec.loader.exec_module(win_probe)


class _FakeProc:
    """``asyncio.subprocess.Process`` の ``wait()`` だけを模す。"""

    def __init__(self, *, hang: bool = False) -> None:
        self.hang = hang
        self.waited = False

    async def wait(self) -> int:
        self.waited = True
        if self.hang:
            await asyncio.Event().wait()  # 永久に返らない（timeout で刈られる想定）
        return 0


# ---------------------------------------------------------------------------
# _stop_and_await_exit
# ---------------------------------------------------------------------------


async def test_stop_and_await_exit_requests_stop_when_session_ts_present(monkeypatch, tmp_path):
    calls: list[tuple[Path, str]] = []

    async def fake_request_graceful_stop(project: Path, session_ts: str) -> None:
        calls.append((project, session_ts))

    monkeypatch.setattr(win_probe, "_request_graceful_stop", fake_request_graceful_stop)
    proc = _FakeProc()

    ok = await win_probe._stop_and_await_exit(proc, tmp_path, "20260910-120000")

    assert ok is True
    assert proc.waited is True
    assert calls == [(tmp_path, "20260910-120000")]


async def test_stop_and_await_exit_skips_stop_when_session_ts_absent(monkeypatch, tmp_path):
    calls: list[tuple[Path, str]] = []

    async def fake_request_graceful_stop(project: Path, session_ts: str) -> None:
        calls.append((project, session_ts))

    monkeypatch.setattr(win_probe, "_request_graceful_stop", fake_request_graceful_stop)
    proc = _FakeProc()

    ok = await win_probe._stop_and_await_exit(proc, tmp_path, None)

    assert ok is True  # stop 要求はしないが自然終了は待つ（既存分岐と同じ）
    assert calls == []


async def test_stop_and_await_exit_returns_false_on_timeout(monkeypatch, tmp_path):
    async def fake_request_graceful_stop(project: Path, session_ts: str) -> None:
        return None

    monkeypatch.setattr(win_probe, "_request_graceful_stop", fake_request_graceful_stop)
    monkeypatch.setattr(win_probe, "_LISTEN_EXIT_TIMEOUT_S", 0.05)
    proc = _FakeProc(hang=True)

    ok = await win_probe._stop_and_await_exit(proc, tmp_path, "20260910-120000")

    assert ok is False


# ---------------------------------------------------------------------------
# _finish_after_launch_failure（#2024 の中心ロジック）
# ---------------------------------------------------------------------------


async def test_finish_after_launch_failure_confirms_transcript_when_recording_continued(monkeypatch, tmp_path):
    """degrade 検知後、graceful stop を要求し、録音が残っていれば transcript_exists=True。"""
    stop_calls: list[tuple[Path, str]] = []

    async def fake_request_graceful_stop(project: Path, session_ts: str) -> None:
        stop_calls.append((project, session_ts))

    monkeypatch.setattr(win_probe, "_request_graceful_stop", fake_request_graceful_stop)

    session_ts = "20260910-093000"
    session_dir = tmp_path / win_probe.SESSIONS_DIR / session_ts
    session_dir.mkdir(parents=True)
    (session_dir / "transcript.txt").write_text("[onsite] 議論しました。\n", encoding="utf-8")

    obs = win_probe._WireObservation(
        session_ts=session_ts,
        launch_failure={
            "tracking": "#1909 G1",
            "enforcement": "windows-tool-gate",
            "error": "worker の起動に失敗しました。",
            "degraded": True,
        },
    )
    proc = _FakeProc()

    result = await win_probe._finish_after_launch_failure(proc, tmp_path, obs)

    assert result["ok"] is False
    assert result["blocked"] == "#1909 G1"
    assert result["enforcement"] == "windows-tool-gate"
    assert result["degraded"] is True
    assert result["graceful_exit"] is True
    assert result["transcript_exists"] is True
    assert stop_calls == [(tmp_path, session_ts)]


async def test_finish_after_launch_failure_reports_missing_transcript(monkeypatch, tmp_path):
    """録音が実際には残っていなければ transcript_exists=False で正直に報告する（見て見ぬふりをしない）。"""

    async def fake_request_graceful_stop(project: Path, session_ts: str) -> None:
        return None

    monkeypatch.setattr(win_probe, "_request_graceful_stop", fake_request_graceful_stop)

    session_ts = "20260910-094500"
    obs = win_probe._WireObservation(
        session_ts=session_ts,
        launch_failure={"tracking": "#1909 G1", "degraded": True},
    )
    proc = _FakeProc()

    result = await win_probe._finish_after_launch_failure(proc, tmp_path, obs)

    assert result["transcript_exists"] is False
    assert result["graceful_exit"] is True


async def test_finish_after_launch_failure_without_session_ts_does_not_request_stop(monkeypatch, tmp_path):
    """session_ts を観測できていない防御的分岐: stop は要求せず transcript も確認できない。"""
    calls: list[object] = []

    async def fake_request_graceful_stop(*args, **kwargs) -> None:
        calls.append((args, kwargs))

    monkeypatch.setattr(win_probe, "_request_graceful_stop", fake_request_graceful_stop)

    obs = win_probe._WireObservation(session_ts=None, launch_failure={"tracking": "#1909 G1"})
    proc = _FakeProc()

    result = await win_probe._finish_after_launch_failure(proc, tmp_path, obs)

    assert calls == []
    assert result["transcript_exists"] is False


# ---------------------------------------------------------------------------
# 注入手段: _clean_child_env（既定 False では通常フローに影響しない）
# ---------------------------------------------------------------------------


def test_clean_child_env_default_does_not_inject(monkeypatch):
    monkeypatch.delenv("DOGGIES_CONFINEMENT", raising=False)

    env = win_probe._clean_child_env()

    assert "DOGGIES_CONFINEMENT" not in env


def test_listen_green_condition_is_chat_and_pre_meeting():
    """会議中の助言（in_meeting spine）は #3185 で無くなった。緑判定は chat + pre_meeting の spine 開始。"""
    assert win_probe._WireObservation(spines_started=["chat", "pre_meeting"]).both_spines
    assert not win_probe._WireObservation(spines_started=["pre_meeting", "in_meeting"]).both_spines
