"""ファイル 1 件の中身の抜粋を、同梱済みの依存だけで作る（#3212）。対象（データ・作業）には依存しない。

LLM に渡す資料の材料で、抜粋は信用しない入力として呼び出し側が境界で囲む。形式ごとの読み方:

- テキスト（``.txt``・``.md``・``.csv``・``.vtt``・``.py`` など）: 先頭 ``TEXT_BYTES`` バイト。UTF-8（BOM 可）、
  だめなら cp932。NUL を含めばバイナリ
- Excel（``.xlsx``・``.xlsm``）: openpyxl の read_only。保存された計算結果だけを読み、数式・マクロ・外部リンクは
  実行も解決もしない
- PowerPoint（``.pptx``）・Word（``.docx``）: 標準ライブラリの zipfile と ElementTree。決まった名前の XML だけを
  ``XML_PART_BYTES`` まで読む
- PDF: pypdfium2（Husky の ``pdf-read`` と同じ）。先頭 ``MAX_PAGES`` ページの文字。空白を除いた文字が 1 ページ平均
  ``MIN_PAGE_CHARS`` 字未満なら ``no_text_layer``（#3502）
- メール（``.eml``）: 標準ライブラリの email。先頭 ``EML_HEAD_BYTES`` だけを読み、ヘッダ・添付の名前・本文の先頭
  （text/plain を優先、HTML だけならタグを落とす）。添付は復号しない（#3522）
  件数の多いフォルダの束（#3503）では、``mail_headers`` がヘッダ部だけ（先頭 ``MAIL_HEAD_BYTES`` まで）を読む
- Outlook のメール（``.msg``）: olefile で OLE の複合ファイルの決まった項目（MS-OXMSG）だけを読み、``.eml`` と同じ
  並びにする。olefile はストリームを丸ごと読むので、``MSG_STREAM_BYTES`` を超えるストリームは開かない。構造の欠陥は
  見逃さず例外にする（``DEFECT_INCORRECT``）。RTF だけの本文は展開しない。添付は名前だけ（#3526）
- ZIP（``.zip``）: 標準ライブラリの zipfile で中のファイル名の一覧だけ。UTF-8 の印が無い名前は cp932 で読み直す
  （#3522）
- 画像として渡すもの（``images=True`` のときだけ、#3560）: 文字の層が無い PDF は先頭 ``IMAGE_PAGES`` ページを
  pypdfium2 で描き、画像のファイル（``IMAGE_SUFFIXES``）は Pillow で先頭 ``IMAGE_PAGES`` 枚を読む。どちらも長辺
  ``IMAGE_LONG_EDGE`` px に縮めた JPEG（1 枚 ``IMAGE_MAX_BYTES`` まで）をメモリの中だけに作り、ディスクには書かない。
  画像のファイルは開く前に大きさ、画素を読む前に見出しの画素数で止める。``images=False``（根拠を決めるためだけの
  抜粋）は画像を作らず、文字の層が無い PDF は ``no_text_layer``、画像のファイルは ``unsupported_format`` のまま
- 全体から取る段（``whole=True`` のときだけ、#3597）: 先頭の抜粋が途中で切れていなければそのまま。切れていたら、前半
  （``HEAD_CHARS``）を先頭の抜粋にし、後半を形式ごとの決まった規則で文書の全体から取る。テキスト・PDF・Word・メールは
  全体（``_FULL`` の上限まで）に等間隔の窓 ``WINDOWS`` 個、PowerPoint は ``MAX_SLIDES`` 枚より後ろのスライドの冒頭を
  同じ字数ずつ、Excel は全シートの行数・先頭と末尾 ``EDGE_ROWS`` 行・``MAX_COLS`` 列より右、スキャン PDF は先頭・
  1/4・1/2・3/4 のページを 2 ページずつ横に並べた画像（描けなければ先頭と同じく ``broken``）。全体の段で失敗したら
  先頭の抜粋のまま（``head_only``）

python-pptx は使わない（全パーツをメモリに載せるので、画像の多い資料で数十 MB を使う）。ZIP の中身はディスクに
展開しない。大きすぎるファイルは開かずに理由を返す（1 つのプロセスの中で openpyxl・pdfium を途中で止める確実な
方法が無いので、時間ではなく大きさで止める）。ZIP の形の形式（Excel・PowerPoint・Word・ZIP）は、中央ディレクトリ
（名前の一覧）が ``ZIP_DIR_MAX_BYTES`` を超えたら開かない（#3522）。読めないときは例外にせず ``problem`` に
理由の名前を入れる。
"""

from __future__ import annotations

import html
import io
import re
import struct
import threading
import warnings
import zipfile
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from email import message_from_bytes, policy
from email.parser import BytesHeaderParser, HeaderParser
from email.message import EmailMessage, Message
from email.utils import format_datetime
from pathlib import Path
from typing import BinaryIO
from xml.etree.ElementTree import ParseError, iterparse

from doggies.domain.doberman import data_tag

