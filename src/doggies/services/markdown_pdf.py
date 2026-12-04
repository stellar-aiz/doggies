"""議事録 markdown の共有PDF変換器（Shepherd #867 / Husky #2408）。

トライアル運用では議事録をローカル folder の ``.md`` ではなく Slack に PDF として
添付共有する（folder / CLI を隠蔽し Slack UI で完結させる）。本モジュールは
meeting-minutes が出力する markdown サブセット（H1〜H3 / 段落 / 箇条書き / 太字 /
ToDo テーブル / 区切り線）を reportlab Platypus で PDF に変換する。

既存呼び出しの日本語は reportlab 内蔵 CID フォント（``HeiseiKakuGo-W5``）で出す（フォント同梱不要・
主要ビューア対応。非埋め込み）。ReportLabは呼び出し時にlazy importする。Huskyのstrict経路はTrueTypeを埋め込む。
"""

from __future__ import annotations

import html
import io
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import unquote

if TYPE_CHECKING:
    from reportlab.platypus import Flowable
    from reportlab.lib.styles import ParagraphStyle


class MinutesPdfError(ValueError):
    """Safe named renderer/grammar errors; third-party exception text must never be logged."""

    def __init__(self, reason: str, *, diagnostic: dict | None = None):
        super().__init__(reason)
        self.diagnostic = diagnostic


_JP_FONT = "HeiseiKakuGo-W5"
_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_TABLE_SEP_RE = re.compile(r"^\|?\s*:?-{2,}.*$")  # |---|---| の区切り行

# 先頭の frontmatter は PDF に出さない（#3202。議事録の共通項目は本文ではない）。認識規則は
# domain/shepherd/minutes.py と desktop の lib/markdown-frontmatter.ts の複製で、3 か所を揃える。
# services から domain を import しないため、ここに写す。
_FM_OPEN = re.compile(r"---[ \t]*")
_FM_CLOSE = re.compile(r"(?:---|\.\.\.)[ \t]*")
_FM_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*:(?:[ \t][^\n]*)?")
_FM_LINE = re.compile(
    r"[A-Za-z_][A-Za-z0-9_-]*:(?:[ \t][^\n]*)?|[ \t]*-(?:[ \t][^\n]*)?|[ \t]+[^ \t\n][^\n]*|[ \t]*#[^\n]*|[ \t]*"
)


def _strip_frontmatter(md: str) -> str:
    """先頭の frontmatter を除いた本文。1 行目が ``---``、閉じが ``---`` か ``...``、中身が ``key:`` で始まり
    全行が YAML の mapping らしい形のときだけ剥がす（水平線で始まる本文を剥がさない）。無ければそのまま。"""
    lines: list[str] = []
    pos = 0
    while pos < len(md):
        newline = md.find("\n", pos)
        end = len(md) if newline == -1 else newline + 1
        line = md[pos:end].removesuffix("\n").removesuffix("\r")
        if not lines:
            if not _FM_OPEN.fullmatch(line):
                return md
        elif _FM_CLOSE.fullmatch(line):
            block = lines[1:]
            if block and _FM_KEY.fullmatch(block[0]) and all(_FM_LINE.fullmatch(item) for item in block):
                return md[end:]
            return md
        lines.append(line)
        pos = end
    return md


def _inline(text: str) -> str:
    """セル / 段落のインライン記法を reportlab Paragraph 用マークアップへ。

    ``&`` ``<`` ``>`` をエスケープしてから ``**bold**`` を ``<b>`` に直す
    （エスケープ後に置換しないと ``<b>`` 自体が escape されてしまう）。
    """
    escaped = html.escape(text.strip())
    return _BOLD_RE.sub(r"<b>\1</b>", escaped)


def _split_row(line: str) -> list[str]:
    """``| a | b |`` 形式の 1 行をセル配列へ（両端の空セルは捨てる）。"""
    cells = line.split("|")
    if cells and cells[0].strip() == "":
        cells = cells[1:]
    if cells and cells[-1].strip() == "":
        cells = cells[:-1]
    return [c.strip() for c in cells]


