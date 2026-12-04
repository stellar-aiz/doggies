"""in-flight マーカー（#1302 / #1659）の読み書き helper（純関数）。

置き場（``reldir``）を引数で受ける共有レイヤなので、犬を特定しない任意の相対パスで検査する。
犬ごとの配線（ハスキー chat が正しい reldir へ書き、ターンの
成否に応じて消す・残す）は各犬のテストが持つ。
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

import doggies.services.inflight as inflight_module
from doggies.services.inflight import (
    clear_marker,
    clear_markers_for_session,
    current_writer_id,
    is_mine,
    load_markers,
    write_marker,
)

RELDIR = Path(".doggies/chat/somedog/in-flight")


class TestInflightMarkerHelpers:
    def test_optional_provenance_roundtrip_and_legacy_shape(self, tmp_path: Path):
        write_marker(
            tmp_path,
            RELDIR,
            run_id="new",
            prompt="p",
            resume_session_id=None,
            session_id="provider",
            session_key="sk1-" + "a" * 32,
            pid=42,
            target="1_Communication/Minutes/20261014_会議.md",
        )
        write_marker(tmp_path, RELDIR, run_id="old", prompt="p", resume_session_id=None, session_id="legacy")
        markers = {marker["run_id"]: marker for marker in load_markers(tmp_path, RELDIR)}
        assert markers["new"]["session_key"] == "sk1-" + "a" * 32
        assert markers["new"]["pid"] == 42
        assert markers["new"]["target"] == "1_Communication/Minutes/20261014_会議.md"
        assert "session_key" not in markers["old"] and "pid" not in markers["old"] and "target" not in markers["old"]

    def test_best_effort_forwards_provenance(self, tmp_path: Path):
        from doggies.services.inflight import write_marker_best_effort

        warnings = []
        write_marker_best_effort(
            tmp_path,
            RELDIR,
            warn=warnings.append,
            run_id="turn",
            prompt="p",
            resume_session_id=None,
            session_id="provider",
            session_key="sk1-" + "b" * 32,
            pid=123,
        )
        assert warnings == []
        assert load_markers(tmp_path, RELDIR)[0]["pid"] == 123

    def test_write_then_load_roundtrip(self, tmp_path: Path):
        write_marker(
            tmp_path, RELDIR, run_id="20260717-101010-chat", prompt="分析して", resume_session_id=None, session_id="s-1"
        )
        markers = load_markers(tmp_path, RELDIR)
        assert len(markers) == 1
        assert markers[0]["run_id"] == "20260717-101010-chat"
        assert markers[0]["session_id"] == "s-1"
        assert markers[0]["prompt"] == "分析して"

    def test_load_excludes_markers_without_session_id(self, tmp_path: Path):
        """session_id 未確定（init 到達前に落ちた）マーカーは再開できないので除外する。"""
        write_marker(tmp_path, RELDIR, run_id="r-no-sid", prompt="p", resume_session_id=None, session_id=None)
        assert load_markers(tmp_path, RELDIR) == []

    def test_load_sorts_newest_first(self, tmp_path: Path):
        write_marker(
            tmp_path,
            RELDIR,
            run_id="old",
            prompt="p1",
            resume_session_id=None,
            session_id="s-old",
            now=datetime(2026, 7, 17, 9, 0, 0),
        )
        write_marker(
            tmp_path,
            RELDIR,
            run_id="new",
            prompt="p2",
            resume_session_id=None,
            session_id="s-new",
            now=datetime(2026, 7, 17, 10, 0, 0),
        )
        assert [m["run_id"] for m in load_markers(tmp_path, RELDIR)] == ["new", "old"]

    def test_clear_marker_removes_one(self, tmp_path: Path):
        write_marker(tmp_path, RELDIR, run_id="r-1", prompt="p", resume_session_id=None, session_id="s-1")
        clear_marker(tmp_path, RELDIR, "r-1")
        assert load_markers(tmp_path, RELDIR) == []

    def test_clear_marker_is_idempotent(self, tmp_path: Path):
        # 存在しない run_id の削除は例外にしない（正常完了で二重に呼ばれても安全）。
        clear_marker(tmp_path, RELDIR, "does-not-exist")

    def test_clear_for_session_removes_matching(self, tmp_path: Path):
        write_marker(tmp_path, RELDIR, run_id="r-1", prompt="p", resume_session_id=None, session_id="s-keep")
        write_marker(tmp_path, RELDIR, run_id="r-2", prompt="p", resume_session_id=None, session_id="s-drop")
        clear_markers_for_session(tmp_path, RELDIR, "s-drop")
        assert [m["session_id"] for m in load_markers(tmp_path, RELDIR)] == ["s-keep"]

    def test_load_on_missing_dir_is_empty(self, tmp_path: Path):
        assert load_markers(tmp_path, RELDIR) == []

    def test_reldirs_are_isolated(self, tmp_path: Path):
        """別の会話面（別 reldir）のマーカーは互いに見えない（#1659: 犬ごとに置き場を分ける）。"""
        other = Path(".doggies/chat/otherdog/in-flight")
        write_marker(tmp_path, RELDIR, run_id="r-1", prompt="p", resume_session_id=None, session_id="s-1")
        assert load_markers(tmp_path, other) == []
        assert len(load_markers(tmp_path, RELDIR)) == 1

    def test_write_marker_embeds_current_writer_id(self, tmp_path: Path):
        write_marker(tmp_path, RELDIR, run_id="r-1", prompt="p", resume_session_id=None, session_id="s-1")
        assert load_markers(tmp_path, RELDIR)[0]["writer"] == current_writer_id()

    def test_is_mine_true_for_own_writer(self, tmp_path: Path):
        write_marker(tmp_path, RELDIR, run_id="r-1", prompt="p", resume_session_id=None, session_id="s-1")
        assert is_mine(load_markers(tmp_path, RELDIR)[0]) is True

    def test_is_mine_false_for_another_writer(self):
        assert is_mine({"writer": "colleague@their-mac"}) is False

    def test_is_mine_false_for_legacy_marker_without_writer(self):
        """#2075 以前に書かれた writer 無しマーカーは、自分のものと断定できないため
        ``is_mine`` は False（他人）を返す（安全側）。"""
        assert is_mine({"run_id": "legacy", "session_id": "s-1"}) is False

    def test_is_mine_reflects_current_writer_id_at_call_time(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        write_marker(tmp_path, RELDIR, run_id="r-1", prompt="p", resume_session_id=None, session_id="s-1")
        marker = load_markers(tmp_path, RELDIR)[0]
        assert is_mine(marker) is True
        monkeypatch.setattr(inflight_module, "current_writer_id", lambda: "someone-else@another-mac")
        assert is_mine(marker) is False
