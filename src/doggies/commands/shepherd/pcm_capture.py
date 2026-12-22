"""認識器を持たないマイク・OS音声収音。出力はFloat32/48kHz/mono。"""

from __future__ import annotations

import asyncio
import hashlib
import queue as threadqueue
import re
import struct
import sys
import time
from collections.abc import Awaitable, Callable
from typing import Any, cast

import numpy as np

from doggies.domain.shepherd.events import AudioCaptureMode, AudioInputState, input_state_of
from doggies.services import systap
from doggies.services.runlog import current_runlog
from doggies.services.subprocess_stderr import StderrTap


class CaptureError(RuntimeError):
    """収音側が組み立てた、診断に残してよい理由。外部例外の本文は渡さない。"""


def capture_error_reason(exc: Exception) -> str:
    """機器や OS の例外本文を転記せず、例外の種類と数値コードを残す。"""
    if isinstance(exc, CaptureError):
        return str(exc)
    kind = type(exc).__name__
    code = getattr(exc, "winerror", None) or getattr(exc, "errno", None)
    if kind == "PortAudioError" and len(exc.args) > 1:
        # sounddevice.PortAudioError の第2引数は PortAudio のエラー番号。
        code = exc.args[1]
    return f"{kind} (code={code})" if type(code) is int else kind


