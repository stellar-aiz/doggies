"""ONNX Runtime を処理の中に読み込む部品（``services/onnx_speech.py``、``file_transcription.Held``。#3170）。"""

from __future__ import annotations

import wave
from array import array
from pathlib import Path

import pytest

from doggies.services import file_transcription as ft, onnx_speech

REPO = Path(__file__).resolve().parents[2]


def _wav(
    path: Path, *, rate: int = 16_000, channels: int = 1, width: int = 2, samples: list[int] | None = None
) -> Path:
    with wave.open(str(path), "wb") as out:
        out.setnchannels(channels)
        out.setsampwidth(width)
        out.setframerate(rate)
        out.writeframes(array("h", samples or [0, 16384, -32768]).tobytes())
    return path


def _tone_wav(path: Path, *, rate: int, channels: int, freq: float, seconds: float = 1.0, amp: float = 0.5) -> Path:
    """正弦波の 16 bit の WAV（どのチャンネルも同じ音）。"""
    import numpy as np

    t = np.arange(int(rate * seconds)) / rate
    wave_ = np.round(np.sin(2 * np.pi * freq * t) * amp * 32767).astype("<i2")
    return _wav(path, rate=rate, channels=channels, samples=np.repeat(wave_, channels).tolist())


def _level_db(pcm) -> float:
    """端の 0.1 秒を除いた RMS（振幅 0.5 の正弦波 = 0 dB）。"""
    import numpy as np

    middle = np.asarray(pcm, dtype=np.float64)[1600:-1600]
    return float(20 * np.log10(np.sqrt(np.mean(middle**2)) / (0.5 / np.sqrt(2)) + 1e-12))


class TestReadPcm:
    def test_16khz_mono_16bit_becomes_float32(self, tmp_path):
        pcm, converted = onnx_speech.read_pcm(_wav(tmp_path / "a.wav"))
        assert str(pcm.dtype) == "float32" and pcm.ndim == 1
        assert list(pcm) == [0.0, 0.5, -1.0]
        assert converted is None

    def test_16khz_mono_16bit_is_read_as_before_without_converting(self, tmp_path, monkeypatch):
        """#3215 AC-4: 16 kHz・mono・16 bit は今と同じ式で読み、直す処理を通らない。 # [LOGIC]"""
        import numpy as np

        samples = [0, 1, -1, 12345, -32768, 32767, 7, -7] * 200
        monkeypatch.setattr(onnx_speech, "_to_16k_mono", lambda *a: pytest.fail("直す処理を通った"))
        monkeypatch.setattr(np.fft, "rfft", lambda *a, **k: pytest.fail("直す処理を通った"))
        pcm, converted = onnx_speech.read_pcm(_wav(tmp_path / "a.wav", samples=samples))
        expected = np.frombuffer(array("h", samples).tobytes(), dtype="<i2").astype(np.float32)
        expected *= 1 / 32768.0
        assert converted is None
        assert pcm.dtype == expected.dtype and np.array_equal(pcm, expected)

    @pytest.mark.parametrize(("rate", "channels"), [(48_000, 2), (44_100, 2), (22_050, 1), (8_000, 1), (16_000, 2)])
    def test_other_rates_and_channels_become_16khz_mono(self, tmp_path, rate, channels):
        """#3215: 16 bit なら、サンプルレートとチャンネル数が違っても 16 kHz・mono にする。 # [LOGIC]"""
        pcm, converted = onnx_speech.read_pcm(
            _tone_wav(tmp_path / "a.wav", rate=rate, channels=channels, freq=1000, seconds=1.0)
        )
        assert str(pcm.dtype) == "float32" and pcm.ndim == 1
        assert len(pcm) == 16_000, "長さは元の秒数 × 16 kHz"
        assert converted is not None and (converted["rate"], converted["channels"]) == (rate, channels)
        assert converted["ms"] >= 0
        assert abs(_level_db(pcm)) < 0.1, "8 kHz より低い音はそのまま残る"

    @pytest.mark.parametrize(("rate", "freq"), [(48_000, 10_000), (48_000, 12_000), (44_100, 10_000)])
    def test_sounds_above_8khz_are_removed_not_folded(self, tmp_path, rate, freq):
        """#3215: 8 kHz より高い音は捨てる（別の高さに化けて残らない）。 # [LOGIC]"""
        pcm, _ = onnx_speech.read_pcm(_tone_wav(tmp_path / "a.wav", rate=rate, channels=1, freq=freq))
        assert _level_db(pcm) < -60

    def test_channels_are_averaged(self, tmp_path):
        """#3215: チャンネルは平均を取る（片側だけ鳴っていれば半分の大きさ）。 # [LOGIC]"""
        import numpy as np

        t = np.arange(48_000) / 48_000
        left = np.round(np.sin(2 * np.pi * 1000 * t) * 0.5 * 32767).astype("<i2")
        stereo = np.stack([left, np.zeros_like(left)], axis=1).reshape(-1)
        pcm, _ = onnx_speech.read_pcm(_wav(tmp_path / "a.wav", rate=48_000, channels=2, samples=stereo.tolist()))
        assert abs(_level_db(pcm) - 20 * np.log10(0.5)) < 0.1

    @pytest.mark.parametrize(
        ("rate", "channels", "samples", "length"),
        [
            (48_000, 2, [], 0),  # 長さ 0
            (48_000, 1, [100], 0),  # 1 標本（16 kHz では 1 標本に満たない）
            (8_000, 1, [100], 2),  # 1 標本（低いレートは増える）
            (44_100, 1, [100] * 441, 160),
            (48_000, 3, [1, 2], 0),  # 端の欠けた標本は数えない
        ],
    )
    def test_tiny_inputs_do_not_fail(self, tmp_path, rate, channels, samples, length):
        """#3215: 極端に短い入力でも落ちない。 # [LOGIC]"""
        path = tmp_path / "a.wav"
        with wave.open(str(path), "wb") as out:
            out.setnchannels(channels)
            out.setsampwidth(2)
            out.setframerate(rate)
            out.writeframes(array("h", samples).tobytes())
        pcm, _ = onnx_speech.read_pcm(path)
        assert len(pcm) == length and str(pcm.dtype) == "float32"

    @pytest.mark.parametrize(("rate", "channels", "width"), [(16_000, 1, 3), (48_000, 2, 1), (48_000, 1, 4)])
    def test_other_widths_are_refused_with_the_actual_values(self, tmp_path, rate, channels, width):
        """#3215: 16 bit 以外は今と同じく断る（表の次の手段へ回る）。 # [LOGIC]"""
        path = tmp_path / "a.wav"
        with wave.open(str(path), "wb") as out:
            out.setnchannels(channels)
            out.setsampwidth(width)
            out.setframerate(rate)
            out.writeframes(bytes(width * channels * 4))
        with pytest.raises(
            onnx_speech.UnsupportedAudio, match=f"16 bit の WAV だけ.*{rate} Hz・{channels} ch・{width * 8} bit"
        ):
            onnx_speech.read_pcm(path)

    @pytest.mark.parametrize("rate", [0, onnx_speech.MAX_SOURCE_RATE + 1, 2**31 - 1])
    def test_out_of_range_rates_are_refused(self, tmp_path, rate):
        """#3215: サンプルレートが 0 や非常に高い WAV は、直そうとせずに断る。 # [LOGIC]"""
        path = _wav(tmp_path / "a.wav", rate=16_000, samples=[0, 0])
        data = bytearray(path.read_bytes())
        data[24:28] = rate.to_bytes(4, "little")  # fmt チャンクのサンプルレート
        path.write_bytes(bytes(data))
        with pytest.raises(onnx_speech.UnsupportedAudio, match=f"{rate} Hz"):
            onnx_speech.read_pcm(path)

    def test_zero_channels_are_refused(self, tmp_path):
        """#3215: チャンネル 0 の WAV は断る。 # [LOGIC]"""
        path = _wav(tmp_path / "a.wav", rate=16_000, samples=[0, 0])
        data = bytearray(path.read_bytes())
        data[22:24] = (0).to_bytes(2, "little")
        path.write_bytes(bytes(data))
        with pytest.raises(onnx_speech.UnsupportedAudio):
            onnx_speech.read_pcm(path)

    def test_non_wav_is_refused(self, tmp_path):
        path = tmp_path / "a.m4a"
        path.write_bytes(b"not a wav")
        with pytest.raises(onnx_speech.UnsupportedAudio, match="WAV として読めません"):
            onnx_speech.read_pcm(path)


