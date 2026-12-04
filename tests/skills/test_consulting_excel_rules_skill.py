"""Excel 規約層 consulting-excel-rules の契約（#2941）。

規約層は「どう作るべきか」を持ち、再計算できないときの扱いは会話 stage が持つ。
"""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SKILL_DIR = REPO_ROOT / "core" / "skills" / "husky" / "basic" / "consulting-excel-rules"
CHAT_MD = REPO_ROOT / "core" / "dogs" / "husky" / "chat.md"


def _excel_rule() -> str:
    lines = [line for line in CHAT_MD.read_text(encoding="utf-8").splitlines() if "consulting-excel-rules" in line]
    rules = [line for line in lines if line.startswith("- ")]
    assert len(rules) == 1, rules
    return rules[0]


def test_skill_holds_only_skill_md():
    """AC-3: 規約層はスクリプトを持たない（憲章 3）。"""
    files = [p.relative_to(SKILL_DIR).as_posix() for p in SKILL_DIR.rglob("*") if p.is_file()]
    assert files == ["SKILL.md"]


def test_excel_rules_are_independent_of_official_skill():
    rule = _excel_rule()
    assert "`consulting-excel-rules` を必ず読む" in rule
    skill = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    for text in (rule, skill):
        assert "document-skills:xlsx" not in text
        assert "xlsx スキル" not in text
        assert "LibreOffice" not in text
        assert "recalc.py" not in text


def test_chat_withholds_on_errors_and_discloses_unrecalculated():
    """AC-6 (b)"""
    rule = _excel_rule()
    assert "エラーが残る間は成果物を提示しない" in rule
    assert "再計算やエラー確認ができなかったときは、その旨を回答で明言" in rule
