"""Unit tests for the cross-channel echo gate (#304).

The gate suppresses ``[onsite]`` lines that look like an acoustic echo of a
recent ``[remote]`` line, addressing the case where the meeting room
speaker output is picked up by the laptop mic.
"""

from __future__ import annotations

from doggies.domain.shepherd.session import (
    _ECHO_SIMILARITY_THRESHOLD,
    _EchoGate,
    _echo_overlap_ratio,
)


class _MockClock:
    """Deterministic monotonic clock for echo-gate tests."""

    def __init__(self, t: float = 0.0) -> None:
        self._t = t

    def __call__(self) -> float:
        return self._t

    def advance(self, dt: float) -> None:
        self._t += dt


# ============================================================================
# _echo_overlap_ratio — asymmetric similarity (matched_chars_in_remote / len(remote))
# ============================================================================


class TestEchoOverlapRatio:
    def test_identical_strings_ratio_one(self):
        assert _echo_overlap_ratio("了解です", "了解です") == 1.0

    def test_remote_substring_of_onsite_ratio_one(self):
        # The typical post-#305 echo pattern: onsite contains remote verbatim
        # plus extra trailing context.
        ratio = _echo_overlap_ratio("合計の例えば3回リターン", "合計の例えば3回リターンして100ヤードのの時の")
        assert ratio == 1.0

    def test_partial_overlap(self):
        # Remote and onsite share "3回のうちの" + some tail morphemes.
        ratio = _echo_overlap_ratio("3回のうちの一番長の", "3回のうちの最長の最長のイヤードが入った")
        assert ratio >= 0.7

    def test_unrelated_strings_low_ratio(self):
        ratio = _echo_overlap_ratio("今日は晴れです", "明日は雨が降る予定です")
        assert ratio < _ECHO_SIMILARITY_THRESHOLD

    def test_empty_remote_returns_zero(self):
        assert _echo_overlap_ratio("", "anything") == 0.0


# ============================================================================
# _EchoGate — buffer + suppression behaviour
# ============================================================================


class TestEchoGate:
    def test_remote_then_identical_onsite_suppressed(self):
        clock = _MockClock()
        gate = _EchoGate(clock=clock)

        passes, matched = gate.filter("[remote] 了解です")
        assert passes is True
        assert matched is None

        clock.advance(1.0)
        passes, matched = gate.filter("[onsite] 了解です")
        assert passes is False
        assert matched == "[remote] 了解です"

    def test_remote_substring_of_onsite_suppressed(self):
        """Typical post-#305 echo pattern: onsite contains remote verbatim
        plus extra trailing context (mic picked up the speaker output and
        also captured local participants speaking afterwards)."""
        clock = _MockClock()
        gate = _EchoGate(clock=clock)

        gate.filter("[remote] 合計の例えば3回リターン")
        clock.advance(2.0)
        passes, matched = gate.filter("[onsite] 合計の例えば3回リターンして100ヤードのの時の")
        assert passes is False
        assert matched == "[remote] 合計の例えば3回リターン"

    def test_dissimilar_onsite_passes(self):
        clock = _MockClock()
        gate = _EchoGate(clock=clock)

        gate.filter("[remote] 今日の議題について話しましょう")
        clock.advance(1.0)
        passes, matched = gate.filter("[onsite] 明日は雨が降る予定です")
        assert passes is True
        assert matched is None

    def test_onsite_passes_when_buffer_empty(self):
        gate = _EchoGate(clock=_MockClock())
        passes, matched = gate.filter("[onsite] 何か発言しています")
        assert passes is True
        assert matched is None

    def test_onsite_passes_after_ttl_expiry(self):
        clock = _MockClock()
        gate = _EchoGate(ttl_seconds=8.0, clock=clock)

        gate.filter("[remote] 了解です")
        clock.advance(10.0)  # past TTL
        passes, matched = gate.filter("[onsite] 了解です")
        assert passes is True
        assert matched is None

    def test_remote_lines_always_pass(self):
        gate = _EchoGate(clock=_MockClock())
        passes, _ = gate.filter("[remote] hello")
        assert passes is True
        # Even an exact-duplicate remote line passes (the gate is unidirectional).
        passes, _ = gate.filter("[remote] hello")
        assert passes is True

    def test_buffer_max_size_evicts_oldest(self):
        clock = _MockClock()
        gate = _EchoGate(max_size=2, clock=clock)

        # Use lexically distinct strings so eviction can be observed without
        # cross-entry similarity confusing the assertion.
        gate.filter("[remote] 朝の議題は予算でした")
        clock.advance(0.1)
        gate.filter("[remote] 昼食はラーメンを食べました")
        clock.advance(0.1)
        gate.filter("[remote] 夜は会議で疲れ果てました")  # evicts "朝の..."

        # echo of evicted remote now passes
        passes, _ = gate.filter("[onsite] 朝の議題は予算でした")
        assert passes is True

        # echo of still-buffered remote stays suppressed
        passes, matched = gate.filter("[onsite] 昼食はラーメンを食べました")
        assert passes is False
        assert matched == "[remote] 昼食はラーメンを食べました"

    def test_untagged_line_passes_through(self):
        """Defensive: lines without a known channel prefix are passed through
        unchanged so the gate can never accidentally drop them."""
        gate = _EchoGate(clock=_MockClock())
        passes, matched = gate.filter("plain untagged line")
        assert passes is True
        assert matched is None

    def test_threshold_boundary_just_below_passes(self):
        """A genuinely different onsite line that happens to share some
        morphemes must NOT be misclassified as an echo."""
        clock = _MockClock()
        gate = _EchoGate(clock=clock)

        gate.filter("[remote] 明日は晴れ")
        clock.advance(1.0)
        passes, _ = gate.filter("[onsite] 明日は雨")
        assert passes is True