TEXT_BYTES = 8_000
MAX_CHARS = 8_000  # 抜粋全体の文字数
XLSX_MAX_BYTES = 20 * 1024 * 1024
PDF_MAX_BYTES = 100 * 1024 * 1024
XML_PART_BYTES = 2 * 1024 * 1024
MAX_SHEET_NAMES = 50
MAX_SHEETS = 5
MAX_ROWS = 15
MAX_COLS = 15
CELL_CHARS = 60
MAX_PAGES = 5
#: 読んだページの平均がこれ未満の PDF は、文字の層が無いとみなす（``no_text_layer``、#3502）。
MIN_PAGE_CHARS = 50
MAX_SLIDES = 20
EML_HEAD_BYTES = 4 * 1024 * 1024
EML_BODY_CHARS = 4_000
MAIL_HEAD_BYTES = 64 * 1024  # 束の判定で読むメールのヘッダ部の上限（AC-1 の実測で見直す、#3503）
MSG_MAX_BYTES = 100 * 1024 * 1024
MSG_STREAM_BYTES = 4 * 1024 * 1024  # .msg のストリーム 1 つの上限（本文・HTML・元のヘッダ）
LINE_CHARS = 300  # メールのヘッダ 1 つ・ZIP の名前 1 つ
MAX_ATTACHMENTS = 50
ZIP_MAX_NAMES = 200
ZIP_DIR_MAX_BYTES = 4 * 1024 * 1024
# 画像として渡す上限（#3560。値はどれも推定で、実測で見直す）。長辺は Claude の標準の段の上限（超えると API 側で
# 縮められる）、1 枚のバイト数は provider の上限（base64 で 5〜10 MB）に十分な余裕を取った値。
IMAGE_PAGES = 2
IMAGE_LONG_EDGE = 1_568
IMAGE_JPEG_QUALITIES = (80, 60)  # 上限を超えたら 1 回だけ画質を下げて作り直す
IMAGE_MAX_BYTES = 1024 * 1024
IMAGE_FILE_MAX_BYTES = 50 * 1024 * 1024
IMAGE_MAX_PIXELS = 40_000_000  # 元の画像の幅×高さ（およそ 8000×5000）
IMAGE_MEDIA_TYPE = "image/jpeg"  # 作る画像の形
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff")
# 全体から取る段（#3597）。
HEAD_CHARS = MAX_CHARS // 2  # 前半（先頭の抜粋）の文字数
WINDOWS = 6
WHOLE_BYTES = 8 * 1024 * 1024  # 全体として読むテキストのバイト・Word の XML のバイト・メールの本文の字数
WHOLE_PAGES = 500
EDGE_ROWS = 3  # Excel の各シートの先頭・末尾の行数
TILED_PAGES = 4  # スキャン PDF で見せるページ数（1 枚に 2 ページ）
_WINDOW_LABEL = "\n### 全体の {}% の位置\n"

TEXT_SUFFIXES = (
    ".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".yaml", ".yml",
    ".vtt", ".srt", ".py", ".log", ".xml", ".html", ".htm", ".ini", ".toml", ".sql", ".sh", ".js", ".ts",
)  # fmt: skip
EXCEL_SUFFIXES = (".xlsx", ".xlsm")
FORMAT_LABELS = {
    "text": "テキスト",
    "excel": "Excel",
    "powerpoint": "PowerPoint",
    "word": "Word",
    "pdf": "PDF",
    "email": "メール",
    "outlook": "メール（Outlook）",
    "zip": "ZIP",
    "image": "画像",
    "other": "その他",
}
#: ``data_tag_excerpted`` に出す ``details`` のキー（件数と機械の名前だけ。名前・本文は出さない、#3502・#3522）。
#: ``body`` は .msg の本文の出どころ、``error`` は ``broken``・``unreadable`` にした例外のクラス名か細目（#3526）。
#: 例外を経由しない ``broken``（ZIP の終端が無い・PDF を開けないなど）には付かない。
#: ``images``・``image_bytes`` は作った画像の枚数と JPEG の合計バイト、``image_pixels`` は元の画像の幅×高さ（#3560）。
LOGGED_DETAILS = (
    "pages_read", "text_chars", "files", "locked", "attachments", "body", "error", "images", "image_bytes",
    "image_pixels", "sampling", "sampling_error", "positions", "pages_shown", "slides_shown", "sheets_shown",
    "whole_chars",
)  # fmt: skip
_OLE = bytes.fromhex("D0CF11E0A1B11AE1")  # パスワード付きの OOXML と旧形式の Office は OLE の形
#: pdfium はスレッドに対して安全でない。抜粋は ``asyncio.to_thread`` で並ぶので 1 つずつにする（#3502）。
_PDFIUM = threading.Lock()
_SLIDE = re.compile(r"ppt/slides/slide(\d+)\.xml")
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_MAIL_HEADERS = (("from", "差出人"), ("to", "宛先"), ("cc", "CC"), ("date", "日付"), ("subject", "件名"))
_SJIS = frozenset({"shift_jis", "shift-jis", "sjis", "x-sjis", "windows-31j", "cp932", "ms_kanji"})
_HTML_BLOCK = re.compile(r"(?is)<(script|style)\b.*?</\1\s*>")
_HTML_TAG = re.compile(r"<[^>]*>")


@dataclass(frozen=True)
class _Limits:
    """読む量の上限。先頭の抜粋は ``_HEAD``、全体から取る段は ``_FULL`` で同じ読み口を使う（全体の先頭＝抜粋）。"""

    text_bytes: int
    part_bytes: int  # Word の XML
    pages: int
    body_chars: int  # メールの本文
    chars: int  # 抜粋全体


_HEAD = _Limits(TEXT_BYTES, XML_PART_BYTES, MAX_PAGES, EML_BODY_CHARS, MAX_CHARS)
_FULL = _Limits(WHOLE_BYTES, WHOLE_BYTES, WHOLE_PAGES, WHOLE_BYTES, WHOLE_BYTES)


@dataclass(frozen=True)
class Excerpt:
    format: str  # FORMAT_LABELS のキー
    text: str  # 抜粋。作れなければ ""
    truncated: bool
    details: dict = field(default_factory=dict)  # sheets / pages / slides
    problem: str | None = None  # 抜粋を作れなかった理由の名前
    images: tuple[bytes, ...] = ()  # LLM に画像として渡す JPEG（#3560）


def format_of(name: str) -> str:
    suffix = Path(name).suffix.lower()
    if suffix in TEXT_SUFFIXES:
        return "text"
    if suffix in EXCEL_SUFFIXES:
        return "excel"
    if suffix in IMAGE_SUFFIXES:
        return "image"
    kinds = {".pptx": "powerpoint", ".docx": "word", ".pdf": "pdf", ".eml": "email", ".msg": "outlook", ".zip": "zip"}
    return kinds.get(suffix, "other")


def _decode(data: bytes, truncated: bool) -> str | None:
    """文字にする。切った位置で割れた文字だけは捨てる。UTF-8・cp932 のどちらでもなければ ``None``。"""
    if b"\x00" in data:
        return None
    for encoding in ("utf-8-sig", "cp932"):
        for cut in range(4 if truncated else 1):
            try:
                return data[: len(data) - cut].decode(encoding)
            except UnicodeDecodeError:
                continue
    return None


def _clip(text: str, truncated: bool = False, chars: int = MAX_CHARS) -> tuple[str, bool]:
    if len(text) > chars:
        return text[:chars], True
    return text, truncated


