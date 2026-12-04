"""Compatibility import for conversation process shutdown."""

from doggies.commands.chat_shutdown import (
    Deadline,
    KILL_GRACE,
    STOP_GRACE,
    isolate_process,
    kill_tree,
    unmanaged_force,
)

__all__ = ["Deadline", "KILL_GRACE", "STOP_GRACE", "isolate_process", "kill_tree", "unmanaged_force"]
