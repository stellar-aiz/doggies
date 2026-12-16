"""未読の議事録を検索語で選ぶ（Issue #289 AC-2）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from doggies.commands.doberman import catchup, catchup_followup, digest
from doggies.domain.doberman.catchup import Item, Source

MINUTES = Path("1_Communication/Minutes")


def _question(*terms: str) -> Item:
    return Item("scope", None, "問い", (), "missing_information", terms)


def _search(project: Path, files: dict[str, str], *questions: Item, limit: int = 3, fits=lambda added: True):
    folder = project / MINUTES
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (folder / name).write_text(text, encoding="utf-8")
    paths = [(MINUTES / name).as_posix() for name in files]
    results = [
        catchup_followup.search(project, order, questions, limit=limit, fits=fits) for order in (paths, paths[::-1])
    ]
    assert results[0] == results[1]  # 渡す順によらない
    return results[0]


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
    found = _search(tmp_path, files, question, fits=lambda added: sum(len(s.text) for s in added) < 50)
    assert found.outcome == "added" and _names(found.added) == ["20260501_small.md"]
    assert [(Path(item.path).name, item.reason) for item in found.skipped] == [("20260502_large.md", "too_large")]
    assert _search(tmp_path, files, question, fits=lambda added: False).outcome == "too_large"


@pytest.mark.parametrize("margin", [0, -1])
def test_fits_counts_the_same_bytes_as_generation(monkeypatch, margin):
    """行番号と指示文を含めて数える。"""
    source = Source("a.md", "2026-05-01", "一行目\n二行目\n", "0")
    prompt = catchup.rules.build_prompt([source], {})
    size = len((prompt + catchup.stages.DOBERMAN_CATCHUP.system_prompt).encode("utf-8"))
    monkeypatch.setattr(digest, "INPUT_LIMIT_BYTES", size + margin)
    assert catchup.fits([source], {}) is (margin == 0)
