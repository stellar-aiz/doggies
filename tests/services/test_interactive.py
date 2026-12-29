"""Tests for cursor-based interactive selectors.

The real termios event loop is driven by scripted ``_read_key`` mocks
so we can exercise confirm/cancel/wrap paths without a PTY.
"""

from __future__ import annotations

import os
import sys
from unittest.mock import MagicMock, patch

import pytest

from doggies.services.interactive import (
    _KEY_ACTIONS,
    _apply_action,
    _compute_visible_window,
    _event_loop,
    _read_key,
    cursor_select,
    cursor_select_task,
    is_interactive,
)


class TestKeyDispatch:
    def test_arrow_up_and_vim_k_both_move_up(self):
        assert _KEY_ACTIONS["\x1b[A"] == "up"
        assert _KEY_ACTIONS["k"] == "up"
        assert _KEY_ACTIONS["\x1bOA"] == "up"

    def test_arrow_down_and_vim_j_both_move_down(self):
        assert _KEY_ACTIONS["\x1b[B"] == "down"
        assert _KEY_ACTIONS["j"] == "down"

    def test_enter_confirms_esc_cancels(self):
        assert _KEY_ACTIONS["\r"] == "confirm"
        assert _KEY_ACTIONS["\n"] == "confirm"
        assert _KEY_ACTIONS["\x1b"] == "cancel"
        assert _KEY_ACTIONS["q"] == "cancel"

    def test_ctrl_c_is_not_mapped(self):
        """Ctrl-C is handled by the kernel via SIGINT (tty.setcbreak keeps ISIG),
        so it must not appear in the dispatch table."""
        assert "\x03" not in _KEY_ACTIONS


class TestReadKey:
    """_read_key must bypass Python's TextIOWrapper/BufferedReader, which
    would otherwise slurp the full CSI sequence into userspace on the first
    read and break the follow-up fd-level select — that regression silently
    collapsed every arrow key into a bare Esc (== cancel)."""

    def _fake_stdin(self, fd: int = 99):
        import types as _types

        return _types.SimpleNamespace(fileno=lambda: fd)

    def test_single_printable_byte(self, monkeypatch):
        import doggies.services.interactive as mod

        monkeypatch.setattr(mod.sys, "stdin", self._fake_stdin())
        monkeypatch.setattr("os.read", lambda fd, n: b"j")
        assert _read_key() == "j"

    def test_bare_esc_when_select_times_out(self, monkeypatch):
        import doggies.services.interactive as mod

        monkeypatch.setattr(mod.sys, "stdin", self._fake_stdin())
        monkeypatch.setattr("os.read", lambda fd, n: b"\x1b")
        monkeypatch.setattr("select.select", lambda *a, **k: ([], [], []))
        assert _read_key() == "\x1b"

    def test_arrow_up_reads_full_csi_sequence(self, monkeypatch):
        """Regression: fd-level select must see the continuation bytes so we
        return the full ``\x1b[A`` instead of a bare Esc."""
        import doggies.services.interactive as mod

        monkeypatch.setattr(mod.sys, "stdin", self._fake_stdin())
        reads = iter([b"\x1b", b"[", b"A"])
        monkeypatch.setattr("os.read", lambda fd, n: next(reads))
        monkeypatch.setattr("select.select", lambda rlist, *a, **k: (list(rlist), [], []))
        assert _read_key() == "\x1b[A"

    def test_ss3_sequence_arrow(self, monkeypatch):
        """Some terminals emit SS3 form ``\x1bOA`` for arrows; must also be preserved."""
        import doggies.services.interactive as mod

        monkeypatch.setattr(mod.sys, "stdin", self._fake_stdin())
        reads = iter([b"\x1b", b"O", b"B"])
        monkeypatch.setattr("os.read", lambda fd, n: next(reads))
        monkeypatch.setattr("select.select", lambda rlist, *a, **k: (list(rlist), [], []))
        assert _read_key() == "\x1bOB"


