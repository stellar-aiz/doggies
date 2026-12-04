"""会議後の文字起こしは利用者の操作に譲る: スレッド数は全コア − 2、優先度は 1 段低く（#2987）。"""

from __future__ import annotations

import asyncio
import subprocess
import sys

import pytest

from doggies.services import whisper

_BELOW_NORMAL_PRIORITY_CLASS = 0x4000  # Windows の値。Windows 以外の subprocess には定義が無い


class _FakeProc:
    def __init__(self, *, returncode=0, hang=False):
        self.pid = 4321
        self.returncode = None
        self._final = returncode
        self._hang = hang

    async def communicate(self):
        if self._hang:
            await asyncio.sleep(3600)
        self.returncode = self._final
        return "発言\n".encode(), b""

    def kill(self):
        self.returncode = -9

    async def wait(self):
        return self.returncode


@pytest.fixture
def spawn(monkeypatch, tmp_path):
    """``create_subprocess_exec`` を差し替え、渡された引数を記録する。"""
    monkeypatch.setattr(whisper, "preflight_file", lambda language, **_: (tmp_path / "whisper-cli", tmp_path / "m.bin"))
    calls = []
    proc_kwargs = {}

    async def fake_exec(*args, **kwargs):
        calls.append((args, kwargs))
        return _FakeProc(**proc_kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    return calls, proc_kwargs


@pytest.mark.parametrize(("count", "expected"), [(6, 4), (3, 1), (2, 1), (1, 1), (None, 2)])
@pytest.mark.asyncio
async def test_threads_are_logical_processors_minus_two_at_least_one(spawn, monkeypatch, tmp_path, count, expected):
    """AC-1: 論理プロセッサ数 6・3・2・1・None → 4・1・1・1・2。"""
    calls, _ = spawn
    monkeypatch.setattr(whisper.os, "cpu_count", lambda: count)
    monkeypatch.setattr(whisper.os, "setpriority", lambda *a: None, raising=False)
    run = await whisper.run_file(tmp_path / "a.wav")
    args = list(calls[0][0])
    assert int(args[args.index("--threads") + 1]) == expected and run.threads == expected


@pytest.fixture
def windows(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", _BELOW_NORMAL_PRIORITY_CLASS, raising=False)

    def not_on_windows(*a):
        raise AssertionError("Windows では setpriority を使わない")

    monkeypatch.setattr(whisper.os, "setpriority", not_on_windows, raising=False)


@pytest.mark.parametrize("outcome", ["ok", "nonzero", "timeout"])
@pytest.mark.asyncio
async def test_windows_spawns_below_normal_and_reports_it_on_every_outcome(
    spawn, windows, monkeypatch, tmp_path, outcome
):
    """AC-2: Windows は起動時に通常以下の優先度クラスを渡し、正常・非 0・タイムアウトのどれでも below_normal。"""
    calls, proc_kwargs = spawn
    if outcome == "nonzero":
        proc_kwargs["returncode"] = 1
    if outcome == "timeout":
        proc_kwargs["hang"] = True
        monkeypatch.setattr(whisper, "FILE_TRANSCRIBE_TIMEOUT_SEC", 0.01)
    run = await whisper.run_file(tmp_path / "a.wav")
    assert calls[0][1]["creationflags"] == _BELOW_NORMAL_PRIORITY_CLASS
    assert run.priority == "below_normal"
    assert (run.text is not None) is (outcome == "ok")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX の setpriority")
@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (None, "below_normal"),
        (PermissionError("denied"), "lower_failed"),
        (ProcessLookupError(3, "No such process"), "already_exited"),
    ],
)
@pytest.mark.asyncio
async def test_posix_lowers_the_child_right_after_spawn(spawn, monkeypatch, tmp_path, error, expected):
    """AC-3: Windows 以外は起動直後に子の pid の nice を 10 にし、creationflags は渡さない。
    setpriority が OSError なら lower_failed として記録し、文字起こしは続ける。
    下げる前に子が終わっていた（ProcessLookupError）なら already_exited と分ける（#3045）。"""
    calls, _ = spawn
    lowered = []

    def setpriority(which, pid, nice):
        if error is not None:
            raise error
        lowered.append((which, pid, nice))

    monkeypatch.setattr(whisper.os, "setpriority", setpriority)
    run = await whisper.run_file(tmp_path / "a.wav")
    assert lowered == ([] if error else [(whisper.os.PRIO_PROCESS, 4321, 10)])
    assert "creationflags" not in calls[0][1]
    assert run.priority == expected and run.text == "発言"
