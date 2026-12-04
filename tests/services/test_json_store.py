"""``services/json_store``（#2454）: 台帳 JSON の読み書きの流儀を 1 か所で検査する。"""

from __future__ import annotations

import json
from pathlib import Path

from doggies.services.json_store import read_json_dict, write_json_atomic


def test_read_returns_empty_for_missing_broken_unreadable_or_non_object(tmp_path: Path) -> None:
    """[LOGIC] AC-2: 無い・壊れている・読めない（dir）・object でない、の 4 つはどれも空 dict。"""
    assert read_json_dict(tmp_path / "missing.json") == {}
    (tmp_path / "broken.json").write_text("{", encoding="utf-8")
    assert read_json_dict(tmp_path / "broken.json") == {}
    assert read_json_dict(tmp_path) == {}  # dir を読む → OSError
    (tmp_path / "list.json").write_text("[1, 2]", encoding="utf-8")
    assert read_json_dict(tmp_path / "list.json") == {}
    (tmp_path / "ok.json").write_text('{"a": {"b": 1}}', encoding="utf-8")
    assert read_json_dict(tmp_path / "ok.json") == {"a": {"b": 1}}


def test_write_creates_parent_replaces_atomically_and_leaves_no_tmp(tmp_path: Path) -> None:
    """[LOGIC] AC-2: 親 dir を作り、置き換え、一時名を残さない。非 ASCII はそのまま。"""
    path = tmp_path / "deep" / "ledger.json"
    write_json_atomic(path, {"犬": ["a"]})
    assert json.loads(path.read_text(encoding="utf-8")) == {"犬": ["a"]}
    assert "犬" in path.read_text(encoding="utf-8")
    write_json_atomic(path, {"b": 1}, sort_keys=True)
    assert json.loads(path.read_text(encoding="utf-8")) == {"b": 1}
    assert sorted(p.name for p in path.parent.iterdir()) == ["ledger.json"]