def _text(path: Path, limits: _Limits = _HEAD) -> Excerpt:
    with path.open("rb") as stream:
        data = stream.read(limits.text_bytes + 1)
    truncated = len(data) > limits.text_bytes
    if (text := _decode(data[: limits.text_bytes], truncated)) is None:
        return Excerpt("text", "", False, problem="not_text")
    return Excerpt("text", *_clip(text, truncated, limits.chars))


def _cell(value: object) -> str:
    text = "" if value is None else " ".join(str(value).split())
    return text[:CELL_CHARS] + ("…" if len(text) > CELL_CHARS else "")


def _row_text(row: tuple) -> str:
    cells = [_cell(value) for value in row]
    while cells and not cells[-1]:
        cells.pop()
    return " | ".join(cells)


@contextmanager
def _book(path: Path) -> Iterator:
    """openpyxl の read_only で開く（警告は出さない）。保存された計算結果だけを読む。"""
    from openpyxl import load_workbook

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        book = load_workbook(path, read_only=True, data_only=True, keep_vba=False, keep_links=False)
        try:
            yield book
        finally:
            book.close()


def _excel(path: Path) -> Excerpt:
    """先頭 ``MAX_SHEETS`` シートの先頭 ``MAX_ROWS`` 行×``MAX_COLS`` 列。上限の外に文字があれば途中で切ったことにする
    （1 行・1 列だけ余分に読んで見る、#3597）。"""
    if path.stat().st_size > XLSX_MAX_BYTES:
        return Excerpt("excel", "", False, problem="too_large_to_excerpt")
    archive = _open_office(path)
    if isinstance(archive, str):
        return Excerpt("excel", "", False, problem=archive)
    archive.close()
    with _book(path) as book:
        names = list(book.sheetnames)
        truncated = len(names) > MAX_SHEETS
        lines: list[str] = []
        for sheet in book.worksheets[:MAX_SHEETS]:
            lines.append(f"### シート「{sheet.title}」")
            rows = []
            for index, row in enumerate(sheet.iter_rows(max_row=MAX_ROWS + 1, max_col=MAX_COLS + 1, values_only=True)):
                if index == MAX_ROWS:
                    truncated |= bool(_row_text(row))
                    break
                truncated |= bool(_row_text(row[MAX_COLS:]))
                if text := _row_text(row[:MAX_COLS]):
                    rows.append(text)
            lines += rows or ["（空）"]
    details = {"sheets": names[:MAX_SHEET_NAMES]}
    return Excerpt("excel", *_clip("\n".join(lines), truncated), details=details)


class _Capped:
    """先頭 ``limit`` バイトだけを返す読み口（ZIP の中の XML を決まった量まで読む）。"""

    def __init__(self, stream, limit: int) -> None:
        self._stream, self._left, self.capped = stream, limit, False

    def read(self, size: int = -1) -> bytes:
        if self._left <= 0:
            self.capped = True
            return b""
        size = self._left if size < 0 else min(size, self._left)
        data = self._stream.read(size)
        self._left -= len(data)
        return data


def _paragraphs(
    archive: zipfile.ZipFile, name: str, paragraph: str, text: str, limit: int = XML_PART_BYTES
) -> tuple[list[str], bool]:
    """XML の段落ごとの文字（``limit`` バイトまで読む）。途中で切ったら ``True``。"""
    found: list[str] = []
    with archive.open(name) as raw:
        stream = _Capped(raw, limit)
        try:
            for _, element in iterparse(stream, events=("end",)):
                if element.tag == paragraph:
                    if joined := "".join(t.text or "" for t in element.iter(text)).strip():
                        found.append(joined)
                    element.clear()
        except ParseError:
            if not stream.capped:
                raise
    return found, stream.capped


def _zip_directory_bytes(stream: BinaryIO) -> int | None:
    """終端レコード（ZIP64 ならその先の記録）にある中央ディレクトリの大きさ。見つからなければ ``None``。"""
    end = stream.seek(0, 2)
    stream.seek(max(0, end - 22 - 0xFFFF))
    tail = stream.read()
    at = tail.rfind(b"PK\x05\x06")
    if at < 0 or len(tail) - at < 22:
        return None
    size = struct.unpack_from("<I", tail, at + 12)[0]
    if size != 0xFFFFFFFF:
        return size
    if at < 20 or tail[at - 20 : at - 16] != b"PK\x06\x07":
        return None
    stream.seek(struct.unpack_from("<Q", tail, at - 12)[0])
    record = stream.read(56)
    return struct.unpack_from("<Q", record, 40)[0] if len(record) == 56 and record[:4] == b"PK\x06\x06" else None


def _open_zip(path: Path) -> zipfile.ZipFile | str:
    """ZIP の形のファイルを開く唯一の口。終端レコードが無ければ ``broken``、中央ディレクトリ（名前の一覧）が
    ``ZIP_DIR_MAX_BYTES`` を超えたら開かずに ``too_large_to_excerpt``（一覧を丸ごとメモリに載せるため、#3522）。"""
    with path.open("rb") as stream:
        size = _zip_directory_bytes(stream)
    if size is None:
        return "broken"
    if size > ZIP_DIR_MAX_BYTES:
        return "too_large_to_excerpt"
    return zipfile.ZipFile(path)


def _open_office(path: Path) -> zipfile.ZipFile | str:
    """Office の形式（OOXML）を開く。パスワード付き・旧形式（OLE）と、ZIP でないものを先に見分ける。"""
    with path.open("rb") as stream:
        head = stream.read(8)
    if head == _OLE:
        return "encrypted_or_legacy_office"
    if not head.startswith(b"PK"):
        return "broken"
    return _open_zip(path)


def _slides(archive: zipfile.ZipFile) -> list[tuple[int, str]]:
    return sorted((int(m[1]), name) for name in archive.namelist() if (m := _SLIDE.fullmatch(name)))


def _powerpoint(path: Path) -> Excerpt:
    archive = _open_office(path)
    if isinstance(archive, str):
        return Excerpt("powerpoint", "", False, problem=archive)
    with archive:
        slides = _slides(archive)
        lines: list[str] = []
        truncated = len(slides) > MAX_SLIDES
        for number, name in slides[:MAX_SLIDES]:
            texts, capped = _paragraphs(archive, name, f"{_A}p", f"{_A}t")
            truncated |= capped
            lines += [f"### スライド {number}", *texts]
    return Excerpt("powerpoint", *_clip("\n".join(lines), truncated), details={"slides": len(slides)})


