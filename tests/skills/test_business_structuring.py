"""業務構造を Excel に整理する business-structuring の契約（#2977）。

AI がセルの値を埋めるだけのスキルで、スクリプトもブックも持たない（描画と検査は図を作る側が持つ）。
既存の業務フローのスキルとは独立しており、その存在を知らない。
"""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SKILL_DIR = REPO_ROOT / "core" / "skills" / "husky" / "basic" / "business-structuring"
SHEETS = ["概要", "L1業務間の関係", "L2業務プロセス", "フロー"]


def _texts() -> dict[str, str]:
    return {p.relative_to(SKILL_DIR).as_posix(): p.read_text(encoding="utf-8") for p in SKILL_DIR.rglob("*.md")}


def test_skill_holds_only_documents():
    """AC-21: SKILL.md と references/*.md だけを持つ（スクリプト・ブックなし）。"""
    files = sorted(p.relative_to(SKILL_DIR).as_posix() for p in SKILL_DIR.rglob("*") if p.is_file())
    assert files == [
        "SKILL.md",
        "references/hierarchy.md",
        "references/notation.md",
        "references/workbook.md",
    ]


def test_skill_md_states_how_to_write_the_book():
    """AC-21: Excel の規約に従い、隠さない。"""
    skill = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    assert "`consulting-excel-rules` に従う" in skill
    assert "シート・行・列を隠さない" in skill
    assert '"${DOGGIES_BIN:-doggies}" tool exec --python' in skill


def test_does_not_know_the_legacy_flow_skill():
    """AC-20: 既存の業務フローのスキルの名前を一切出さない。"""
    for name, text in _texts().items():
        assert "as-is-flow" not in text, name
        assert "asis-flow" not in text, name


def test_output_folder():
    """AC-14: 出力先は {YYYYMMDD}_{HHMM}_業務構造/v{n}/outputs/ で、既存の *_現状業務フロー/ を使わない。"""
    texts = _texts()
    assert "3_Work/{YYYYMMDD}_{HHMM}_業務構造/v{n}/outputs/業務構造.xlsx" in texts["SKILL.md"]
    for name, text in texts.items():
        assert "_現状業務フロー/" not in text, name


def test_workbook_lists_every_sheet_in_order():
    """workbook.md の列の表は 4 シートをこの順に持つ（図を作る側がこの表の列を読む）。"""
    workbook = (SKILL_DIR / "references" / "workbook.md").read_text(encoding="utf-8")
    cells = [[c.strip() for c in line.strip("|").split("|")] for line in workbook.splitlines() if line.startswith("| ")]
    columns = {row[0]: row[3].split("、") for row in cells if len(row) == 5 and row[0] in SHEETS}
    assert list(columns) == SHEETS
    assert all(columns.values())


def test_l1_relations_come_from_l2_triggers_and_outcomes():
    """#3064: L1業務間の関係は、L2 のトリガと成果のうち L1 の外とやり取りするものを全部書く。
    #3050 の「主な入り 1 つと主な出 1 つまで」の上限は置かない。"""
    notation = (SKILL_DIR / "references" / "notation.md").read_text(encoding="utf-8")
    section = notation.split("## L1業務間の関係", 1)[1]
    for rule in (
        "各 L2 のトリガと成果のうち、L1 の外とやり取りするものを全部書く",
        "L1 の中で L2 どうしがつながる分は書かない",
        "トリガでも成果でもないやり取りは書かない",
        "他とつながらない L1 があってよい",
    ):
        assert rule in section, rule
    for removed in ("主な入り 1 つと主な出 1 つまで", "3 本目以降"):
        assert removed not in section, removed
    hierarchy = (SKILL_DIR / "references" / "hierarchy.md").read_text(encoding="utf-8")
    assert "各 L2 のトリガと成果のうち、L1 の外とやり取りするものだけを書く" in hierarchy
    skill = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    step5 = skill.split("## Step 5", 1)[1].split("## Step 6", 1)[0]
    assert "どれかの L2 のトリガか成果に当たる" in step5
    assert "主な入り" not in skill + hierarchy


def test_continuation_follows_husky_rule():
    """#3307 AC-7: 反映を無条件に同じ作業フォルダへ入れず、複数あるだけで確認もしない。Husky の規則を指す。"""
    skill = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    assert "「作業の置き場と版」" in skill
    assert "同じ作業フォルダで Step 1 から" not in skill
    assert "どれに反映するかをユーザーに確認する" not in skill


def test_versions_come_from_work_start():
    """#76 AC-4・AC-6・AC-11: 作業フォルダと版は work start が決め、旧来の置き場は複製元にだけ使い、図は描き直す。"""
    skill = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    assert 'work start name --summary "<概要>" -- "業務構造"' in skill
    assert "前の作業の版の直下に `業務構造.xlsx` がある（旧来の置き場）なら、そこから揃えてよい" in skill
    assert "前の納品物の揃え方も同じ規則に従い、返った `seed` の `outputs/` から揃える" in skill
    assert "描けなければ古い図を消し" in skill
    assert "scripts/build.py --dir <outputs>" in skill