def peak_level(pcm: bytes) -> float:
    """Float32 PCM のフレームの最大振幅（絶対値）。全サンプルを見る（間引かない、#3104）。空なら 0.0。
    ``active`` / ``silent`` の判定は domain の ``input_state_of``（閾値は 1 か所）。"""
    usable = len(pcm) - len(pcm) % 4  # 端数のバイトは観測から外す（観測が音声の経路を止めない）
    if not usable:
        return 0.0
    return float(np.abs(np.frombuffer(pcm, dtype=np.float32, count=usable // 4)).max())


class _SignalMeter:
    """塊ごとの最大振幅を集め、約 1 秒ごとに直近の最大を報告する（#345）。

    報告は約 1 秒に 1 回だが、最大振幅はすべての塊から取る（報告の間の塊だけに音があっても ``active`` に
    なる）。``join`` の集計（``domain/shepherd/session.py`` の ``_audio_activity_callback``）と同じ考え方。
    ``max_peak`` は録音全体の最大振幅で、終了時の全編無音の判定（``listen_audio``）に使う。
    """

    def __init__(self, on_status: Callable[[AudioInputState, float], Awaitable[None]] | None) -> None:
        self._on_status = on_status
        self._reported_at: float | None = None
        self._window = 0.0
        self.max_peak = 0.0

    def reset_window(self) -> None:
        """切り替え前の最大値は次の機器のレベルに混ぜない。録音全体の最大値は維持する。"""
        self._window = 0.0
        self._reported_at = None

    async def add(self, pcm: bytes) -> None:
        peak = peak_level(pcm)
        self.max_peak = max(self.max_peak, peak)
        self._window = max(self._window, peak)
        if self._on_status is None:
            return
        now = time.monotonic()
        if self._reported_at is not None and now - self._reported_at < 1:
            return
        window, self._window, self._reported_at = self._window, 0.0, now
        await self._on_status(input_state_of(window), window)


class _CapturedLog:
    """``audio_captured`` を音源ごとに約 1 秒 1 行へまとめる（#101）。

    1 行ずつ書くと、ログの書き込みが遅い PC で音声の受け取りが追いつかない。区間は受け取った時刻
    （``time.monotonic()``）で切り、区間の最初のかたまりから 1 秒以上たって届いたかたまりまでを 1 行にする。
    受け取りが遅れると ``chunks`` が減り、``ts`` と ``captured_at``（最後のかたまりの収音時刻）の差が遅れになる。
    """

    def __init__(self, source: str) -> None:
        self._source = source
        self._chunks = 0

    def add(self, start_frame: int, frames: int, captured_at: float, **last: Any) -> None:
        now = time.monotonic()
        if not self._chunks:
            self._opened_at = now
            self._start_frame = start_frame
            self._frames = 0
            self._captured_from = captured_at
        self._chunks += 1
        self._frames += frames
        self._captured_at = captured_at
        self._last = last
        if now - self._opened_at >= 1:
            self.flush()

    def flush(self) -> None:
        """書きかけの区間を 1 行に書く。区間が無ければ何もしない。"""
        if not self._chunks:
            return
        runlog = current_runlog()
        if runlog is not None:
            runlog.event_sync(
                "audio_captured",
                stage="listen",
                source=self._source,
                start_frame=self._start_frame,
                frames=self._frames,
                chunks=self._chunks,
                captured_from=self._captured_from,
                captured_at=self._captured_at,
                **self._last,
            )
        self._chunks = 0


# Windows のマイクのプライバシー設定（「デスクトップ アプリがマイクにアクセスできるようにする」など、#345）。
# 値（``Allow`` / ``Deny``）と取得元をそのまま残し、実際に許可されているかの判定まではしない。
_CONSENT_KEY = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone"
_CONSENT_SOURCES = (
    ("HKLM", _CONSENT_KEY),
    ("HKCU", _CONSENT_KEY),
    ("HKCU", _CONSENT_KEY + r"\NonPackaged"),
)


def microphone_consent() -> list[dict[str, str]] | None:
    """Windows のマイク許可の値を取得元ごとに返す。Windows 以外は ``None``。

    読めなかった取得元は ``error`` に例外の名前を入れる（キーが無い既定の PC もある）。
    """
    if sys.platform != "win32":
        return None
    import winreg

    hives = {"HKLM": winreg.HKEY_LOCAL_MACHINE, "HKCU": winreg.HKEY_CURRENT_USER}
    entries: list[dict[str, str]] = []
    for hive, key in _CONSENT_SOURCES:
        entry = {"hive": hive, "key": key}
        try:
            with winreg.OpenKey(hives[hive], key) as handle:
                entry["value"] = str(winreg.QueryValueEx(handle, "Value")[0])
        except OSError as exc:
            entry["error"] = type(exc).__name__
        entries.append(entry)
    return entries


def microphone_id(device: dict[str, Any]) -> str:
    """番号の再利用によって別の機器が開かれないよう、API と名前も照合する。"""
    key = f"{device['index']}:{device['hostapi']}:{device['name']}"
    return hashlib.sha256(key.encode()).hexdigest()[:24]


def microphone_devices(sd: Any) -> list[dict[str, Any]]:
    """候補表示と収音直前の照合で、同じ機器番号とホスト API 名を使う。"""
    apis = sd.query_hostapis()
    return [
        {**item, "hostapi": apis[item["hostapi"]]["name"]}
        for item in sd.query_devices()
        if item["max_input_channels"] > 0
    ]


def _input_index(sd: Any, device_id: str) -> int:
    for device in microphone_devices(sd):
        if microphone_id(device) == device_id:
            return device["index"]
    raise CaptureError("指定したマイクが見つかりません")


async def _pad_switch(output, source: str, previous_end: float, next_start: float) -> int:
    """機器を開き直した間の欠測を両原音の時間軸に残す。補填分は振幅計に流さない。"""
    # systap の Timeline と同じ上限。時計の飛びで巨大な無音を生成しない。
    gap = next_start - previous_end
    too_long = gap > 3 * 60 * 60
    frames = 0 if too_long else max(0, round(gap * 48000))
    if runlog := current_runlog():
        runlog.event_sync(
            "audio_switch_gap",
            stage="listen",
            source=source,
            previous_end=previous_end,
            next_start=next_start,
            padded_frames=frames,
            too_long=too_long,
        )
    for start in range(0, frames, 48000):
        await output.put(bytes(min(48000, frames - start) * 4))
    return frames


def describe_input_device(sd: Any, index: int | None = None) -> dict[str, Any]:
    """``sounddevice`` が開く入力機器（指定または既定の入力）の名前・番号・ホスト API・既定の標本化周波数（#345）。"""
    try:
        device = sd.query_devices(kind="input") if index is None else sd.query_devices(index, kind="input")
        hostapi = sd.query_hostapis(device["hostapi"])["name"]
        return {
            "name": device["name"],
            "index": device["index"],
            "hostapi": hostapi,
            "default_samplerate": device["default_samplerate"],
            "max_input_channels": device["max_input_channels"],
        }
    except Exception as exc:  # 観測が録音を止めない。取れなかったことと理由を残す
        return {"error": capture_error_reason(exc)}


def microphone_label(device: dict[str, Any]) -> str:
    """同じ実機でも経路が異なる候補を識別する。"""
    return f"{device['name']}（{device['hostapi']}）"


def _record_input_device(sd: Any, index: int | None = None) -> dict[str, Any]:
    """マイクとして開く機器と、Windows のマイク許可の値を RunLog に 1 件残す（#345）。"""
    device = describe_input_device(sd, index)
    runlog = current_runlog()
    if runlog is None:
        return device
    try:
        consent: Any = microphone_consent()
    except Exception as exc:  # winreg の想定外の失敗も録音は止めない
        consent = {"error": capture_error_reason(exc)}
    runlog.event_sync(
        "audio_input_device",
        stage="listen",
        source="onsite",
        device=device,
        microphone_consent=consent,
    )
    return device


class MicrophoneCapture:
    """PortAudio callback は小さな有界キューだけに書き、モデルの処理を待たない。"""

    def __init__(
        self,
        on_status: Callable[[AudioInputState, float], Awaitable[None]] | None = None,
        on_target: Callable[[AudioCaptureMode, str | None], None] | None = None,
    ) -> None:
        self._on_target = on_target
        self.device: dict[str, Any] = {}
        self.device_id: str | None = None
        self._meter = _SignalMeter(on_status)
        self.started_at: float | None = None
        self.ended_at: float | None = None
        self.frames = 0
        self.incomplete = False
        self.last_error: str | None = None  # マイクは CaptureError で通知する。
        self._captured = _CapturedLog("onsite")

    async def stream(self, queue, stop, ready_event=None):
        import sounddevice as sd

        self._meter.reset_window()
        self._previous_end = self.ended_at
        index = _input_index(sd, self.device_id) if self.device_id else None
        self.device = _record_input_device(sd, index)
        if self.device_id and ("index" not in self.device or microphone_id(self.device) != self.device_id):
            raise CaptureError("指定したマイクを確認できません")
        pending: threadqueue.Queue[tuple[bytes, float]] = threadqueue.Queue(maxsize=50)
        problems: set[str] = set()

        def callback(data, frames, timing, status):
            if status:
                problems.add(str(status))
            try:
                pending.put_nowait(
                    (bytes(data), time.time() + timing.inputBufferAdcTime - timing.currentTime + frames / 48000)
                )
            except threadqueue.Full:
                problems.add("保存待ちが5秒を超過")

        try:
            with sd.RawInputStream(
                device=index, samplerate=48000, channels=1, dtype="float32", blocksize=4800, callback=callback
            ) as stream:
                if self._on_target and self.device.get("name"):
                    self._on_target("device", microphone_label(self.device))
                if ready_event is not None:
                    ready_event.set()
                while not stop.is_set():
                    await self._drain(pending, queue)
                    if not stream.active:
                        raise CaptureError("マイクの入力が停止しました")
                    await asyncio.sleep(0.01)
            await self._drain(pending, queue)
        finally:
            self._captured.flush()
        self.incomplete |= bool(problems)
        runlog = current_runlog()
        if runlog is not None:
            runlog.event_sync(
                "audio_capture_finished",
                stage="listen",
                source="onsite",
                frames=self.frames,
                started_at=self.started_at,
                ended_at=self.ended_at,
                problems=sorted(problems),
            )

    async def _drain(self, pending, output):
        while True:
            try:
                pcm, ended_at = pending.get_nowait()
            except threadqueue.Empty:
                return
            count = len(pcm) // 4
            if self.started_at is None:
                self.started_at = ended_at - count / 48000
            if self._previous_end is not None:
                self.frames += await _pad_switch(output, "onsite", self._previous_end, ended_at - count / 48000)
                self._previous_end = None
            self.ended_at = ended_at
            self._captured.add(self.frames, count, ended_at)
            self.frames += count
            await self._meter.add(pcm)
            await output.put(pcm)

    @property
    def max_peak(self) -> float:
        """録音全体の最大振幅（#345）。"""
        return self._meter.max_peak


_INCOMPLETE_WORDS = (("error", "error"), ("overran", "warn"), ("dropped", "warn"))


# Windows の systap が録っている対象を名乗る行（#45、``rust/doggies-systap/src/follow.rs`` の ``target_line``）。
# 例: ``[systap:target] mode=device follow=sessions name="LG ULTRAWIDE"``（#408 から。音の出ている再生先を追う）。
# #45〜#408 の systap は ``mode=process scope=all_apps exclude_pid=1234`` /
# ``mode=device role=Communications name="..." fallback_reason="..."`` を出していた。
# ``name`` は Rust の Debug 表記（``"`` と ``\`` と制御文字だけがエスケープされる）。
_TARGET_PREFIX = "[systap:target] "
_TARGET_MODE = re.compile(r"\bmode=(process|device)\b")
_TARGET_NAME = re.compile(r'\bname="((?:[^"\\]|\\.)*)"')
_TARGET_ID = re.compile(r' id="((?:[^"\\]|\\.)*)"$')
_DEBUG_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", "0": "\0", '"': '"', "'": "'", "\\": "\\"}


def _target_field(pattern: re.Pattern[str], detail: str) -> str | None:
    if match := pattern.search(detail):
        return re.sub(r"\\(.)", lambda m: _DEBUG_ESCAPES.get(m.group(1), m.group(1)), match.group(1))
    return None


def parse_target_line(detail: str) -> tuple[AudioCaptureMode, str | None] | None:
    """``[systap:target]`` 行から ``(mode, name)`` を取り出す。その行でなければ ``None``。"""
    if not detail.startswith(_TARGET_PREFIX):
        return None
    mode = _TARGET_MODE.search(detail)
    if mode is None:
        return None
    return cast(AudioCaptureMode, mode.group(1)), _target_field(_TARGET_NAME, detail)


_PRIVATE_DETAIL = re.compile(
    r"://|\bbearer\s+|(?:authorization|cookie|token|password|secret|api[_-]?key)[\s\"']*[:=]",
    re.IGNORECASE,
)


def _diagnostic_detail(line: str) -> str:
    """固定先の失敗や機密を含みうる行は、外部の自由記述を診断・画面に渡さない。"""
    if line.startswith("[systap] error:") and "fixed_device_lost" in line:
        stage = "capture setup failed: " if "capture setup failed:" in line else ""
        return f"[systap] error: {stage}fixed_device_lost"
    if _PRIVATE_DETAIL.search(line):
        if target := parse_target_line(line):
            return f'{_TARGET_PREFIX}mode={target[0]} name_error="redacted"'
        if line.startswith("[systap]"):
            for word, _ in _INCOMPLETE_WORDS:
                if word in line:
                    return f"[systap] {word}: 詳細を非表示"
        return "詳細を非表示"
    return line


# ``[systap]`` の行のうち録音を不完全にする語と、その行の RunLog の level。欠落・失敗を表す他の
# イベント（``audio_chunk_dropped`` / ``audio_recording_incomplete`` 等）と同じく info にしない（#2493）。
# 先に一致した語で分類する（overran の行は "dropped" も含むので overran を先に置く）。
class SystemPCMCapture:
    """Swift/Rust共通のPCM1 packetを読み、停止完了END1まで排出する。"""

    def __init__(
        self,
        on_status: Callable[[AudioInputState, float], Awaitable[None]] | None = None,
        on_target: Callable[[AudioCaptureMode, str | None], None] | None = None,
    ) -> None:
        self.device_id: str | None = None
        self._meter = _SignalMeter(on_status)
        self._on_target = on_target
        self.started_at: float | None = None
        self.ended_at: float | None = None
        self.frames = 0
        self.incomplete = False
        # 録っている対象（``[systap:target]`` 行。Windows の systap だけが出す、#45）と、それを受けた時刻、
        # 最後に packet が届いた時刻（どちらも ``time.monotonic()``）。PC 音声が届かない案内の判定に使う。
        self.target: tuple[AudioCaptureMode, str | None] | None = None
        self.target_id: str | None = None
        self.target_at: float | None = None
        self.last_packet_at: float | None = None
        # 最後の ``[systap] error`` 行。stdout が先に EOF になると例外は IncompleteReadError で
        # 中身を持たないため、利用者へ見せる失敗理由はこちらを使う（#2570）。
        self.last_error: str | None = None
        # 不完全にした行の語ごとの数。停止時の ``audio_capture_finished`` に載せる。
        self._problems: dict[str, int] = {}
        self._captured = _CapturedLog("remote")

    async def stream(self, queue, stop, ready_event=None):
        self._meter.reset_window()
        self.target = self.target_id = self.target_at = self.last_packet_at = None
        self.last_error = None
        process = await asyncio.create_subprocess_exec(
            str(systap.binary_path()),
            "--stt-backend",
            "pcm",
            "--source",
            "system",
            *(["--device-id", self.device_id] if self.device_id else []),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        reader = asyncio.create_task(self._read(process.stdout, queue))
        tap = StderrTap(process, name="systap-pcm", on_line=lambda line: self._diagnostic(line, ready_event))
        tap.start()
        stopping = asyncio.create_task(stop.wait())
        try:
            await asyncio.wait([reader, stopping], return_when=asyncio.FIRST_COMPLETED)
            if process.stdin is not None:
                process.stdin.close()
            await asyncio.wait_for(asyncio.shield(reader), timeout=10)
            await asyncio.wait_for(process.wait(), timeout=10)
            if process.returncode:
                raise CaptureError(f"システム音声取得が終了しました: {process.returncode}")
        except BaseException:
            self.incomplete = True
            raise
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
            for task in (reader, stopping):
                task.cancel()
            await asyncio.gather(reader, stopping, return_exceptions=True)
            await tap.settle()
            await tap.aclose()
            self._finished()

    def silent_since(self) -> float | None:
        """PC 音声が届かなくなった時刻（``time.monotonic()``）。対象を名乗らない収音は ``None``（#45）。

        対象を名乗った時刻と最後の packet の遅い方。
        """
        if self.target_at is None:
            return None
        return max(self.target_at, self.last_packet_at or self.target_at)

    def _finished(self) -> None:
        """マイク（``MicrophoneCapture``）と同じ形の終わりの要約。stderr を読み切った後に 1 回出す。"""
        runlog = current_runlog()
        if runlog is not None:
            runlog.event_sync(
                "audio_capture_finished",
                stage="listen",
                source="remote",
                frames=self.frames,
                started_at=self.started_at,
                ended_at=self.ended_at,
                problems=sorted(self._problems),
                problem_lines=dict(sorted(self._problems.items())),
                incomplete=self.incomplete,
            )

    def _diagnostic(self, detail, ready):
        if detail == "[systap:ready]" and ready is not None:
            ready.set()
        elif detail:
            detail = _diagnostic_detail(detail)
            target = parse_target_line(detail)
            if target is not None:
                target_id = _target_field(_TARGET_ID, detail)
                if (self.target, self.target_id) != (target, target_id):
                    self._meter.reset_window()
                    self.target_at = time.monotonic()
                self.target, self.target_id = target, target_id
                if self._on_target is not None:
                    self._on_target(*target)
            level = "info"
            if detail.startswith("[systap]"):
                word, level = next(((w, lv) for w, lv in _INCOMPLETE_WORDS if w in detail), (None, "info"))
                if word is not None:
                    self.incomplete = True
                    self._problems[word] = self._problems.get(word, 0) + 1
                    if word == "error":
                        self.last_error = detail
            runlog = current_runlog()
            if runlog is not None:
                runlog.event_sync(
                    "audio_capture_diagnostic", stage="listen", level=level, source="remote", detail=detail
                )

    async def _read(self, reader, output):
        sequence = 0
        input_frames = 0
        output_frames = 0
        try:
            while True:
                magic = await reader.readexactly(4)
                if magic == b"END1":
                    return
                if magic != b"PCM1":
                    raise ValueError("音声packetの形式が不正です")
                rate, count, seq, timestamp = struct.unpack("<IIQd", await reader.readexactly(24))
                if seq != sequence or not 8000 <= rate <= 192000 or not 0 < count <= rate:
                    raise ValueError("音声packetの連番・sample rate・長さが不正です")
                sequence += 1
                data = await reader.readexactly(count * 4)
                self.last_packet_at = time.monotonic()
                if self.started_at is None:
                    self.started_at = timestamp - count / rate
                if seq == 0 and self.ended_at is not None:
                    self.frames += await _pad_switch(output, "remote", self.ended_at, timestamp - count / rate)
                self.ended_at = timestamp
                await self._meter.add(data)
                if rate != 48000:
                    samples = struct.unpack(f"<{count}f", data)
                    end = (input_frames + count) * 48000 // rate
                    converted = [
                        samples[min(count - 1, max(0, i * rate // 48000 - input_frames))]
                        for i in range(output_frames, end)
                    ]
                    data = struct.pack(f"<{len(converted)}f", *converted)
                    output_frames = end
                input_frames += count
                # frames は 48kHz に直した後の数（合計が audio_capture_finished の frames と一致する）
                self._captured.add(self.frames, len(data) // 4, timestamp, sequence=seq, sample_rate=rate)
                self.frames += len(data) // 4
                await output.put(data)
        finally:
            self._captured.flush()  # 停止・エラー・取り消しでも書きかけの区間を残す（#101）

    @property
    def max_peak(self) -> float:
        """録音全体の最大振幅（#345）。"""
        return self._meter.max_peak
