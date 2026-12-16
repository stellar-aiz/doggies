"""未読の議事録を検索語で選ぶ（Issue #289 AC-2）。"""

from __future__ import annotations

from pathlib import Path

from doggies.commands.doberman import catchup_minutes
from doggies.commands.doberman.catchup_minutes import NotSelected, Selection
from doggies.domain.doberman.catchup import Item, Source

MINUTES = Path("1_Communication/Minutes")


def _question(*terms: str) -> Item:
    return Item("scope", None, "問い", (), "missing_information", terms)


def _search(
    project: Path, files: dict[str, str], *questions: Item, limit: int = 3, fits=lambda sources: True, selected=()
):
    folder = project / MINUTES
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (folder / name).write_text(text, encoding="utf-8")
    unread = [NotSelected((MINUTES / name).as_posix(), "out_of_range") for name in files]
    first, second = (
        catchup_minutes.search(project, Selection(selected, tuple(order)), questions, limit=limit, fits=fits)
        for order in (unread, unread[::-1])
    )
    assert (first.added, first.skipped) == (second.added, second.skipped)  # 渡す順によらない
    return first


def _names(items) -> list[str]:
    return [Path(item.path).name for item in items]


def test_each_question_gets_minutes_before_one_takes_them_all(tmp_path):
    files = {
        "20260501_a.md": "佐藤 鈴木",
        "20260502_b.md": "佐藤 鈴木",
        "20260503_c.md": "佐藤 鈴木",
        "20260401_d.md": "納期",
        "20260504_e.md": "無関係",
    }
    found = _search(tmp_path, files, _question("佐藤", "鈴木"), _question("納期"))
    assert _names(found.added) == ["20260503_c.md", "20260401_d.md", "20260502_b.md"]
    assert [(Path(item.path).name, item.reason) for item in found.skipped] == [("20260501_a.md", "over_limit")]


def test_ties_are_broken_by_path(tmp_path):
    found = _search(tmp_path, {f"20260501_{name}.md": "佐藤" for name in "cab"}, _question("佐藤"), limit=2)
    assert _names(found.added) == ["20260501_a.md", "20260501_b.md"]


def test_width_and_case_are_ignored_and_terms_are_limited(tmp_path):
    files = {"20260501_a.md": "担当はＡＢＣ商事", "20260502_b.md": "四番目"}
    found = _search(tmp_path, files, _question("abc", "x", "二番目", "三番目", "四番目"))
    assert _names(found.added) == ["20260501_a.md"]


def test_minutes_that_do_not_fit_give_way_to_the_next(tmp_path):
    files = {"20260502_large.md": "佐藤" * 100, "20260501_small.md": "佐藤"}
    question = _question("佐藤")
    found = _search(tmp_path, files, question, fits=lambda sources: sum(len(s.text) for s in sources) < 50)
    assert found.outcome == "added" and _names(found.added) == ["20260501_small.md"]
    assert [(Path(item.path).name, item.reason) for item in found.skipped] == [("20260502_large.md", "too_large")]
    assert _search(tmp_path, files, question, fits=lambda sources: False).outcome == "too_large"


def test_added_minutes_join_the_selection_in_order(tmp_path):
    """読む順は選定と同じ並び。足したものは未読から外れ、読めないものは未検討に変わる。"""
    read = tuple(
        Source((MINUTES / name).as_posix(), date, "既読", "0")
        for name, date in (("20260401_a.md", "2026-04-01"), ("20260801_z.md", "2026-08-01"))
    )
    files = {"20260502_1000_c.md": "佐藤", "20260502_b.md": "佐藤", "20260503_d.md": "無関係"}
    found = _search(tmp_path, files, _question("佐藤"), selected=read)
    names = ["20260401_a.md", "20260502_b.md", "20260502_1000_c.md", "20260801_z.md"]
    assert _names(found.selection.selected) == names
    assert _names(found.selection.not_selected) == ["20260503_d.md"] and found.selection.status == "ok"

    (tmp_path / MINUTES / "20260503_d.md").write_bytes(b"\xff")
    broken = catchup_minutes.search(tmp_path, found.selection, [_question("佐藤")], limit=3, fits=lambda sources: True)
    assert broken.outcome == "no_match" and broken.selection.selected == found.selection.selected
    assert broken.selection.status == "partially_unreadable" and not broken.selection.unread
