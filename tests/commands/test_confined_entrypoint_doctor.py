"""檻の子をどの実行ファイルで起動したか（``confined_entrypoint``、#3244）を husky / doberman の doctor が出す。"""

from __future__ import annotations

from doggies.commands.doberman.doctor import _failures, _inspect_events
from doggies.commands.husky.doctor import CHILD_RUNTIME_DIFFERS, _has_failure, _inspect_chat


def _record(source: str) -> dict:
    """子の RunLog に書き写された行。host が渡すので ``stage`` は無い。"""
    return {
        "event": "confined_entrypoint",
        "stage": None,
        "payload": {"enforcement": "windows-tool-gate", "source": source, "path": r"C:\Users\u\.local\bin\doggies.exe"},
    }


def test_husky_doctor_shows_the_source_without_the_path():
    assert _inspect_chat([_record("runtime")]) == [
        {"event": "confined_entrypoint", "enforcement": "windows-tool-gate", "source": "runtime"}
    ]


def test_husky_doctor_warns_when_the_child_ran_outside_the_parent_runtime():
    """#3244 AC-7: ``source: path`` は「子が親と別の実行環境の doggies で動いた（版が違いうる）」。失敗に数える。"""
    (step,) = _inspect_chat([_record("path")])

    assert step["warning"] == CHILD_RUNTIME_DIFFERS
    assert _has_failure({"status": "completed", "chat": [step]})
    assert not _has_failure({"status": "completed", "chat": _inspect_chat([_record("runtime")])})


def test_doberman_doctor_counts_only_a_foreign_entrypoint_as_a_failure():
    same = _inspect_events([_record("runtime")])
    foreign = _inspect_events([_record("path")])

    assert same["events"] == [{"event": "confined_entrypoint", "enforcement": "windows-tool-gate", "source": "runtime"}]
    assert _failures(same) == []
    assert _failures(foreign) == ["child_runtime_differs"]


def test_husky_doctor_names_the_place_that_was_too_long_without_the_path():
    """#3296: 会話を始める前に止めた理由（``path_too_long``）と、場所の名前・文字数・上限を写す。"""
    record = {
        "event": "error",
        "stage": "chat-host",
        "payload": {
            "kind": "path_too_long",
            "reason": "path_too_long",
            "target": "session_lock",
            "path_chars": 260,
            "path_limit": 259,
        },
    }
    assert _inspect_chat([record]) == [
        {
            "event": "error",
            "kind": "path_too_long",
            "reason": "path_too_long",
            "target": "session_lock",
            "path_chars": 260,
            "path_limit": 259,
        }
    ]
