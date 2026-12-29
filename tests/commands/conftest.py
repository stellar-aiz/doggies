"""Shared test doubles for ``tests/commands/``（#981 S5b）。"""

from __future__ import annotations

import asyncio
import io
import json
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, TypeVar

import pytest

from doggies.domain.common.ports import TurnResult
from doggies.services.confinement import CONFINEMENT_ENV, IN_CONTAINER_ENV


@contextmanager
def cp932_console():
    """``sys.stdout`` / ``sys.stderr`` を **cp932 の実 stream** に差し替え、生バイトを yield する（#1996）。

    ja-JP Windows（ACP=932）でしか踏めない欠陥（desktop への出力が cp932 バイトで出る /
    CP932 外グリフでプロセスが落ちる）を ubuntu CI でも再現するための二重。``errors="strict"``
    にするのは、退避（``replace``）を入口 seam が明示的に当てたときだけ効かせて「素の端末」との
    差を検証できるようにするため（``tests/commands/test_jsonl_wire.py`` と同手口）。

    **fixture ではなく context manager である理由**: pytest の capture manager は setup
    フェーズの後（call の直前）に ``sys.stdout`` / ``sys.stderr`` を張り替えるので、fixture で
    差した stream はテスト本体に届かない（差した wrapper が GC されて土台の ``BytesIO`` まで
    閉じ、``I/O operation on closed file`` になる）。必ずテスト本体の中で ``with`` する。
    """
    out_raw, err_raw = io.BytesIO(), io.BytesIO()
    out = io.TextIOWrapper(out_raw, encoding="cp932", errors="strict", newline="")
    err = io.TextIOWrapper(err_raw, encoding="cp932", errors="strict", newline="")
    saved = (sys.stdout, sys.stderr)
    sys.stdout, sys.stderr = out, err
    try:
        yield out_raw, err_raw
    finally:
        sys.stdout, sys.stderr = saved
        for wrapper in (out, err):
            wrapper.flush()
            wrapper.detach()  # GC 時の close で BytesIO まで閉じさせない（with の外でも読める）


_T = TypeVar("_T")


def take_after_kill(take: Callable[[], _T], busy: type[Exception], timeout: float = 10.0) -> _T:
    """強制終了した持ち主のロックを、手で消さずに取り直す。取れるまで ``timeout`` 秒だけ待つ。

    Windows は、終わったプロセスのロックをすぐには外さないことがある（解放の時期は OS の資源次第と
    ``LockFileEx`` の仕様にある）。並列で回すと持ち主を止めた直後は ``busy`` になりうる（#576）。
    """
    deadline = time.monotonic() + timeout
    while True:
        try:
            return take()
        except busy:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.05)


