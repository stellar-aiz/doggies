"""``cli_ask_resolved``（#3141）を husky / doberman の doctor が出す。"""

from __future__ import annotations

from doggies.commands.doberman.doctor import _inspect_events
from doggies.commands.husky.doctor import _inspect_chat

_PAYLOAD = {
    "dog": "husky",
    "tool": "Write",
    "tool_use_id": "toolu_secret",
    "decision": "deny",
    "reason": "tool_layer_cage",
    "isolation_class": "tool-layer",
    "confined": True,
}
_EXPECTED = {
    "event": "cli_ask_resolved",
    "tool": "Write",
    "decision": "deny",
    "reason": "tool_layer_cage",
    "isolation_class": "tool-layer",
    "confined": True,
}


def test_husky_doctor_lists_the_resolved_ask_in_the_session_steps():
    records = [{"event": "cli_ask_resolved", "stage": "chat", "payload": _PAYLOAD}]

    assert _inspect_chat(records) == [_EXPECTED]


def test_doberman_doctor_lists_the_resolved_ask_without_counting_it_as_a_failure():
    report = _inspect_events([{"event": "cli_ask_resolved", "stage": "chat-host", "payload": _PAYLOAD}])

    assert report["events"] == [_EXPECTED]
