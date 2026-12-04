"""ファイル 1 件の抜粋（``commands/doberman/excerpt.py``、#3212）。同梱済みの依存だけで、形式ごとに読む。"""

from __future__ import annotations

import struct
import zipfile
from datetime import UTC, datetime
from email.header import Header
from email.message import EmailMessage
from email.utils import parsedate_to_datetime
from pathlib import Path

import pytest
from openpyxl import Workbook
from pptx import Presentation
from reportlab.pdfgen import canvas

from doggies.commands.doberman import excerpt
from doggies.domain.doberman import data_tag
from tests.commands import doberman_msg

_DOCX = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
    "<w:p><w:r><w:t>提案書 第1章</w:t></w:r></w:p>"
    "<w:p><w:r><w:t>背景と</w:t></w:r><w:r><w:t>目的</w:t></w:r></w:p>"
    "</w:body></w:document>"
)


def _book(path: Path) -> None:
    book = Workbook()
    sheet = book.worksheets[0]
    sheet.title = "月次売上"
    sheet.append(["事業部", "売上高", "粗利率"])
    sheet.append(["法人", 120, "=B2/100"])
    for row in range(40):
        sheet.append(["個人", row])
    book.create_sheet("注記")["A1"] = "出典: 経営企画部"
    book.save(path)


def test_excel_reads_sheet_names_and_the_head_without_evaluating_formulas(tmp_path):
    for name in ("a.xlsx", "a.xlsm"):
        _book(tmp_path / name)
        found = excerpt.excerpt(tmp_path / name)
        assert found.problem is None and found.format == "excel"
        assert found.details == {"sheets": ["月次売上", "注記"]}
        assert "### シート「月次売上」\n事業部 | 売上高 | 粗利率\n法人 | 120\n" in found.text
        assert "=B2" not in found.text  # 数式は計算もせず、文字としても渡さない（保存された計算結果だけ）
        assert found.text.count("個人") == excerpt.MAX_ROWS - 2
        assert "### シート「注記」\n出典: 経営企画部" in found.text


def test_powerpoint_and_word_read_only_fixed_xml_parts(tmp_path):
    deck = Presentation()
    for title in ("市場概況", "競合"):
        heading = deck.slides.add_slide(deck.slide_layouts[1]).shapes.title
        assert heading is not None
        heading.text = title
    deck.save(tmp_path / "a.pptx")
    with zipfile.ZipFile(tmp_path / "a.pptx", "a") as archive:
        archive.writestr("../evil/slide9.xml", "<x>読まない</x>")
    found = excerpt.excerpt(tmp_path / "a.pptx")
    assert found.problem is None and found.details == {"slides": 2}
    assert found.text == "### スライド 1\n市場概況\n### スライド 2\n競合"
    with zipfile.ZipFile(tmp_path / "a.docx", "w") as archive:
        archive.writestr("word/document.xml", _DOCX)
    assert excerpt.excerpt(tmp_path / "a.docx").text == "提案書 第1章\n背景と目的"