class _Item:
    def __init__(self) -> None:
        self.closed = 0

    def close(self) -> None:
        self.closed += 1


class TestHeld:
    async def test_loads_once_and_closes_at_the_end(self):
        held, loads = ft.Held(), []

        def load():
            loads.append(1)
            return _Item()

        first = await held.get("k", load)
        assert await held.get("k", load) is first and len(loads) == 1
        held.close()
        assert first.closed == 1

    async def test_remembers_a_failed_load(self):
        held, loads = ft.Held(), []

        def load():
            loads.append(1)
            raise RuntimeError("壊れたモデル")

        for _ in range(2):
            with pytest.raises(RuntimeError, match="壊れたモデル"):
                await held.get("k", load)
        assert len(loads) == 1
        held.close()


def test_optional_bundle_is_checked_without_adding_it_to_setup(monkeypatch, onnx_row):
    from doggies.models import transcription as tr
    from doggies.commands.shepherd import setup

    extra = "extra-test"
    monkeypatch.setitem(tr.MODELS, extra, tr.MODELS["onnx-test"])
    monkeypatch.setitem(tr.MODEL_BUNDLES, "onnx-test", tr.ModelBundle("parakeet", ("onnx-test", extra)))
    monkeypatch.setattr(onnx_speech, "installed", lambda: True)
    monkeypatch.setattr(tr, "model_path_for_key", Path)
    checked = []

    def check(model, path):
        checked.append(path)
        return tr.ModelState.READY

    monkeypatch.setattr(tr, "model_state", check)
    row = ft.plan("en").candidates[0]
    assert row.id == onnx_row.id
    checked.clear()
    assert ft._onnx_speech_unready("en", row) is None
    assert checked == [Path("onnx-test"), Path(extra)] == ft.required_paths(row)[1:]
    assert not {"onnx-test", extra}.intersection(setup.resolve_model_keys())
    assert len(setup.resolve_model_keys()) == 13


def test_loader_uses_declared_format_even_for_encoder_onnx(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace
    from unittest.mock import Mock

    load = Mock()
    monkeypatch.setitem(sys.modules, "onnx_asr", SimpleNamespace(load_model=load))
    monkeypatch.setitem(sys.modules, "onnxruntime", SimpleNamespace(SessionOptions=SimpleNamespace))
    (tmp_path / "config.json").write_text("{}", encoding="utf-8")
    model = onnx_speech.Loaded(tmp_path / "encoder.onnx", 2, loader="parakeet")
    assert load.call_args.args == ("nemo-conformer-tdt",)
    assert load.call_args.kwargs["path"] == tmp_path
    model.close()


def test_unknown_loader_does_not_guess_from_path(tmp_path):
    from typing import Any

    unknown: Any = "unsupported"
    with pytest.raises(ValueError, match="未対応"):
        onnx_speech.Loaded(tmp_path / "encoder.onnx", 2, loader=unknown)
