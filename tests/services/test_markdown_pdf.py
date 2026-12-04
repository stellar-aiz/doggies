"""``services/markdown_pdf.py`` の単体テスト（#867）。

議事録 markdown サブセット → PDF 変換。実際の見た目（文字化けの有無等）は [MANUAL] だが、
ここでは「有効な PDF が生成される」「日本語・表・箇条書きを含んでも例外なく描画できる」
「インライン記法の escape / bold 変換」を機械的に担保する。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from doggies.services.markdown_pdf import _inline, _strip_frontmatter, parse_minutes, render_minutes_pdf

_SAMPLE = """# 定例会議 議事録

## 要点

- **売上**は前年比 +12%
- 新規トライアル3件

## ToDo・アクションアイテム

| # | 概要 | 詳細 | 担当 |
|---|---|---|---|
| 1 | 準備 | 設定を整える | 山田 |
| 2 | 配信 | PDF で Slack 共有 | 佐藤 |

## 議事詳細

### 価格方針

- 月額モデルを軸に検討。

---
"""


class TestInline:
    def test_escapes_html(self):
        assert _inline("a < b & c") == "a &lt; b &amp; c"

    def test_converts_bold(self):
        assert _inline("**強調**") == "<b>強調</b>"

    def test_bold_after_escape(self):
        # < は escape、** は bold に。escape 後に bold 変換しないと <b> 自体が壊れる
        assert _inline("**x < y**") == "<b>x &lt; y</b>"


class TestRender:
    def test_produces_valid_pdf(self, tmp_path: Path):
        md = tmp_path / "m.md"
        md.write_text(_SAMPLE, encoding="utf-8")
        out = render_minutes_pdf(md)
        assert out == md.with_suffix(".pdf")
        data = out.read_bytes()
        assert data[:4] == b"%PDF"
        assert len(data) > 500

    def test_out_path_override(self, tmp_path: Path):
        md = tmp_path / "m.md"
        md.write_text("# タイトル\n", encoding="utf-8")
        out = tmp_path / "custom.pdf"
        assert render_minutes_pdf(md, out_path=out) == out
        assert out.exists()


def _pdf_text(path: Path) -> str:
    from contextlib import closing

    import pypdfium2 as pdfium

    texts = []
    with closing(pdfium.PdfDocument(path)) as document:
        for page in document:
            with closing(page), closing(page.get_textpage()) as text_page:
                texts.append(text_page.get_text_range())
    return "".join(texts)


# 認識規則の共通の例。domain（tests/domain/shepherd/test_minutes_frontmatter.py）と desktop
# （lib/markdown-frontmatter.test.ts）に同じ例を置き、3 か所の複製がずれないようにする（#3202）。
FRONTMATTER_CASES = [
    ("---\ntitle: 会議\nagenda:\n- 予算\n---\n# 会議\n本文\n", "# 会議\n本文\n"),
    ("# 会議\n本文\n", "# 会議\n本文\n"),
    ("---\ntitle: 会議\n# 会議\n本文\n", "---\ntitle: 会議\n# 会議\n本文\n"),
    ("---\r\ntitle: 会議\r\n...\r\n# 会議\r\n", "# 会議\r\n"),
    ("---\n\n本文の段落\n\n---\n後半\n", "---\n\n本文の段落\n\n---\n後半\n"),
    ("---\n本文: 日本語の文\n---\n後半\n", "---\n本文: 日本語の文\n---\n後半\n"),
    ("---\nnote: a\n普通の文\n---\n後半\n", "---\nnote: a\n普通の文\n---\n後半\n"),
    ("---\n---\n本文\n", "---\n---\n本文\n"),
]

_WITH_FRONTMATTER = (
    "---\ntitle: Weekly sync\nstarted_at: '2026-04-23T12:00:00'\nparticipants:\n- Alice Example\n"
    "agenda:\n- Zebra budget\nsession_id: 20260423-120000\n---\n# Weekly sync\n\nBody text stays.\n"
)


class TestFrontmatter:
    """先頭の frontmatter は PDF に出さない（#3202）。frontmatter の無い原稿は従来どおり。"""

    @pytest.mark.parametrize(("text", "body"), FRONTMATTER_CASES)
    def test_recognition_rule_cases(self, text, body):
        assert _strip_frontmatter(text) == body

    def test_legacy_path_omits_frontmatter(self, tmp_path: Path):
        md = tmp_path / "m.md"
        md.write_text(_WITH_FRONTMATTER, encoding="utf-8")
        text = _pdf_text(render_minutes_pdf(md))
        assert "Body text stays." in text and "Weekly sync" in text
        for leaked in ("participants", "Alice Example", "Zebra budget", "session_id", "started_at"):
            assert leaked not in text

    def test_parse_ignores_frontmatter_and_keeps_source_line_numbers(self):
        parsed = parse_minutes(_WITH_FRONTMATTER + "\n[link](https://example.com)\n")
        joined = "".join(parsed.fragments)
        assert "Body text stays." in joined and "Alice Example" not in joined and "participants" not in joined
        # frontmatter は 9 行。リンクは原稿の 14 行目にあり、報告もその行を指す。
        assert parsed.degraded == [{"line": 14, "kind": "link"}]

    def test_minutes_without_frontmatter_are_unchanged(self):
        """AC-10: frontmatter の無い原稿は、剥がす処理の導入前（構文木をそのまま読む）と同じ結果。"""
        from markdown_it import MarkdownIt

        from doggies.services.markdown_pdf import _Parser

        for md in (_SAMPLE, "---\n\n先頭が水平線の本文\n\n---\n[x](y)\n", "# T\n\n---\n\nnote: a\n\n---\n"):
            assert _strip_frontmatter(md) == md
            legacy = _Parser()
            legacy.blocks, _ = legacy.parse(MarkdownIt("commonmark").enable("table").parse(md))
            parsed = parse_minutes(md)
            assert (parsed.blocks, parsed.fragments, parsed.degraded) == (
                legacy.blocks,
                legacy.fragments,
                legacy.degraded,
            )
