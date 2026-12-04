"""切れた抜粋の後半を文書の全体から取る段（``commands/doberman/excerpt.py``、#3597）。

ファイルは同梱の reportlab・openpyxl・python-pptx・Pillow で作る作り物。LLM は呼ばない。
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

from openpyxl import Workbook
from PIL import Image, ImageDraw
from pptx import Presentation
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from doggies.commands.doberman import data_scan, doctor, excerpt
from doggies.domain.doberman import data_tag
from tests.commands import doberman_msg

_TAIL = "TAILMARK"
_LETTER = {0x0037: "見積のご送付", 0x0C1A: "山田", 0x5D01: "yamada@example.com"}
_HEADERS = "From: yamada@example.com\nTo: sato@example.com\nSubject: report\nDate: Mon, 02 Nov 2026 10:00:00 +0900\n"


def _long(prefix: str) -> str:
    return " ".join(f"{prefix}{n}" for n in range(6_000)) + " " + _TAIL


def _pdf(path: Path, texts: list[str]) -> None:
    pdf = canvas.Canvas(str(path))
    for text in texts:
        for line in range(0, len(text), 80):
            pdf.drawString(40, 800 - line // 80 * 14, text[line : line + 80])
        pdf.showPage()
    pdf.save()


def _docx(path: Path, paragraphs: list[str]) -> None:
    body = "".join(f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>" for text in paragraphs)
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body}</w:body></w:document>"
    )
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("word/document.xml", xml)


def _eml(path: Path, body: str) -> None:
    path.write_bytes(f"{_HEADERS}MIME-Version: 1.0\nContent-Type: text/plain; charset=utf-8\n\n{body}".encode())


def _deck(path: Path, slides: int) -> None:
    deck = Presentation()
    for number in range(1, slides + 1):
        heading = deck.slides.add_slide(deck.slide_layouts[1]).shapes.title
        assert heading is not None
        heading.text = f"slide-word-{number}"
    deck.save(str(path))


def _sheets(path: Path, sheets: int, rows: int, cols: int = 3) -> None:
    book = Workbook()
    for index in range(sheets):
        sheet = book.worksheets[0] if index == 0 else book.create_sheet()
        sheet.title = f"sheet{index}"
        for row in range(rows):
            first = {0: f"head-{index}", rows - 1: f"tail-{index}"}.get(row, f"r{row}")
            sheet.append([first] + [f"r{row}"] * (cols - 1))
    book.save(path)


def _scan(path: Path, pages: int) -> None:
    pdf = canvas.Canvas(str(path))
    for _ in range(pages):
        image = Image.new("RGB", (1200, 1700), "white")
        ImageDraw.Draw(image).rectangle((100, 100, 1100, 200), fill="black")
        pdf.drawImage(ImageReader(image), 0, 0, width=595, height=842)
        pdf.showPage()
    pdf.save()


def _short_files(tmp_path: Path) -> list[Path]:
    (tmp_path / "a.txt").write_text("短いメモ", encoding="utf-8")
    (tmp_path / "a.csv").write_text("顧客,売上\nA,1\n", encoding="utf-8")
    _pdf(tmp_path / "a.pdf", ["market report " * 10])
    _docx(tmp_path / "a.docx", ["提案書", "背景"])
    _eml(tmp_path / "a.eml", "短い本文")
    (tmp_path / "a.msg").write_bytes(doberman_msg.message(_LETTER | {0x1000: "短い本文"}))
    _deck(tmp_path / "a.pptx", 3)
    _sheets(tmp_path / "a.xlsx", 2, excerpt.MAX_ROWS, excerpt.MAX_COLS)  # 上限ちょうどは切れていない
    _scan(tmp_path / "scan.pdf", 2)
    return sorted(tmp_path.iterdir())


def test_ac1_an_excerpt_that_is_not_cut_stays_the_same(tmp_path):
    for path in _short_files(tmp_path):
        head = excerpt.excerpt(path, images=True)
        found = excerpt.excerpt(path, images=True, whole=True)
        assert not head.truncated and head.problem is None, path.name
        assert (found.text, found.truncated, found.images) == (head.text, head.truncated, head.images), path.name
        assert found.details == head.details | {"sampling": "same_as_head"}, path.name


def _long_files(tmp_path: Path) -> list[Path]:
    (tmp_path / "a.txt").write_text(_long("word"), encoding="utf-8")
    (tmp_path / "a.csv").write_text("\n".join(f"row{n},{n}" for n in range(6_000)) + f"\n{_TAIL},0", encoding="utf-8")
    _pdf(tmp_path / "a.pdf", [f"page {page} " + "market report " * 30 for page in range(40)] + [f"end {_TAIL}"])
    _docx(tmp_path / "a.docx", [f"paragraph {n}" for n in range(3_000)] + [_TAIL])
    _eml(tmp_path / "a.eml", _long("mail"))
    (tmp_path / "a.msg").write_bytes(doberman_msg.message(_LETTER | {0x1000: _long("msg")}))
    return sorted(tmp_path.iterdir())


def test_ac2_a_long_document_gets_the_head_and_six_windows(tmp_path):
    for path in _long_files(tmp_path):
        head = excerpt.excerpt(path)
        found = excerpt.excerpt(path, images=True, whole=True)
        assert head.truncated and found.truncated and found.problem is None, path.name
        assert len(found.text) <= excerpt.MAX_CHARS, path.name
        assert found.text.startswith(head.text[: excerpt.HEAD_CHARS]), path.name
        assert found.text.count("\n### 全体の ") == excerpt.WINDOWS, path.name
        assert _TAIL in found.text.rsplit("\n### 全体の ", 1)[1], path.name  # 最後の窓は末尾で終わる
        positions = found.details["positions"]
        assert found.details["sampling"] == "head_and_windows" and len(positions) == excerpt.WINDOWS, path.name
        assert positions == sorted(positions) and positions[-1] >= 90, path.name
        assert found.details["whole_chars"] > len(found.text), path.name
        assert data_tag.basis_of(found.problem, found.truncated) == "partial"


def test_ac3_slides_after_the_limit_all_appear(tmp_path):
    _deck(tmp_path / "a.pptx", 30)
    found = excerpt.excerpt(tmp_path / "a.pptx", whole=True)
    assert found.truncated and found.details | {"sampling": "head_and_slides", "slides_shown": 10} == found.details
    for number in range(1, 31):
        assert f"### スライド {number}\nslide-word-{number}" in found.text
    assert len(found.text) <= excerpt.MAX_CHARS


def test_ac4_every_sheet_gives_its_head_and_tail_rows(tmp_path):
    _sheets(tmp_path / "a.xlsx", 8, 10)
    found = excerpt.excerpt(tmp_path / "a.xlsx", whole=True)
    assert found.truncated and found.details | {"sampling": "all_sheets", "sheets_shown": 8} == found.details
    for index in range(8):
        assert f"### シート「sheet{index}」（10 行）\nhead-{index}" in found.text
        assert f"tail-{index}" in found.text
    assert len(found.text) <= excerpt.MAX_CHARS


def test_ac4_a_long_and_wide_sheet_is_truncated_and_partial(tmp_path):
    _sheets(tmp_path / "a.xlsx", 1, 40, 30)
    book_path = tmp_path / "a.xlsx"
    head = excerpt.excerpt(book_path)
    assert head.truncated and data_tag.basis_of(head.problem, head.truncated) == "partial"
    assert "tail-0" not in head.text
    found = excerpt.excerpt(book_path, whole=True)
    assert "（40 行）" in found.text and "tail-0" in found.text
    assert f"{excerpt.MAX_COLS + 1} 列目より右: r0" in found.text
    _sheets(tmp_path / "b.xlsx", 1, excerpt.MAX_ROWS, excerpt.MAX_COLS + 1)  # 列だけが上限を超える
    assert excerpt.excerpt(tmp_path / "b.xlsx").truncated


def test_ac5_a_ten_page_scan_shows_four_pages_in_two_images(tmp_path):
    _scan(tmp_path / "scan.pdf", 10)
    found = excerpt.excerpt(tmp_path / "scan.pdf", images=True, whole=True)
    assert found.problem is None and found.truncated and len(found.images) == excerpt.IMAGE_PAGES
    assert found.details | {"sampling": "tiled_pages", "pages_shown": [1, 3, 6, 8]} == found.details
    for data in found.images:
        image = Image.open(io.BytesIO(data))
        assert image.format == "JPEG" and len(data) <= excerpt.IMAGE_MAX_BYTES
        assert max(image.size) <= excerpt.IMAGE_LONG_EDGE and image.width > image.height  # 2 ページを横に並べた
    assert found.details["images"] == 2 and found.details["image_bytes"] == sum(map(len, found.images))


def _project(tmp_path: Path, name: str, text: str) -> Path:
    folder = tmp_path / data_scan.DATA_RELDIR
    folder.mkdir()
    (folder / name).write_text(text, encoding="utf-8")
    return tmp_path


def test_ac6_the_sampling_and_positions_are_logged_and_read_by_the_doctor(tmp_path):
    project = _project(tmp_path, "a.txt", _long("word"))
    _, fields = data_scan._excerpt(project, "a.txt", "ask")
    entry = doctor._vocabulary_entry("data_tag_excerpted", fields)
    assert entry["purpose"] == "ask" and entry["sampling"] == "head_and_windows"
    assert entry["positions"] == fields["positions"] and len(entry["positions"]) == excerpt.WINDOWS
    assert entry["whole_chars"] == fields["whole_chars"]
    _, fields = data_scan._excerpt(project, "a.txt", "basis")  # 根拠を決めるだけの抜粋は全体を読まない
    assert fields["purpose"] == "basis" and "sampling" not in fields and fields["truncated"]


def test_a_failed_whole_step_keeps_the_head_and_the_doctor_reads_why(tmp_path, monkeypatch):
    project = _project(tmp_path, "a.txt", _long("word"))

    def fail(path: Path, found: excerpt.Excerpt) -> excerpt.Excerpt:
        raise MemoryError

    monkeypatch.setitem(excerpt._WHOLE, "text", fail)
    found, fields = data_scan._excerpt(project, "a.txt", "ask")
    assert found.text == excerpt.excerpt(project / data_scan.DATA_RELDIR / "a.txt").text and found.truncated
    entry = doctor._vocabulary_entry("data_tag_excerpted", fields)
    assert (entry["sampling"], entry["sampling_error"], entry["outcome"]) == ("head_only", "MemoryError", "ok")


def test_a_mail_cut_only_by_its_attachments_stays_the_head(tmp_path, monkeypatch):
    """本文は短く、添付の数だけで切れたメール: 前半より後ろに取る物が無いので、空の窓を付けない。"""
    monkeypatch.setattr(excerpt, "MAX_ATTACHMENTS", 1)
    attachments = tuple(doberman_msg.Attachment(f"{n}.txt", b"x") for n in range(3))
    (tmp_path / "a.msg").write_bytes(doberman_msg.message(_LETTER | {0x1000: "短い本文"}, attachments=attachments))
    head = excerpt.excerpt(tmp_path / "a.msg")
    found = excerpt.excerpt(tmp_path / "a.msg", whole=True)
    assert head.truncated and (found.text, found.truncated) == (head.text, True)
    assert found.details == head.details | {"sampling": "head_only"} and "### 全体の" not in found.text


def test_a_format_without_a_whole_step_stays_the_head(tmp_path, monkeypatch):
    monkeypatch.setattr(excerpt, "ZIP_MAX_NAMES", 1)
    with zipfile.ZipFile(tmp_path / "a.zip", "w") as archive:
        archive.writestr("a.txt", "a")
        archive.writestr("b.txt", "b")
    found = excerpt.excerpt(tmp_path / "a.zip", whole=True)
    assert found.truncated and found.details["sampling"] == "head_only"
    assert found.text == excerpt.excerpt(tmp_path / "a.zip").text
