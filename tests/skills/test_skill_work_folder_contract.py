"""Husky のスキルは作業フォルダ・版を自分で作らず、``work start`` に任せる（#76）。

作業フォルダ ``3_Work/{YYYYMMDD}_{HHMM}_{作業名}/``・版 ``v{n}/``・``TAG.md`` を決めて作るのは
``doggies work start`` だけ（``core/dogs/husky/chat.md`` の「作業の置き場と版」）。スキルの手順や同梱スクリプトの
案内文が作業フォルダを自作させると、``TAG.md`` の無いフォルダや、``work start`` とずれた版ができる。

``3_Work/Routine/`` はルーチンの定義の置き場で作業フォルダではない。``9_FinalOutput/`` の共有版の刻印
（project-knowledge の ``publish.py --stamp``）も作業フォルダの刻印ではないので、ここでは見ない。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SKILLS = REPO_ROOT / "core" / "skills" / "husky"
WORK_FOLDER = "3_Work/{YYYYMMDD}_{HHMM}_"

# 作業フォルダを自作させる指示。見つかったらスキルが work start を迂回している
FORBIDDEN = {
    "copy_into_3_work": re.compile(r"cp\s+-R\b[^\n]*\b3_Work/"),
    "stamp_from_clock": re.compile(r"作業フォルダを作る日時|作業フォルダ[^。]{0,80}?の刻印は[^。]{0,40}?現在時刻"),
    "count_next_version": re.compile(r"v\{n\s*\+\s*1\}\s*を作"),
}


def _texts(pattern: str) -> list[tuple[str, str]]:
    return [
        (p.relative_to(SKILLS).as_posix(), p.read_text(encoding="utf-8"))
        for p in sorted(SKILLS.rglob(pattern))
        if "__pycache__" not in p.parts
    ]


SKILL_MDS = _texts("SKILL.md")
TEXTS = SKILL_MDS + _texts("*.py")


def test_skills_are_found():
    names = {name.split("/")[1] for name, _ in SKILL_MDS}
    assert {"desk-research", "business-structuring", "bpmn-flow-chart", "consulting-slides"} <= names


@pytest.mark.parametrize("rule", sorted(FORBIDDEN))
def test_no_skill_makes_its_own_work_folder(rule):
    """AC-4: SKILL.md と同梱スクリプトに、作業フォルダ・版を自作させる指示が無い。"""
    found = [name for name, text in TEXTS if FORBIDDEN[rule].search(text)]
    assert found == []


def test_skills_writing_work_folders_defer_to_work_start():
    """AC-4: 作業フォルダを置き場にする SKILL.md は、work start か Husky の規則（「作業の置き場と版」）を参照する。"""
    missing = [
        name
        for name, text in SKILL_MDS
        if WORK_FOLDER in text and not any(ref in text for ref in ("work start", "Husky の規則"))
    ]
    assert missing == []


def test_template_copy_goes_under_a_version_work_start_made():
    """AC-7: テンプレートの作業コピーは work start が返した版の下に置き、案内文も同じ置き場を示す。"""
    base = SKILLS / "basic" / "consulting-slides"
    skill = (base / "SKILL.md").read_text(encoding="utf-8")
    guide = (base / "deck_log.py").read_text(encoding="utf-8")
    assert 'work start name --summary "<概要>" -- "テンプレート"' in skill
    assert "返った版の下（`outputs/` の外）の `consulting-slides/`" in skill
    assert "work start name -- テンプレート" in guide
    for text in (skill, guide):
        assert "_テンプレート/consulting-slides" not in text


@pytest.mark.parametrize("skill", ["desk-research", "business-structuring", "bpmn-flow-chart"])
def test_continuations_copy_from_the_seed_work_start_returned(skill):
    """#81 AC-7: 続きの土台は work start の ``seed`` で、スキルは「〜を持つ最大の版」を自分で探さない。"""
    text = (SKILLS / "basic" / skill / "SKILL.md").read_text(encoding="utf-8")
    assert "`seed`" in text
    assert not re.search(r"を持つ[^。]{0,20}最大の版|のある最大の版", text)


def test_husky_rule_copies_from_the_seed():
    """#81: Husky の規則「作業の置き場と版」も、前の納品物を ``seed`` から揃える。"""
    text = (REPO_ROOT / "core" / "dogs" / "husky" / "chat.md").read_text(encoding="utf-8")
    assert "返った `seed`（前の納品済みの版）から揃える" in text
