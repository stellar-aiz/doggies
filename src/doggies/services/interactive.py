"""Cursor-based (arrow-key) selectors for CLI prompts.

Uses POSIX ``termios`` + ANSI escape sequences with Rich's ``Live``
for inline updates. Callers should use :func:`is_interactive` to
branch between the cursor selector and a non-TTY fallback (numeric
prompt, CI log, etc.) — the selector functions themselves reserve
``None`` strictly to mean "user cancelled" once they're entered.

Design notes:
- Up/Down arrows and ``k``/``j`` (vim) / ``Ctrl-P``/``Ctrl-N`` navigate.
- Enter confirms; ``Esc`` or ``q`` cancels; ``Ctrl-C`` is delivered by
  the terminal driver as SIGINT (``tty.setcbreak`` keeps ``ISIG``
  enabled), so the ``finally`` block below still restores termios.
- Selection happens in-place via ``Live``; no scroll spam.
"""

from __future__ import annotations

import sys
from typing import Callable, TypeVar

from rich.console import Console, RenderableType
from rich.live import Live
from rich.table import Table
from rich.text import Text

try:
    import termios
    import tty
except ImportError:  # Windows or other non-POSIX: cursor UI disabled, fallback used.
    termios = None  # type: ignore[assignment]
    tty = None  # type: ignore[assignment]

T = TypeVar("T")

NAV_HELP = "[dim]↑/↓ or j/k で選択 | Enter で決定 | Esc / q でキャンセル[/dim]"

# Keypress → action. "up"/"down" shift the cursor; terminal actions exit the loop.
# Ctrl-C is intentionally absent: tty.setcbreak keeps ISIG enabled, so Ctrl-C is
# delivered as SIGINT by the terminal driver before we see the byte.
_KEY_ACTIONS: dict[str, str] = {
    "\x1b[A": "up", "\x1bOA": "up", "k": "up", "\x10": "up",
    "\x1b[B": "down", "\x1bOB": "down", "j": "down", "\x0e": "down",
    "\r": "confirm", "\n": "confirm",
    "\x1b": "cancel", "q": "cancel", "Q": "cancel",
}  # fmt: skip

_TERMINAL_ACTIONS = {"confirm", "cancel"}


# ---------------------------------------------------------------------------
# Module-level helpers (defined before use for readability)
# ---------------------------------------------------------------------------


def is_interactive() -> bool:
    """True iff we can drive a cursor UI on this stdin/stdout pair.

    Callers should branch on this *before* invoking a cursor selector so
    ``None`` returns can unambiguously mean "user cancelled" inside the
    interactive path.
    """
    if termios is None:
        return False
    try:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            return False
        sys.stdin.fileno()  # pytest capsys-style wrappers may lack a real fd.
    except (AttributeError, OSError, ValueError):
        return False
    return True


def _status_style(status: str) -> str:
    return {"open": "yellow", "in_progress": "cyan", "done": "green"}.get(status, "")


def _with_help(body: RenderableType, scroll_hint: str | None = None) -> RenderableType:
    """Stack ``body`` over a dim help footer (and optional scroll position hint)."""
    grid = Table.grid()
    grid.add_row(body)
    if scroll_hint:
        grid.add_row(Text.from_markup(scroll_hint))
    grid.add_row(Text.from_markup(NAV_HELP))
    return grid


# ---------------------------------------------------------------------------
# Core event loop
# ---------------------------------------------------------------------------


def _read_key() -> str:
    """Read a single keypress (expanded for ANSI arrow sequences).

    Assumes stdin is already in cbreak/raw mode. Uses a tiny ``select``
    timeout to distinguish a bare ``Esc`` from the start of a CSI
    sequence (``Esc [ A`` etc.).

    Reads via ``os.read`` on the raw fd rather than ``sys.stdin.read`` —
    the latter goes through Python's ``BufferedReader``, which slurps the
    entire CSI sequence into userspace on the first call. The subsequent
    fd-level ``select`` would then report "no data" even though two
    continuation bytes were already buffered inside Python, collapsing
    arrow keys into a bare ``Esc`` (== cancel).
    """
    import os as _os
    import select as _select

    fd = sys.stdin.fileno()
    ch = _os.read(fd, 1).decode("utf-8", errors="replace")
    if ch != "\x1b":
        return ch
    if _select.select([fd], [], [], 0.05)[0]:
        ch += _os.read(fd, 1).decode("utf-8", errors="replace")
        if ch[-1] in ("[", "O") and _select.select([fd], [], [], 0.05)[0]:
            ch += _os.read(fd, 1).decode("utf-8", errors="replace")
    return ch


def _apply_action(action: str, idx: int, total: int) -> int:
    if action == "up":
        return (idx - 1) % total
    if action == "down":
        return (idx + 1) % total
    return idx


def _event_loop(options: list[T], render: Callable[[int], RenderableType], console: Console, idx: int) -> T | None:
    with Live(render(idx), console=console, refresh_per_second=30, transient=True) as live:
        while True:
            action = _KEY_ACTIONS.get(_read_key(), "noop")
            if action in _TERMINAL_ACTIONS:
                return options[idx] if action == "confirm" else None
            idx = _apply_action(action, idx, len(options))
            live.update(render(idx))


