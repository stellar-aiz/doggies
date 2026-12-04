"""PDF の「動くもの」の検知と無害化（#3140 / #3337）。試験用の PDF は ``tests/fixtures/pdf``。"""

from __future__ import annotations

import json
import re
import zlib
from pathlib import Path

import pypdfium2 as pdfium
import pytest

from doggies.services import pdf_sanitize
from doggies.services.pdf_sanitize import ACTIVE_NAMES, PdfSanitizeError, sanitize, scan

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "pdf"
EXPECTED = json.loads((FIXTURES / "expected_scan.json").read_text(encoding="utf-8"))
REPO = Path(__file__).resolve().parents[2]


def _text(data: bytes) -> str:
    document = pdfium.PdfDocument(data)
    return "".join(document[i].get_textpage().get_text_range() for i in range(len(document)))


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_scan_matches_the_shared_expectation(name: str) -> None:
    result = scan((FIXTURES / name).read_bytes())
    assert result.active == EXPECTED[name]["active"]
    assert result.encrypted == EXPECTED[name]["encrypted"]
    assert result.truncated is False


def test_scan_finds_names_hidden_in_compressed_streams_and_hex_escapes() -> None:
    assert scan((FIXTURES / "objstm_js.pdf").read_bytes()).active == {"JavaScript": 1, "JS": 1}
    assert scan((FIXTURES / "hex_name_js.pdf").read_bytes()).active == {"JavaScript": 1, "JS": 1}


def test_scan_does_not_count_uri_links() -> None:
    assert "URI" not in ACTIVE_NAMES
    assert "URI" not in scan((FIXTURES / "js_launch_uri.pdf").read_bytes()).active


def test_scan_reports_encryption() -> None:
    data = (FIXTURES / "clean_pages5.pdf").read_bytes().replace(b"trailer\n<< ", b"trailer\n<< /Encrypt 99 0 R ", 1)
    assert scan(data).encrypted is True


def test_scan_stops_inflating_at_the_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pdf_sanitize, "MAX_INFLATED_BYTES", 1000)
    bomb = zlib.compress(b"/JavaScript " * 1000)
    data = b"%PDF-1.7\n1 0 obj\n<< /Length 1 >>\nstream\n" + bomb + b"\nendstream\nendobj\n"
    assert scan(data).truncated is True


@pytest.mark.parametrize(
    "name", ["js_launch_uri.pdf", "objstm_js.pdf", "hex_name_js.pdf", "widget_aa_js.pdf", "clean_pages5.pdf"]
)
def test_sanitize_removes_active_names_and_keeps_pages_and_text(name: str) -> None:
    data = (FIXTURES / name).read_bytes()
    output, info = sanitize(data)
    assert scan(output).active == {}
    assert info["pages"] == len(pdfium.PdfDocument(data))
    assert _text(output) == _text(data)


def test_sanitize_drops_unreferenced_leftovers_of_removed_annotations() -> None:
    # 入力欄の JavaScript は、1 回の取り込みでは参照されないまま残る。2 回目の取り込みで落ちていること。
    output, _ = sanitize((FIXTURES / "widget_aa_js.pdf").read_bytes())
    assert b"keystroke JS ran" not in output
    assert not re.search(rb"/AA\b", output)


def test_sanitize_refuses_what_pdfium_cannot_read() -> None:
    with pytest.raises(PdfSanitizeError) as error:
        sanitize((FIXTURES / "fake_html.pdf").read_bytes())
    assert error.value.kind == "unreadable"


def test_sanitize_fails_when_active_names_remain(monkeypatch: pytest.MonkeyPatch) -> None:
    real = pdf_sanitize.scan
    monkeypatch.setattr(pdf_sanitize, "scan", lambda data: real(b"/JavaScript"))
    with pytest.raises(PdfSanitizeError) as error:
        sanitize((FIXTURES / "clean_pages5.pdf").read_bytes())
    assert error.value.kind == "residue"


def test_active_names_match_the_desktop_guard() -> None:
    source = (REPO / "desktop" / "src-tauri" / "src" / "pdf_guard.rs").read_text(encoding="utf-8")
    body = re.search(r"pub const ACTIVE_NAMES: \[&str; \d+\] = \[(.*?)\];", source, re.S)
    assert body, "ACTIVE_NAMES not found in pdf_guard.rs"
    assert tuple(re.findall(r'"([^"]+)"', body.group(1))) == ACTIVE_NAMES