def _word(path: Path, limits: _Limits = _HEAD) -> Excerpt:
    archive = _open_office(path)
    if isinstance(archive, str):
        return Excerpt("word", "", False, problem=archive)
    with archive:
        if "word/document.xml" not in archive.namelist():
            return Excerpt("word", "", False, problem="broken")
        texts, capped = _paragraphs(archive, "word/document.xml", f"{_W}p", f"{_W}t", limits.part_bytes)
    return Excerpt("word", *_clip("\n".join(texts), capped, limits.chars))


def _pdf(path: Path, limits: _Limits = _HEAD) -> Excerpt:
    if path.stat().st_size > PDF_MAX_BYTES:
        return Excerpt("pdf", "", False, problem="too_large_to_excerpt")
    with _PDFIUM:
        return _pdf_text(path, limits)


def _pdf_text(path: Path, limits: _Limits) -> Excerpt:
    import pypdfium2

    try:
        document = pypdfium2.PdfDocument(path)
    except pypdfium2.PdfiumError as exc:
        return Excerpt("pdf", "", False, problem="encrypted" if "password" in str(exc).lower() else "broken")
    lines: list[str] = []
    chars = 0
    with closing(document):
        pages = len(document)
        read = min(pages, limits.pages)
        for number in range(read):
            page = document[number]
            with closing(page), closing(page.get_textpage()) as text_page:
                text = text_page.get_text_range().strip()
            chars += len("".join(text.split()))
            lines += [f"### {number + 1} ページ", text]
    details = {"pages": pages, "pages_read": read, "text_chars": chars}
    if chars < MIN_PAGE_CHARS * max(read, 1):  # 文字の層が無い（スキャンした画像など、#3502）
        return Excerpt("pdf", "", False, details=details, problem="no_text_layer")
    return Excerpt("pdf", *_clip("\n".join(lines), pages > read, limits.chars), details=details)


def _one_line(text: str) -> str:
    """抜粋の 1 行に収める（改行・制御文字は空白、長ければ切る）。信用しない名前・ヘッダで行を割らないように。"""
    text = data_tag.one_line(text)
    return text[:LINE_CHARS] + ("…" if len(text) > LINE_CHARS else "")


def _attachments(message: Message) -> list[str]:
    """添付の名前（中身は復号しない）。添付のメールは件名で、その中の添付も並べる。"""
    names = []
    for part in message.walk():
        if part is message:
            continue
        if part.get_content_type() == "message/rfc822":
            inner = part.get_payload(0) if part.is_multipart() else None
            names.append(f"添付のメール: {inner.get('subject', '') if isinstance(inner, Message) else ''}")
        elif name := part.get_filename():
            names.append(name)
    return names


def _mail_body(message: EmailMessage, chars: int) -> tuple[str, bool]:
    """本文の先頭と、途中で切ったか。Shift_JIS の宣言は cp932 で読む（Windows のメールの ① などのため）。"""
    part = message.get_body(preferencelist=("plain", "html"))
    if part is None:
        return "", False
    data = part.get_payload(decode=True)
    data = data if isinstance(data, bytes) else b""
    charset = (part.get_content_charset() or "utf-8").lower()
    try:
        text = data.decode("cp932" if charset in _SJIS else charset, errors="replace")
    except LookupError:
        text = data.decode("utf-8", errors="replace")
    if part.get_content_subtype() == "html":
        text = _html_text(text)
    return _body_head(text, chars)


def _html_text(text: str) -> str:
    """HTML の本文の文字（script・style を除き、タグを落とす）。"""
    return " ".join(html.unescape(_HTML_TAG.sub(" ", _HTML_BLOCK.sub(" ", text))).split())


def _body_head(text: str, chars: int) -> tuple[str, bool]:
    text = text.strip()
    return text[:chars], len(text) > chars


def _mail_excerpt(
    kind: str, lines: list[str], attachments: tuple[list[str], int], body: tuple[str, bool], chars: int
) -> Excerpt:
    """ヘッダの行に、添付の名前（名前・数）と本文の先頭（本文・切ったか）を続ける（``.eml``・``.msg`` で同じ並び）。"""
    names, count = attachments
    if count:
        lines.append(f"添付（{count} 件）:")
        lines += [f"- {_one_line(name)}" for name in names[:MAX_ATTACHMENTS]]
    lines += ["## 本文", body[0] or "（本文なし）"]
    truncated = body[1] or count > MAX_ATTACHMENTS
    return Excerpt(kind, *_clip("\n".join(lines), truncated, chars), details={"attachments": count})


def _email(path: Path, limits: _Limits = _HEAD) -> Excerpt:
    with path.open("rb") as stream:
        data = stream.read(EML_HEAD_BYTES)
        cut_head = bool(stream.read(1))
    message = message_from_bytes(data, policy=policy.default)
    lines = [f"{label}: {_one_line(str(message[key]))}" for key, label in _MAIL_HEADERS if message[key] is not None]
    if not lines:
        return Excerpt("email", "", False, problem="broken")
    body, cut = _mail_body(message, limits.body_chars)
    attachments = _attachments(message)
    return _mail_excerpt("email", lines, (attachments, len(attachments)), (body, cut or cut_head), limits.chars)


def mail_headers(path: Path, names: tuple[str, ...]) -> dict[str, str] | None:
    """メールのヘッダのうち ``names``（小文字）の値。先頭 ``MAIL_HEAD_BYTES`` までの最初の空行より前だけを読み、本文と
    添付は読まない（#3503）。``.msg`` は元のメールのヘッダを読み、無い項目は差出人・件名・日付の項目で埋める（元の
    ヘッダが無ければ自動送信の印も無い、#3526）。読めなければ None。"""
    try:
        if format_of(path.name) == "outlook":
            return _outlook_headers(path, names)
        with path.open("rb") as stream:
            data = stream.read(MAIL_HEAD_BYTES)
        head = data.replace(b"\r\n", b"\n").split(b"\n\n", 1)[0]
        return _header_values(BytesHeaderParser(policy=policy.default).parsebytes(head), names)
    except Exception:  # noqa: BLE001 -- 壊れたヘッダは形ごとに例外の型が違う（email の各ヘッダの解析・olefile）
        return None


