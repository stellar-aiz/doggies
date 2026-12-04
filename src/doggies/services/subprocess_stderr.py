"""音声キャプチャ subprocess の stderr / exit code を捨てない共有 seam（#552）。

``whisper-stream`` / ``doggies-systap`` / ``doggies-speech`` はいずれも失敗理由を stderr に
正しく出しているが、呼び出し側が個別に「読んで捨てる drain」を書いたため真因が消えていた。
drain・末尾保持・exit code 検査・既知パターンの日本語化をこの 1 箇所に集約し、
``tests/test_subprocess_stderr_contract.py`` が「seam 以外で ``proc.stderr`` を直接消費しない」
ことを検査する。
"""

from __future__ import annotations

import asyncio
import contextlib
from collections import deque
from collections.abc import Callable
from typing import IO, Any

from doggies.domain.shepherd.ports import AudioSourceUnavailable
from doggies.services.runlog import current_runlog

# 死因診断に十分で、RunLog を肥大化させない行数。
STDERR_TAIL_LINES = 20


def pump_stderr_lines(stream: IO[bytes], on_line: Callable[[str], None]) -> None:
    """blocking な byte stderr stream を 1 行ずつ読み、各行（rstrip 済み・空行除く）を ``on_line`` へ渡す。

    ``StderrTap`` は ``asyncio.StreamReader`` 前提だが、``subprocess.Popen``（匿名パイプ）を
    スレッドから drain する経路（``windows_transport``）はそれに乗れない。
    その blocking-pipe 版の消費をこの
    共有 seam に閉じ込め、``tests/test_subprocess_stderr_contract.py`` の「seam 以外で
    ``proc.stderr`` を直接消費しない」を満たす。読み続けないと pipe buffer が詰まって子が
    stderr 書き込みでブロックする点は ``StderrTap`` の drain と同じ。

    ``on_line`` の例外は 1 行ごとに握り潰す（1 行の失敗で drain 全体が死に、以降の行を
    落とすのを防ぐ）。stream 側の例外（クローズ等）も握り潰してスレッドを静かに畳む。
    """
    try:
        for raw in stream:
            line = raw.decode("utf-8", "replace").rstrip()
            if not line:
                continue
            try:
                on_line(line)
            except Exception:
                pass
    except Exception:
        pass


# subprocess の設定・環境不備で待ち時間が変わらない待機（終了 / drain 完走）の上限。
_SETTLE_TIMEOUT_S = 2.0

# 既知の stderr パターン → ユーザーが次に何をすればよいかまで書いた日本語。
# 経路ごとに表を分けない（同じ文言が散ると本 Issue が直した二重化を再導入するため）。
# systap 固有のパターンは ``[systap] error:`` 込みで書き、経路の取り違えを防ぐ。
_KNOWN_FAILURES: tuple[tuple[str, str], ...] = (
    (
        "found 0 capture devices",
        "録音デバイスが見つかりません。マイクを接続してください"
        "（リモートデスクトップの場合は音声入力のリダイレクトを有効にしてください）。",
    ),
    (
        "audio.init() failed",
        "録音デバイスを開けませんでした。マイクの接続と OS の録音許可をご確認ください"
        "（リモートデスクトップの場合は音声入力のリダイレクトを有効にしてください）。",
    ),
    (
        # サイズ照合（models/transcription.py の ``model_state``）をすり抜けた破損の最後の砦。
        # ディスク破損等でサイズが合ったまま中身が壊れているとここに来る（#1755）。
        "not all tensors loaded from model file",
        "音声認識モデルのファイルが壊れています。doggies deps ensure --stt-models で取り直してください。",
    ),
    (
        "[systap] error: unknown argument",
        "システム音声キャプチャのバイナリが古い可能性があります。make systap で再ビルドしてください。",
    ),
)


def explain_stderr(stderr_tail: str) -> str | None:
    """既知の stderr パターンを導線つきの日本語 1 行へ変換する。未知なら ``None``。"""
    lowered = stderr_tail.lower()
    for needle, message in _KNOWN_FAILURES:
        if needle.lower() in lowered:
            return message
    return None


