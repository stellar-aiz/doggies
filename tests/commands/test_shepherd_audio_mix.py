"""原音保持、開始時刻差、二重収音、片側故障の統合契約。"""

import struct
import wave

from doggies.commands.shepherd.audio_mix import mix_recordings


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
    assert max(_read(output)) == 3276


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


def test_gain_is_bounded_and_does_not_amplify_digital_silence(tmp_path):
    _wav(tmp_path / "onsite.wav", [100] * 16000 + [0] * 16000)
    output = mix_recordings(tmp_path, {"onsite": {"started_at": 0, "ended_at": 2}})
    result = _read(output)
    assert set(result[:16000]) == {400}
    assert not any(result[16000:])