def _header_values(message: Message, names: tuple[str, ...]) -> dict[str, str]:
    return {name: str(value) for name in names if (value := message.get(name)) is not None}


# --- Outlook のメール（.msg、#3526）。項目の名前と形は MS-OXMSG・MS-OXPROPS ---

_MSG_ATTACH = "__attach_version1.0_#"
_MSG_EMBEDDED = "__substg1.0_3701000D"
#: ``__properties_version1.0`` の見出しの長さ（トップの message・埋め込みの message・添付）。項目は 16 B。
_MSG_HEAD, _EMBEDDED_HEAD, _ATTACH_HEAD = 32, 24, 8
_FILETIME_EPOCH = datetime(1601, 1, 1, tzinfo=UTC)
#: PidTagMessageCodepage・PidTagInternetCodepage の番号のうち ``cp<番号>`` で引けないもの。
_CODEPAGES = {65001: "utf-8", 50220: "iso2022_jp", 50221: "iso2022_jp", 50222: "iso2022_jp", 20127: "ascii"}
_SUBJECT, _SENDER_NAME, _SENDER_TYPE, _SENDER_ADDRESS, _SENDER_SMTP = 0x0037, 0x0C1A, 0x0C1E, 0x0C1F, 0x5D01
_DISPLAY_TO, _DISPLAY_CC, _HEADERS, _SUBMITTED, _DELIVERED = 0x0E04, 0x0E03, 0x007D, 0x0039, 0x0E06
_BODY, _HTML, _RTF, _MESSAGE_CODEPAGE, _INTERNET_CODEPAGE = 0x1000, 0x1013, 0x1009, 0x3FFD, 0x3FDE


def _codepage_text(data: bytes, codepage: int | None) -> str:
    """コードページの番号で文字にする。番号が無い・引けないときは UTF-8 → cp932 の順（cp932 は置き換えで必ず読む）。"""
    if codepage:
        try:
            return data.decode(_CODEPAGES.get(codepage, f"cp{codepage}"))
        except (LookupError, UnicodeDecodeError):
            pass
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp932", errors="replace")


