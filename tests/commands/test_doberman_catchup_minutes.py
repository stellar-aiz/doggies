"""案件の原点と現在地を把握するための議事録の選定（Issue #272）。"""

from __future__ import annotations

import os
from datetime import date, timedelta
from pathlib import Path

import pytest

from doggies.commands.doberman import catchup_minutes, context_proposals, minutes_files, minutes_ledger
from doggies.commands.doberman.catchup_minutes import NotSelected, Selection

_MINUTES = Path("1_Communication/Minutes")
_START = date(2026, 1, 1)


def _write(project: Path, *names: str, text: str = "決定事項\n") -> None:
    for name in names:
        path = project / _MINUTES / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"# {name}\n\n{text}", encoding="utf-8")


def _day(offset: int, start: date = _START) -> str:
    """``start`` を 1 日目として ``offset`` 日目の名前。"""
    return f"{start + timedelta(days=offset - 1):%Y%m%d}_定例.md"


def _select(project: Path) -> Selection:
    return catchup_minutes.select(project, days=30, limit=10)


def _names(selection: Selection) -> list[str]:
    return [item.path.removeprefix(f"{_MINUTES.as_posix()}/") for item in selection.selected]


def _reasons(selection: Selection) -> dict[str, str]:
    return {item.path.removeprefix(f"{_MINUTES.as_posix()}/"): item.reason for item in selection.not_selected}


def _tree(project: Path) -> dict[str, bytes]:
    return {p.relative_to(project).as_posix(): p.read_bytes() for p in project.rglob("*") if p.is_file()}


def test_ac1_known_minutes_are_all_selected_and_nothing_is_written(tmp_path):
    names = [_day(n) for n in range(1, 8)]
    _write(tmp_path, *names)
    without_ledger = _tree(tmp_path)
    assert _names(_select(tmp_path)) == names
    assert _tree(tmp_path) == without_ledger

    assert context_proposals.start(tmp_path)["status"] == "baseline"
    assert context_proposals.unconsidered(tmp_path) == []
    with_ledger = _tree(tmp_path)
    selection = _select(tmp_path)
    assert _names(selection) == names
    assert selection.status == "ok"
    assert [item.sha256 for item in selection.selected] == [
        item.sha256 for item in minutes_ledger.current_bodies(tmp_path)
    ]
    assert _tree(tmp_path) == with_ledger


def test_ac2_windows_start_from_the_oldest_and_newest_minutes(tmp_path):
    """両端から 29 日差までが対象で、30 日差は外れる。更新時刻を変えても結果は同じ。"""
    _write(tmp_path, *(_day(n) for n in (1, 30, 31, 100, 170, 171, 200)))
    selection = _select(tmp_path)
    assert _names(selection) == [_day(n) for n in (1, 30, 171, 200)]
    assert _reasons(selection) == {_day(n): "out_of_range" for n in (31, 100, 170)}
    for path in (tmp_path / _MINUTES).iterdir():
        os.utime(path, (0, 0))
    assert _select(tmp_path) == selection


def test_ac2_long_project_selects_at_most_twenty(tmp_path):
    _write(tmp_path, *(_day(n) for n in range(1, 201)))
    assert len(_select(tmp_path).selected) == 20


def test_ac3_order_and_reasons_across_a_month_end(tmp_path):
    """1/31 から 30 日間（3/1 まで）。同日は時刻なし・時刻順・ファイル名・パスの順。"""
    ordered = [
        "20260131_定例.md",
        "20260131_0900_定例.md",
        "a/20260131_1000_定例.md",
        "b/20260131_1000_定例.md",
        "20260301_定例.md",
    ]
    _write(tmp_path, *reversed(ordered), "20260302_期間外.md", "20260601_最新.md", "20261399_日付でない.md", "メモ.md")
    (tmp_path / _MINUTES / "20260201_壊れた文字.md").write_bytes(b"\xff\xfe\xff")
    selection = _select(tmp_path)
    assert _names(selection) == [*ordered, "20260601_最新.md"]
    assert [item.date for item in selection.selected][:2] == ["2026-01-31", "2026-01-31T09:00"]
    assert _reasons(selection) == {
        "20260201_壊れた文字.md": "unreadable",
        "20260302_期間外.md": "out_of_range",
        "20261399_日付でない.md": "undated",
        "メモ.md": "undated",
    }


def test_ac4_daily_minutes_are_spread_evenly(tmp_path):
    """両期間が完全に一致する 30 件なら 10 件。"""
    _write(tmp_path, *(_day(n) for n in range(1, 31)))
    selection = _select(tmp_path)
    expected = [1, 4, 7, 11, 14, 17, 20, 24, 27, 30]
    assert _names(selection) == [_day(n) for n in expected]
    assert _reasons(selection) == {_day(n): "over_limit" for n in range(1, 31) if n not in expected}


def test_ac4_unused_places_do_not_move_to_the_other_window(tmp_path):
    _write(tmp_path, *(_day(n) for n in (1, 2, 3)), *(_day(n) for n in range(171, 201)))
    assert len(_select(tmp_path).selected) == 13


