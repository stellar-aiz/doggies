"""会議の開始前に録音と同じ入口で音源を確認する。録音用のファイルやセッションは作らない。"""

from __future__ import annotations

import asyncio
import hashlib
import math
import subprocess
import sys
from typing import Any

import numpy as np

from doggies.commands.shepherd.pcm_capture import MicrophoneCapture, SystemPCMCapture, microphone_label
from doggies.domain.shepherd.events import input_state_of
from doggies.services import systap

_TEST_SECONDS = 4.0


def _mic_id(device: dict[str, Any]) -> str:
    """番号の再利用によって別の機器が開かれないよう、API と名前も照合する。"""
    key = f"{device['index']}:{device['hostapi']}:{device['name']}"
    return hashlib.sha256(key.encode()).hexdigest()[:24]


def _microphones() -> list[dict]:
    import sounddevice as sd

    raw = sd.query_devices()
    default = sd.default.device[0]
    apis = sd.query_hostapis()
    devices = []
    for item in raw:
        if item["max_input_channels"] <= 0:
            continue
        device = {**item, "hostapi": apis[item["hostapi"]]["name"]}
        devices.append(
            {
                "source": "onsite",
                "id": _mic_id(device),
                "name": microphone_label(device),
                "default": device["index"] == default,
                # PortAudio は機器のメーターを提供しない。未測定をゼロで埋めない。
                "peak": None,
            }
        )
    return devices


def _outputs() -> list[dict]:
    if sys.platform != "win32":
        return []
    result = subprocess.run([str(systap.binary_path()), "--list-devices"], capture_output=True, check=True, timeout=5)
    devices = []
    for line in result.stdout.decode("utf-8").splitlines():
        device_id, name, default, raw_peak = line.split("\t")
        peak = float(raw_peak) if raw_peak else None
        if not device_id or default not in ("0", "1") or (peak is not None and not math.isfinite(peak)):
            raise ValueError("再生機器の情報が不正です")
        devices.append({"source": "remote", "id": device_id, "name": name, "default": default == "1", "peak": peak})
    return devices


def _test_tone() -> None:
    """既定の再生先に小さな確認音を出す。システム音量や既定先を変更しない。"""
    import sounddevice as sd

    rate = 48000
    t = np.arange(rate // 2) / rate
    signal = (0.04 * np.sin(2 * np.pi * 440 * t) * np.hanning(len(t))).astype("float32")
    with sd.RawOutputStream(samplerate=rate, channels=1, dtype="float32") as stream:
        stream.write(signal.tobytes())


class _Discard:
    """録音と同じ振幅計を通過した後の PCM を保持しない。"""

    async def put(self, _pcm: bytes) -> None:
        pass


async def _play_when_ready(ready: asyncio.Event, task: asyncio.Task, errors: dict) -> None:
    try:
        await asyncio.wait_for(ready.wait(), timeout=5)
        if not task.done():
            await asyncio.to_thread(_test_tone)
        else:
            errors["tone"] = "PC 音声の取得が終了したため確認音を再生しませんでした。"
    except TimeoutError:
        errors["tone"] = "PC 音声の準備が間に合わなかったため確認音を再生しませんでした。"
    except Exception:
        errors["tone"] = "確認音を再生できません。既定の出力先を確認してください。"


async def _probe(inputs: dict, errors: dict, tone: bool) -> None:
    mic = MicrophoneCapture()
    ready = asyncio.Event()
    targets = set()

    def remember_target(mode, name):
        targets.add((mode, name, pc.target_id))

    pc = SystemPCMCapture(on_target=remember_target)
    captures = {"onsite": mic, "remote": pc}
    stop = asyncio.Event()
    tasks = {
        "onsite": asyncio.create_task(mic.stream(_Discard(), stop)),
        "remote": asyncio.create_task(pc.stream(_Discard(), stop, ready)),
    }
    try:
        if tone:
            await _play_when_ready(ready, tasks["remote"], errors)
        await asyncio.sleep(_TEST_SECONDS)
    finally:
        stop.set()
        await asyncio.gather(*tasks.values(), return_exceptions=True)
    if "index" in mic.device:
        inputs["onsite"].update(name=microphone_label(mic.device), id=_mic_id(mic.device))
    if pc.target:
        inputs["remote"].update(name=pc.target[1], id=pc.target_id)
    for source, task in tasks.items():
        capture = captures[source]
        if task.cancelled() or task.exception() or capture.incomplete:
            inputs[source]["state"] = "failed"
            errors[source] = "取得できません。機器の接続とアクセス許可を確認してください。"
        elif source == "remote" and len(targets) > 1:
            errors[source] = "確認中に取得先が変わりました。もう一度確認してください。"
        elif capture.frames:
            peak = capture.max_peak
            inputs[source].update(state=input_state_of(peak), peak=peak)


async def inspect_audio(*, test: bool = False, tone: bool = False) -> dict:
    """列挙だけでは収音を開始しない。機器側のピークは実収音の判定に使わない。"""
    devices = []
    errors: dict[str, str] = {}
    inputs = {source: dict(state="waiting", peak=None, name=None, id=None) for source in ("onsite", "remote")}
    for source, enumerate_devices in (("onsite", _microphones), ("remote", _outputs)):
        try:
            devices.extend(await asyncio.to_thread(enumerate_devices))
        except Exception:
            errors[source] = "機器の一覧を取得できませんでした。"
    if test or tone:
        await _probe(inputs, errors, tone)
    return {"devices": devices, "inputs": inputs, "errors": errors}
