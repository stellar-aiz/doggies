"""事前確認は保存と切り離し、機器側の信号から録音の成否を推定しない。"""

import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from doggies.commands.shepherd import audio_devices as audio
from doggies.commands.shepherd.pcm_capture import SystemPCMCapture


def test_outputs_preserve_missing_meter_and_escaped_id(monkeypatch):
    monkeypatch.setattr(audio, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(audio.systap, "binary_path", lambda: "test")
    line = "spk-1\t内蔵\t1\t0.5\nspk-2\t外部\t0\t\n"
    monkeypatch.setattr(audio.subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout=line.encode()))
    assert audio._outputs() == [
        dict(source="remote", id="spk-1", name="内蔵", default=True, peak=0.5),
        dict(source="remote", id="spk-2", name="外部", default=False, peak=None),
    ]
    pc = SystemPCMCapture()
    pc._diagnostic('[systap:target] mode=device follow=sessions name="内蔵" id="spk-1"', None)
    assert pc.target_id == "spk-1" and pc.target == ("device", "内蔵")


@pytest.fixture
def devices(monkeypatch):
    info = dict(name="マイク", index=3, hostapi=0, max_input_channels=1)
    sd = SimpleNamespace(
        default=SimpleNamespace(device=(3, 0)), query_devices=lambda: [info], query_hostapis=lambda: [dict(name="MME")]
    )
    monkeypatch.setitem(sys.modules, "sounddevice", sd)
    monkeypatch.setattr(audio, "_outputs", lambda: [dict(source="remote", id="a", name="再生", default=True, peak=0.8)])
    monkeypatch.setattr(audio, "_TEST_SECONDS", 0)
    tone = Mock()
    monkeypatch.setattr(audio, "_test_tone", tone)
    return tone


async def test_device_meter_never_counts_as_recording(devices, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    snap = await audio.inspect_audio()
    assert snap["devices"][0]["default"]
    assert snap["inputs"]["remote"]["state"] == "waiting"
    assert snap["inputs"]["remote"]["peak"] is None

    async def silent(self, queue, stop, ready):
        self.frames = 1
        self.target = ("device", "再生")
        self.target_id = "a"
        await queue.put(bytes(4))

    async def spoken(self, queue, stop):
        self.device = dict(name="マイク", index=3, hostapi="MME")
        self.frames = 1
        await self._meter.add(audio.np.array([0.25], dtype="float32").tobytes())

    monkeypatch.setattr(audio.SystemPCMCapture, "stream", silent)
    monkeypatch.setattr(audio.MicrophoneCapture, "stream", spoken)
    snap = await audio.inspect_audio(test=True)
    assert snap["inputs"]["remote"] == dict(state="silent", peak=0.0, name="再生", id="a")
    assert snap["inputs"]["onsite"]["id"] == snap["devices"][0]["id"]
    assert snap["inputs"]["onsite"]["state"] == "active"
    assert list(tmp_path.iterdir()) == []
    devices.assert_not_called()


async def test_tone_is_explicit_and_failed_source_stays_distinct(devices, monkeypatch):
    async def failed(self, queue, stop, ready):
        ready.set()
        raise OSError("private")

    async def empty(*args):
        pass

    monkeypatch.setattr(audio.SystemPCMCapture, "stream", failed)
    monkeypatch.setattr(audio.MicrophoneCapture, "stream", empty)
    snap = await audio.inspect_audio(tone=True)
    devices.assert_not_called()
    assert "tone" in snap["errors"]
    assert snap["inputs"]["onsite"]["state"] == "waiting"
    assert snap["inputs"]["remote"]["state"] == "failed"
    assert "private" not in str(snap)


async def test_probe_uses_each_selection_independently(devices, monkeypatch):
    opened = {}

    async def mic(self, *args, **kwargs):
        opened["onsite"] = self.device_id

    async def pc(self, *args, **kwargs):
        opened["remote"] = self.device_id

    monkeypatch.setattr(audio.MicrophoneCapture, "stream", mic)
    monkeypatch.setattr(audio.SystemPCMCapture, "stream", pc)
    await audio.inspect_audio(test=True, devices={"remote": "外部"})
    assert opened == {"onsite": None, "remote": "外部"}


async def test_tone_after_ready_and_no_peak_across_devices(devices, monkeypatch):
    async def switching(self, queue, stop, ready):
        devices.assert_not_called()
        self.frames = 2
        self._diagnostic('[systap:target] mode=device follow=sessions name="A" id="a"', ready)
        await self._meter.add(audio.np.array([0.25], dtype="float32").tobytes())
        ready.set()
        await stop.wait()
        self._diagnostic('[systap:target] mode=device follow=sessions name="B" id="b"', ready)

    async def empty(*args):
        pass

    monkeypatch.setattr(audio.SystemPCMCapture, "stream", switching)
    monkeypatch.setattr(audio.MicrophoneCapture, "stream", empty)
    snap = await audio.inspect_audio(tone=True)
    devices.assert_called_once()
    assert snap["inputs"]["remote"] == dict(state="waiting", peak=None, name="B", id="b")
    assert "もう一度" in snap["errors"]["remote"]
