"""#3289: 誤り率の向きと、高域雑音が実際に比較入力へ入ることを守る。"""

import importlib.util
from pathlib import Path

import numpy as np
import pytest

from doggies.services.runlog import RunLog
from doggies.services.onnx_speech import read_pcm

SPEC = importlib.util.spec_from_file_location(
    "resampling_study", Path(__file__).parents[2] / "scripts/shepherd_resampling_study.py"
)
assert SPEC is not None and SPEC.loader is not None
study = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(study)


def test_scoring_counts_deletion_and_insertion_without_capping_coverage():
    assert study.normalize("ja", "Ａあ、 １２。") == list("aあ12")
    assert study.normalize("en", "It's a TEST!") == ["it's", "a", "test"]
    assert study.distance(list("abc"), list("ac")) == 1
    assert study.distance(list("abc"), list("abxc")) == 1
    result = study.summary(
        [
            {
                "lang": "en",
                "condition": "normal",
                "method": "decimate",
                "repeat": 1,
                "reference_units": 3,
                "hypothesis_units": 4,
                "edits": 1,
                "hypothesis": "a b x c",
            },
        ]
    )[0]
    assert result["error_pct"] == 100 / 3
    assert result["coverage_pct"] == 400 / 3


def test_high_band_noise_aliases_only_in_current_writer(tmp_path):
    speech = np.sin(2 * np.pi * 1000 * np.arange(16000) / 16000).astype(np.float32)
    clean = study.synthesize(speech, 0.03, False, 3289)
    noisy = study.synthesize(speech, 0.03, True, 3289)
    spectrum = np.fft.rfft(noisy - clean)
    freq = np.fft.rfftfreq(len(noisy), 1 / 48000)
    assert np.linalg.norm(spectrum[freq > 8000]) > 100
    assert np.linalg.norm(spectrum[freq < 8000]) < 0.001
    with RunLog(tmp_path, dog="shepherd", run_kind="study-test"):
        baseline = study.convert(clean, tmp_path / "clean")
        outputs = study.convert(noisy, tmp_path / "noisy")
    residual = {}
    for method in outputs:
        actual, conversion = read_pcm(outputs[method])
        reference, _ = read_pcm(baseline[method])
        assert conversion is None and len(actual) == 16000
        residual[method] = np.sqrt(np.mean((actual - reference) ** 2))
    assert residual["decimate"] > 0.005
    assert residual["bandlimited"] < 0.00004


def test_runtime_failure_is_not_hidden():
    class Model:
        def run(self, pcm):
            raise RuntimeError("環境故障")

    with pytest.raises(RuntimeError, match="環境故障"):
        study.recognize(Model(), np.zeros(16000), "ja")
