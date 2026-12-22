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


def test_chat_searches_each_all_index_without_usecase_indexes():
    """#3210・Issue #113: データ・議事録・作業・ルーチンの一覧を検索する。探し方ごとの目次は案内しない。"""
    text = _text(_CHAT)
    for target in ("data", "minutes", "work", "routine"):
        assert target in text, target
    assert "`*_INDEX.md`" not in text and "definitions/usecases" not in text


@pytest.mark.parametrize("path", [_CHAT, _MAKE_ROUTINE], ids=["chat", "make-routine"])
def test_data_is_found_through_the_index_and_the_folder_tag(path):
    """#3210・#3381: データは一覧を検索し、当たったフォルダの TAG.md を読んでから開く。古い一覧は案内しない。"""
    text = _text(path)
    assert "FROM _objects" in text and "`TAG.md`" in text
    assert "2_Data/INDEX.md" not in text


@pytest.mark.parametrize(
    "path", [_CHAT, _MAKE_ROUTINE, _PROJECT_KNOWLEDGE], ids=["chat", "make-routine", "project-knowledge"]
)
def test_all_index_is_searched_not_read_whole(path):
    """#11 AC-10: 目次の全文を読まず、Grep で当たった行だけを読む指示が、目次の案内の後にある。"""
    text = _text(path)
    assert "ALL_INDEX" not in text
    for word in ("FROM _objects", "LIMIT 20", "未作成", "破損", "未同期", "原本", "全文を読まない"):
        assert word in text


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


def test_chat_topics_tell_one_work_apart_in_the_index():
    """Issue #144: 話題は目次で作業を探す言葉。案件全体の名前 1 個に寄らないよう、
    対象・論点・やることを 3〜5 個書く。"""
    text = _text(_CHAT)
    for phrase in (
        "目次でこの作業を後から探す言葉",
        "対象・論点・やることを重複なく 3〜5 個",
        "話題ごとに `--topic` を繰り返す",
        "案件全体の名前（クライアント名・案件名）だけにせず",
        "同じ意味の既存の名前が目次にあれば 1〜2 個そのまま使う",
        "`work start routine` とスキルの行にも足す",
    ):
        assert phrase in text, phrase
    assert "話題は 1〜5 個" not in text


def test_chat_checks_personal_index_then_falls_back_to_originals():
    text = _text(_CHAT)
    start = text.index("index catalog")
    assert start < text.index("index schema", start) < text.index("index query", start) < text.index("FROM _objects")
    search = text[start : text.index("FROM _objects")]
    assert search.index("index query") < search.index("SELECT") < search.index("TAG.md") < search.index("index cite")
    for term in (
        "version",
        "sha256",
        "原本",
        "セル",
        "記載なしなら参照も不明",
        "「参照した」だけなら「使った」と答えず必ず「使用・採用は未確認」",
        "不採用",
        "訂正",
        "保存値",
        "未確認",
        "上限",
        "破損",
        "目次",
    ):
        assert term in search
    assert "index apply" not in text and "doberman index" not in text