def _line_flowable(stripped: str, styles: dict[str, ParagraphStyle]) -> Flowable:
    """見出し / 区切り線 / 段落の「単発行」を 1 flowable に変換する。

    箇条書き・テーブルは複数行を跨いで蓄積するため呼び出し側で扱い、本関数は扱わない。
    """
    from reportlab.lib import colors
    from reportlab.platypus import HRFlowable, Paragraph

    if stripped.startswith("### "):
        return Paragraph(_inline(stripped[4:]), styles["h3"])
    if stripped.startswith("## "):
        return Paragraph(_inline(stripped[3:]), styles["h2"])
    if stripped.startswith("# "):
        return Paragraph(_inline(stripped[2:]), styles["title"])
    if set(stripped) <= {"-", "*", "_"} and len(stripped) >= 3:
        return HRFlowable(width="100%", thickness=0.5, color=colors.grey, spaceBefore=4, spaceAfter=4)
    return Paragraph(_inline(stripped), styles["body"])


def _flush_bullets(flow: list[Flowable], bullets: list[str], styles: dict[str, ParagraphStyle]) -> None:
    """蓄積した連続箇条書きを 1 つの ``ListFlowable`` にして flow へ。buffer は空にする。"""
    if not bullets:
        return
    from reportlab.platypus import ListFlowable, Paragraph, Spacer

    items = [Paragraph(_inline(b), styles["body"]) for b in bullets]
    flow.append(ListFlowable(items, bulletType="bullet", leftIndent=14))
    flow.append(Spacer(1, 4))
    bullets.clear()


