"""同一の壁時計へ置いた2原音を、原本を保持して統合する。"""

from __future__ import annotations

from array import array
from contextlib import ExitStack
import math
from pathlib import Path
import sys
import wave


def mix_recordings(directory: Path, timing: dict[str, dict]) -> Path | None:
    """16kHz mono PCM16を時刻合わせ。最大±1000ppmの時計差を線形補正する。

    1秒窓で同時刻の波形がほぼ同一なら二重加算を避ける。音量補正は最大4倍、
    クリッピングは飽和とする。
    """
    with ExitStack() as stack:
        inputs = _open_inputs(stack, directory, timing)
        if not inputs:
            return None
        origin = min(start for _, start, _, _ in inputs)
        count = math.ceil(max(start - origin + duration for _, start, duration, _ in inputs) * 16000)
        target = directory / "audio.wav"
        # 会議中の原音確定後に1回だけ生成する。既存の統合版は無言で破壊しない。
        handle = stack.enter_context(target.open("xb"))
        output = stack.enter_context(wave.open(handle, "wb"))
        output.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        for offset in range(0, count, 16000):
            size = min(16000, count - offset)
            tracks = [
                _aligned(source, start - origin, duration, offset, size, frames)
                for source, start, duration, frames in inputs
            ]
            mixed = _mix_window(tracks, size)
            if sys.byteorder != "little":
                mixed.byteswap()
            output.writeframesraw(mixed.tobytes())
        return target


def _open_inputs(stack, directory, timing):
    inputs = []
    for name, info in timing.items():
        if name not in ("onsite", "remote"):
            raise ValueError("未知の原音です")
        path = directory / f"{name}.wav"
        if info.get("started_at") is None or not path.is_file():
            continue
        source = stack.enter_context(wave.open(str(path), "rb"))
        if (source.getnchannels(), source.getsampwidth(), source.getframerate()) != (1, 2, 16000):
            raise ValueError("統合する原音は16kHz mono PCM16である必要があります")
        frames = info.get("written_frames", source.getnframes())
        if frames > source.getnframes():
            raise EOFError("原音のヘッダが書き出し済み範囲に達していません")
        nominal = frames / 16000
        measured = (info.get("ended_at") or info["started_at"] + nominal) - info["started_at"]
        duration = min(nominal * 1.001, max(nominal * 0.999, measured))
        inputs.append((source, info["started_at"], duration, frames))
    return inputs


def read_mixed_interval(directory: Path, timing: dict, start: int, end: int) -> tuple[bytes, dict]:
    """先行計算用の部分読み取り。最終混合と同じ1秒窓で計算し、必要部分だけ返す。

    timingは親が公開した範囲。増加中のWAVの最新サイズを時計補正の分母には使わない。
    """
    with ExitStack() as stack:
        inputs = _open_inputs(stack, directory, timing)
        if not inputs:
            raise EOFError("書き出し済みの原音がありません")
        origin = min(t for _, t, _, _ in inputs)
        ranges = []
        for _, t, duration, frames in inputs:
            first = math.floor((start // 16000 - (t - origin)) * frames / duration) if duration else 0
            last = math.floor(((end - 1) / 16000 - (t - origin)) * frames / duration) + 1 if duration else 0
            ranges.append({"started_at": t, "first": max(0, first), "last": min(frames, max(0, last))})
        output = bytearray()
        for offset in range(start // 16000 * 16000, end, 16000):
            tracks = [
                _aligned(source, t - origin, duration, offset, 16000, frames) for source, t, duration, frames in inputs
            ]
            mixed = _mix_window(tracks, 16000)
            if sys.byteorder != "little":
                mixed.byteswap()
            output.extend(mixed.tobytes()[max(0, start - offset) * 2 : min(16000, end - offset) * 2])
        return bytes(output), {"origin": origin, "ranges": ranges}


def _aligned(source, start, duration, offset, size, frames=None):
    frames = source.getnframes() if frames is None else frames
    positions = (
        [math.floor(((offset + i) / 16000 - start) * frames / duration) for i in range(size)] if duration else []
    )
    valid = [pos for pos in positions if 0 <= pos < frames]
    if not valid:
        return [0] * size
    first, last = min(valid), max(valid)
    source.setpos(first)
    samples = array("h", source.readframes(last - first + 1))
    if len(samples) != last - first + 1:
        raise EOFError("原音が要求した範囲まで書き出されていません")
    if sys.byteorder != "little":
        samples.byteswap()
    return [samples[pos - first] if first <= pos <= last else 0 for pos in positions]


def _mix_window(tracks, size):
    if len(tracks) == 2:
        a, b = tracks
        aa, bb = sum(x * x for x in a), sum(x * x for x in b)
        cross = sum(x * y for x, y in zip(a, b, strict=True))
        if aa and bb and cross / math.sqrt(aa * bb) > 0.98:
            tracks = [a if aa >= bb else b]
    gains = []
    for track in tracks:
        rms = math.sqrt(sum(x * x for x in track) / max(1, size))
        gains.append(min(4.0, 3276 / rms) if rms > 64 else 1.0)
    return array(
        "h",
        (
            max(-32768, min(32767, int(sum(track[i] * gain for track, gain in zip(tracks, gains, strict=True)))))
            for i in range(size)
        ),
    )
