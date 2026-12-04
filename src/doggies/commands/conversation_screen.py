"""``{犬} chat`` を端末で開いたときの画面の driving host（#2193 / #3420 / #3424）。

画面の寿命で、自分自身を ``{犬} chat --json`` として起動した子を 1 本持つ。入力・停止・終了は
子の stdin JSONL、会話の判断は confined 子が担う。host は起動・wire・終了の観測だけを、その犬の
RunLog（run_kind ``chat-interactive``）に残し、prompt 本文は記録しない。

犬を問わない。犬ごとに違うもの（子へ足す引数、案内の文言、RunLog の犬の名前）は ``ScreenDog`` で
犬の側（``commands/{dog}``）から渡す。依頼の行は 2 匹とも ``{"type": "prompt", "text": …}`` で、``turn_key`` は
会話の側が作る。``ScreenDog.opening`` があれば、子が入力を待たずに始める最初のターンを、送った依頼と
同じに表示する（#3550）。フォルダの承認や入口の検査は、
犬の側が ``run_screen`` を呼ぶ前に済ませる。

2 匹の wire の差はここで吸収する（#3424）:

- ``ready`` に ``resumed`` が無い犬（Doberman）は、``chat_started`` の ``resume_session_id`` で再開を判断する
- ``turn_completed`` に ``stopped`` が無い犬（Doberman）は、``outcome == "stopped"`` で停止を判断する
- ターンの失敗で ``error`` に原因を載せない犬（Doberman は ``error`` の ``message`` が終了理由の名前
  ``turn_failed`` だけ）は、``turn_failed`` の ``reason`` を添えて表示する
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shlex
import signal
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import click

from doggies.paths import own_binary
from doggies.services.llm.effort import effort_cli_args
from doggies.services.runlog import RunLog
from doggies.services.subprocess_stderr import StderrTap

if TYPE_CHECKING:
    from doggies.tui.chat import ChatTUI

STAGE = "chat-interactive"
_POSIX = os.name == "posix"
_WIRE_LINE_LIMIT = 64 * 1024 * 1024
_SHUTDOWN_TIMEOUT_S = 30.0
NOTICE_STOPPED = "途中で停止しました。次の入力は続きとして送ります"
NOTICE_NOT_SENT = "送信前に停止しました。何も送られていません"
#: 終了理由の名前しか載らない ``error`` の ``message``（Doberman の ``ClickException("turn_failed")``）。
_BARE_TURN_FAILED = "turn_failed"
Spawn = Callable[[list[str]], Awaitable[asyncio.subprocess.Process]]
KillTree = Callable[[int], dict[str, Any]]


@dataclass(frozen=True)
class ScreenDog:
    """画面の犬ごとに違うもの。犬の側（``commands/{dog}``）が定数として持ち、``run_screen`` に渡す。"""

    #: ``doggies {name} chat`` の犬の名前。子の起動・続きの案内・RunLog の犬の名前に使う
    name: str
    #: 応答の見出しと入力欄の案内に出す呼び名（例「ハスキー」）
    assistant_name: str
    #: 会話ログの枠の題（例 ``Husky Chat``）
    title: str
    #: 子の ``{name} chat --json`` へ足す引数
    child_args: tuple[str, ...] = ()
    #: 子が入力を待たずに自分で始める最初のターンの依頼文。画面は利用者の行として出し、返答待ちにする
    opening: str | None = None


def dispatch_wire(tui: ChatTUI, record: dict) -> None:
    """子の wire を表示へ写す。停止結果は子が確定したものだけを表示する。"""
    event, payload = record.get("event"), record.get("payload") or {}
    if event == "chat_titled" and payload.get("title"):
        tui.set_title(str(payload["title"]))
    elif event == "preflight_warning":
        tui.add_warning(f"{payload.get('impact', '')}{payload.get('remedy', '')}")
    elif event == "tool_activity":
        tui.add_tool_activity(str(payload.get("tool") or "tool"), payload.get("input_hint"))
    elif event == "turn_completed":
        tui.add_reply(str(payload.get("text") or ""))
        # Husky は ``stopped``、Doberman は ``outcome`` だけを載せる（どちらも同じ判断）。
        if payload.get("stopped") or payload.get("outcome") == "stopped":
            tui.add_notice(NOTICE_STOPPED)
        tui.set_busy(False)
    elif event == "turn_stopped" and payload.get("stop_result") == "not_sent":
        tui.add_notice(NOTICE_NOT_SENT)
        tui.set_busy(False)
    elif event == "error":
        tui.add_error(str(payload.get("message") or "エラーが発生しました"))


def kill_tree(pid: int, *, posix: bool = _POSIX) -> dict[str, Any]:
    """子とその子孫を強制終了し、何をしたかを返す（RunLog の ``chat_killed`` に載せる）。

    POSIX の子は ``start_new_session=True`` で起動しているので pgid == pid。``os.getpgid`` を
    引かないのは、子が既に reap 済みでも confined 孫が残っているグループを撃てるようにするため。
    """
    if posix:
        try:
            os.killpg(pid, signal.SIGKILL)
        except ProcessLookupError:
            return {"method": "killpg", "pgid": pid, "result": "already_gone"}
        except OSError as exc:
            return {"method": "killpg", "pgid": pid, "result": "failed", "error_type": type(exc).__name__}
        return {"method": "killpg", "pgid": pid, "result": "sent"}
    cmd = ["taskkill", "/F", "/T", "/PID", str(pid)]
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"method": "taskkill", "argv": cmd, "result": "failed", "error_type": type(exc).__name__}
    return {
        "method": "taskkill",
        "argv": cmd,
        "result": "sent" if done.returncode == 0 else "nonzero",
        "returncode": done.returncode,
        "output_tail": (done.stdout + done.stderr).strip()[-500:],
    }


async def spawn_child(argv: list[str]) -> asyncio.subprocess.Process:
    """端末の stdin とは別の JSONL パイプを持つ会話プロセスを起動する。"""
    return await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=_POSIX,
        limit=_WIRE_LINE_LIMIT,
    )


class InteractiveHost:
    """画面の寿命と子の寿命を結ぶ。再起動・再開可否の推測はしない。"""

    def __init__(
        self,
        project_dir: Path,
        tui: ChatTUI,
        runlog: RunLog,
        *,
        dog: ScreenDog,
        backend_name: str,
        chat_key: str | None = None,
        require_existing: bool = False,
        spawn: Spawn = spawn_child,
        kill: KillTree = kill_tree,
        close_timeout: float = _SHUTDOWN_TIMEOUT_S,
        doggies_bin: Callable[[], str] = own_binary,
    ) -> None:
        self._dir, self._tui, self._log, self._dog = project_dir, tui, runlog, dog
        self._backend, self._spawn, self._kill = backend_name, spawn, kill
        self._close_timeout, self._doggies_bin = close_timeout, doggies_bin
        self.chat_key = chat_key
        self._require_existing = require_existing
        self.turn_index = 0
        self._proc: asyncio.subprocess.Process | None = None
        self._spawned, self._done = asyncio.Event(), asyncio.Event()
        self._closing = False
        self._writes = asyncio.Lock()
        self._stop_tasks: set[asyncio.Task[None]] = set()
        self._child_runlog: str | None = None
        self._ended_reason: str | None = None
        self._unparsed = 0
        self._started_at = 0.0
        self._resumed = False
        self._failed_reason: str | None = None
        self._error_shown = False
        tui.set_chat_key(chat_key)
        tui.set_starting(True)

    @property
    def resume_command(self) -> str | None:
        if self.chat_key is None:
            return None
        return shlex.join(["doggies", self._dog.name, "chat", str(self._dir), "--chat-key", self.chat_key])

    def _child_argv(self) -> list[str]:
        """子として起動する ``{犬} chat --json`` の argv。"""
        # --effort は親の実行内だけの値なので、子へ明示して渡す（#3420。パイプ経由の chat と揃える）。
        argv = [self._doggies_bin(), self._dog.name, "chat", str(self._dir), "--backend", self._backend]
        argv += [*effort_cli_args(), "--json", *self._dog.child_args]
        if self.chat_key:
            argv += ["--chat-key", self.chat_key]
        if self._require_existing:
            argv.append("--require-existing")
        return argv

    async def run(self) -> None:
        """画面を開いたら起動し、stdout を子の終了まで読む。"""
        argv = self._child_argv()
        self._started_at = time.monotonic()
        try:
            try:
                self._proc = await self._spawn(argv)
            except OSError as exc:
                self._ended_reason = "spawn_failed"
                self._log.event_sync(
                    "chat_spawn_failed",
                    stage=STAGE,
                    level="error",
                    argv=argv,
                    error_type=type(exc).__name__,
                    error=str(exc),
                )
                self._tui.add_error(f"{self._dog.name} chat を起動できませんでした: {exc}")
                return
            finally:
                self._spawned.set()
            proc = self._proc
            self._log.event_sync(
                "chat_spawned", stage=STAGE, argv=argv, pid=proc.pid, chat_key_present=bool(self.chat_key)
            )
            self._show_opening()
            async with StderrTap(proc, name=f"{self._dog.name} chat") as tap:
                reader = asyncio.create_task(self._read_wire(proc))
                try:
                    # asyncio Process.wait() は継承された pipe の EOF まで戻らない。
                    # 直下の子が死んだら stdin を閉じ、隔離内の孫にも EOF を渡す。
                    while proc.returncode is None and not reader.done():
                        await asyncio.sleep(0.05)
                    if proc.stdin is not None:
                        proc.stdin.close()
                    self._ended_reason = self._ended_reason or "stdout_eof"
                    try:
                        async with asyncio.timeout(self._close_timeout):
                            await asyncio.shield(reader)
                            await proc.wait()
                    except asyncio.TimeoutError:
                        self._kill_proc("exit_timeout")
                        await proc.wait()
                    await tap.settle()
                finally:
                    if proc.returncode is None or not reader.done():
                        self._kill_proc("app_closed")
                        await tap.settle()
                    if proc.stdin is not None:
                        proc.stdin.close()
                    reader.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await reader
                    self._log.event_sync(
                        "chat_exited",
                        stage=STAGE,
                        pid=proc.pid,
                        exit_code=proc.returncode,
                        child_runlog_dir=self._child_runlog,
                        ended_reason=self._ended_reason,
                        stderr_tail=tap.tail,
                        unparsed_lines=self._unparsed,
                    )
        finally:
            self._spawned.set()
            self._done.set()
            self._tui.set_busy(False)
            self._tui.set_starting(False)
            if self._failed_reason and not self._error_shown:
                # ターンの失敗を ``error`` で知らせないまま子が終わった（Doberman で wire に出る前に落ちた等）。
                self._show_failure()
            if not self._closing:
                self._tui.add_notice(f"会話プロセスが終了しました（{self._ended_reason or 'app_closed'}）")
                if self.resume_command:
                    self._tui.add_notice(f"続きは {self.resume_command}")
            self._tui.finish()

    def _show_opening(self) -> None:
        """子が始める最初のターン（``ScreenDog.opening``）を、送った依頼と同じに見せる。stdin へは書かない。"""
        if self._dog.opening:
            self.turn_index += 1
            self._tui.set_busy(True)
            self._tui.add_user(self._dog.opening)

    async def _read_wire(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stdout is not None
        while True:
            try:
                line = await proc.stdout.readline()
            except ValueError:
                self._unparsed += 1
                self._log.event_sync("wire_line_too_long", stage=STAGE, level="warning")
                continue
            if not line:
                return
            self._handle_line(line)
            if self._ended_reason == "error":
                return

    async def _write(self, record: dict) -> bool:
        # spawn 待ちも含め FIFO にする。ready は待たず、子の queue に任せる。
        async with self._writes:
            await self._spawned.wait()
            proc = self._proc
            try:
                if proc is None or proc.stdin is None or proc.stdin.is_closing() or proc.returncode is not None:
                    raise BrokenPipeError("chat is not running")
                proc.stdin.write((json.dumps(record, ensure_ascii=False) + "\n").encode())
                await proc.stdin.drain()
            except (OSError, RuntimeError) as exc:
                self._log.event_sync(
                    "stdin_write_failed",
                    stage=STAGE,
                    level="error",
                    message_type=record["type"],
                    error_type=type(exc).__name__,
                )
                self._tui.add_error("会話プロセスに入力を送れませんでした")
                return False
            self._log.event_sync(
                "stdin_written", stage=STAGE, message_type=record["type"], prompt_chars=len(record.get("text", ""))
            )
            return True

    async def send(self, prompt: str) -> None:
        if self._closing or self._done.is_set():
            return
        self.turn_index += 1
        self._tui.set_busy(True)
        self._tui.add_user(prompt)
        if not await self._write({"type": "prompt", "text": prompt}):
            await self.shutdown("stdin_write_failed")

    def stop(self) -> None:
        if self._closing or self._done.is_set() or not self._tui.busy:
            return
        task = asyncio.create_task(self._stop())
        self._stop_tasks.add(task)
        task.add_done_callback(self._stop_tasks.discard)

    async def _stop(self) -> None:
        if not await self._write({"type": "stop"}):
            await self.shutdown("stdin_write_failed")

    async def shutdown(self, via: str) -> None:
        if self._closing:
            await self._done.wait()
            return
        self._closing = True
        started = time.monotonic()
        self._log.event_sync("close_requested", stage=STAGE, via=via)
        try:
            async with asyncio.timeout(self._close_timeout):
                if not self._done.is_set():
                    await self._write({"type": "close"})
                    await self._done.wait()
        except asyncio.TimeoutError:
            self._kill_proc("close_timeout")
            if self._proc is not None:
                await self._proc.wait()
        finally:
            self._log.event_sync("close_waited", stage=STAGE, seconds=round(time.monotonic() - started, 3))
            self._log.event_sync("interactive_exit", stage=STAGE, via=via)

    def kill_running_best_effort(self, reason: str) -> None:
        proc = self._proc
        if proc is not None and proc.returncode is None:
            self._kill_proc(reason)

    def _kill_proc(self, reason: str) -> None:
        proc = self._proc
        if proc is not None:
            result = self._kill(proc.pid)
            self._log.event_sync("chat_killed", stage=STAGE, pid=proc.pid, reason=reason, **result)

    def _handle_line(self, raw: bytes) -> None:
        try:
            record = json.loads(raw)
        except ValueError:
            record = None
        if (
            not isinstance(record, dict)
            or not isinstance(record.get("event"), str)
            or not isinstance(record.get("payload"), dict)
        ):
            self._unparsed += 1
            self._log.event_sync("wire_line_unparsed", stage=STAGE, length=len(raw))
            return
        event, payload = record["event"], record["payload"]
        if event == "stream_started":
            self._child_runlog = payload.get("runlog_dir")
        elif event == "chat_started":
            self.chat_key = payload.get("chat_key") or self.chat_key
            self._tui.set_chat_key(self.chat_key)
            self._resumed = payload.get("resume_session_id") is not None
        elif event == "ready":
            self._tui.set_starting(False)
            # ``resumed`` を載せない犬（Doberman）は ``chat_started`` の再開先の有無で判断する。
            resumed = payload.get("resumed", self._resumed) is True
            self._log.event_sync(
                "chat_ready",
                stage=STAGE,
                resumed=resumed,
                seconds=round(time.monotonic() - self._started_at, 3),
                child_runlog_dir=self._child_runlog,
            )
            if resumed:
                self._tui.add_notice("同じ会話の続きとして再開しました")
        elif event == "chat_ended":
            self._ended_reason = payload.get("reason")
        if not self._observe_failure(event, payload):
            dispatch_wire(self._tui, record)

    def _observe_failure(self, event: str, payload: dict) -> bool:
        """ターンの失敗の理由を覚える。終了理由の名前だけの ``error`` は理由を添えて出し、``True`` を返す。"""
        if event == "turn_failed":
            self._failed_reason = str(payload.get("reason") or _BARE_TURN_FAILED)
        elif event == "error":
            self._error_shown = True
            if payload.get("message") == _BARE_TURN_FAILED and self._failed_reason:
                self._show_failure()
                return True
        return False

    def _show_failure(self) -> None:
        self._tui.add_error(f"依頼を完了できませんでした（{self._failed_reason}）")


def run_screen(
    project_dir: Path,
    dog: ScreenDog,
    *,
    backend_name: str,
    chat_key: str | None = None,
    require_existing: bool = False,
) -> None:
    """画面と会話を開き、終了時に続きのコマンドを残す。入口の検査と承認は呼ぶ犬が済ませている。"""
    from doggies.tui.chat import ChatApp, ChatTUI

    with RunLog(cwd=project_dir, dog=dog.name, run_kind=STAGE) as runlog:
        runlog.event_sync(
            "interactive_started",
            stage=STAGE,
            project_dir=str(project_dir),
            backend=backend_name,
            platform=sys.platform,
            chat_key_present=bool(chat_key),
        )
        tui = ChatTUI(project_dir.name, assistant_name=dog.assistant_name, title=dog.title)
        host = InteractiveHost(
            project_dir,
            tui,
            runlog,
            dog=dog,
            backend_name=backend_name,
            chat_key=chat_key,
            require_existing=require_existing,
        )
        app = ChatApp(tui, on_start=host.run, on_submit=host.send, on_stop=host.stop, on_exit=host.shutdown)
        try:
            app.run()
        finally:
            host.kill_running_best_effort("app_closed")
            runlog.write_summary(turns=host.turn_index)
            if not host._closing and host._ended_reason:
                click.echo(f"会話プロセスが終了しました（{host._ended_reason}）", err=True)
            if host.resume_command:
                click.echo(f"続きは {host.resume_command}", err=True)
