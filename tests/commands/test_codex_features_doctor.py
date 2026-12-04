"""Codex を起動するときに切った機能（``codex_features_disabled``、#3325）を husky / doberman の doctor が出す。"""

from __future__ import annotations

from doggies.commands.doberman.doctor import _failures, _inspect_events
from doggies.commands.husky.doctor import _has_failure, _inspect_chat


def _record(features: object) -> dict:
    """backend が本体ターンの stage で残す行。"""
    return {"event": "codex_features_disabled", "stage": "chat", "payload": {"features": features}}


def test_husky_doctor_shows_the_disabled_feature_names():
    """#3325 AC-5: 切った機能の名前が session の経過に出る。失敗には数えない。"""
    steps = _inspect_chat([_record(["plugins", "remote_plugin"])])

    assert steps == [{"event": "codex_features_disabled", "features": ["plugins", "remote_plugin"]}]
    assert not _has_failure({"status": "completed", "chat": steps})


def test_husky_doctor_drops_values_that_are_not_names():
    (step,) = _inspect_chat([_record(["plugins", "not a name", 3])])

    assert step["features"] == ["plugins"]


def test_doberman_doctor_shows_the_disabled_feature_names():
    report = _inspect_events([_record(["plugins", "remote_plugin"])])

    assert report["events"] == [{"event": "codex_features_disabled", "features": ["plugins", "remote_plugin"]}]
    assert _failures(report) == []