def read_runlog_events(runlog_dir: Path) -> list[dict]:
    """RunLog の ``events.jsonl`` を 1 行 1 dict で読む（``tests/services/test_runlog.py`` と同形）。"""
    return [
        json.loads(line)
        for line in (runlog_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


@pytest.fixture
def confined_home_with_orphan(tmp_path, monkeypatch):
    """confined 子プロセスの再現環境（#1565）。

    「user scope に orphan を抱え、かつ実際に書き込めない ``~/.claude/skills``」＝ 本番で
    ``PermissionError`` を引いた状態を作る。orphan があると ``_install_skills`` が prune 結果を
    manifest に書きに行き、seatbelt の write-deny に当たって即死していた。

    enforcement は ``seatbelt`` に固定する。guard は「子が自分の user scope を持つか」という
    enforcement の宣言で分岐するため、固定しないと**実行 OS で意味が変わる**（Windows CI では
    子が install する側になり、guard を検証したことにならない）。

    ``chmod(0o500)`` は teardown で必ず戻す（戻さないと pytest の ``tmp_path`` 掃除が EACCES で
    落ちる）。root / Windows では mode ビットが効かないが、その場合も「guard により書き込みが
    発生しない」という検証内容自体は成立するので skip はしない。
    """
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv(IN_CONTAINER_ENV, "1")
    monkeypatch.setenv(CONFINEMENT_ENV, "seatbelt")
    manifest = home / ".claude" / "skills" / ".doggies" / "manifest.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({"pug-tidy": "deadbeef"}))  # core に無い leaf = prune 対象
    manifest.parent.chmod(0o500)
    try:
        yield home
    finally:
        manifest.parent.chmod(0o700)


def make_project_dir(base: Path, name: str) -> Path:
    """``add_project`` が要求する project marker（``0_KeyContext``）付きフォルダを作る。

    ``test_project.py``/``test_project_cli.py`` で内容が重複していたものをここへ集約
    （#1303）。
    """
    proj = base / name
    (proj / "0_KeyContext").mkdir(parents=True)
    return proj


class FakeAsyncProc:
    """``asyncio.subprocess.Process`` のテストダブル。

    ``BwrapWorker``/``SeatbeltWorker``/``WindowsWorker`` の ``astop``（``terminate``）/``kill``/``wait``
    を実プロセスを起動せず検証するため、``test_bwrap.py``/``test_seatbelt.py``/``test_windows.py`` が
    共有する（3 ファイルで内容が重複していたものをここへ集約）。
    """

    def __init__(self, rc: int = 0) -> None:
        self._rc = rc
        self.waited = False
        self.terminated = False
        self.killed = False

    def terminate(self) -> None:
        self.terminated = True

    def kill(self) -> None:
        self.killed = True

    async def wait(self) -> int:
        self.waited = True
        return self._rc


def squash(text: str) -> str:
    """空白を全て畳む（#1363）。

    rich Console は非 TTY で 80 桁 wrap し、折り返しは空白位置で起きて空白自体が消える。
    空白を含む長い文言を substring 検証するときは、両辺をこれで畳んでから比較する。
    """
    return "".join(text.split())


def write_worker_runlog(project: Path, session_ts: str, costs: list[float | None]) -> str:
    """confined worker が自分の RunLog に書く形（``listen_worker_start`` + ``turn_metrics``）を再現する。

    listen broker（``test_shepherd_listen_worker.py``）などが同じ費用集計（#1966 / #2202）を検証するため共有する。
    """
    from doggies.services.runlog import RunLog

    worker_log = RunLog(cwd=project, dog="shepherd", run_kind="listen-worker")
    worker_log.event_sync("listen_worker_start", stage="listen", agent="shepherd", session_ts=session_ts)
    for cost in costs:
        if cost is None:
            worker_log.event_sync("turn_metrics", stage="pre_meeting", input_tokens=10)
        else:
            worker_log.event_sync("turn_metrics", stage="pre_meeting", input_tokens=10, cost_usd=cost)
    return worker_log.run_id


class FakeConfinedWorker:
    """``confinement.ConfinedWorker`` のテストダブル（astop / kill / wait の呼び出し順を記録）。

    listen broker（``test_shepherd_listen_worker.py``）などが同じ停止規律（``astop`` → ``wait``、2 回目シグナルで
    のみ ``kill``）を検証するため共有する（#1438/#1439）。

    ``exit_code`` は ``wait()`` が返す値（既定 0 = graceful stop）。非 0 を返させると、親が
    worker の失敗を観測できているかを検証できる（#1565）。
    """

    def __init__(self, name: str = "doggies-shepherd-worker-test", exit_code: int = 0) -> None:
        self.name = name
        self.calls: list[str] = []
        self.exit_code = exit_code

    async def astop(self) -> None:
        self.calls.append("astop")

    async def kill(self) -> None:
        self.calls.append("kill")

    async def wait(self) -> int:
        self.calls.append("wait")
        return self.exit_code


class FakeTranscript:
    """``TranscriptStore`` の最小ダブル（``read_all`` だけを持つ）。

    post-meeting の入力ガードを検証する 2 モジュール（``test_shepherd_post_meeting_gate.py`` /
    ``test_shepherd_post_meeting_broadcast.py``）が同じ形を必要とするため、ここへ集約する（#1557）。
    """

    def __init__(self, text: str = "[onsite] 発話") -> None:
        self._text = text

    def read_all(self) -> str:
        return self._text


class ScriptedBackend:
    """``resolve_backend`` スタブ（async context manager + turn）。turn ごとに scripted 応答を返す。

    post-meeting の one-shot stage を回す 2 モジュール（``test_shepherd.py`` の retry / repair 単体と
    ``test_shepherd_post_meeting_minutes.py`` の子プロセス end-to-end）が同じ形を必要とするため、ここへ集約する
    （#1700。sibling の test モジュールから import すると collection 順の副作用を持ち込む）。
    """

    def __init__(self, responses: list[str]) -> None:
        self._responses = responses
        self.turn_prompts: list[str] = []

    async def __aenter__(self) -> "ScriptedBackend":
        return self

    async def __aexit__(self, *exc: object) -> bool:
        return False

    async def turn(self, prompt: str) -> "TurnResult":
        self.turn_prompts.append(prompt)
        return TurnResult(text=self._responses[len(self.turn_prompts) - 1], session_id="sess-1")


class ExplodingBackend(ScriptedBackend):
    """``turn`` が必ず ``error`` を投げる backend（線が切れた session の代役）。#1700。"""

    def __init__(self, error: Exception) -> None:
        super().__init__([])
        self._error = error

    async def turn(self, prompt: str) -> "TurnResult":
        self.turn_prompts.append(prompt)
        raise self._error


class MissingResumeSDKClient:
    """``ClaudeSDKClient`` の代役。``--resume`` 先の記録が無い CLI と同じ ``ResultError`` を返す（#2610）。

    2026-10-20 実測の形（``errors`` に ``No conversation found with session ID: <sid>``）。
    """

    def __init__(self, options=None, transport=None) -> None:
        self.session_id = (options.extra_args or {}).get("resume") if options is not None else None

    async def __aenter__(self) -> "MissingResumeSDKClient":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def query(self, prompt: object) -> None:
        return None

    async def receive_response(self):
        from claude_agent_sdk import ResultError

        if False:
            yield
        raise ResultError(
            "CLI failed",
            data={
                "subtype": "error_during_execution",
                "errors": [f"No conversation found with session ID: {self.session_id}"],
            },
            exit_code=1,
        )


@pytest.fixture
def finished(monkeypatch):
    """``await finished(n)`` waits until ``n`` turns of a conversation host have ended.

    A conversation takes one request at a time (Issue #386), so a test driver sends the next prompt only
    after the previous turn's terminal event.
    """
    from doggies.commands.conversation_host import ConversationHost

    ended: list[str] = []
    waiters: list[asyncio.Event] = []
    original = ConversationHost.run_turn

    async def run_turn(self, backend, turn):
        try:
            await original(self, backend, turn)
        finally:
            ended.append(turn.key)
            for waiter in waiters:
                waiter.set()

    monkeypatch.setattr(ConversationHost, "run_turn", run_turn)

    async def wait(n: int) -> None:
        waiter = asyncio.Event()
        waiters.append(waiter)
        try:
            async with asyncio.timeout(5):
                while len(ended) < n:
                    await waiter.wait()
                    waiter.clear()
        finally:
            waiters.remove(waiter)

    return wait
