"""#3290: 末尾下限は整数切上げ、全体を覆い、短い録音を削らない。"""

import numpy as np
import pytest

from doggies.models.transcription import SNAP_25, quiet_frame_samples, quietest_bounds


@pytest.mark.parametrize("rate", [1, 8, 11025, 16000, 44100, 48000])
@pytest.mark.parametrize("measured", [None, 0, 100])
def test_tail_minimum_preserves_every_sample_and_is_deterministic(rate, measured):
    minimum = (rate * 300 + 999) // 1000
    cap = rate * 25
    lengths = {
        1,
        minimum - 1,
        minimum,
        minimum + 1,
        cap - 1,
        cap,
        cap + 1,
        cap + minimum - 1,
        cap + minimum,
        cap + minimum + 1,
        cap * 2 + 1,
        cap * 3 + 127,
    }
    for frames in sorted(lengths - {0}):
        loudness = None if measured is None else np.full(frames // quiet_frame_samples(rate), measured, dtype=np.int64)
        bounds = quietest_bounds(frames, rate, SNAP_25, loudness)
        assert bounds == quietest_bounds(frames, rate, SNAP_25, loudness)
        assert bounds[0][0] == 0 and bounds[-1][1] == frames
        assert all(a[1] == b[0] for a, b in zip(bounds, bounds[1:], strict=False))
        assert sum(end - start for start, end in bounds) == frames
        assert all(0 < end - start <= cap for start, end in bounds)
        assert bounds[-1][1] - bounds[-1][0] >= min(frames, minimum)


@pytest.mark.parametrize("rate", [11025, 16000, 44100])
@pytest.mark.parametrize("offset", [-1, 0, 1])
def test_threshold_neighbors_move_only_too_short_tail(rate, offset):
    minimum = (rate * 300 + 999) // 1000
    cap = 25 * rate
    frames = cap + minimum + offset
    boundary = cap - 1 if offset == -1 else cap
    assert quietest_bounds(frames, rate, SNAP_25, None) == [(0, boundary), (boundary, frames)]


def test_recording_that_fits_one_interval_is_never_split_or_padded():
    for frames in (1, 4799, 4800, 4801, 400000):
        assert quietest_bounds(frames, 16000, SNAP_25, None) == [(0, frames)]
    assert quietest_bounds(0, 16000, SNAP_25, None) == []


def test_cap_plus_one_moves_the_last_boundary_back():
    assert quietest_bounds(400001, 16000, SNAP_25, None) == [(0, 395201), (395201, 400001)]
