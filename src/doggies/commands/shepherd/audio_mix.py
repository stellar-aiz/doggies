"""同一の壁時計へ置いた2原音を、原本を保持して統合する。"""

from __future__ import annotations

from contextlib import ExitStack
import math
from pathlib import Path
import wave

import numpy as np

_RATE = 16000
_BLOCK = 8 * _RATE
_MAX_SHIFT = 2 * _RATE


def mix_extent(source_count: int, start: int, end: int) -> tuple[int, int]:
    """合成に必要な原音の範囲をサンプル単位で返す。二音源では前後の推定窓も含める。"""
    if source_count == 1:
        return start, end
    first = max(0, (start // _BLOCK - 1) * _BLOCK)
    last = ((end - 1) // _BLOCK + 2) * _BLOCK
    return first, last


def mix_recordings(directory: Path, timing: dict[str, dict]) -> Path | None:
    """16kHz mono PCM16を時刻合わせ。最大±1000ppmの時計差を線形補正する。

    1秒窓で同時刻の波形がほぼ同一なら二重加算を避ける。音量比は維持し、
    クリッピングは飽和とする。
    """
    with ExitStack() as stack:
        inputs = _open_inputs(stack, directory, timing)
        if not inputs:
            return None
        origin = min(start for _, start, _, _ in inputs.values())
        count = math.ceil(max(start - origin + duration for _, start, duration, _ in inputs.values()) * 16000)
        target = directory / "audio.wav"
        # 会議中の原音確定後に1回だけ生成する。既存の統合版は無言で破壊しない。
        handle = stack.enter_context(target.open("xb"))
        output = stack.enter_context(wave.open(handle, "wb"))
        output.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        for chunk in _mix(inputs, origin, 0, count):
            output.writeframesraw(chunk)
        return target


def _open_inputs(stack, directory, timing):
    inputs = {}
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
        inputs[name] = (source, info["started_at"], duration, frames)
    return inputs


def read_mixed_interval(directory: Path, timing: dict, start: int, end: int) -> tuple[bytes, dict]:
    """先行計算用の部分読み取り。最終混合と同じ1秒窓で計算し、必要部分だけ返す。

    timingは親が公開した範囲。増加中のWAVの最新サイズを時計補正の分母には使わない。
    """
    with ExitStack() as stack:
        inputs = _open_inputs(stack, directory, timing)
        if not inputs:
            raise EOFError("書き出し済みの原音がありません")
        origin = min(t for _, t, _, _ in inputs.values())
        first, last = mix_extent(len(inputs), start, end)
        ranges = []
        for _, t, duration, frames in inputs.values():
            lo = math.floor((first / _RATE - (t - origin)) * frames / duration) if duration else 0
            hi = math.floor(((last - 1) / _RATE - (t - origin)) * frames / duration) + 1 if duration else 0
            ranges.append({"started_at": t, "first": min(frames, max(0, lo)), "last": min(frames, max(0, hi))})
        return b"".join(_mix(inputs, origin, start, end)), {"origin": origin, "ranges": ranges}


def _aligned(source, start, duration, offset, size, frames):
    """壁時計から各原音のサンプルへ写す。未収音の範囲は無音。"""
    out = np.zeros(size)
    if not duration:
        return out
    # 等速の収音では秒への往復で整数位置が一つ手前に丸まるのを避ける。
    positions = np.arange(offset, offset + size)
    if duration == frames / _RATE:
        positions -= math.ceil(start * _RATE)
    else:
        positions = np.floor((positions / _RATE - start) * frames / duration).astype(int)
    valid = (positions >= 0) & (positions < frames)
    indices = positions[valid]
    if indices.size:
        first, last = int(indices[0]), int(indices[-1])
        source.setpos(first)
        samples = np.frombuffer(source.readframes(last - first + 1), dtype="<i2")
        if len(samples) != last - first + 1:
            raise EOFError("原音が要求した範囲まで書き出されていません")
        out[valid] = samples[indices - first]
    return out


def _shift(a, b):
    """remote の時刻に対応する onsite の位置差。無音・曖昧な反復は動かさない。"""
    if len(a) <= 2 * (_MAX_SHIFT + 1):
        return 0  # 補正量を両端で滑らかに戻せない短い末尾
    a, b = a - a.mean(), b - b.mean()
    if min(a.std(), b.std()) < 64:
        return 0
    from scipy.signal import correlate

    limit = _MAX_SHIFT
    center = len(a) - 1
    scores = np.abs(correlate(a, b, method="fft")[center - limit : center + limit + 1])
    peak = int(scores.argmax())
    strength = scores[peak]
    # 低いピークや、50ms 以上離れた次点と5%も差がない窓では補正しない。
    if strength < 0.075 * np.linalg.norm(a) * np.linalg.norm(b):
        return 0
    scores[max(0, peak - 800) : peak + 801] = 0
    return peak - limit if scores.max() < strength * 0.95 else 0


def _retime(previous, current, following):
    """隣接する推定値の中点でつなぐ。補正しない窓との境界は元の時刻に戻す。"""
    a, _, shift = current
    if not shift:
        return a
    prev, _, before = previous
    nxt, _, after = following
    left = (before + shift) / 2 if before else 0
    right = (shift + after) / 2 if after else 0
    # 補正量の変化幅より長い区間で読み位置を移し、時刻の逆行を防ぐ。
    ramp = _MAX_SHIFT + 1
    i = np.arange(len(a))
    delta = np.interp(i, [0, ramp, len(a) - ramp, len(a)], [left, shift, shift, right])
    samples = np.concatenate((prev, a, nxt))
    return np.interp(i + delta + len(prev), np.arange(len(samples)), samples)


def _mix(inputs, origin, start, end):
    """録音開始に固定した窓を前後一つずつ参照。全編をメモリに載せない。"""
    first, last = mix_extent(len(inputs), start, end)
    total = math.ceil(max(t - origin + duration for _, t, duration, _ in inputs.values()) * _RATE)

    def windows(name):
        src, t, duration, frames = inputs[name]
        for offset in range(first, min(last, total), _BLOCK):
            size = min(_BLOCK, total - offset, last - offset)
            yield _aligned(src, t - origin, duration, offset, size, frames)

    if len(inputs) == 1:
        for a in windows(next(iter(inputs))):
            yield a.astype("<i2").tobytes()
        return

    # 候補の読み取り範囲は timing 順、補正時の基準音源は常に remote。
    pairs = zip(windows("onsite"), windows("remote"), strict=True)
    blocks = ((a, b, _shift(a, b)) for a, b in pairs)
    empty = (np.empty(0), np.empty(0), 0)
    prev = empty
    current = next(blocks, empty)
    for pos in range(first, min(end, total), _BLOCK):
        following = next(blocks, empty)
        if pos + _BLOCK > start:
            a = _retime(prev, current, following)
            b = current[1]
            for j in range(0, len(a), _RATE):
                lo, hi = max(0, start - pos - j), min(_RATE, end - pos - j)
                if lo < hi:
                    yield _mix_window(a[j : j + _RATE], b[j : j + _RATE])[lo:hi].tobytes()
        prev, current = current, following


def _mix_window(a, b):
    aa, bb = a @ a, b @ b
    if aa and bb and abs(a @ b) > 0.98 * math.sqrt(aa * bb):
        mixed = a if aa >= bb else b
    else:
        mixed = a + b
    return np.clip(mixed, -32768, 32767).astype("<i2")
