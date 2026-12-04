"""Windows tool-gate 実行向けの custom SDK Transport（#1939）。

SDK 既定の Proactor subprocess transport が閉じられないまま worker を終了すると、
interpreter shutdown 時に「unclosed transport」「Event loop is closed」が出る。
匿名パイプの ``subprocess.Popen`` とスレッドで I/O を処理し、明示的に後始末する。

## 設計

``SubprocessCLITransport`` を継承し、コマンド構築・env 構築・CLI 探索といった
プロセス起動に至る「前段」ロジックは親クラスのものをそのまま再利用する
（``_build_command()`` / ``_find_cli()`` / ``_apply_skills_defaults()`` 等）。
差し替えるのは「プロセスを起動し、その標準入出力とどうやり取りするか」という
I/O 配線だけ: ``connect()`` / ``read_messages()`` / ``write()`` / ``end_input()`` /
``close()`` の全てを、匿名パイプ（``subprocess.Popen``）+ バックグラウンドスレッド
（stdout/stderr のポンプ）+ ``queue.Queue``（スレッド→async 受け渡し）で作り直す。

``_ACTIVE_CHILDREN``（親モジュールの atexit クリーンアップ集合）は ``anyio.abc.Process``
専用の型で、``subprocess.Popen`` を持ち込むには不適合なので登録しない。この transport は
``close()`` が正常系での後始末を担い（terminate → kill のエスカレーション）、異常終了
（プロセスクラッシュ等で ``close()`` が呼ばれない）時の孤児プロセス回収は本 Issue の
スコープ外とする（親クラスの atexit フックと同等の保証をここで作り込むのは過剰）。
"""

from __future__ import annotations

import functools
import os
import queue
import subprocess
import threading
from collections.abc import AsyncIterator
from contextlib import suppress
from typing import Any

import anyio
import anyio.to_thread

from claude_agent_sdk._errors import CLIConnectionError, CLINotFoundError, ProcessError
from claude_agent_sdk._internal.transport.subprocess_cli import (
    SubprocessCLITransport,
    _parse_stdout_line,
)
from claude_agent_sdk._version import __version__

from doggies.services.subprocess_stderr import pump_stderr_lines

# stdout ポンプスレッドが「もう行は来ない」ことを示す番兵。生の bytes 行と型で
# 区別できるよう object() を使う（bytes の特定値と衝突しない）。
_STDOUT_EOF = object()