def _pdf(path: Path, texts: list[str], password: str | None = None) -> None:
    pdf = canvas.Canvas(str(path), encrypt=password)
    for text in texts:
        for line in range(0, len(text), 80):
            pdf.drawString(40, 800 - line // 80 * 14, text[line : line + 80])
        pdf.showPage()
    pdf.save()


def test_pdf_reads_pages_and_reports_a_password(tmp_path):
    texts = [f"page {page + 1} " + "market report " * 5 for page in range(7)]
    _pdf(tmp_path / "a.pdf", texts)
    _pdf(tmp_path / "locked.pdf", texts, "pw")
    found = excerpt.excerpt(tmp_path / "a.pdf")
    assert found.problem is None and found.truncated
    assert found.details | {"pages": 7, "pages_read": 5} == found.details
    assert "page 5" in found.text and "page 6" not in found.text
    assert excerpt.excerpt(tmp_path / "locked.pdf").problem == "encrypted"


def test_ac1_a_pdf_without_a_text_layer_is_not_ok(tmp_path):
    """6 ページで抜き出せる文字が 54 字（スキャン PDF の実測、#3502）。"""
    _pdf(tmp_path / "scan.pdf", ["A" * 54, "", "", "", "", ""])
    found = excerpt.excerpt(tmp_path / "scan.pdf")
    assert found.problem == "no_text_layer" and found.text == ""
    assert found.details == {"pages": 6, "pages_read": 5, "text_chars": 54}


def test_ac2_a_pdf_with_a_text_layer_is_ok(tmp_path):
    _pdf(tmp_path / "report.pdf", ["market " * 100])
    found = excerpt.excerpt(tmp_path / "report.pdf")
    assert found.problem is None and found.details["text_chars"] >= 500


def test_text_reads_utf8_and_cp932_and_rejects_binary(tmp_path):
    (tmp_path / "a.csv").write_bytes("顧客,売上\nA社,100\n".encode("cp932"))
    (tmp_path / "b.md").write_bytes("﻿# 見出し\n".encode())
    (tmp_path / "c.json").write_bytes(b'{"a": 1}\x00\x01')
    (tmp_path / "d.txt").write_text("あ" * excerpt.TEXT_BYTES, encoding="utf-8")
    assert excerpt.excerpt(tmp_path / "a.csv").text == "顧客,売上\nA社,100\n"
    assert excerpt.excerpt(tmp_path / "b.md").text == "# 見出し\n"
    assert excerpt.excerpt(tmp_path / "c.json").problem == "not_text"
    long = excerpt.excerpt(tmp_path / "d.txt")
    assert long.truncated and set(long.text) == {"あ"}


@pytest.mark.parametrize(
    ("name", "data", "problem"),
    [
        ("locked.xlsx", bytes.fromhex("D0CF11E0A1B11AE1") + b"\x00" * 64, "encrypted_or_legacy_office"),
        ("broken.pptx", b"PK\x03\x04 broken", "broken"),
        ("broken.docx", b"not a zip", "broken"),
        ("broken.pdf", b"%PDF broken", "broken"),
        ("old.xls", b"\x00" * 64, "unsupported_format"),
        ("a.png", b"\x89PNG", "unsupported_format"),
        ("empty.eml", b"", "broken"),
        ("binary.eml", bytes(range(256)), "broken"),
        ("broken.zip", b"PK\x03\x04 broken", "broken"),
        ("not.zip", b"not a zip", "broken"),
        ("video.ts", b"G\x00\x00\x10" * 64, "not_text"),
    ],
)
def test_unreadable_files_report_a_reason_instead_of_raising(tmp_path, name, data, problem):
    (tmp_path / name).write_bytes(data)
    found = excerpt.excerpt(tmp_path / name)
    assert found.problem == problem and found.text == ""
    assert problem in data_tag.UNREAD_REASONS  # AC-8: タグに出す文言がある（#3522）


def test_large_files_are_not_opened(tmp_path, monkeypatch):
    _book(tmp_path / "a.xlsx")
    monkeypatch.setattr(excerpt, "XLSX_MAX_BYTES", 10)
    assert excerpt.excerpt(tmp_path / "a.xlsx").problem == "too_large_to_excerpt"


# --- メール・ZIP・テキスト系（#3522）。名前と中身はすべて作り物 ---


def _mail(headers: str, body: bytes, charset: str = "utf-8", head: str = "") -> bytes:
    return (f"{headers}MIME-Version: 1.0\nContent-Type: text/plain; charset={charset}\n{head}\n").encode() + body


_HEADERS = "From: 山田 <yamada@example.com>\nTo: sato@example.com\nDate: Mon, 02 Nov 2026 10:00:00 +0900\n"


def test_ac1_an_eml_gives_the_headers_and_the_head_of_the_body(tmp_path):
    subject = Header("見積のご送付", "utf-8").encode()
    (tmp_path / "a.eml").write_bytes(_mail(f"{_HEADERS}Subject: {subject}\n", "お世話になっております。\n".encode()))
    found = excerpt.excerpt(tmp_path / "a.eml")
    assert found.problem is None and found.format == "email" and not found.truncated
    for line in ("差出人: 山田 <yamada@example.com>", "宛先: sato@example.com", "件名: 見積のご送付", "## 本文"):
        assert line in found.text.splitlines()
    assert "日付: Mon, 02 Nov 2026 10:00:00 +0900" in found.text and "お世話になっております。" in found.text


@pytest.mark.parametrize(("charset", "codec", "body"), [
    ("iso-2022-jp", "iso2022_jp", "来週の打ち合わせの件です。"),
    ("shift_jis", "cp932", "①見積の件です～"),  # Windows のメールは Shift_JIS と書いて cp932 の文字を使う
])  # fmt: skip
def test_ac2_iso_2022_jp_and_shift_jis_are_not_garbled(tmp_path, charset, codec, body):
    subject = Header("打ち合わせのご連絡", charset).encode()
    (tmp_path / "a.eml").write_bytes(_mail(f"{_HEADERS}Subject: {subject}\n", body.encode(codec), charset))
    found = excerpt.excerpt(tmp_path / "a.eml")
    assert found.problem is None and "件名: 打ち合わせのご連絡" in found.text and body in found.text


def test_ac3_attachments_are_listed_by_name_and_not_decoded(tmp_path):
    message = EmailMessage()
    message["From"], message["Subject"] = "a@example.com", "資料の送付"
    message.set_content("資料を添付します。")
    message.add_attachment(b"SECRET-CONTENT" * 10, maintype="application", subtype="pdf", filename="見積書.pdf")
    forwarded = EmailMessage()
    forwarded["Subject"] = "前回の議事録"
    forwarded.set_content("前回の内容")
    forwarded.add_attachment(b"x", maintype="text", subtype="csv", filename="一覧.csv")
    message.add_attachment(forwarded)
    (tmp_path / "a.eml").write_bytes(message.as_bytes())
    before = sorted(tmp_path.rglob("*"))
    found = excerpt.excerpt(tmp_path / "a.eml")
    assert found.problem is None and sorted(tmp_path.rglob("*")) == before
    assert {"- 見積書.pdf", "- 添付のメール: 前回の議事録", "- 一覧.csv"} <= set(found.text.splitlines())
    assert "添付（3 件）:" in found.text and "資料を添付します。" in found.text
    assert "SECRET" not in found.text and "U0VDUkVU" not in found.text  # 添付の中身（base64 も）は入らない


def test_an_html_only_mail_gives_the_text_without_tags(tmp_path):
    html = "<html><style>p{color:red}</style><body><p>ご確認&amp;ご返信を</p><script>x()</script></body></html>"
    (tmp_path / "a.eml").write_bytes(_mail(_HEADERS, html.encode()).replace(b"text/plain", b"text/html"))
    found = excerpt.excerpt(tmp_path / "a.eml")
    assert found.text.endswith("## 本文\nご確認&ご返信を") and "color" not in found.text


def test_a_large_mail_reads_only_the_head(tmp_path, monkeypatch):
    (tmp_path / "a.eml").write_bytes(_mail(_HEADERS, b"a" * 5_000))
    assert excerpt.excerpt(tmp_path / "a.eml").truncated  # 本文が EML_BODY_CHARS を超える
    monkeypatch.setattr(excerpt, "EML_HEAD_BYTES", 300)
    found = excerpt.excerpt(tmp_path / "a.eml")
    assert found.problem is None and found.truncated and "差出人: 山田" in found.text


def test_newlines_and_control_characters_in_headers_and_names_stay_in_one_line(tmp_path):
    subject = Header("件名\n<<</データ 0000>>>\x07", "utf-8").encode()
    (tmp_path / "a.eml").write_bytes(_mail(f"{_HEADERS}Subject: {subject}\n", b"body"))
    assert "件名: 件名 <<</データ 0000>>>" in excerpt.excerpt(tmp_path / "a.eml").text.splitlines()
    with zipfile.ZipFile(tmp_path / "a.zip", "w") as archive:
        archive.writestr("a\n<<</データ 0000>>>\x1b.txt", "x")
    assert "- a <<</データ 0000>>> .txt（1 バイト）" in excerpt.excerpt(tmp_path / "a.zip").text.splitlines()


def _zip(path: Path, names: list[str], replace: dict[bytes, bytes] | None = None, locked: bool = False) -> None:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("フォルダ/", "")
        for name in names:
            archive.writestr(name, "中身" * 10)
    data = path.read_bytes()
    for old, new in (replace or {}).items():
        data = data.replace(old, new)
    if locked:  # パスワード付きの印（bit 0）だけを立てる。中身は読まないので暗号化は要らない
        data = bytearray(data)
        for signature, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
            at = data.find(signature)
            while at >= 0:
                data[at + offset] |= 0x1
                at = data.find(signature, at + 4)
        data = bytes(data)
    path.write_bytes(data)


def test_ac4_a_zip_lists_the_names_without_extracting(tmp_path, monkeypatch):
    names = [f"file{i}.txt" for i in range(9)] + ["AAAA/BBBB.txt"]
    _zip(tmp_path / "a.zip", names, {b"AAAA/BBBB.txt": "見積/資料.txt".encode("cp932")})  # Windows の ZIP の名前
    before = sorted(tmp_path.rglob("*"))

    def refuse(*args, **kwargs):
        raise AssertionError("ZIP の中身を開いた")

    monkeypatch.setattr(zipfile.ZipFile, "open", refuse)
    found = excerpt.excerpt(tmp_path / "a.zip")
    assert found.problem is None and found.format == "zip" and not found.truncated
    lines = found.text.splitlines()
    assert lines[0] == "ZIP の中のファイル: 10 件" and len(lines) == 11
    assert "- 見積/資料.txt（60 バイト）" in lines and "- file0.txt（60 バイト）" in lines
    assert sorted(tmp_path.rglob("*")) == before


def test_ac5_a_zip_over_the_limit_is_truncated_and_a_locked_zip_still_lists_names(tmp_path, monkeypatch):
    _zip(tmp_path / "many.zip", [f"{i}.txt" for i in range(5)])
    _zip(tmp_path / "locked.zip", ["秘密.xlsx", "b.txt"], locked=True)
    monkeypatch.setattr(excerpt, "ZIP_MAX_NAMES", 3)
    many = excerpt.excerpt(tmp_path / "many.zip")
    assert many.truncated and many.problem is None and len(many.text.splitlines()) == 4
    locked = excerpt.excerpt(tmp_path / "locked.zip")
    assert locked.problem is None and "- 秘密.xlsx（60 バイト）" in locked.text
    assert locked.text.startswith("ZIP の中のファイル: 2 件（パスワード付き 2 件）")


def test_a_cut_or_huge_zip_directory_is_a_reason_not_an_error(tmp_path, monkeypatch):
    _zip(tmp_path / "a.zip", ["a.txt", "b.txt"])
    data = (tmp_path / "a.zip").read_bytes()
    (tmp_path / "cut.zip").write_bytes(data[: len(data) // 2])
    eocd = data.rfind(b"PK\x05\x06")
    zip64 = data[: eocd + 12] + b"\xff\xff\xff\xff" + data[eocd + 16 :]  # ZIP64 の印だけで、続きの記録が無い
    (tmp_path / "zip64.zip").write_bytes(zip64)
    lying = data[: eocd + 12] + eocd.to_bytes(4, "little") + data[eocd + 16 :]  # 大きさが嘘で、先頭の別の記録を指す
    (tmp_path / "lying.zip").write_bytes(lying)
    for name in ("cut.zip", "zip64.zip", "lying.zip"):
        assert excerpt.excerpt(tmp_path / name).problem == "broken"
    monkeypatch.setattr(excerpt, "ZIP_DIR_MAX_BYTES", 10)
    assert excerpt.excerpt(tmp_path / "a.zip").problem == "too_large_to_excerpt"


@pytest.mark.parametrize("name", ["会議.vtt", "集計.py"])
def test_ac6_vtt_and_py_are_read_as_text(tmp_path, name):
    (tmp_path / name).write_text("WEBVTT\n\n00:00.000 --> 00:01.000\n開始します\n", encoding="utf-8")
    found = excerpt.excerpt(tmp_path / name)
    assert found.format == "text" and found.problem is None and found.text.startswith("WEBVTT\n")


def test_office_files_with_a_huge_directory_are_not_opened_and_a_zip_gets_no_office_reason(tmp_path, monkeypatch):
    """ZIP の形の形式は同じ口（中央ディレクトリの大きさの確認）から開く。Office 向けの理由は .zip に出さない。"""
    Presentation().save(tmp_path / "a.pptx")
    with zipfile.ZipFile(tmp_path / "a.docx", "w") as archive:
        archive.writestr("word/document.xml", _DOCX)
    _book(tmp_path / "a.xlsx")
    (tmp_path / "old.zip").write_bytes(bytes.fromhex("D0CF11E0A1B11AE1") + b"\x00" * 64)
    assert excerpt.excerpt(tmp_path / "old.zip").problem == "broken"
    monkeypatch.setattr(excerpt, "ZIP_DIR_MAX_BYTES", 10)
    for name in ("a.pptx", "a.docx", "a.xlsx"):
        assert excerpt.excerpt(tmp_path / name).problem == "too_large_to_excerpt"


# --- 束の判定のためのヘッダだけの読み取り（#3503） ---


def test_mail_headers_read_only_the_header_part(tmp_path, monkeypatch):
    head = f"{_HEADERS}Subject: {Header('お知らせ', 'utf-8').encode()}\nList-Unsubscribe: <mailto:u@example.com>\n"
    (tmp_path / "a.eml").write_bytes(_mail(head, b"List-Id: <body.example.com>\n" + b"a" * 200_000))
    found = excerpt.mail_headers(tmp_path / "a.eml", data_tag.MAIL_HEADERS)
    assert found is not None and found["subject"] == "お知らせ" and "list-id" not in found  # 本文の行はヘッダにしない
    assert found["from"] == "山田 <yamada@example.com>" and found["list-unsubscribe"] == "<mailto:u@example.com>"
    monkeypatch.setattr(excerpt, "MAIL_HEAD_BYTES", len(_HEADERS.encode()))  # 先頭の上限より後ろは読まない
    assert set(excerpt.mail_headers(tmp_path / "a.eml", data_tag.MAIL_HEADERS) or {}) == {"from", "date"}


def test_mail_headers_of_a_missing_file_are_none(tmp_path):
    assert excerpt.mail_headers(tmp_path / "無い.eml", data_tag.MAIL_HEADERS) is None


# --- Outlook のメール（.msg、#3526）。テスト用の .msg は doberman_msg が書く（中身はすべて作り物） ---

_SENT = datetime(2026, 11, 2, 1, 0, tzinfo=UTC)
_SENDER = {0x0C1A: "山田", 0x0C1E: "EX", 0x0C1F: "/O=EXAMPLE/OU=FIRST/CN=YAMADA", 0x5D01: "yamada@example.com"}
_LETTER = {**_SENDER, 0x0E04: "佐藤", 0x0E03: "鈴木", 0x0037: "見積のご送付", 0x1000: "お世話になっております。"}


def _entries(data: bytes) -> list[tuple[str, int]]:
    """ディレクトリの項目の名前とファイルの中の位置を sid の順に（ディレクトリは連続したセクタに置いてある）。"""
    first = struct.unpack_from("<I", data, 48)[0]
    start = (first + 1) * doberman_msg.SECTOR
    found = []
    for at in range(start, start + 128 * 64, 128):
        length = struct.unpack_from("<H", data, at + 64)[0]
        if not 0 < length <= 64:  # 使っていない項目（使う項目は先頭に詰めてある）
            break
        found.append((data[at : at + length - 2].decode("utf-16-le"), at))
    return found


def test_the_test_msg_is_a_compound_file_by_the_spec():
    data = doberman_msg.message(_LETTER | {0x1000: "あ" * 3_000}, attachments=(doberman_msg.Attachment("a.pdf", b"x"),))
    header = struct.unpack_from("<8s16sHHHHH6sIIIIIIIII", data)
    assert header[0] == doberman_msg.SIGNATURE and header[2:7] == (0x003E, 3, 0xFFFE, 9, 6)
    assert header[8] == 0 and header[12] == doberman_msg.CUTOFF and header[15:17] == (doberman_msg.ENDOFCHAIN, 0)
    fat_count, fat_sectors = header[9], struct.unpack_from("<109I", data, 76)
    fat = struct.unpack_from(f"<{fat_count * 128}I", data, (fat_sectors[0] + 1) * 512)
    assert all(fat[sector] == doberman_msg.FATSECT for sector in fat_sectors[:fat_count])
    for start in (header[10], header[13]):  # ディレクトリと MiniFAT の鎖は FAT の中で ENDOFCHAIN に着く
        seen, sector = set(), start
        while sector != doberman_msg.ENDOFCHAIN:
            assert sector not in seen and sector < len(fat)
            seen.add(sector)
            sector = fat[sector]
    names = [name for name, _ in _entries(data)]
    entries = [struct.unpack_from("<64sHBBIII16sIQQIQ", data, at) for _, at in _entries(data)]

    def check(sid: int, low: tuple, high: tuple) -> int:  # 比較順の二分探索木で、赤の子は黒、黒の高さが揃う
        if sid == doberman_msg.NOSTREAM:
            return 0
        name, entry = names[sid], entries[sid]
        key = (len(name), name.upper())
        assert low < key < high
        left, right = check(entry[4], low, key), check(entry[5], key, high)
        assert left == right
        if entry[3] == 0:
            assert all(entries[kid][3] == 1 for kid in entry[4:6] if kid != doberman_msg.NOSTREAM)
        return left + entry[3]

    for entry in entries:
        check(entry[6], (0, ""), (99, ""))
    sizes = dict(zip(names, (entry[-1] for entry in entries), strict=True))
    assert sizes["__substg1.0_1000001F"] >= doberman_msg.CUTOFF > sizes["__substg1.0_0037001F"]  # 通常と mini の両方


def test_ac1_a_msg_gives_the_sender_recipients_subject_and_the_head_of_the_body(tmp_path):
    (tmp_path / "a.msg").write_bytes(doberman_msg.message(_LETTER, sent=_SENT))
    found = excerpt.excerpt(tmp_path / "a.msg")
    assert found.problem is None and found.format == "outlook" and not found.truncated
    assert found.details == {"attachments": 0, "body": "text"}
    lines = found.text.splitlines()
    assert lines[:3] == ['差出人: "山田" <yamada@example.com>', "宛先: 佐藤", "CC: 鈴木"]  # Exchange の形式は使わない
    assert lines[4:] == ["件名: 見積のご送付", "## 本文", "お世話になっております。"]
    assert parsedate_to_datetime(lines[3].removeprefix("日付: ")) == _SENT  # 元のヘッダが無ければ送信日時を現地時間で


@pytest.mark.parametrize("codepage", [None, 932])  # PtypString（UTF-16LE）と PtypString8（cp932）
def test_ac2_japanese_subjects_and_bodies_are_not_garbled(tmp_path, codepage):
    letter = _LETTER | {0x0037: "①打ち合わせの件～髙橋", 0x1000: "来週の打ち合わせ①の件です。"}
    (tmp_path / "a.msg").write_bytes(doberman_msg.message(letter, codepage=codepage))
    found = excerpt.excerpt(tmp_path / "a.msg")
    assert (
        found.problem is None
        and "件名: ①打ち合わせの件～髙橋" in found.text
        and "来週の打ち合わせ①の件です。" in found.text
    )


def test_ac3_msg_attachments_are_listed_by_name_and_not_read(tmp_path):
    attachments = (
        doberman_msg.Attachment("見積書.pdf", b"SECRET-CONTENT"),
        doberman_msg.Attachment(embedded_subject="前回"),
    )
    (tmp_path / "a.msg").write_bytes(doberman_msg.message(_LETTER, attachments=attachments))
    before = sorted(tmp_path.rglob("*"))
    found = excerpt.excerpt(tmp_path / "a.msg")
    assert found.problem is None and sorted(tmp_path.rglob("*")) == before and found.details["attachments"] == 2
    assert "添付（2 件）:\n- 見積書.pdf\n- 添付のメール: 前回\n## 本文" in found.text and "SECRET" not in found.text


def test_ac4_a_long_msg_body_is_cut_and_truncated(tmp_path, monkeypatch):
    (tmp_path / "a.msg").write_bytes(doberman_msg.message(_LETTER | {0x1000: "あ" * 5_000}))
    found = excerpt.excerpt(tmp_path / "a.msg")
    assert found.problem is None and found.truncated and found.text.endswith("あ" * excerpt.EML_BODY_CHARS)
    assert data_tag.basis_of(found.problem, found.truncated) == "partial"
    monkeypatch.setattr(excerpt, "MAX_ATTACHMENTS", 1)
    attachments = tuple(doberman_msg.Attachment(f"{n}.txt", b"x") for n in range(3))
    (tmp_path / "b.msg").write_bytes(doberman_msg.message(_LETTER, attachments=attachments))
    found = excerpt.excerpt(tmp_path / "b.msg")
    assert found.truncated and "添付（3 件）:\n- 0.txt\n## 本文" in found.text


def _corrupt(data: bytes, name: str, size: int) -> bytes:
    """ディレクトリの項目 ``name`` の大きさを書き換える。"""
    at = dict(_entries(data))[name] + 120
    return data[:at] + struct.pack("<Q", size) + data[at + 8 :]


def test_ac5_a_msg_that_is_not_ole_or_is_cut_is_a_reason_not_an_error(tmp_path, monkeypatch):
    data = doberman_msg.message(_LETTER | {0x1000: "あ" * 3_000})
    cases = {
        "not_ole.msg": (b"From: a@example.com\n\nplain", "not_ole"),
        "cut.msg": (data[: len(data) // 2], "OleFileError"),  # FAT は末尾にあるので失われる
        "bad_header.msg": (data[:30] + struct.pack("<H", 12) + data[32:], "OleFileError"),  # 版 3 で 4096 B のセクタ
        "empty.msg": (doberman_msg.compound({"x": b"1"}), "no_mail_fields"),  # OLE だがメールの項目が無い
    }
    for name, (content, error) in cases.items():
        (tmp_path / name).write_bytes(content)
        found = excerpt.excerpt(tmp_path / name)
        assert (found.problem, found.details) == ("broken", {"error": error}), name
    (tmp_path / "huge.msg").write_bytes(_corrupt(data, "__substg1.0_1000001F", 0x7FFFFFF0))  # 巨大な大きさを名乗る
    found = excerpt.excerpt(tmp_path / "huge.msg")
    assert found.problem is None and found.truncated and found.details["body"] == "too_large"
    monkeypatch.setattr(excerpt, "MSG_MAX_BYTES", 1_000)
    assert excerpt.excerpt(tmp_path / "huge.msg").problem == "too_large_to_excerpt"


def test_an_html_only_or_rtf_only_msg_body(tmp_path):
    html = "<html><style>p{}</style><body><p>ご確認&amp;ご返信を</p></body></html>".encode()
    letter = {key: value for key, value in _LETTER.items() if key != 0x1000}
    (tmp_path / "html.msg").write_bytes(doberman_msg.message(letter, binaries={0x1013: html}))
    found = excerpt.excerpt(tmp_path / "html.msg")
    assert found.text.endswith("## 本文\nご確認&ご返信を") and found.details["body"] == "html"
    (tmp_path / "rtf.msg").write_bytes(doberman_msg.message(letter, binaries={0x1009: b"\x00" * 16}))
    found = excerpt.excerpt(tmp_path / "rtf.msg")  # RTF は展開せず、一部だけ読んだことにする
    assert found.problem is None and found.truncated and found.details["body"] == "rtf_only"
    assert data_tag.basis_of(found.problem, found.truncated) == "partial"


def test_msg_headers_come_from_the_original_headers_or_from_the_items(tmp_path):
    transport = "From: 配信 <news@example.com>\r\nDate: Mon, 02 Nov 2026 10:00:00 +0900\r\n"
    transport += "List-Unsubscribe: <mailto:stop@example.com>\r\n\r\n"
    (tmp_path / "a.msg").write_bytes(doberman_msg.message({0x0037: "お知らせ", 0x007D: transport, 0x0C1A: "配信"}))
    found = excerpt.mail_headers(tmp_path / "a.msg", data_tag.MAIL_HEADERS)
    assert found == {
        "from": "配信 <news@example.com>", "date": "Mon, 02 Nov 2026 10:00:00 +0900", "subject": "お知らせ",
        "list-unsubscribe": "<mailto:stop@example.com>",
    }  # fmt: skip
    assert data_tag.mail_of(found or {}).automatic
    (tmp_path / "b.msg").write_bytes(doberman_msg.message(_LETTER, sent=_SENT))  # 元のヘッダが無い（社内のメールなど）
    found = excerpt.mail_headers(tmp_path / "b.msg", data_tag.MAIL_HEADERS) or {}
    assert set(found) == {"from", "date", "subject"} and not data_tag.mail_of(found).automatic
    assert data_tag.mail_of(found).sender == "yamada@example.com"
    (tmp_path / "c.msg").write_bytes(b"x")
    assert excerpt.mail_headers(tmp_path / "c.msg", data_tag.MAIL_HEADERS) is None
