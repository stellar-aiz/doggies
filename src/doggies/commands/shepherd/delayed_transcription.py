"""listenが所有する先行認識の子。録音と別プロセスで計算し、最終稿は書かない。"""

from __future__ import annotations

import asyncio
import json
import math
import os
import signal
import sys
import threading
import time
import uuid
import wave
from pathlib import Path
from typing import Any

from doggies.commands.shepherd.audio_mix import mix_extent, read_mixed_interval
from doggies.models.transcription import (
    Plan,
    QUIET_SMOOTH_FRAMES,
    frame_loudness,
    quiet_frame_samples,
    quietest_cut,
    smooth_loudness,
)
from doggies.services import confinement, file_transcription, shepherd_session_manifest
from doggies.services import shepherd_transcription_candidates as candidates
from doggies.services.runlog import RunLog, current_runlog
from doggies.services.transcription_rules import file_threads

RATE = candidates.RATE
GRACE_SECONDS = 5
REAP_SECONDS = 7


class WindowsJob:
    """親の終了時に子孫ごと止める。割当成功前には子へ処理開始を送らない。"""

    kernel: Any
    handle: Any

    def __init__(self, pid: int):
        if os.name != "nt":
            raise OSError("Windows専用")
        import ctypes
        from ctypes import wintypes as w

        class Limits(ctypes.Structure):
            _fields_ = [
                ("process_time", ctypes.c_int64),
                ("job_time", ctypes.c_int64),
                ("flags", w.DWORD),
                ("min_ws", ctypes.c_size_t),
                ("max_ws", ctypes.c_size_t),
                ("active", w.DWORD),
                ("affinity", ctypes.c_size_t),
                ("priority", w.DWORD),
                ("scheduling", w.DWORD),
            ]

        class Extended(ctypes.Structure):
            _fields_ = [("basic", Limits), ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]

        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        signatures = {
            "CreateJobObjectW": ([ctypes.c_void_p, w.LPCWSTR], w.HANDLE),
            "SetInformationJobObject": ([w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD], w.BOOL),
            "OpenProcess": ([w.DWORD, w.BOOL, w.DWORD], w.HANDLE),
            "AssignProcessToJobObject": ([w.HANDLE, w.HANDLE], w.BOOL),
            "QueryInformationJobObject": ([w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD, ctypes.c_void_p], w.BOOL),
            "TerminateJobObject": ([w.HANDLE, w.UINT], w.BOOL),
            "CloseHandle": ([w.HANDLE], w.BOOL),
        }
        for name, (args, result) in signatures.items():
            fn = getattr(self.kernel, name)
            fn.argtypes, fn.restype = args, result
        self.handle = self.kernel.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        process = None
        try:
            limits = Extended()
            limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not self.kernel.SetInformationJobObject(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
                raise ctypes.WinError(ctypes.get_last_error())
            process = self.kernel.OpenProcess(0x0100 | 0x0001, False, pid)  # SET_QUOTA | TERMINATE
            if not process or not self.kernel.AssignProcessToJobObject(self.handle, process):
                raise ctypes.WinError(ctypes.get_last_error())
        except BaseException:
            self.close()
            raise
        finally:
            if process:
                self.kernel.CloseHandle(process)

    def empty(self) -> bool:
        if os.name != "nt":
            raise OSError("Windows専用")
        import ctypes

        # JOBOBJECT_BASIC_ACCOUNTING_INFORMATION: 4 LARGE_INTEGER + 4 DWORD。
        info = ctypes.create_string_buffer(48)
        if not self.kernel.QueryInformationJobObject(self.handle, 1, info, len(info), None):
            raise ctypes.WinError(ctypes.get_last_error())
        return int.from_bytes(info.raw[40:44], "little") == 0

    def kill(self) -> None:
        if not self.kernel.TerminateJobObject(self.handle, 1):
            raise OSError("先行認識のJob Objectを終了できません")

    def close(self) -> None:
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


def worker_command() -> list[str]:
    entry = confinement.frozen_dog_entrypoint()
    if entry is None:
        local = Path(sys.executable).with_name("doggies.exe" if os.name == "nt" else "doggies")
        if not local.is_file():
            raise OSError("先行文字起こし用のdoggies実行ファイルがありません")
        entry = [str(local)]
    return [*entry, "shepherd", "_delayed-transcription"]


class DelayedProcess:
    """原音の保存を待たせない状態通知と、期限付きの子・子孫回収。manifestは親だけが書く。"""

    def __init__(self, directory: Path, minutes: int, snapshot, warn):
        self.directory, self.minutes = directory, minutes
        self.snapshot, self.warn = snapshot, warn
        self.run_id = uuid.uuid4().hex
        self.process = None
        self.job = None
        self.sender = None
        self.failure = None
        self.skipped = 0

    async def start(self) -> None:
        runlog = current_runlog()
        assert runlog is not None
        env = {
            k: v
            for k, v in os.environ.items()
            if k
            in {
                "PATH",
                "HOME",
                "USERPROFILE",
                "SYSTEMROOT",
                "WINDIR",
                "TEMP",
                "TMP",
                "TMPDIR",
                "LANG",
                "LC_ALL",
                "LOCALAPPDATA",
                "APPDATA",
                "VIRTUAL_ENV",
            }
        }
        try:
            with (runlog.dir / "delayed-stderr.log").open("ab") as stderr:
                spawn = asyncio.create_task(
                    asyncio.create_subprocess_exec(
                        *worker_command(),
                        "--session-dir",
                        str(self.directory.resolve()),
                        "--run-id",
                        self.run_id,
                        "--minutes",
                        str(self.minutes),
                        "--parent-run-id",
                        runlog.run_id,
                        cwd=runlog.cwd,
                        env=env,
                        stdin=asyncio.subprocess.PIPE,
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=stderr,
                        start_new_session=os.name != "nt",
                    )
                )
                try:
                    self.process = await asyncio.shield(spawn)
                except asyncio.CancelledError:
                    from doggies.commands.shepherd.adapters import _wait_task_shielded

                    await _wait_task_shielded(spawn)
                    self.process = spawn.result()
                    raise
            self._attach_job()
            shepherd_session_manifest.update(
                self.directory,
                delayed_transcription={
                    "minutes": self.minutes,
                    "run_id": self.run_id,
                    "reaped": False,
                    "normal": False,
                },
            )
            candidates.event(
                "delayed_started",
                session=self.directory.name,
                child_run_id=self.run_id,
                minutes=self.minutes,
                pid=self.process.pid,
                parent_run_id=runlog.run_id,
            )
            self.sender = asyncio.create_task(self._send())
        except Exception as exc:
            self._failed("start", exc)
            if self.process is not None and self.process.stdin is not None:
                self.process.stdin.close()

    def _attach_job(self):
        assert self.process is not None
        if os.name == "nt":
            self.job = WindowsJob(self.process.pid)

    def _failed(self, phase: str, exc: Exception) -> None:
        self.failure = phase
        candidates.event(
            "delayed_failed",
            level="warn",
            session=self.directory.name,
            child_run_id=self.run_id,
            phase=phase,
            error_type=type(exc).__name__,
        )
        self.warn("会議中の先行文字起こしを停止しました。録音を続け、会議後に文字起こしします。")

    async def _send(self) -> None:
        assert self.process is not None and self.process.stdin is not None
        writer = self.process.stdin
        try:
            while self.process.returncode is None:
                payload = json.dumps({"now": time.time(), "sources": self.snapshot()}).encode() + b"\n"
                if len(payload) > 8192:
                    raise ValueError("収音状態の通知が上限を超えました")
                writer.write(payload)
                # 1通ずつ。子が読まなければここだけが待ち、録音のevent loopとキューには戻さない。
                try:
                    await asyncio.wait_for(writer.drain(), timeout=1)
                except TimeoutError:
                    self.skipped += 1
                    raise
                await asyncio.sleep(1)
            raise RuntimeError("先行文字起こしの子が終了しました")
        except Exception as exc:
            self._failed("notify", exc)
        finally:
            writer.close()

    def _empty(self) -> bool:
        if self.job is not None:
            return self.job.empty()
        if self.process is None:
            return True
        if os.name == "nt":
            # Job割当失敗時は開始通知前なので子孫を持たない。
            return self.process.returncode is not None
        try:
            os.killpg(self.process.pid, 0)
            return False
        except ProcessLookupError:
            return True

    def _kill(self) -> None:
        if self.job is not None:
            self.job.kill()
        elif self.process is not None:
            if os.name == "nt":
                self.process.kill()
            else:
                os.killpg(self.process.pid, signal.SIGKILL)

    async def stop(self) -> dict:
        began = time.monotonic()
        forced, reaped = False, self.process is None
        candidates.event("delayed_stopping", session=self.directory.name, child_run_id=self.run_id)
        if self.sender is not None:
            self.sender.cancel()
            await asyncio.gather(self.sender, return_exceptions=True)
        if self.process is not None:
            if self.process.stdin is not None:
                self.process.stdin.close()  # EOFで受付を止める。flush完了を録音側に待たせない。
            waiter = asyncio.create_task(self.process.wait())
            try:
                await asyncio.wait_for(asyncio.shield(waiter), GRACE_SECONDS)
                reaped = self._empty()
            except (TimeoutError, OSError):
                reaped = False
            if not reaped:
                forced = True
                reaped = await self._force_reap(waiter, began)
            if not waiter.done():
                waiter.cancel()
            await asyncio.gather(waiter, return_exceptions=True)
        normal = bool(
            reaped and not forced and not self.failure and self.process is not None and self.process.returncode == 0
        )
        if self.job is not None:
            self.job.close()
        if reaped:
            self._discard_audio()
        result = {"minutes": self.minutes, "run_id": self.run_id, "reaped": reaped, "normal": normal}
        candidates.event(
            "delayed_stopped",
            session=self.directory.name,
            child_run_id=self.run_id,
            reaped=reaped,
            normal=normal,
            forced=forced,
            skipped_notifications=self.skipped,
            returncode=self.process.returncode if self.process else None,
            elapsed_s=round(time.monotonic() - began, 3),
        )
        return result

    def _discard_audio(self):
        try:
            for path in candidates.candidate_dir(self.directory, self.run_id).glob("*.wav"):
                path.unlink(missing_ok=True)
        except (OSError, ValueError) as exc:
            candidates.event(
                "delayed_cleanup_failed",
                session=self.directory.name,
                child_run_id=self.run_id,
                error_type=type(exc).__name__,
            )

    async def _force_reap(self, waiter, began):
        try:
            self._kill()
        except ProcessLookupError:
            pass
        except OSError as exc:
            self._failed("kill", exc)
        try:
            async with asyncio.timeout(max(0.01, REAP_SECONDS - (time.monotonic() - began))):
                await asyncio.shield(waiter)
                while not self._empty():
                    await asyncio.sleep(0.05)
            return True
        except (TimeoutError, OSError):
            return False


def next_interval(directory: Path, snapshot: dict, plan, start: int, minutes: int):
    """補正に必要な前後の音まで書き出され、遅延を満たした区間だけ返す。"""
    timing = snapshot["sources"]
    sources = candidates.source_identity(directory, timing)
    active = [info for info in timing.values() if info.get("started_at") is not None]
    if not active:
        return None
    origin = min(info["started_at"] for info in active)
    frame = quiet_frame_samples(RATE)
    cap = plan.chunking.seconds * RATE
    lookahead = frame * (QUIET_SMOOTH_FRAMES // 2 + 1) if plan.chunking.kind != "fixed" else 0
    end_read = math.ceil((start + cap + lookahead) / RATE) * RATE
    context_start = max(0, start // frame * frame - frame * (QUIET_SMOOTH_FRAMES // 2 + 1))
    _, required = mix_extent(len(active), context_start, end_read)
    if origin + required / RATE > snapshot["now"] - minutes * 60:
        return None
    for info in active:
        # ended_atは書き出し済み範囲へ補正された時刻。取得済みframesでは資格を判定しない。
        nominal = info["written_frames"] / RATE
        duration = min(nominal * 1.001, max(nominal * 0.999, info["ended_at"] - info["started_at"]))
        if info["started_at"] + duration < origin + required / RATE:
            return None
    pcm, read_info = read_mixed_interval(directory, timing, context_start, end_read)
    if plan.chunking.kind == "fixed":
        end = start + cap
    else:
        loudness = frame_loudness(pcm, 1, frame)
        end = quietest_cut(start, RATE, plan.chunking, smooth_loudness(loudness), context_start // frame)
    interval_pcm = pcm[(start - context_start) * 2 : (end - context_start) * 2]
    return end, interval_pcm, sources, read_info


async def _work(directory: Path, run_id: str, minutes: int, inbox: asyncio.Queue, stop: asyncio.Event) -> None:
    language, _ = shepherd_session_manifest.session_language(directory)
    async with file_transcription.session_plan(directory, language) as plan:
        await _work_plan(directory, run_id, minutes, inbox, stop, plan)


async def _work_plan(
    directory: Path, run_id: str, minutes: int, inbox: asyncio.Queue, stop: asyncio.Event, plan: Plan
) -> None:
    language = plan.language
    signature = candidates.fingerprint(plan)
    held = file_transcription.Held()
    start, processed = 0, 0
    latest = None
    work = candidates.candidate_dir(directory, run_id)
    work.mkdir(parents=True, exist_ok=False)
    candidates.event(
        "delayed_plan",
        session=directory.name,
        child_run_id=run_id,
        candidates=[r.id for r in plan.candidates],
        chunking=plan.chunking.kind,
        chunk_seconds=plan.chunking.seconds,
        file_threads_rule=file_threads(),
        logical_cpus=os.cpu_count(),
    )
    try:
        while not stop.is_set():
            if latest is None:
                latest = await inbox.get()
            while not inbox.empty():
                latest = inbox.get_nowait()
            try:
                interval = await asyncio.to_thread(next_interval, directory, latest, plan, start, minutes)
            except (OSError, EOFError, ValueError, wave.Error) as exc:
                # 音源の状態で待つときは、その状態の名前を残す（#3505）。
                reason = getattr(exc, "reason", type(exc).__name__)
                candidates.event("delayed_waiting", child_run_id=run_id, start_frame=start, reason=reason)
                interval = None
            if interval is None:
                latest = None
                continue
            end, pcm, sources, read_info = interval
            if stop.is_set():
                break
            chunk = work / f"{start}-{end}.wav"
            run = None
            try:
                with wave.open(str(chunk), "wb") as out:
                    out.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
                    out.writeframes(pcm)
                if any(pcm):
                    run = await file_transcription.run_file(
                        chunk, language=language, recognizers=plan.candidates, held=held
                    )
                text = run.text if run is not None else ""
                if text is None or (any(pcm) and not text.strip()):
                    candidates.event(
                        "delayed_interval_failed",
                        child_run_id=run_id,
                        start_frame=start,
                        end_frame=end,
                        reason="empty_recognition",
                    )
                else:
                    candidates.save(
                        directory,
                        run_id,
                        start,
                        end,
                        pcm=pcm,
                        text=text,
                        signature=signature,
                        sources=sources,
                        timing=latest["sources"],
                        read_info=read_info,
                        engine=run.engine if run else None,
                        model=run.model if run else None,
                    )
                    processed += end - start
                    candidates.event(
                        "delayed_interval_done",
                        child_run_id=run_id,
                        session=directory.name,
                        start_frame=start,
                        end_frame=end,
                        processed_s=processed / RATE,
                        lag_s=latest["now"]
                        - min(v["started_at"] for v in latest["sources"].values() if v.get("started_at") is not None)
                        - end / RATE,
                        engine=run.engine if run else None,
                        model=run.model if run else None,
                        threads=run.threads if run else None,
                        priority=run.priority if run else None,
                    )
            finally:
                chunk.unlink(missing_ok=True)
            start = end
    finally:
        held.close()


async def _child(directory: Path, run_id: str, minutes: int) -> None:
    loop = asyncio.get_running_loop()
    inbox: asyncio.Queue = asyncio.Queue(maxsize=1)
    stop = asyncio.Event()
    finished = threading.Event()

    def deliver(payload):
        if not inbox.empty():
            inbox.get_nowait()
        inbox.put_nowait(payload)

    def read_input():
        try:
            # sys.stdin.buffer を待機中の daemon thread に読ませると、終了時に Python が abort する（Issue #511）。
            control = open(sys.stdin.fileno(), "rb", closefd=False)
            while line := control.readline(8193):
                if len(line) > 8192:
                    break
                loop.call_soon_threadsafe(deliver, json.loads(line))
        finally:
            loop.call_soon_threadsafe(stop.set)
            # 親が異常終了したときもnativeの終了待ちを永久に続けない。子孫も同じprocess group。
            if os.name != "nt" and not finished.wait(REAP_SECONDS):
                os.killpg(os.getpid(), signal.SIGKILL)

    threading.Thread(target=read_input, name="delayed-control", daemon=True).start()
    worker = asyncio.create_task(_work(directory, run_id, minutes, inbox, stop))
    stopped = asyncio.create_task(stop.wait())
    try:
        done, _ = await asyncio.wait([worker, stopped], return_when=asyncio.FIRST_COMPLETED)
        if worker in done:
            await worker
        else:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=False)
    except asyncio.CancelledError:
        if not stop.is_set():
            raise
    finally:
        stopped.cancel()
        await asyncio.gather(stopped, return_exceptions=True)
        finished.set()


def run_child(directory: Path, run_id: str, minutes: int, parent_run_id: str) -> None:
    project = Path.cwd().resolve()
    directory = directory.resolve()
    if not directory.is_relative_to(project) or not 1 <= minutes <= 60:
        raise ValueError("先行処理の対象または遅延が不正です")
    candidates.candidate_dir(directory, run_id)
    with RunLog(cwd=project, dog="shepherd", run_kind="delayed-transcription") as runlog:
        candidates.event(
            "delayed_child",
            session=directory.name,
            child_run_id=run_id,
            parent_run_id=parent_run_id,
            run_id=runlog.run_id,
        )
        asyncio.run(_child(directory, run_id, minutes))