class TestApplyAction:
    def test_up_wraps_at_top(self):
        assert _apply_action("up", 0, 3) == 2

    def test_down_wraps_at_bottom(self):
        assert _apply_action("down", 2, 3) == 0

    def test_unknown_action_keeps_index(self):
        assert _apply_action("noop", 1, 3) == 1
        assert _apply_action("confirm", 1, 3) == 1


class TestIsInteractive:
    def test_false_when_stdin_not_tty(self):
        with (
            patch("doggies.services.interactive.sys.stdin") as stdin,
            patch("doggies.services.interactive.sys.stdout") as stdout,
        ):
            stdin.isatty.return_value = False
            stdout.isatty.return_value = True
            assert is_interactive() is False

    def test_false_when_stdout_not_tty(self):
        with (
            patch("doggies.services.interactive.sys.stdin") as stdin,
            patch("doggies.services.interactive.sys.stdout") as stdout,
        ):
            stdin.isatty.return_value = True
            stdout.isatty.return_value = False
            assert is_interactive() is False

    def test_false_when_fileno_raises(self):
        """pytest capsys-style wrappers report isatty() True but raise on fileno()."""
        with (
            patch("doggies.services.interactive.sys.stdin") as stdin,
            patch("doggies.services.interactive.sys.stdout") as stdout,
        ):
            stdin.isatty.return_value = True
            stdout.isatty.return_value = True
            import io

            stdin.fileno.side_effect = io.UnsupportedOperation()
            assert is_interactive() is False

    def test_false_when_termios_missing(self):
        """On Windows / non-POSIX the module keeps termios=None; cursor UI must be disabled."""
        with patch("doggies.services.interactive.termios", None):
            assert is_interactive() is False

    @pytest.mark.skipif(sys.platform == "win32", reason="termios は POSIX 専用で、Windows では常に False を返す")
    def test_true_when_all_good(self):
        with (
            patch("doggies.services.interactive.sys.stdin") as stdin,
            patch("doggies.services.interactive.sys.stdout") as stdout,
        ):
            stdin.isatty.return_value = True
            stdout.isatty.return_value = True
            stdin.fileno.return_value = 0
            assert is_interactive() is True


class TestCursorSelectFallbacks:
    """When cursor UI isn't available, cursor_select returns None so callers
    can fall back to a numeric prompt. Inside the interactive path None
    means "user cancelled"."""

    def test_returns_none_without_tty(self):
        with patch("doggies.services.interactive.is_interactive", return_value=False):
            assert cursor_select([1, 2, 3], render=lambda _i: "x") is None

    def test_returns_none_for_empty_options(self):
        assert cursor_select([], render=lambda _i: "x") is None

    def test_cursor_select_task_returns_none_without_tty(self):
        with patch("doggies.services.interactive.is_interactive", return_value=False):
            assert cursor_select_task([]) is None


class TestEventLoop:
    """Drive the event loop via scripted _read_key sequences.

    This bypasses the termios setup in ``cursor_select`` so we can test
    the pure keypress→state logic without a real TTY.
    """

    def _console(self):
        # Real Rich Console works fine with Live in non-TTY; we use force_terminal=False.
        from rich.console import Console

        return Console(file=open(os.devnull, "w", encoding="utf-8"), force_terminal=False)

    def test_enter_confirms_current_index(self):
        with patch("doggies.services.interactive._read_key", side_effect=["\r"]):
            result = _event_loop(["a", "b", "c"], render=lambda _i: "x", console=self._console(), idx=1)
        assert result == "b"

    def test_down_then_enter_advances(self):
        with patch("doggies.services.interactive._read_key", side_effect=["j", "\r"]):
            result = _event_loop(["a", "b", "c"], render=lambda _i: "x", console=self._console(), idx=0)
        assert result == "b"

    def test_up_wraps_from_top(self):
        with patch("doggies.services.interactive._read_key", side_effect=["k", "\r"]):
            result = _event_loop(["a", "b", "c"], render=lambda _i: "x", console=self._console(), idx=0)
        assert result == "c"

    def test_down_wraps_from_bottom(self):
        with patch("doggies.services.interactive._read_key", side_effect=["\x1b[B", "\r"]):
            result = _event_loop(["a", "b", "c"], render=lambda _i: "x", console=self._console(), idx=2)
        assert result == "a"

    def test_esc_cancels(self):
        with patch("doggies.services.interactive._read_key", side_effect=["\x1b"]):
            result = _event_loop(["a", "b"], render=lambda _i: "x", console=self._console(), idx=0)
        assert result is None

    def test_q_cancels(self):
        with patch("doggies.services.interactive._read_key", side_effect=["q"]):
            result = _event_loop(["a", "b"], render=lambda _i: "x", console=self._console(), idx=0)
        assert result is None

    def test_unknown_key_is_ignored(self):
        with patch("doggies.services.interactive._read_key", side_effect=["x", "y", "\r"]):
            result = _event_loop(["a", "b"], render=lambda _i: "x", console=self._console(), idx=0)
        assert result == "a"


