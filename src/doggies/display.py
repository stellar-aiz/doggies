"""Rich-based terminal output for doggies CLI."""

from __future__ import annotations

from datetime import datetime
from rich.console import Console, RenderableType
from rich.panel import Panel

from doggies.services.claude import PostMeetingMetrics

console = Console(highlight=False)


def _box(body: RenderableType, *, title: str, color: str) -> Panel:
    """Framed panel that auto-fits terminal width and wraps CJK content cleanly.

    Using ``rich.Panel`` instead of hand-rolled ASCII box-drawing ensures the
    right border actually closes, wrapping honors East-Asian Wide widths, and
    continuation lines stay inside the frame.
    """
    return Panel(
        body,
        title=f"[bold {color}]{title}[/]",
        title_align="left",
        border_style=color,
        padding=(0, 1),
        expand=True,
    )


def print_transcript(line: str) -> None:
    ts = datetime.now().strftime("%H:%M:%S")
    if line.startswith("[remote] "):
        console.print(f"  [dim]│ {ts}[/]  [magenta]{line}[/]")
    else:
        console.print(f"  [dim]│ {ts}[/]  {line}")


def print_error(msg: str) -> None:
    console.print(f"[red]error: {msg}[/]")


def print_warning(msg: str) -> None:
    console.print(f"[yellow]warning: {msg}[/]")


def print_post_meeting_timing(wall_ms: int, metrics: PostMeetingMetrics | None) -> None:
    """Display post-meeting timing summary."""
    parts = [f"wall {wall_ms / 1000:.1f}s"]
    if metrics:
        # provider が返さなかった項目（None）は出さない（#2710）。
        if metrics.duration_ms is not None:
            parts.append(f"sdk {metrics.duration_ms / 1000:.1f}s")
        if metrics.duration_api_ms is not None:
            parts.append(f"api {metrics.duration_api_ms / 1000:.1f}s")
        if metrics.num_turns is not None:
            parts.append(f"{metrics.num_turns} turns")
        if metrics.total_cost_usd is not None:
            parts.append(f"${metrics.total_cost_usd:.2f}")
    console.print(f"[dim]post-meeting: {' / '.join(parts)}[/]")


def print_info(msg: str) -> None:
    console.print(f"[dim]{msg}[/]")


def print_success(msg: str) -> None:
    console.print(f"[green]{msg}[/]")
