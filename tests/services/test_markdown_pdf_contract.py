"""Husky strict 経路の契約: どんな Markdown でも例外なく描画し、可視文字列が PDF に残る（#2446）。

文法を足すたびに直すのではなく、markdown-it の有効な規則を全件列挙して「描画か縮退のどちらかに
落ちる」ことを検査する。markdown-it の更新で規則が増えると、ここが落ちて分類を強制する。
"""

from __future__ import annotations

import random
from pathlib import Path

import pytest
from markdown_it import MarkdownIt

from doggies import assets
from tests.skills.test_markdown_to_pdf import worker
from doggies.services.markdown_pdf import DEGRADED_KINDS, MinutesPdfError, parse_minutes, render_minutes_pdf

# 規則名 → その規則が出すトークンを含む入力。値は本文を持つ日本語/英字のみ。
_SAMPLES = {
    "table": "| 担当 | 内容 |\n|---|---|\n| 山田 | 準備する |\n",
    "code": "段落\n\n    indented code 日本語\n",
    "fence": "```python\nprint('x_y')\n```\n",
    "blockquote": "> 引用 本文\n> - 入れ子の項目\n",
    "hr": "前\n\n***\n\n後\n",
    "list": "1. 番号付き\n2. 二つ目\n   - 入れ子\n\n- 箇条書き\n  1. 子\n",
    "reference": "[ref]: https://example.com\n\n参照 [ref] を使う\n",
    "html_block": "<div>\nblock html\n</div>\n",
    "heading": "# H1\n## H2\n### H3\n#### H4\n##### H5\n###### H6\n",
    "lheading": "Setext 見出し\n===\n\n別の見出し\n---\n",
    "paragraph": "ふつうの段落。snake_case と [ ] と \\* を含む。\n",
    "text": "text only",
    "newline": "一行目\n二行目  \n三行目\\\n四行目\n",
    "escape": "\\* \\_ \\[ \\] \\` \\\\ \\<\n",
    "backticks": "`inline_code` と ``double `tick` ``\n",
    "emphasis": "*斜体* と **太字** と ***両方*** と _under_\n",
    "link": '[文字](https://example.com/a?b=1) と [二つ目](https://example.com "title")\n',
    "image": "![代替文字](a.png)\n",
    "autolink": "<https://example.com/auto> と <mail@example.com>\n",
    "html_inline": "text <span>inline</span> <br> end\n",
    "entity": "&amp; &lt; &copy; &#35;\n",
}
_BOOKKEEPING = {"balance_pairs", "fragments_join", "normalize", "block", "inline", "text_join"}


def _fonts() -> tuple[Path, Path]:
    return (
        assets.husky_pdf_fonts_dir() / "NotoSansJP-Regular.ttf",
        assets.husky_pdf_fonts_dir() / "NotoSansJP-Bold.ttf",
    )


def _convert(tmp_path: Path, md: str):
    source, output = tmp_path / "minutes.md", tmp_path / "minutes.pdf"
    source.write_text(md, encoding="utf-8")
    regular, bold = _fonts()
    render_minutes_pdf(source, output, font_path=regular, bold_font_path=bold, strict=True)
    parsed = parse_minutes(md)
    assert worker.validate_pdf(output, parsed.fragments) >= 1
    return parsed


def _enabled_rules() -> set[str]:
    md = MarkdownIt("commonmark").enable("table")
    rules = set()
    for ruler in (md.block.ruler, md.inline.ruler, md.inline.ruler2, md.core.ruler):
        rules |= {rule.name for rule in ruler.__rules__ if rule.enabled}
    return rules - _BOOKKEEPING


def test_every_markdown_it_rule_has_a_classified_sample():
    assert _enabled_rules() == set(_SAMPLES)


@pytest.mark.parametrize("name", sorted(_SAMPLES))
def test_each_rule_renders_or_degrades_and_keeps_text(tmp_path, name):
    parsed = _convert(tmp_path, _SAMPLES[name])
    assert {d["kind"] for d in parsed.degraded} <= set(DEGRADED_KINDS)
    assert all(d["line"] >= 1 for d in parsed.degraded)


def test_degradation_kinds_and_lines():
    parsed = parse_minutes("# T\n\n[a](https://x.example/y)\n\n![alt](i.png)\n\n<b>h</b>\n\n#### deep\n")
    assert {(d["line"], d["kind"]) for d in parsed.degraded} == {
        (3, "link"),
        (5, "image"),
        (7, "html"),
        (9, "heading_level"),
    }


def test_plain_autolink_is_not_degraded():
    assert parse_minutes("<https://example.com>\n").degraded == []


def test_ordered_lists_quotes_code_and_emphasis_are_regular_rendering():
    assert parse_minutes("1. a\n2. b\n\n> q\n\n`c`\n\n*e*\n").degraded == []


def test_fragments_keep_source_order_and_visible_text():
    fragments = parse_minutes("# 見出し\n\n本文 **太字** [リンク](https://e.example/x)\n").fragments
    assert "".join(fragments).replace(" ", "") == "見出し本文太字リンク(https://e.example/x)"


@pytest.mark.parametrize("md", ["", "\n\n", "   \n", "---\n"])
def test_text_free_documents_are_empty_not_unsupported(md):
    with pytest.raises(MinutesPdfError, match="markdown_empty"):
        parse_minutes(md)


_PIECES = [
    "# 見出し",
    "## 会議概要",
    "#### 深い見出し",
    "本文 の 段落 です。",
    "snake_case と a*b*c と [ ] と \\* と <tag> と `code`",
    "1. 番号付き\n2. 二つ目\n   - 入れ子",
    "- 箇条書き\n  - 子\n    - 孫",
    "> 引用 の 行\n> 続き",
    "| 列A | 列B |\n|---|---|\n| あ | い |\n| う |",
    "```\ncode _block_\n  indented\n```",
    "[リンク](https://example.com/p?q=1)",
    "![図](img.png)",
    "<div>生 HTML</div>",
    "***",
    "**太字** と *斜体* と ***両方***",
    "行末ハード  \n改行",
    "&amp; &lt; エンティティ",
    "\t先頭タブ",
]


def test_seeded_combinations_never_fail_and_keep_text(tmp_path):
    rng = random.Random(2446)
    for case in range(40):
        pieces = [rng.choice(_PIECES) for _ in range(rng.randint(2, 7))]
        md = "".join(piece + rng.choice(["\n", "\n\n", "\n\n\n"]) for piece in pieces)
        directory = tmp_path / f"c{case}"
        directory.mkdir()
        _convert(directory, md)