class TestVisibleWindow:
    """Sliding viewport math for tables taller than the terminal.

    Rich Live cannot scroll content past the bottom — once the cursor leaves
    the visible region the marker disappears. We render only a window around
    ``selected_idx`` to keep the cursor on screen.
    """

    def _console(self, height: int):
        c = MagicMock()
        c.size.height = height
        return c

    def test_returns_full_range_when_console_unavailable(self):
        # Without a console we can't measure height — render everything (legacy behavior).
        assert _compute_visible_window(100, 50, None) == (0, 100)

    def test_returns_full_range_when_table_fits(self):
        # 10 rows in a 30-row terminal — no windowing needed.
        assert _compute_visible_window(10, 0, self._console(30)) == (0, 10)

    def test_window_centers_on_cursor(self):
        # 50 rows, height=20 → max_rows=14. Cursor at 25, window centered.
        start, end = _compute_visible_window(50, 25, self._console(20))
        assert end - start == 14
        assert start <= 25 < end

    def test_window_clamps_at_top(self):
        # Cursor near the top — window can't start below 0.
        start, end = _compute_visible_window(50, 0, self._console(20))
        assert start == 0
        assert end == 14

    def test_window_clamps_at_bottom(self):
        # Cursor at the very end — window pinned to the last max_rows entries.
        start, end = _compute_visible_window(50, 49, self._console(20))
        assert end == 50
        assert start == 50 - 14

    def test_minimum_three_rows_in_tiny_terminal(self):
        # Even on absurdly short terminals we render at least 3 rows so the
        # cursor + neighbors are visible.
        start, end = _compute_visible_window(50, 25, self._console(4))
        assert end - start == 3


class TestCursorSelectRestoresTermios:
    """termios must be restored on confirm, cancel, and KeyboardInterrupt."""

    def _mock_termios(self):
        m = MagicMock()
        m.tcgetattr.return_value = "OLD_ATTRS"
        m.TCSADRAIN = 1
        return m

    def test_restores_termios_on_confirm(self):
        mock_termios = self._mock_termios()
        mock_tty = MagicMock()
        with (
            patch("doggies.services.interactive.is_interactive", return_value=True),
            patch("doggies.services.interactive.termios", mock_termios),
            patch("doggies.services.interactive.tty", mock_tty),
            patch("doggies.services.interactive.sys.stdin") as stdin,
            patch("doggies.services.interactive._event_loop", return_value="a"),
        ):
            stdin.fileno.return_value = 0
            cursor_select(["a", "b"], render=lambda _i: "x")
        mock_termios.tcsetattr.assert_called_once_with(0, mock_termios.TCSADRAIN, "OLD_ATTRS")

    def test_restores_termios_on_keyboard_interrupt(self):
        mock_termios = self._mock_termios()
        mock_tty = MagicMock()
        with (
            patch("doggies.services.interactive.is_interactive", return_value=True),
            patch("doggies.services.interactive.termios", mock_termios),
            patch("doggies.services.interactive.tty", mock_tty),
            patch("doggies.services.interactive.sys.stdin") as stdin,
            patch("doggies.services.interactive._event_loop", side_effect=KeyboardInterrupt),
        ):
            stdin.fileno.return_value = 0
            with pytest.raises(KeyboardInterrupt):
                cursor_select(["a"], render=lambda _i: "x")
        mock_termios.tcsetattr.assert_called_once()
