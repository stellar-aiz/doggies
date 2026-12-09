"""Husky の指示文が、他の犬が作る目次・作業の読み方を伝えていること（#3681）。

言い回しではなく、決まりの要になる道具の名前・パスと、読む順序だけを照合する。決まりを変えずに言い換えても
落ちず、道具やパスを消したり順序を入れ替えたりすると落ちる。タグの形式の正本との照合は Doberman のテスト
（``tests/domain/doberman/test_work_tag.py``）が持つ。
"""

from __future__ import annotations

from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_CHAT = _ROOT / "core/dogs/husky/chat.md"
_MAKE_ROUTINE = _ROOT / "core/skills/husky/basic/make-routine/SKILL.md"
_PROJECT_KNOWLEDGE = _ROOT / "core/skills/husky/basic/project-knowledge/SKILL.md"


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_chat_reads_the_usecase_indexes_before_each_all_index():
    """#3210・#3572: 探し方ごとの目次を先に見て、足りなければデータ・議事録・作業の一覧を検索する。"""
    text = _text(_CHAT)
    first = text.index("`*_INDEX.md`")
    for target in ("data", "minutes", "work"):
        assert first < text.index(f"`.doggies/index/{target}/ALL_INDEX.md`"), target
    assert "definitions/usecases" not in text


@pytest.mark.parametrize("path", [_CHAT, _MAKE_ROUTINE], ids=["chat", "make-routine"])
def test_data_is_found_through_the_index_and_the_folder_tag(path):
    """#3210・#3381: データは一覧を検索し、当たったフォルダの TAG.md を読んでから開く。古い一覧は案内しない。"""
    text = _text(path)
    assert "`.doggies/index/data/ALL_INDEX.md`" in text and "`TAG.md`" in text
    assert "2_Data/INDEX.md" not in text


@pytest.mark.parametrize(
    "path", [_CHAT, _MAKE_ROUTINE, _PROJECT_KNOWLEDGE], ids=["chat", "make-routine", "project-knowledge"]
)
def test_all_index_is_searched_not_read_whole(path):
    """#11 AC-10: 目次の全文を読まず、Grep で当たった行だけを読む指示が、目次の案内の後にある。"""
    text = _text(path)
    index = text.index("ALL_INDEX.md`")
    assert index < text.index("全文を読まない", index) < text.index("Grep", index) < text.index("当たった行", index)


def test_husky_declarations_do_not_mention_the_old_continued_pages():
    """#11 AC-9: 目次は 1 ファイルなので、分けていたころの続きのページ（``ALL_INDEX_2.md``…）を案内しない。"""
    for root in (_ROOT / "core/dogs/husky", _ROOT / "core/skills/husky"):
        for path in root.rglob("*.md"):
            text = _text(path)
            assert "ALL_INDEX_2" not in text and "続きは" not in text, path


def test_chat_starts_work_with_work_start():
    """#3679: 作業フォルダ・版・納品先は ``work start`` で決め、ルーチン・置き場所の明示・確認が要る場合を渡す。"""
    text = _text(_CHAT)
    for word in (
        "work start name",
        "work start routine",
        "--report-to",
        "--place",
        "needs_confirmation",
        "work find name",
    ):
        assert word in text, word


def test_chat_leaves_the_tag_to_the_command_and_keeps_other_lines():
    """#3308・#3255・#3679・Issue #91: TAG.md はコマンドが書き、自分では書き換えない。報告対象・話題は work start に
    渡す。"""
    text = _text(_CHAT)
    assert "`TAG.md` はコマンドが書き、自分では書き換えない" in text
    for word in ("--report-to", "--topic"):
        assert word in text, word
    assert "```markdown" not in text  # 形式の例は持たない（書くのはコマンド）