class _Msg:
    """.msg の message 1 つ（トップ・添付・埋め込み）の項目。``prefix`` はその storage のパス。"""

    def __init__(self, ole, prefix: str = "", head: int = _MSG_HEAD, codepage: int | None = None) -> None:
        self.ole, self.prefix = ole, prefix
        self._fixed = self._properties(head)
        self.codepage = self.integer(_MESSAGE_CODEPAGE) or codepage

    def child(self, path: str, head: int) -> _Msg:
        return _Msg(self.ole, self.prefix + path, head, self.codepage)

    def size(self, name: str) -> int | None:
        """ストリームの大きさ。無ければ None。"""
        from olefile.olefile import STGTY_STREAM

        path = self.prefix + name
        if not self.ole.exists(path) or self.ole.get_type(path) != STGTY_STREAM:
            return None
        return self.ole.get_size(path)

    def stream(self, name: str) -> bytes | None:
        """ストリームの中身。無い・``MSG_STREAM_BYTES`` を超える（olefile は丸ごと読むので開かない）なら None。"""
        size = self.size(name)
        if size is None or size > MSG_STREAM_BYTES:
            return None
        with self.ole.openstream(self.prefix + name) as stream:
            return stream.read()

    def binary(self, prop: int) -> bytes | None:
        return self.stream(f"__substg1.0_{prop:04X}0102")

    def text(self, prop: int) -> str:
        """文字列の項目。PtypString（001F、UTF-16LE）を先に、無ければ PtypString8（001E、message のコードページ）。"""
        if (data := self.stream(f"__substg1.0_{prop:04X}001F")) is not None:
            return data.decode("utf-16-le", errors="replace").rstrip("\0")
        if (data := self.stream(f"__substg1.0_{prop:04X}001E")) is not None:
            return _codepage_text(data.rstrip(b"\0"), self.codepage)
        return ""

    def _properties(self, head: int) -> dict[int, bytes]:
        data = self.stream("__properties_version1.0") or b""
        return {struct.unpack_from("<I", data, at)[0]: data[at + 8 : at + 16] for at in range(head, len(data) - 15, 16)}

    def integer(self, prop: int) -> int | None:
        value = self._fixed.get(prop << 16 | 0x0003)
        return struct.unpack_from("<i", value)[0] if value else None

    def time(self, prop: int) -> datetime | None:
        """PtypTime（FILETIME、UTC）。0・範囲外は None。"""
        value = self._fixed.get(prop << 16 | 0x0040)
        ticks = struct.unpack_from("<Q", value)[0] if value else 0
        try:
            return _FILETIME_EPOCH + timedelta(microseconds=ticks // 10) if ticks else None
        except OverflowError:
            return None


@contextmanager
def _open_msg(path: Path) -> Iterator[_Msg | str]:
    """.msg を開く。開かなかった理由（``too_large_to_excerpt``・``not_ole``）は文字で返す。構造の欠陥は
    ``olefile.OleFileError`` で止まる（既定の ``DEFECT_FATAL`` は FAT の循環・大きさの偽りを見逃して読み続ける）。"""
    from olefile.olefile import DEFECT_INCORRECT, OleFileIO

    if path.stat().st_size > MSG_MAX_BYTES:
        yield "too_large_to_excerpt"
        return
    with path.open("rb") as stream:
        if stream.read(8) != _OLE:
            yield "not_ole"
            return
        stream.seek(0)
        ole = OleFileIO(stream, raise_defects=DEFECT_INCORRECT)
        try:
            yield _Msg(ole)
        finally:
            ole.close()


def _transport(msg: _Msg) -> Message:
    """元のメールのヘッダ（PidTagTransportMessageHeaders）。先頭 ``MAIL_HEAD_BYTES`` 字の最初の空行より前だけ。"""
    text = msg.text(_HEADERS)[:MAIL_HEAD_BYTES].replace("\r\n", "\n").split("\n\n", 1)[0]
    return HeaderParser(policy=policy.default).parsestr(text)


def _outlook_fields(msg: _Msg, transport: Message) -> dict[str, str]:
    """差出人・宛先・CC・日付・件名（``_MAIL_HEADERS`` のキー）。差出人は名前と SMTP のアドレス（Exchange の形式しか
    無ければ元のヘッダの From、それも無ければ名前だけ）。日付は元のヘッダの Date、無ければ送信日時を現地時間で。"""
    name, address = msg.text(_SENDER_NAME), msg.text(_SENDER_SMTP)
    if not address:
        raw = msg.text(_SENDER_ADDRESS)
        if msg.text(_SENDER_TYPE).upper() == "SMTP" or ("@" in raw and not raw.startswith("/")):
            address = raw
    sender = str(transport.get("from") or name)
    if address:
        quoted = name.replace("\\", "\\\\").replace('"', '\\"')
        sender = f'"{quoted}" <{address}>' if name else address
    date = str(transport.get("date") or "")
    if not date and (moment := msg.time(_SUBMITTED) or msg.time(_DELIVERED)):
        date = format_datetime(moment.astimezone())
    subject = msg.text(_SUBJECT) or str(transport.get("subject") or "")
    values = {"from": sender, "to": msg.text(_DISPLAY_TO), "cc": msg.text(_DISPLAY_CC), "date": date}
    return {key: value for key, value in (values | {"subject": subject}).items() if value}


def _outlook_attachments(msg: _Msg) -> tuple[list[str], int]:
    """添付の名前と数（中身は読まない）。添付のメールは件名。名前を読むのは ``MAX_ATTACHMENTS`` 件まで。"""
    storages = sorted(
        entry[0] for entry in msg.ole.listdir(streams=False, storages=True)
        if len(entry) == 1 and entry[0].lower().startswith(_MSG_ATTACH)
    )  # fmt: skip
    names = []
    for storage in storages[:MAX_ATTACHMENTS]:
        attachment = msg.child(f"{storage}/", _ATTACH_HEAD)
        if msg.ole.exists(f"{storage}/{_MSG_EMBEDDED}"):
            names.append(f"添付のメール: {attachment.child(f'{_MSG_EMBEDDED}/', _EMBEDDED_HEAD).text(_SUBJECT)}")
        else:
            names.append(attachment.text(0x3707) or attachment.text(0x3704) or attachment.text(0x3001))
    return names, len(storages)


def _outlook_body(msg: _Msg, chars: int) -> tuple[str, bool, str]:
    """本文の先頭・途中で切ったか・出どころ（``text``・``html``・``rtf_only``・``too_large``・``none``）。"""
    if text := msg.text(_BODY).strip():
        return *_body_head(text, chars), "text"
    if (data := msg.binary(_HTML)) is not None:
        return *_body_head(_html_text(_codepage_text(data, msg.integer(_INTERNET_CODEPAGE))), chars), "html"
    names = (f"__substg1.0_{_BODY:04X}001F", f"__substg1.0_{_BODY:04X}001E", f"__substg1.0_{_HTML:04X}0102")
    if any((msg.size(name) or 0) > MSG_STREAM_BYTES for name in names):
        return "（本文が大きすぎるので読んでいません）", True, "too_large"
    if msg.size(f"__substg1.0_{_RTF:04X}0102"):
        return "（本文が RTF だけなので読んでいません）", True, "rtf_only"
    return "", False, "none"


def _outlook(path: Path, limits: _Limits = _HEAD) -> Excerpt:
    from olefile.olefile import OleFileError

    try:
        with _open_msg(path) as msg:
            if isinstance(msg, str):
                if msg == "too_large_to_excerpt":
                    return Excerpt("outlook", "", False, problem=msg)
                return Excerpt("outlook", "", False, details={"error": msg}, problem="broken")
            fields = _outlook_fields(msg, _transport(msg))
            if not fields:
                return Excerpt("outlook", "", False, details={"error": "no_mail_fields"}, problem="broken")
            lines = [f"{label}: {_one_line(fields[key])}" for key, label in _MAIL_HEADERS if key in fields]
            body, cut, source = _outlook_body(msg, limits.body_chars)
            found = _mail_excerpt("outlook", lines, _outlook_attachments(msg), (body, cut), limits.chars)
            return replace(found, details=found.details | {"body": source})
    except OleFileError as exc:  # OSError の子なので、ここで止めないと unreadable になる
        return Excerpt("outlook", "", False, details={"error": type(exc).__name__}, problem="broken")


def _outlook_headers(path: Path, names: tuple[str, ...]) -> dict[str, str] | None:
    """束の判定に使う .msg のヘッダ。元のヘッダの値を先に、無い差出人・件名・日付は .msg の項目で埋める。"""
    with _open_msg(path) as msg:
        if isinstance(msg, str):
            return None
        transport = _transport(msg)
        found, fields = _header_values(transport, names), _outlook_fields(msg, transport)
        return {name: value for name in names if (value := found.get(name) or fields.get(name))}


def _zip_name(info: zipfile.ZipInfo) -> str:
    """UTF-8 の印（bit 11）が無い名前は、日本語の Windows が作った cp932 として読み直す。読めなければそのまま。"""
    if info.flag_bits & 0x800:
        return info.filename
    try:
        return info.filename.encode("cp437").decode("cp932")
    except UnicodeError:
        return info.filename


def _zip(path: Path) -> Excerpt:
    archive = _open_zip(path)
    if isinstance(archive, str):
        return Excerpt("zip", "", False, problem=archive)
    with archive:  # 一覧だけを読み、中身は開かない
        files = [info for info in archive.infolist() if not info.is_dir()]
    locked = sum(1 for info in files if info.flag_bits & 0x1)
    lines = [f"ZIP の中のファイル: {len(files)} 件" + (f"（パスワード付き {locked} 件）" if locked else "")]
    lines += [f"- {_one_line(_zip_name(info))}（{info.file_size} バイト）" for info in files[:ZIP_MAX_NAMES]]
    details = {"files": len(files), "locked": locked}
    return Excerpt("zip", *_clip("\n".join(lines), len(files) > ZIP_MAX_NAMES), details=details)


# --- 画像として渡すもの（#3560） ---


def _jpeg(image) -> bytes | None:  # noqa: ANN001 -- PIL.Image.Image（Pillow は使うときだけ読み込む）
    """長辺 ``IMAGE_LONG_EDGE`` px に縮めた JPEG。透明は白の上に重ねる。``IMAGE_MAX_BYTES`` に収まらなければ None。"""
    from PIL import Image

    if image.mode in ("RGBA", "LA", "PA") or (image.mode == "P" and "transparency" in image.info):
        image = image.convert("RGBA")
        canvas = Image.new("RGB", image.size, "white")
        canvas.paste(image, mask=image.getchannel("A"))
        image = canvas
    elif image.mode != "RGB":
        image = image.convert("RGB")
    image.thumbnail((IMAGE_LONG_EDGE, IMAGE_LONG_EDGE))
    for quality in IMAGE_JPEG_QUALITIES:
        buffer = io.BytesIO()
        image.save(buffer, "JPEG", quality=quality)
        if len(data := buffer.getvalue()) <= IMAGE_MAX_BYTES:
            return data
    return None


def _shots(found: Excerpt, shots: list[bytes], total: int, extra: dict | None = None) -> Excerpt:
    """画像を渡す抜粋。``total`` はページ・枚数の全体で、``IMAGE_PAGES`` を超えたら途中で切ったことにする。"""
    details = found.details | (extra or {}) | {"images": len(shots), "image_bytes": sum(map(len, shots))}
    return Excerpt(found.format, "", total > IMAGE_PAGES, details=details, images=tuple(shots))


def _page_image(document, number: int):  # noqa: ANN001, ANN202 -- pypdfium2 の文書と PIL の画像
    """1 ページを長辺 ``IMAGE_LONG_EDGE`` px で描いた画像。"""
    with closing(document[number]) as page:
        width, height = page.get_size()
        if width <= 0 or height <= 0:
            raise ValueError("page_size")
        with closing(page.render(scale=IMAGE_LONG_EDGE / max(width, height))) as bitmap:
            return bitmap.to_pil().copy()  # to_pil は描いた領域を共有するので、閉じる前に写す


def _side_by_side(images: list):  # noqa: ANN202 -- PIL の画像
    from PIL import Image

    if len(images) == 1:
        return images[0]
    canvas = Image.new("RGB", (sum(i.width for i in images), max(i.height for i in images)), "white")
    for index, image in enumerate(images):
        canvas.paste(image, (sum(i.width for i in images[:index]), 0))
    return canvas


def _pdf_pages(path: Path, found: Excerpt, tiled: bool = False) -> Excerpt:
    """文字の層が無い PDF の先頭 ``IMAGE_PAGES`` ページを画像にする。``tiled`` でページが ``IMAGE_PAGES`` を超えれば、
    先頭・1/4・1/2・3/4 のページを 1 枚に 2 ページずつ横に並べる（#3597）。描けなければ ``broken``（例外のクラス名を
    ``error`` に。``no_text_layer`` のままにすると、画像を渡す前の行として毎回聞き直してしまう）、縮めても大きすぎれば
    ``too_large_to_excerpt``。"""
    import pypdfium2

    try:
        with _PDFIUM, closing(pypdfium2.PdfDocument(path)) as document:
            pages = len(document)
            tiled = tiled and pages > IMAGE_PAGES
            if tiled:
                picks = sorted({pages * k // TILED_PAGES for k in range(TILED_PAGES)})
                groups = [picks[at : at + 2] for at in range(0, len(picks), 2)]
            else:
                picks = list(range(min(pages, IMAGE_PAGES)))
                groups = [[number] for number in picks]
            rendered = [[_page_image(document, number) for number in group] for group in groups]
        shots: list[bytes] = []
        for images in rendered:  # JPEG にするのは pdfium の錠の外で
            if (data := _jpeg(_side_by_side(images))) is None:
                return replace(found, problem="too_large_to_excerpt")
            shots.append(data)
    except (pypdfium2.PdfiumError, ValueError, OSError) as exc:
        return replace(found, details=found.details | {"error": type(exc).__name__}, problem="broken")
    shown = {"sampling": "tiled_pages", "pages_shown": [number + 1 for number in picks]} if tiled else None
    return _shots(found, shots, pages, shown)


def _image(path: Path) -> Excerpt:
    """画像のファイルの先頭 ``IMAGE_PAGES`` 枚（複数ページの TIFF・動く GIF）。開く前にファイルの大きさ、画素を
    読む前に見出しの画素数で止める。Pillow が読めない・途中で切れた画像は ``broken``（Pillow の例外の多くは
    ``OSError`` の子なので、ここで捕まえないと ``unreadable`` に化ける）。"""
    from PIL import Image, ImageOps

    found = Excerpt("image", "", False)
    if path.stat().st_size > IMAGE_FILE_MAX_BYTES:
        return replace(found, problem="too_large_to_excerpt")
    with path.open("rb") as stream:  # 開けない（権限など）は呼び出し側の unreadable
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                with Image.open(stream) as image:
                    width, height = image.size
                    pixels = {"image_pixels": width * height}
                    if width * height > IMAGE_MAX_PIXELS:
                        return replace(found, details=pixels, problem="too_large_to_excerpt")
                    frames = getattr(image, "n_frames", 1)
                    image.draft("RGB", (IMAGE_LONG_EDGE, IMAGE_LONG_EDGE))  # JPEG は読む段階から縮める
                    shots: list[bytes] = []
                    for index in range(min(frames, IMAGE_PAGES)):
                        image.seek(index)
                        if (data := _jpeg(ImageOps.exif_transpose(image))) is None:
                            return replace(found, details=pixels, problem="too_large_to_excerpt")
                        shots.append(data)
        except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
            return replace(found, details={"error": type(exc).__name__}, problem="too_large_to_excerpt")
        except (OSError, ValueError, SyntaxError, EOFError) as exc:  # UnidentifiedImageError は OSError の子
            return replace(found, details={"error": type(exc).__name__}, problem="broken")
    return _shots(found, shots, frames, pixels)


_READERS = {
    "text": _text,
    "excel": _excel,
    "powerpoint": _powerpoint,
    "word": _word,
    "pdf": _pdf,
    "email": _email,
    "outlook": _outlook,
    "zip": _zip,
    "image": _image,
}


def excerpt(path: Path, *, images: bool = False, whole: bool = False) -> Excerpt:
    """1 件の抜粋。読めない・対応しない形式なら ``problem`` に理由の名前を入れる（例外にしない）。

    ``images`` なら、文字の層が無い PDF と画像のファイルは画像を作る（#3560）。``whole`` なら、切れた抜粋の後半を
    文書の全体から取る（#3597）。"""
    kind = format_of(path.name)
    reader = _READERS.get(kind)
    if reader is None or (kind == "image" and not images):
        return Excerpt(kind, "", False, problem="unsupported_format")
    try:
        found = reader(path)
        found = _pdf_pages(path, found, tiled=whole) if images and found.problem == "no_text_layer" else found
    except OSError as exc:
        return Excerpt(kind, "", False, details={"error": type(exc).__name__}, problem="unreadable")
    except Exception as exc:  # noqa: BLE001 -- 壊れたファイルは形式ごとに例外の型が違う（zipfile・XML・openpyxl）
        return Excerpt(kind, "", False, details={"error": type(exc).__name__}, problem="broken")
    return _whole(path, found) if whole else found


# --- 全体から取る段（#3597） ---


def _sampled(found: Excerpt, sampling: str, **extra: object) -> Excerpt:
    return replace(found, details=found.details | {"sampling": sampling} | extra)


def _windows(found: Excerpt, full: str) -> Excerpt:
    """前半は先頭の抜粋、後半は ``full`` の前半より後ろに等間隔の窓 ``WINDOWS`` 個（最後の窓は末尾で終わる）。
    前半より後ろに取る物が無ければ（添付の数だけで切れた短いメールなど）、先頭の抜粋のまま。"""
    front = found.text[:HEAD_CHARS]
    rest = len(full) - len(front)
    label = len(_WINDOW_LABEL.format(100))
    size = max(0, min((MAX_CHARS - len(front)) // WINDOWS - label, rest // WINDOWS))
    if size == 0:
        return _sampled(found, "head_only")
    parts, positions = [front], []
    for index in range(WINDOWS):
        at = len(front) + (rest - size) * index // (WINDOWS - 1)
        positions.append(at * 100 // len(full))
        parts.append(_WINDOW_LABEL.format(positions[-1]) + full[at : at + size])
    return _sampled(replace(found, text="".join(parts)), "head_and_windows", positions=positions, whole_chars=len(full))


def _slides_rest(path: Path, found: Excerpt) -> Excerpt:
    """前半は先頭の抜粋、後半は ``MAX_SLIDES`` 枚より後ろのスライドの冒頭を、残りの字数を枚数で割った字数ずつ。"""
    front = found.text[:HEAD_CHARS]
    with zipfile.ZipFile(path) as archive:  # 先頭の抜粋で開けた（_open_office を通った）ファイル
        rest = _slides(archive)[MAX_SLIDES:]
        if not rest:
            return _sampled(found, "head_only")
        share = (MAX_CHARS - len(front)) // len(rest)
        parts, shown = [front], 0
        for number, name in rest:
            heading = f"\n### スライド {number}\n"
            if share < len(heading):
                break
            texts, _ = _paragraphs(archive, name, f"{_A}p", f"{_A}t")
            parts.append((heading + "\n".join(texts))[:share])
            shown += 1
    return _sampled(replace(found, text="".join(parts)), "head_and_slides", slides_shown=shown)


def _sheet_summary(sheet) -> str:  # noqa: ANN001 -- openpyxl の read_only のシート
    """シート名・行数・先頭と末尾の ``EDGE_ROWS`` 行と、先頭の行の ``MAX_COLS`` 列より右。行は流すだけで溜めない。"""
    head: list[tuple] = []
    tail: deque[tuple] = deque(maxlen=EDGE_ROWS)
    count = 0
    # stellar:debt(perf) 末尾の行と行数のために全行を流す（10 万行×20 列で約 14 秒）。upgrade: AC-8 の実測で上限を決める
    for row in sheet.iter_rows(values_only=True):
        count += 1
        (head if count <= EDGE_ROWS else tail).append(row)
    lines = [f"### シート「{sheet.title}」（{count} 行）"]
    lines += [text for row in head if (text := _row_text(row[:MAX_COLS]))]
    if count > 2 * EDGE_ROWS:
        lines.append("…")
    lines += [text for row in tail if (text := _row_text(row[:MAX_COLS]))]
    if wide := [text for row in head if (text := _row_text(row[MAX_COLS:]))]:
        lines.append(f"{MAX_COLS + 1} 列目より右: " + " / ".join(wide))
    return "\n".join(lines)


def _sheets_all(path: Path, found: Excerpt) -> Excerpt:
    """前半は先頭の抜粋、後半は全シート（``MAX_SHEET_NAMES`` まで）の要約を同じ字数ずつ。"""
    front = found.text[:HEAD_CHARS]
    with _book(path) as book:
        sheets = [_sheet_summary(sheet) for sheet in book.worksheets[:MAX_SHEET_NAMES]]
    share = (MAX_CHARS - len(front)) // max(len(sheets), 1) - 1
    text = "\n".join([front, *(sheet[:share] for sheet in sheets)])
    return _sampled(replace(found, text=text), "all_sheets", sheets_shown=len(sheets))


def _whole_text(reader: Callable[[Path, _Limits], Excerpt]) -> Callable[[Path, Excerpt], Excerpt]:
    def take(path: Path, found: Excerpt) -> Excerpt:
        full = reader(path, _FULL)
        if full.problem is not None:
            return _sampled(found, "head_only", sampling_error=full.problem)
        return _windows(found, full.text)

    return take


_WHOLE: dict[str, Callable[[Path, Excerpt], Excerpt]] = {
    "text": _whole_text(_text),
    "pdf": _whole_text(_pdf),
    "word": _whole_text(_word),
    "email": _whole_text(_email),
    "outlook": _whole_text(_outlook),
    "powerpoint": _slides_rest,
    "excel": _sheets_all,
}


def _whole(path: Path, found: Excerpt) -> Excerpt:
    """切れていなければ先頭の抜粋のまま（``same_as_head``）。切れていれば形式ごとに全体から取る。スキャン PDF の
    画像は ``_pdf_pages`` が取り方まで決める。"""
    if found.problem is not None or "sampling" in found.details:
        return found
    if not found.truncated:
        return _sampled(found, "same_as_head")
    if (take := _WHOLE.get(found.format)) is None:
        return _sampled(found, "head_only")
    try:
        return take(path, found)
    except Exception as exc:  # noqa: BLE001 -- 全体の段の失敗で先頭の抜粋を落とさない
        return _sampled(found, "head_only", sampling_error=type(exc).__name__)
