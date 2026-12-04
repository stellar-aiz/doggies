"""Husky の PDF 読み取り手順を同梱 Python の実行口から検証する。"""

import json
import os
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont


SCRIPT = Path(__file__).resolve().parents[2] / "core/skills/husky/basic/pdf-read/extract.py"
RENDER = SCRIPT.with_name("render.py")
DOGGIES = Path(sys.executable).parent / ("doggies.exe" if os.name == "nt" else "doggies")


def _extract(path: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(DOGGIES), "tool", "exec", "--python", str(SCRIPT), str(path)],
        capture_output=True,
        encoding="utf-8",
        check=False,
    )


def test_extracts_pages_without_changing_input(tmp_path: Path) -> None:
    pdf = tmp_path / "sample.pdf"
    document = canvas.Canvas(str(pdf))
    pdfmetrics.registerFont(UnicodeCIDFont("HeiseiKakuGo-W5"))
    document.setFont("HeiseiKakuGo-W5", 12)
    document.drawString(50, 700, "見積 12345")
    document.showPage()
    document.showPage()
    document.save()
    original = pdf.read_bytes()

    result = _extract(pdf)

    assert result.returncode == 0, result.stderr
    pages = json.loads(result.stdout)["pages"]
    assert len(pages) == 2
    assert pages[0]["page"] == 1 and "見積 12345" in pages[0]["text"]
    assert pages[1] == {"page": 2, "text": ""}
    assert pdf.read_bytes() == original


def test_corrupt_pdf_reports_failure(tmp_path: Path) -> None:
    pdf = tmp_path / "broken.pdf"
    pdf.write_bytes(b"not a pdf")

    result = _extract(pdf)

    assert result.returncode != 0
    assert "PDF を抽出できません" in result.stderr
    assert not result.stdout


def test_renders_page_to_temporary_image(tmp_path: Path) -> None:
    pdf = tmp_path / "sample.pdf"
    document = canvas.Canvas(str(pdf))
    source_image = Image.new("RGB", (200, 80), "white")
    ImageDraw.Draw(source_image).rectangle((20, 20, 180, 60), fill="black")
    document.drawImage(ImageReader(source_image), 50, 600, width=200, height=80)
    document.save()
    original = pdf.read_bytes()
    extracted = _extract(pdf)
    assert extracted.returncode == 0
    assert json.loads(extracted.stdout)["pages"][0]["text"] == ""
    result = subprocess.run(
        [str(DOGGIES), "tool", "exec", "--python", str(RENDER), str(pdf), "1"],
        capture_output=True,
        encoding="utf-8",
        check=False,
        env={**os.environ, "TMPDIR": str(tmp_path), "TEMP": str(tmp_path), "TMP": str(tmp_path)},
    )

    assert result.returncode == 0, result.stderr
    image = Path(json.loads(result.stdout)["image"])
    assert image.parent == tmp_path
    assert image.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    assert pdf.read_bytes() == original


def test_render_rejects_invalid_page(tmp_path: Path) -> None:
    pdf = tmp_path / "sample.pdf"
    document = canvas.Canvas(str(pdf))
    document.drawString(50, 700, "Estimate")
    document.save()
    result = subprocess.run(
        [str(DOGGIES), "tool", "exec", "--python", str(RENDER), str(pdf), "2"],
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    assert result.returncode != 0
    assert "page_out_of_range" in result.stderr
    assert not result.stdout