def cursor_select(
    options: list[T],
    *,
    render: Callable[[int], RenderableType],
    console: Console | None = None,
    default_index: int = 0,
) -> T | None:
    """Arrow-key driven single-choice selector.

    Returns the selected option, or ``None`` when the user cancels
    (``Esc`` / ``q``). Callers should check :func:`is_interactive`
    *before* calling this so that a ``None`` return is unambiguous.

    ``render(idx)`` must return a Rich renderable that highlights the
    row at ``idx``. It is called on every keystroke.
    """
    if not options or not is_interactive():
        return None

    console = console or Console()
    idx = max(0, min(default_index, len(options) - 1))
    fd = sys.stdin.fileno()
    # is_interactive() returns False when termios/tty are None (non-POSIX),
    # so reaching here guarantees both modules imported successfully.
    assert termios is not None and tty is not None
    old_attrs = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        return _event_loop(options, render, console, idx)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old_attrs)


# ---------------------------------------------------------------------------
# Rendering helpers for the Husky call sites
# ---------------------------------------------------------------------------


def _compute_visible_window(total: int, selected_idx: int, console: Console | None) -> tuple[int, int]:
    """Return ``(start, end)`` row indices to render around ``selected_idx``.

    Rich ``Live`` cannot scroll content taller than the terminal — it crops to
    height and the cursor disappears once it leaves the visible region. We work
    around this by rendering only a sliding window of rows around the cursor.

    Falls back to ``(0, total)`` when console size is unavailable or when the
    full table fits.
    """
    # Rows reserved for non-row chrome: title + table header + scroll hint + help + 余白。
    _NON_ROW_OVERHEAD = 6
    if console is None:
        return 0, total
    max_rows = max(3, console.size.height - _NON_ROW_OVERHEAD)
    if total <= max_rows:
        return 0, total
    start = max(0, min(selected_idx - max_rows // 2, total - max_rows))
    return start, start + max_rows


def _render_cursor_table(
    *,
    title: str,
    columns: list[dict],
    rows: list[list],
    selected_idx: int,
    show_header: bool = True,
    console: Console | None = None,
) -> RenderableType:
    """Build a Rich table with a left-cursor column and reverse-style on the selected row.

    ``columns`` are passed through to ``Table.add_column`` as kwargs.
    ``rows`` is a list of cell sequences whose length must match ``columns``.

    When ``console`` is provided and the table would exceed the terminal
    height, only a sliding window around ``selected_idx`` is rendered (see
    :func:`_compute_visible_window`).
    """
    total = len(rows)
    start, end = _compute_visible_window(total, selected_idx, console)
    table = Table(
        title=title,
        title_style="bold magenta",
        show_header=show_header,
        box=None if not show_header else None,
        pad_edge=False,
    )
    table.add_column(" ", width=2)  # cursor marker column
    for col in columns:
        table.add_column(**col)
    for offset, cells in enumerate(rows[start:end]):
        i = start + offset
        is_sel = i == selected_idx
        marker = Text(">", style="bold magenta") if is_sel else Text(" ")
        row_style = "bold reverse" if is_sel else ""
        table.add_row(marker, *cells, style=row_style)

    return _with_help(table, scroll_hint=_scroll_hint(total, selected_idx, start, end))


def _scroll_hint(total: int, selected_idx: int, start: int, end: int) -> str | None:
    """Footer hint shown when the table is windowed — e.g., ``25/50  ↑ 18 more  ↓ 7 more``."""
    if start == 0 and end == total:
        return None
    parts = [f"{selected_idx + 1}/{total}"]
    if start > 0:
        parts.append(f"↑ {start} more")
    if end < total:
        parts.append(f"↓ {total - end} more")
    return f"[dim]{'  '.join(parts)}[/dim]"


def cursor_select_task(tasks, *, console: Console | None = None):
    """Arrow-key task picker. ``tasks`` is a list of ``TodoRow``-shaped objects.

    Returns the selected task or ``None`` (cancelled / non-TTY).
    """
    columns = [
        {"header": "#", "justify": "right", "style": "bold"},
        {"header": "ToDo", "max_width": 40},
        {"header": "Status", "style": "dim"},
        {"header": "Owner", "style": "dim"},
        {"header": "Deadline", "style": "dim"},
    ]

    def _cells(t):
        style = _status_style(t.todo_status)
        status_cell = f"[{style}]{t.todo_status}[/{style}]" if style else t.todo_status
        return [str(t.seq), t.todo_overview, status_cell, t.assignee_name or "", t.deadline or "不明"]

    task_list = list(tasks)
    rows = [_cells(t) for t in task_list]

    def _render(idx: int) -> RenderableType:
        return _render_cursor_table(
            title="実行するタスクを選択",
            columns=columns,
            rows=rows,
            selected_idx=idx,
            console=console,
        )

    return cursor_select(task_list, render=_render, console=console)