def test_equal_distance_prefers_the_earlier_minutes(tmp_path):
    """1 日目と 5 日目の中間（3 日目）から等距離の 2・4 日目では、先の 2 日目を採る。"""
    _write(tmp_path, *(_day(n) for n in (1, 2, 4, 5)))
    assert _names(catchup_minutes.select(tmp_path, days=30, limit=3)) == [_day(n) for n in (1, 2, 5)]


def test_ac5_unreadable_oldest_is_replaced_within_the_same_window(tmp_path):
    days = [1, 3, 5, 7, 9, 11, 13, 15, 17, 19, 21, 30]
    _write(tmp_path, *(_day(n) for n in days), _day(31), _day(200))
    (tmp_path / _MINUTES / _day(1)).write_bytes(b"a" * (128 * 1024 + 1))
    selection = _select(tmp_path)
    names = _names(selection)
    assert len(names) == 11 and {_day(3), _day(30), _day(200)} <= set(names)
    reasons = _reasons(selection)
    assert (reasons[_day(1)], reasons[_day(31)]) == ("unreadable", "out_of_range")
    assert list(reasons.values()).count("over_limit") == 1
    assert next(item.detail for item in selection.not_selected if item.reason == "unreadable") == "minutes_too_large"
    assert selection.status == "partially_unreadable"


def test_ac5_no_minutes_and_all_unreadable_are_distinguished(tmp_path):
    assert _select(tmp_path) == Selection((), ())
    assert _select(tmp_path).status == "no_minutes"
    _write(tmp_path, _day(1), _day(2))
    for path in (tmp_path / _MINUTES).iterdir():
        path.write_bytes(b"\xff")
    selection = _select(tmp_path)
    assert (selection.selected, selection.status) == ((), "all_unreadable")


def _deny_listing(monkeypatch, folder: Path) -> None:
    """``folder`` の一覧だけを権限エラーにする（Windows でも同じに再現するため、権限は変えない）。"""
    real = os.scandir

    def scandir(path="."):
        if Path(path) == folder:
            raise PermissionError(13, "denied", str(path))
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)


def test_ac5_unreadable_folder_is_reported(tmp_path, monkeypatch):
    """過去の月のフォルダを一覧できないときは、全部読めたことにしない。"""
    _write(tmp_path, "202601/20260105_開始.md", "20260601_最新.md")
    _deny_listing(monkeypatch, tmp_path / _MINUTES / "202601")
    selection = _select(tmp_path)
    assert (_names(selection), selection.status) == (["20260601_最新.md"], "partially_unreadable")
    assert selection.not_selected == (
        NotSelected(f"{_MINUTES.as_posix()}/202601", "unreadable_folder", "PermissionError"),
    )


def test_ac5_unreadable_minutes_folder_is_not_no_minutes(tmp_path, monkeypatch):
    _write(tmp_path, _day(1))
    _deny_listing(monkeypatch, tmp_path / _MINUTES)
    selection = _select(tmp_path)
    assert (selection.selected, selection.status) == ((), "all_unreadable")
    assert [item.path for item in selection.not_selected] == [_MINUTES.as_posix()]


def test_ac5_exactly_128_kib_is_readable(tmp_path):
    _write(tmp_path, _day(1))
    (tmp_path / _MINUTES / _day(1)).write_bytes(b"a" * (128 * 1024))
    assert _select(tmp_path).status == "ok"


def test_ac6_version_follows_the_body_only(tmp_path):
    _write(tmp_path, _day(1))
    path = tmp_path / _MINUTES / _day(1)
    body = path.read_text(encoding="utf-8")
    before = _select(tmp_path).selected[0].sha256
    path.write_text(f"---\ntopics: []\n---\n{body}", encoding="utf-8")
    assert _select(tmp_path).selected[0].sha256 == before
    path.write_text(f"---\ntopics: []\n---\n{body}追記\n", encoding="utf-8")
    assert _select(tmp_path).selected[0].sha256 != before


def test_selected_minutes_carry_the_text_they_were_versioned_from(tmp_path):
    """原文（先頭の管理情報を含む）を版と一緒に返し、表示には載せない（Issue #273）。"""
    _write(tmp_path, _day(1), text="社外秘の決定\n")
    path = tmp_path / _MINUTES / _day(1)
    path.write_text(f"---\ntopics: []\n---\n{path.read_text(encoding='utf-8')}", encoding="utf-8")
    selection = _select(tmp_path)
    (source,) = selection.selected
    assert (source.text, source.sha256) == minutes_files.read_checked(tmp_path, source.path)
    assert source.text.startswith("---\ntopics: []") and "社外秘の決定" in source.text
    assert "社外秘の決定" not in repr(selection)


@pytest.mark.parametrize(("days", "limit"), [(0, 10), (30, 1)])
def test_conditions_that_cannot_keep_both_ends_are_rejected(tmp_path, days, limit):
    with pytest.raises(ValueError):
        catchup_minutes.select(tmp_path, days=days, limit=limit)