def _flush_table(
    flow: list[Flowable],
    table_rows: list[list[str]],
    styles: dict[str, ParagraphStyle],
    available_width: float,
) -> None:
    """蓄積した連続テーブル行を 1 つの ``Table`` にして flow へ。先頭行をヘッダ扱い。buffer は空にする。"""
    if not table_rows:
        return
    from reportlab.lib import colors
    from reportlab.platypus import Paragraph, Spacer, Table, TableStyle

    ncols = max(len(r) for r in table_rows)
    col_w = available_width / ncols
    data = [[Paragraph(_inline(c), styles["cell"]) for c in (row + [""] * (ncols - len(row)))] for row in table_rows]
    table = Table(data, colWidths=[col_w] * ncols, repeatRows=1)
    table.setStyle(
        TableStyle(
            [
                ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f0f0f0")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ]
        )
    )
    flow.append(table)
    flow.append(Spacer(1, 8))
    table_rows.clear()


def _build_flowables(md: str, styles: dict[str, ParagraphStyle], available_width: float) -> list[Flowable]:
    """既存（shepherd）経路: 行単位の素朴な変換。Husky の ``strict`` 経路は ``parse_minutes`` を使う。"""
    flow: list[Flowable] = []
    bullets: list[str] = []
    table_rows: list[list[str]] = []

    for raw in md.splitlines():
        stripped = raw.strip()
        is_table = stripped.startswith("|")
        is_bullet = stripped.startswith(("- ", "* "))
        if not is_table:
            _flush_table(flow, table_rows, styles, available_width)
        if not is_bullet:
            _flush_bullets(flow, bullets, styles)

        if stripped == "":
            continue
        if is_table:
            if not _TABLE_SEP_RE.match(stripped):
                table_rows.append(_split_row(stripped))
        elif is_bullet:
            bullets.append(stripped[2:])
        else:
            flow.append(_line_flowable(stripped, styles))

    _flush_table(flow, table_rows, styles, available_width)
    _flush_bullets(flow, bullets, styles)
    return flow


# --- Husky strict 経路: CommonMark 構文木 → 中間表現 → flowable（#2446） -------------------------------
# 受理する文法を列挙して拒否するのではなく、全入力を構文木にして全域に描画する。守る不変則は
# 「可視文字列が PDF に残ること」で、検査は呼び出し側（husky_markdown_pdf.validate_pdf）が行う。

DEGRADED_KINDS = ("link", "image", "html", "heading_level", "unknown")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
# 段落の markup に埋める画像の位置。制御文字は parse_minutes が先に拒否するので本文とぶつからない。
_IMAGE_MARK_RE = re.compile(r"\x00(\d+)\x00")
_SCHEME_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:")  # http: / file: / data: / C: など
MAX_IMAGE_BYTES = 10_000_000
MAX_IMAGE_PIXELS = 25_000_000
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _local_png_ref(src: str) -> str | None:
    """相対パスの PNG 参照なら復号したパスを返す。ネットワーク・絶対パス・UNC・他形式は None。

    ファイルシステムに触れる前に、文字列だけで判定する。
    """
    path = unquote(src)
    if (
        not path
        or "?" in src
        or "#" in src
        or "\\" in path
        or "\x00" in path
        or path.startswith("/")
        or _SCHEME_RE.match(path)
        or not path.lower().endswith(".png")
    ):
        return None
    return path


def _read_png(ref: str, base: Path, root: Path) -> tuple[bytes, int, int] | None:
    """project 内の PNG を上限付きで読み、復号できることを確かめる。外・不在・不正なら None。

    ``..`` で外へ出る参照は字面で落としてから実体を解決し、symlink で外へ出る参照も読まない。
    """
    from PIL import Image

    lexical = Path(os.path.normpath(base / ref))
    if not lexical.is_relative_to(root):
        return None
    try:
        path = lexical.resolve()
        if not path.is_relative_to(root) or not path.is_file():
            return None
        with path.open("rb") as handle:
            data = handle.read(MAX_IMAGE_BYTES + 1)
        if len(data) > MAX_IMAGE_BYTES or not data.startswith(_PNG_SIGNATURE):
            return None
        with Image.open(io.BytesIO(data), formats=["PNG"]) as image:
            width, height = image.size
            if not 0 < width * height <= MAX_IMAGE_PIXELS:
                return None
            image.load()
    except Exception:  # noqa: BLE001 — unreadable or undecodable images degrade to their alt text
        return None
    return data, width, height


@dataclass
class ParsedMinutes:
    blocks: list  # 中間表現（_render_blocks が消費する）
    fragments: list[str]  # 描画順の可視文字列。PDF 抽出文字列との突き合わせに使う
    required: dict[str, set[int]]  # style 別に実際に描く字形
    degraded: list[dict] = field(default_factory=list)  # {"line": int, "kind": DEGRADED_KINDS}
    images: int = 0  # 描く画像の数。PDF の画像オブジェクト数との突き合わせに使う


class _Parser:
    def __init__(self, line_offset: int = 0, image_dirs: tuple[Path, Path] | None = None) -> None:
        self.blocks: list = []
        self.fragments: list[str] = []
        self.required: dict[str, set[int]] = {"regular": set(), "bold": set()}
        self.degraded: list[dict] = []
        self.line = 1 + line_offset
        # 剥がした frontmatter の行数。縮退の報告が原稿の行を指し続けるよう足す（#3202）。
        self.line_offset = line_offset
        self.image_dirs = image_dirs  # (原稿のフォルダ, project)。None なら画像は代替文字だけ
        self.images: list[tuple[bytes, int, int]] = []  # 描く順。同じ図を 2 度描けば 2 つ並ぶ
        self._loaded: dict[str, tuple[bytes, int, int] | None] = {}  # 同じ参照を読み直さない

    def _degrade(self, kind: str) -> None:
        item = {"line": self.line, "kind": kind}
        if item not in self.degraded:
            self.degraded.append(item)

    def _seen(self, text: str, bold: bool) -> None:
        self.fragments.append(text)
        self.required["bold" if bold else "regular"].update(ord(c) for c in text if not c.isspace())

    def _text(self, text: str, bold: bool) -> str:
        text = text.replace("\t", " ")
        self._seen(text, bold)
        return html.escape(text)

    def _image(self, src: str | None) -> str | None:
        """描ける画像なら段落 markup に埋める印を返す。描けなければ None（呼び出し側が縮退させる）。"""
        ref = _local_png_ref(src or "")
        if self.image_dirs is None or ref is None:
            return None
        if ref not in self._loaded:
            self._loaded[ref] = _read_png(ref, *self.image_dirs)
        image = self._loaded[ref]
        if image is None:
            return None
        self.images.append(image)
        return f"\x00{len(self.images) - 1}\x00"

    def inline(self, token, bold: bool = False, *, images: bool = False) -> str:  # noqa: C901 — inline token kinds dispatch
        """``images`` は段落だけが真にする。描いた画像の前後の文字は ``_paragraph`` が別の段落に分ける。"""
        out: list[str] = []
        depth = 0  # <b> の入れ子
        emphasis = 0  # <i> の入れ子。タグの途中で段落を割らないよう、強調の中の画像は描かない
        href, link_text = None, ""
        for child in token.children or []:
            kind = child.type
            if kind == "text":
                out.append(self._text(child.content, bold or depth > 0))
                link_text += child.content
            elif kind in ("softbreak", "hardbreak"):
                out.append("<br/>")
            elif kind == "code_inline":
                out.append(f'<font backColor="#eeeeee">{self._text(child.content, bold or depth > 0)}</font>')
                link_text += child.content
            elif kind == "strong_open":
                out.append("<b>")
                depth += 1
            elif kind == "strong_close":
                out.append("</b>")
                depth -= 1
            elif kind == "em_open":
                out.append("<i>")
                emphasis += 1
            elif kind == "em_close":
                out.append("</i>")
                emphasis -= 1
            elif kind == "link_open":
                href, link_text = child.attrGet("href"), ""
            elif kind == "link_close":
                if href and href != link_text:
                    self._degrade("link")
                    out.append(self._text(f" ({href})", bold or depth > 0))
                href = None
            elif kind == "image":
                mark = self._image(child.attrGet("src")) if images and not (bold or depth or emphasis) else None
                if mark is None:
                    self._degrade("image")
                    out.append(self._text(child.content, bold or depth > 0) if child.content else "")
                else:
                    out.append(mark)
            elif kind == "html_inline":
                self._degrade("html")
                out.append(self._text(child.content, bold or depth > 0))
            else:
                self._degrade("unknown")
                out.append(self._text(child.content, bold or depth > 0) if child.content else "")
        return "".join(out)

    def _lines(self, text: str, *, kind: str | None = None) -> str:
        """改行と行頭の空白を保って 1 つの Paragraph markup にする（コード・生 HTML 用）。"""
        if kind:
            self._degrade(kind)
        lines = text.rstrip("\n").split("\n")
        self._seen("".join(lines), False)
        return "<br/>".join(
            "&nbsp;" * (len(x) - len(x.lstrip(" "))) + html.escape(x.lstrip(" ").replace("\t", " ")) for x in lines
        )

    def parse(self, tokens: list, i: int = 0, end: str | None = None) -> tuple[list, int]:  # noqa: C901 — block token kinds dispatch
        blocks: list = []
        while i < len(tokens):
            token = tokens[i]
            kind = token.type
            if token.map:
                self.line = token.map[0] + 1 + self.line_offset
            if kind == end:
                return blocks, i + 1
            if kind == "heading_open":
                level = int(token.tag[1])
                if level > 3:
                    self._degrade("heading_level")
                blocks.append(("heading", min(level, 3), self.inline(tokens[i + 1], bold=True)))
                i += 3
            elif kind == "paragraph_open":
                blocks.extend(self._paragraph(self.inline(tokens[i + 1], images=True)))
                i += 3
            elif kind in ("bullet_list_open", "ordered_list_open"):
                items, i = self._list(tokens, i, kind.replace("open", "close"))
                start = int(token.attrGet("start") or 1)
                if kind == "bullet_list_open":
                    self.required["regular"].add(0x2022)
                blocks.append(("list", kind == "ordered_list_open", start, items))
            elif kind == "blockquote_open":
                inner, i = self.parse(tokens, i + 1, "blockquote_close")
                blocks.append(("quote", inner))
            elif kind in ("fence", "code_block"):
                blocks.append(("code", self._lines(token.content)))
                i += 1
            elif kind == "html_block":
                blocks.append(("para", self._lines(token.content, kind="html")))
                i += 1
            elif kind == "hr":
                blocks.append(("hr",))
                i += 1
            elif kind == "table_open":
                rows, i = self._table(tokens, i)
                blocks.append(("table", rows))
            elif kind == "inline":
                self._degrade("unknown")
                blocks.append(("para", self.inline(token)))
                i += 1
            else:
                if token.content:
                    self._degrade("unknown")
                    blocks.append(("para", self._lines(token.content)))
                i += 1
        return blocks, i

    def _paragraph(self, markup: str) -> list:
        """画像の印で段落を割り、文字と画像を原稿の順に並べる。画像だけを挟んで空になった断片は捨てる。"""
        parts = _IMAGE_MARK_RE.split(markup)
        if len(parts) == 1:
            return [("para", markup)]
        blocks: list = []
        for index, part in enumerate(parts):
            if index % 2:
                blocks.append(("image", *self.images[int(part)]))
            elif text := re.sub(r"^(?:\s|<br/>)+|(?:\s|<br/>)+$", "", part):
                blocks.append(("para", text))
        return blocks

    def _list(self, tokens: list, i: int, close: str) -> tuple[list, int]:
        items: list = []
        i += 1
        while tokens[i].type != close:
            inner, i = self.parse(tokens, i + 1, "list_item_close")
            items.append(inner)
        return items, i + 1

    def _table(self, tokens: list, i: int) -> tuple[list, int]:
        rows: list[list[str]] = []
        cells: list[str] = []
        while tokens[i].type != "table_close":
            if tokens[i].type in ("th_open", "td_open"):
                cells.append(self.inline(tokens[i + 1]))
                i += 3
                continue
            if tokens[i].type == "tr_close":
                rows.append(cells)
                cells = []
            i += 1
        return rows, i + 1


def parse_minutes(md: str, *, image_dirs: tuple[Path, Path] | None = None) -> ParsedMinutes:
    """議事録 markdown を構文木にして描画用の中間表現と可視文字列を返す。構文を理由には拒否しない。

    先頭の frontmatter は描かず、可視文字列にも含めない（#3202）。
    ``image_dirs`` は (原稿のフォルダ, project)。段落の中の相対パスの PNG を、project 内に実在して上限内で
    復号できるときだけ描く。描けない画像は従来どおり代替文字にし、``image`` の縮退として行番号を残す。
    """
    from markdown_it import MarkdownIt

    if _CONTROL_RE.search(md):
        raise MinutesPdfError("markdown_control_character")
    body = _strip_frontmatter(md)
    parser = _Parser(line_offset=md[: len(md) - len(body)].count("\n"), image_dirs=image_dirs)
    parser.blocks, _ = parser.parse(MarkdownIt("commonmark").enable("table").parse(body))
    if not parser.images and not any(f.strip() for f in parser.fragments):
        raise MinutesPdfError("markdown_empty")
    return ParsedMinutes(parser.blocks, parser.fragments, parser.required, parser.degraded, len(parser.images))


def _image_flowable(data: bytes, width_px: int, height_px: int, max_width: float, max_height: float) -> Flowable:
    """縦横比を保ち、本文領域に収まるまで縮める（拡大はしない。1px = 0.75pt）。

    分割できない flowable なので、残りの高さに入らなければ platypus が次のページへ送る。
    """
    from reportlab.platypus import Image

    class _Fit(Image):
        def wrap(self, availWidth, availHeight):  # noqa: N803 — reportlab の署名
            # 箇条書きの中は使える幅が狭い。幅だけはその場で縮め、高さは残りに合わせず改ページに任せる。
            if self.drawWidth > availWidth:
                self.drawHeight *= availWidth / self.drawWidth
                self.drawWidth = availWidth
            return self.drawWidth, self.drawHeight

    scale = min(0.75, max_width / width_px, max_height / height_px)
    return _Fit(io.BytesIO(data), width=width_px * scale, height=height_px * scale)


def _render_blocks(  # noqa: C901 — block kinds dispatch
    blocks: list,
    styles: dict[str, ParagraphStyle],
    available_width: float,
    indent: float = 0,
    *,
    max_image_height: float,
) -> list[Flowable]:
    from reportlab.lib import colors
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import HRFlowable, ListFlowable, ListItem, Paragraph, Spacer, Table, TableStyle

    def nested(inner: list, inner_indent: float) -> list[Flowable]:
        return _render_blocks(inner, styles, available_width, inner_indent, max_image_height=max_image_height)

    def styled(name: str) -> ParagraphStyle:
        style = styles[name]
        return ParagraphStyle(f"{style.name}_i", parent=style, leftIndent=indent) if indent else style

    flow: list[Flowable] = []
    for block in blocks:
        kind = block[0]
        if kind == "heading":
            flow.append(Paragraph(block[2], styled({1: "title", 2: "h2", 3: "h3"}[block[1]])))
        elif kind == "para":
            flow.append(Paragraph(block[1], styled("body")))
        elif kind == "code":
            flow.append(Paragraph(block[1], styled("code")))
            flow.append(Spacer(1, 4))
        elif kind == "hr":
            flow.append(HRFlowable(width="100%", thickness=0.5, color=colors.grey, spaceBefore=4, spaceAfter=4))
        elif kind == "image":
            _, data, width_px, height_px = block
            flow.append(_image_flowable(data, width_px, height_px, available_width - indent, max_image_height))
            flow.append(Spacer(1, 4))
        elif kind == "quote":
            flow.extend(nested(block[1], indent + 14))
        elif kind == "list":
            _, ordered, start, items = block
            body = styles["body"]
            rendered = [ListItem(nested(item, 0) or [Paragraph(" ", body)]) for item in items]
            flow.append(
                ListFlowable(
                    rendered,  # pyright: ignore[reportArgumentType] — ListItem は ListFlowable が受ける正規の要素
                    bulletType="1" if ordered else "bullet",
                    start=start if ordered else None,
                    bulletFormat="%s." if ordered else None,
                    leftIndent=(18 if ordered else 14) + indent,
                    bulletFontName=body.fontName,
                    bulletFontSize=10 if ordered else 8,
                )
            )
            flow.append(Spacer(1, 4))
        elif kind == "table" and block[1]:
            rows = block[1]
            ncols = max(len(r) for r in rows)
            data = [[Paragraph(c, styles["cell"]) for c in row + [""] * (ncols - len(row))] for row in rows]
            table = Table(data, colWidths=[(available_width - indent) / ncols] * ncols, repeatRows=1, splitInRow=1)
            table.setStyle(
                TableStyle(
                    [
                        ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f0f0f0")),
                        ("VALIGN", (0, 0), (-1, -1), "TOP"),
                        ("TOPPADDING", (0, 0), (-1, -1), 3),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                    ]
                )
            )
            flow.extend([table, Spacer(1, 8)])
    return flow


def check_embedded_font(font_path: Path, required: set[int], *, bold: bool = False):
    """Return a directly embeddable font and bounded diagnostics; never expose raw parser errors."""
    from reportlab.pdfbase.ttfonts import TTFont

    style = "bold" if bold else "regular"
    prefix = "pdf_bold_font" if bold else "pdf_font"
    diagnostic: dict = {"style": style, "result": "invalid"}
    try:
        font = TTFont("MinutesEmbeddedBold" if bold else "MinutesEmbedded", str(font_path))
        # OS/2 usWeightClass: report the actual weight, not the requested style label.
        weight = int.from_bytes(font.face.get_table("OS/2")[4:6], "big")
        if not 1 <= weight <= 1000:
            raise ValueError("font_weight_invalid")
        diagnostic["weight"] = weight
    except Exception as exc:  # noqa: BLE001 — parser errors may contain paths or arbitrary font data
        raise MinutesPdfError(f"{prefix}_invalid", diagnostic=diagnostic) from exc
    missing = sorted(code for code in required if not font.face.charToGlyph.get(code))
    diagnostic.update(
        result="missing_glyph" if missing else "selected",
        missing_codepoints=[f"U+{code:04X}" for code in missing[:32]],
        missing_count=len(missing),
        omitted_count=max(0, len(missing) - 32),
    )
    if missing:
        raise MinutesPdfError(f"{prefix}_missing_glyph", diagnostic=diagnostic)
    if bold and diagnostic["weight"] < 600:
        diagnostic["result"] = "weight_mismatch"
        raise MinutesPdfError(f"{prefix}_weight_mismatch", diagnostic=diagnostic)
    return font, diagnostic


def _embedded_font(
    md: str,
    font_path: Path | None,
    bold_font_path: Path | None,
    required: dict[str, set[int]] | None,
) -> str:
    """``required`` が None なら既存経路（字形の事前確認なし）、あれば Husky の strict 経路。"""
    strict = required is not None
    from reportlab.pdfbase import pdfmetrics

    font_name = _JP_FONT
    if font_path is not None:
        font_name = "MinutesEmbedded"
        needed = required or {"regular": set(), "bold": set()}
        font, _ = check_embedded_font(font_path, needed["regular"])
        pdfmetrics.registerFont(font)
        bold_name = font_name
        if needed["bold"] or (not strict and "**" in md):
            if strict and bold_font_path is None:
                raise MinutesPdfError("pdf_bold_font_required")
            if bold_font_path is not None:
                bold_name = "MinutesEmbeddedBold"
                bold_font, _ = check_embedded_font(bold_font_path, needed["bold"], bold=True)
                pdfmetrics.registerFont(bold_font)
        pdfmetrics.registerFontFamily(
            font_name, normal=font_name, bold=bold_name, italic=font_name, boldItalic=bold_name
        )
    elif strict:
        raise MinutesPdfError("pdf_font_required")

    return font_name


def render_minutes_pdf(
    minutes_path: Path,
    out_path: Path | None = None,
    *,
    font_path: Path | None = None,
    bold_font_path: Path | None = None,
    strict: bool = False,
    parsed: ParsedMinutes | None = None,
) -> Path:
    """議事録 markdown を PDF に変換し、出力パスを返す。

    ``strict`` はHusky用: CommonMarkの構文木を描画し（未対応記法でも本文は落とさず縮退する。#2446）、
    字形の事前確認とCJK折返しを有効にする。``parsed`` は呼び出し側が解析済みの結果で、渡すと
    解析し直さない（検証に使う可視文字列・画像数と、描く内容を一致させる）。
    ``font_path`` は加工せず埋め込むTrueType font。既存呼び出しはCID既定を維持する。

    ``out_path`` 省略時は ``minutes_path`` と同じ場所へ拡張子だけ ``.pdf`` にして書く。
    """
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import cm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.platypus import SimpleDocTemplate

    if _JP_FONT not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(UnicodeCIDFont(_JP_FONT))

    source = minutes_path.read_text(encoding="utf-8")
    if parsed is None and strict:
        parsed = parse_minutes(source)
    md = _strip_frontmatter(source)
    font_name = _embedded_font(md, font_path, bold_font_path, parsed.required if parsed else None)

    out_path = out_path or minutes_path.with_suffix(".pdf")
    base = getSampleStyleSheet()["Normal"]
    styles: dict[str, ParagraphStyle] = {
        "title": ParagraphStyle("mt_title", parent=base, fontName=font_name, fontSize=18, leading=24, spaceAfter=10),
        "h2": ParagraphStyle(
            "mt_h2", parent=base, fontName=font_name, fontSize=14, leading=20, spaceBefore=10, spaceAfter=6
        ),
        "h3": ParagraphStyle(
            "mt_h3", parent=base, fontName=font_name, fontSize=12, leading=17, spaceBefore=6, spaceAfter=4
        ),
        "body": ParagraphStyle("mt_body", parent=base, fontName=font_name, fontSize=10, leading=15, alignment=TA_LEFT),
        "cell": ParagraphStyle("mt_cell", parent=base, fontName=font_name, fontSize=9, leading=13),
        "code": ParagraphStyle(
            "mt_code",
            parent=base,
            fontName=font_name,
            fontSize=9,
            leading=13,
            backColor=colors.HexColor("#f5f5f5"),
            borderPadding=3,
        ),
    }

    if strict:
        for style in styles.values():
            style.wordWrap = "CJK"
        styles["body"].spaceAfter = 4  # 空行で区切られた段落の間隔（旧経路は 1 行 1 段落）
        for name in ("title", "h2", "h3"):
            styles[name].fontName = "MinutesEmbeddedBold"

    margin = 2 * cm
    available_width = A4[0] - 2 * margin
    doc = SimpleDocTemplate(
        str(out_path),
        pagesize=A4,
        leftMargin=margin,
        rightMargin=margin,
        topMargin=margin,
        bottomMargin=margin,
        title=minutes_path.stem,
    )
    # 本文領域の高さ（SimpleDocTemplate の frame は上下に 6pt の余白を持つ）。
    max_image_height = A4[1] - 2 * margin - 12
    flow = (
        _render_blocks(parsed.blocks, styles, available_width, max_image_height=max_image_height)
        if parsed
        else _build_flowables(md, styles, available_width)
    )
    doc.build(flow)
    return out_path
