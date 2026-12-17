"""原音保持、開始時刻差、二重収音、片側故障の統合契約。"""

import struct
import wave

import numpy as np
import pytest

from doggies.commands.shepherd.audio_mix import mix_recordings, read_mixed_interval


def _wav(path, samples):
    with wave.open(str(path), "wb") as out:
        out.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        out.writeframes(struct.pack(f"<{len(samples)}h", *samples))


def _read(path):
    with wave.open(str(path)) as source:
        return struct.unpack(f"<{source.getnframes()}h", source.readframes(source.getnframes()))


def test_offsets_and_originals_are_preserved(tmp_path):
    samples = [1000] * 16000
    _wav(tmp_path / "onsite.wav", samples)
    _wav(tmp_path / "remote.wav", samples)
    original = (tmp_path / "onsite.wav").read_bytes()
    output = mix_recordings(
        tmp_path, {"onsite": {"started_at": 100, "ended_at": 101}, "remote": {"started_at": 102, "ended_at": 103}}
    )
    result = _read(output)
    assert len(result) == 48000
    assert not any(result[16000:32000])
    assert all(x > 0 for x in result[:16000])
    assert all(x > 0 for x in result[32000:])
    assert (tmp_path / "onsite.wav").read_bytes() == original


def test_duplicate_audio_is_not_added_twice(tmp_path):
    for name in ("onsite", "remote"):
        _wav(tmp_path / f"{name}.wav", [1000, -1000] * 8000)
    output = mix_recordings(tmp_path, {name: {"started_at": 100, "ended_at": 101} for name in ("onsite", "remote")})
    assert max(_read(output)) == 1000


def test_missing_source_is_explicit_and_remaining_audio_survives(tmp_path):
    _wav(tmp_path / "remote.wav", [1000] * 100)
    timing = {
        "onsite": {"started_at": None, "incomplete": True},
        "remote": {"started_at": 100, "ended_at": 100 + 100 / 16000},
    }
    output = mix_recordings(tmp_path, timing)
    assert len(_read(output)) >= 100


def test_clock_drift_preserves_tail_at_measured_time(tmp_path):
    samples = [0] * 31968 + [1000] * 32
    _wav(tmp_path / "remote.wav", samples)
    output = mix_recordings(tmp_path, {"remote": {"started_at": 0, "ended_at": 2.002}})
    result = _read(output)
    assert 32031 <= len(result) <= 32032
    assert result[-1] > 0
    assert not any(result[:31990])
    assert _read(tmp_path / "remote.wav") == tuple(samples)


def test_single_source_keeps_original_level_and_silence(tmp_path):
    _wav(tmp_path / "onsite.wav", [100] * 16000 + [0] * 16000)
    output = mix_recordings(tmp_path, {"onsite": {"started_at": 0, "ended_at": 2}})
    result = _read(output)
    assert set(result[:16000]) == {100}
    assert not any(result[16000:])


def _pair(directory, local, remote):
    timing = {}
    for name, data in (("remote", remote), ("onsite", local)):
        _wav(directory / f"{name}.wav", data)
        timing[name] = {"started_at": 0, "ended_at": len(data) / 16000}
    result = mix_recordings(directory, timing)
    return np.asarray(_read(result)), timing


@pytest.mark.parametrize("delay", [0, 6400, 10400, -11200])
def test_delayed_copy_aligns_to_remote_time(tmp_path, delay):
    local = np.zeros(128000, dtype=int)
    local[64000:72000] = np.random.default_rng(307).integers(-3000, 3000, 8000)
    remote = np.roll(local, delay) * 2
    mixed, _ = _pair(tmp_path, local, remote)
    np.testing.assert_array_equal(mixed, remote)


def test_unrelated_and_silent_windows_do_not_inherit_delay(tmp_path):
    rng = np.random.default_rng(307)
    local, remote = rng.integers(-500, 500, (2, 384000))
    remote[:128000] = np.roll(local[:128000], 6400)
    remote[256000:] = 0
    mixed, _ = _pair(tmp_path, local, remote)
    np.testing.assert_array_equal(mixed[128000:], (local + remote)[128000:])


def test_partial_reads_preserve_markers_across_changes_and_tail(tmp_path):
    rng = np.random.default_rng(307)
    local = np.zeros(394000, dtype=int)
    remote = local.copy()
    for start, lag in [(64000, 6400), (192000, 10400), (320000, -9200)]:
        local[start : start + 8000] = rng.integers(-3000, 3000, 8000)
        remote[start + lag : start + lag + 8000] = local[start : start + 8000]
    for edge in [128000, 256000, 384000]:
        local[edge - 100 : edge + 100] = 10000
    local[-1] = 12000
    mixed, timing = _pair(tmp_path, local, remote)
    assert np.count_nonzero(np.diff((mixed > 8000).astype(int)) == 1) == 4
    assert mixed[-1] == 12000
    for start, end in [(0, 149990), (149990, 330000), (330000, len(local))]:
        pcm, _ = read_mixed_interval(tmp_path, timing, start, end)
        np.testing.assert_array_equal(np.frombuffer(pcm, dtype="<i2"), mixed[start:end])


def test_read_ranges_follow_declared_source_order(tmp_path):
    local = np.arange(16000)
    _, timing = _pair(tmp_path, local, local)
    timing["remote"].update(started_at=0.2, ended_at=1.2)
    _, info = read_mixed_interval(tmp_path, timing, 0, 16000)
    assert [span["started_at"] for span in info["ranges"]] == [0.2, 0]


def test_inverted_duplicate_does_not_cancel_speech(tmp_path):
    local = np.random.default_rng(307).integers(-2000, 2000, 16000)
    mixed, _ = _pair(tmp_path, local, -local)
    np.testing.assert_array_equal(abs(mixed), abs(local))