class DoggiesWindowsSubprocessTransport(SubprocessCLITransport):
    """匿名パイプ ``subprocess.Popen`` ベースの ``Transport``（Windows 用）。"""

    def __init__(self, prompt: Any, options: Any) -> None:
        super().__init__(prompt, options)
        self._popen: subprocess.Popen | None = None
        self._stdout_queue: queue.Queue = queue.Queue()
        self._stdout_thread: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None

    async def connect(self) -> None:
        """匿名パイプで CLI サブプロセスを起動する。"""
        if self._popen is not None:
            return

        if self._cli_path is None:
            self._cli_path = await anyio.to_thread.run_sync(self._find_cli)

        # 親の _check_claude_version() は呼ばない: これも anyio.open_process
        # を使うため、この transport の匿名パイプによる後始末の契約を外れる。
        # バージョンチェックは advisory（below-minimum の警告ログ）なので省略する。
        cmd = self._build_command()

        # env 構築は親の connect() と同じ規則（OTEL 伝搬・file checkpointing・
        # session store 連携は対象外 — この transport では未使用のため意図的に省略）。
        inherited_env = {k: v for k, v in os.environ.items() if k != "CLAUDECODE"}
        process_env = {
            **inherited_env,
            "CLAUDE_CODE_ENTRYPOINT": "sdk-py",
            **self._options.env,
            "CLAUDE_AGENT_SDK_VERSION": __version__,
        }
        # SDK の Query が session_state_changed を使って run の終了を判定する。
        # Windows の環境変数名は大小文字を区別しない。明示値を優先する。
        if "CLAUDE_CODE_SDK_READS_SESSION_STATE" not in {key.upper() for key in process_env}:
            process_env["CLAUDE_CODE_SDK_READS_SESSION_STATE"] = "1"
        if self._cwd:
            process_env["PWD"] = self._cwd

        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        stderr_dest = subprocess.PIPE if self._options.stderr is not None else None
        try:
            self._popen = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=stderr_dest,
                cwd=self._cwd,
                env=process_env,
                # bufsize=-1（既定のブロックバッファ）で stdout/stderr を BufferedReader に
                # する。bufsize=0（unbuffered=FileIO）だと行イテレーションが read(1) の
                # バイト単位読みに落ち、画像 tool_result のような数 MB 行（#1611）で
                # 100 倍以上遅くなる（実測 5MB 行で 2231ms vs 20ms）。バッファリングは
                # 行の到着を遅らせない（readline は改行到達で即返す）し、stdin は
                # _write_sync が都度 flush するので stream buffer は溜まらない。
                bufsize=-1,
                creationflags=creationflags,
            )
        except FileNotFoundError as e:
            # 親の connect() と同じ切り分け: cwd が無いのか CLI が無いのか。
            if self._cwd and not os.path.exists(self._cwd):
                error: Exception = CLIConnectionError(f"Working directory does not exist: {self._cwd}")
                self._exit_error = error
                raise error from e
            error = CLINotFoundError(f"Claude Code not found at: {self._cli_path}")
            self._exit_error = error
            raise error from e
        except Exception as e:
            error = CLIConnectionError(f"Failed to start Claude Code: {e}")
            self._exit_error = error
            raise error from e

        self._stdout_thread = threading.Thread(target=self._pump_stdout, daemon=True)
        self._stdout_thread.start()

        if stderr_dest is subprocess.PIPE:
            self._stderr_thread = threading.Thread(target=self._pump_stderr, daemon=True)
            self._stderr_thread.start()

        self._ready = True

    def _pump_stdout(self) -> None:
        """バックグラウンドスレッド: stdout を行単位で読み ``self._stdout_queue`` へ流す。"""
        assert self._popen is not None
        stream = self._popen.stdout
        try:
            if stream is not None:
                # ファイルオブジェクトの反復は b"\n" 区切りの行を返す（任意長の行も扱える）。
                for raw in stream:
                    self._stdout_queue.put(raw)
        finally:
            self._stdout_queue.put(_STDOUT_EOF)

    def _pump_stderr(self) -> None:
        """バックグラウンドスレッド: stderr を共有 seam 経由で drain し ``options.stderr`` へ渡す。

        stderr の直接消費は ``services/subprocess_stderr.py`` に集約する契約（#552）があるため、
        readline ループ自体は ``pump_stderr_lines`` に持たせ、ここは ``self._popen.stderr`` を
        引数として渡すだけにする（``.stderr`` を local 変数へ束ねない）。
        """
        assert self._popen is not None
        if self._popen.stderr is None or self._options.stderr is None:
            return
        pump_stderr_lines(self._popen.stderr, self._options.stderr)

    def read_messages(self) -> AsyncIterator[dict[str, Any]]:
        return self._read_messages_impl()

    async def _read_messages_impl(self) -> AsyncIterator[dict[str, Any]]:
        if self._popen is None:
            raise CLIConnectionError("Not connected")

        while True:
            item = await anyio.to_thread.run_sync(self._stdout_queue.get, abandon_on_cancel=True)
            if item is _STDOUT_EOF:
                break
            line = item.decode("utf-8", "replace")
            data = _parse_stdout_line(line)
            if data is not None:
                yield data

        returncode = await anyio.to_thread.run_sync(self._popen.wait, abandon_on_cancel=True)
        if returncode is not None and returncode != 0:
            self._exit_error = ProcessError(
                f"Command failed with exit code {returncode}",
                exit_code=returncode,
                stderr="Check stderr output for details",
            )
            raise self._exit_error

    async def write(self, data: str) -> None:
        async with self._write_lock:
            if not self._ready or self._popen is None or self._popen.stdin is None:
                raise CLIConnectionError("ProcessTransport is not ready for writing")
            if self._popen.returncode is not None:
                raise CLIConnectionError(f"Cannot write to terminated process (exit code: {self._popen.returncode})")
            if self._exit_error:
                raise CLIConnectionError(
                    f"Cannot write to process that exited with error: {self._exit_error}"
                ) from self._exit_error
            try:
                await anyio.to_thread.run_sync(self._write_sync, data.encode("utf-8"), abandon_on_cancel=False)
            except Exception as e:
                self._ready = False
                self._exit_error = CLIConnectionError(f"Failed to write to process stdin: {e}")
                raise self._exit_error from e

    def _write_sync(self, data: bytes) -> None:
        assert self._popen is not None and self._popen.stdin is not None
        self._popen.stdin.write(data)
        self._popen.stdin.flush()

    async def end_input(self) -> None:
        async with self._write_lock:
            if self._popen is not None and self._popen.stdin is not None:
                with suppress(Exception):
                    self._popen.stdin.close()

    async def close(self) -> None:
        if self._popen is None:
            self._ready = False
            return

        with anyio.CancelScope(shield=True):
            self._ready = False
            with suppress(Exception):
                if self._popen.stdin is not None:
                    self._popen.stdin.close()

            if self._popen.returncode is None:
                rc = await anyio.to_thread.run_sync(functools.partial(self._wait_timeout, 5), abandon_on_cancel=True)
                if rc is None:
                    with suppress(Exception):
                        self._popen.terminate()
                    rc = await anyio.to_thread.run_sync(
                        functools.partial(self._wait_timeout, 5), abandon_on_cancel=True
                    )
                    if rc is None:
                        with suppress(Exception):
                            self._popen.kill()
                        await anyio.to_thread.run_sync(functools.partial(self._wait_timeout, 5), abandon_on_cancel=True)

            for t in (self._stdout_thread, self._stderr_thread):
                if t is not None:
                    await anyio.to_thread.run_sync(functools.partial(t.join, 2), abandon_on_cancel=True)

            self._popen = None
            self._stdout_thread = None
            self._stderr_thread = None
            self._exit_error = None

    def _wait_timeout(self, timeout: float) -> int | None:
        assert self._popen is not None
        try:
            return self._popen.wait(timeout)
        except subprocess.TimeoutExpired:
            return None
