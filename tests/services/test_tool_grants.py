"""``services/tool_grants``（#2451）: 事前の許可の台帳と判定。"""

from __future__ import annotations

from pathlib import Path

import pytest

from doggies.services import tool_grants
from doggies.paths import user_config_dir


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: h))
    return h


def test_prefix_grant_matches_only_matching_args(home: Path, tmp_path: Path) -> None:
    """[LOGIC] AC-3: 先頭が一致する依頼だけ許す。"""
    assert tool_grants.granted(tmp_path, "fx:echo", ["a", "b"]) is None
    assert tool_grants.allow(tmp_path, "fx:echo", ["a"]) is True
    assert tool_grants.allow(tmp_path, "fx:echo", ["a"]) is False
    assert tool_grants.granted(tmp_path, "fx:echo", ["a", "b"]) == ["a"]
    assert tool_grants.granted(tmp_path, "fx:echo", ["a"]) == ["a"]
    assert tool_grants.granted(tmp_path, "fx:echo", ["c"]) is None
    assert tool_grants.granted(tmp_path, "fx:other", ["a"]) is None
    assert tool_grants.granted(tmp_path / "other", "fx:echo", ["a"]) is None


def test_any_args_grant(home: Path, tmp_path: Path) -> None:
    tool_grants.allow(tmp_path, "fx:echo", [])
    assert tool_grants.granted(tmp_path, "fx:echo", ["anything"]) == []
    assert tool_grants.granted(tmp_path, "fx:echo", []) == []


def test_revoke(home: Path, tmp_path: Path) -> None:
    tool_grants.allow(tmp_path, "fx:echo", ["a"])
    tool_grants.allow(tmp_path, "fx:echo", ["b"])
    assert tool_grants.revoke(tmp_path, "fx:echo", ["a"]) is True
    assert tool_grants.granted(tmp_path, "fx:echo", ["a"]) is None
    assert tool_grants.granted(tmp_path, "fx:echo", ["b"]) == ["b"]
    assert tool_grants.revoke(tmp_path, "fx:echo", ["zzz"]) is False
    assert tool_grants.revoke(tmp_path, "fx:echo") is True
    assert tool_grants.listing(tmp_path) == {}
    assert tool_grants.revoke(tmp_path, "fx:echo") is False


def test_ledger_is_user_scope_and_survives_garbage(home: Path, tmp_path: Path) -> None:
    tool_grants.allow(tmp_path, "fx:echo", ["a"])
    path = tool_grants.ledger_path()
    assert path == user_config_dir(home) / "tool_grants.json"
    path.write_text("{", encoding="utf-8")
    assert tool_grants.load() == {}


def test_allow_command_text_is_shell_safe(tmp_path: Path) -> None:
    """犬が選んだ引数を利用者が shell に貼る行なので、1 語ずつ quote する。"""
    assert tool_grants.allow_command(tmp_path, "fx:echo", ["a", "b"]).endswith("fx:echo a b")
    assert tool_grants.allow_command(tmp_path, "fx:echo", []).endswith("fx:echo --any-args")
    assert tool_grants.allow_command(tmp_path, "fx:echo", ["$(id)", "a;b"]).endswith("fx:echo '$(id)' 'a;b'")