class StderrTap:
    """subprocess の stderr を drain しつつ末尾 N 行と exit code を保持する（#552）。

    読み続けないと pipe buffer が詰まって subprocess が stderr 書き込みでブロックするので
    drain 自体は必須。捨てずに ring buffer へ溜め、``raise_if_startup_failed`` が
    「ready 到達前の非 0 終了」を導線つきの :class:`AudioSourceUnavailable` へ変換する。
    """

    def __init__(
        self,
        proc: asyncio.subprocess.Process,
        *,
        name: str,
        tail_lines: int = STDERR_TAIL_LINES,
        on_line: Callable[[str], None] | None = None,
    ) -> None:
        self._proc = proc
        self._on_line = on_line
        self._name = name
        self._tail: deque[str] = deque(maxlen=tail_lines)
        self._task: asyncio.Task[None] | None = None

    async def __aenter__(self) -> "StderrTap":
        self.start()
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.aclose()

    def start(self) -> None:
        """drain タスクを起動する（多重起動は no-op）。"""
        if self._task is None:
            self._task = asyncio.create_task(self._drain())

    async def aclose(self) -> None:
        """drain タスクを畳む。``stream()`` の finally から呼ぶ。"""
        task, self._task = self._task, None
        if task is None:
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task

    async def _drain(self) -> None:
        stderr = self._proc.stderr
        assert stderr is not None  # proc は stderr=PIPE で起動する
        while True:
            line = await stderr.readline()
            if not line:
                break
            decoded = line.decode("utf-8", errors="replace").rstrip()
            self._tail.append(decoded)
            if self._on_line is not None:
                self._on_line(decoded)
            if decoded.startswith("[speech:live_skipped]"):
                runlog = current_runlog()
                if runlog is not None:
                    runlog.event_sync("audio_live_skipped", stage="listen", engine=self._name, detail=decoded)

    @property
    def tail(self) -> str:
        """保持している stderr 末尾（改行結合）。"""
        return "\n".join(self._tail)

    def summary_line(self) -> str | None:
        """末尾の非空行 1 行。死因を 1 行で運ぶ呼び出し元（#1267）向け。"""
        for line in reversed(self._tail):
            if line.strip():
                return line.strip()
        return None

    async def settle(self, timeout: float = _SETTLE_TIMEOUT_S) -> int | None:
        """プロセス終了と drain 完走を待ち、returncode を返す。

        stdout が EOF に達した時点では returncode も stderr 末尾も未確定なことがある。
        待ちは両方 ``timeout`` で打ち切る（drain 自体は shield してキャンセルしない）。
        """
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self._proc.wait(), timeout=timeout)
        task = self._task
        if task is not None:
            with contextlib.suppress(asyncio.TimeoutError, asyncio.CancelledError):
                await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
        return self._proc.returncode

    def record(self, event: str, *, level: str = "warn", **payload: Any) -> None:
        """returncode と stderr 末尾を載せた RunLog イベントを 1 本立てる。"""
        runlog = current_runlog()
        if runlog is None:
            return
        runlog.event_sync(
            event,
            stage="listen",
            level=level,
            returncode=self._proc.returncode,
            stderr_tail=self.tail,
            **payload,
        )

    async def raise_if_startup_failed(self, *, ready: bool) -> None:
        """ready 到達前に非 0 で終了していたら :class:`AudioSourceUnavailable` を送出する。

        ready 到達後の死は ``SttEngineDied`` 経路（#1097 / #1267）の担当なので送出しないが、
        非 0 終了なら RunLog へは必ず残す。
        """
        returncode = await self.settle()
        if returncode is None or returncode == 0:
            return
        self.record("audio_subprocess_died", level="error", process=self._name, ready=ready)
        if ready:
            return
        raise AudioSourceUnavailable(self.startup_failure_message(returncode))

    def startup_failure_message(self, returncode: int) -> str:
        """exit code と stderr 末尾を含むユーザー向けメッセージを組み立てる。"""
        headline = explain_stderr(self.tail) or f"{self._name} が起動直後に終了しました。"
        lines = [headline, f"  終了コード: {returncode}"]
        if self._tail:
            lines.append(f"  {self._name} の stderr（末尾 {len(self._tail)} 行）:")
            lines.extend(f"    {line}" for line in self._tail)
        return "\n".join(lines)
