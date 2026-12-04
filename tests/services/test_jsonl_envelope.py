"""犬に依存しない CLI の envelope と user scope の置き場の解決（#2330）。"""

from __future__ import annotations

from pathlib import Path

from doggies.paths import user_config_dir
from doggies.services.jsonl_envelope import envelope


def test_envelope_keeps_key_set_and_order() -> None:
    record = envelope("x_listed", {"a": 1})
    assert list(record) == ["ts", "level", "stage", "event", "payload"]
    assert (record["level"], record["stage"], record["event"], record["payload"]) == (
        "info",
        None,
        "x_listed",
        {"a": 1},
    )


def test_envelope_level_and_stage_are_keyword_only() -> None:
    record = envelope("error", {"message": "m"}, level="error", stage="s")
    assert (record["level"], record["stage"]) == ("error", "s")


def test_user_config_dir_follows_home(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    assert user_config_dir() == tmp_path / ".doggies" / "config"
    assert user_config_dir(Path("/h")) == Path("/h") / ".doggies" / "config"
