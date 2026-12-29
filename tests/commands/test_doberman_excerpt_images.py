"""スキャンした PDF と画像のファイルを、画像として渡すための抜粋（``commands/doberman/excerpt.py``、#3560）。

画像は同梱の reportlab と Pillow で作る。LLM は呼ばない。
"""

from __future__ import annotations

import io
import tempfile
from pathlib import Path

import pytest
from PIL import Image, ImageDraw
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from doggies.commands.doberman import doctor, doctor_data, excerpt
from doggies.domain.doberman import data_tag


def _picture(size: tuple[int, int] = (1200, 1700), mode: str = "RGB") -> Image.Image:
    image = Image.new(mode, size, "white" if mode != "RGBA" else (255, 255, 255, 0))
    draw = ImageDraw.Draw(image)
    for top in range(100, size[1] - 100, 80):
        draw.rectangle((100, top, size[0] - 100, top + 30), fill="black")
    return image


def _scan(path: Path, pages: int, password: str | None = None) -> None:
    """文字の層が無い PDF（ページ全体が画像）。"""
    pdf = canvas.Canvas(str(path), encrypt=password)
    for _ in range(pages):
        pdf.drawImage(ImageReader(_picture()), 0, 0, width=595, height=842)
        pdf.showPage()
    pdf.save()


def _text_pdf(path: Path) -> None:
    pdf = canvas.Canvas(str(path))
    for line in range(20):
        pdf.drawString(40, 800 - line * 14, "market report " * 5)
    pdf.showPage()
    pdf.save()


def _decoded(data: bytes) -> Image.Image:
    image = Image.open(io.BytesIO(data))
    assert image.format == "JPEG"
    return image


def _within_limits(found: excerpt.Excerpt) -> None:
    for data in found.images:
        assert len(data) <= excerpt.IMAGE_MAX_BYTES
        assert max(_decoded(data).size) <= excerpt.IMAGE_LONG_EDGE
    assert found.details["images"] == len(found.images)
    assert found.details["image_bytes"] == sum(map(len, found.images))


def test_ac2_a_scanned_pdf_becomes_its_first_pages_as_images(tmp_path):
    _scan(tmp_path / "scan.pdf", 2)
    found = excerpt.excerpt(tmp_path / "scan.pdf", images=True)
    assert found.problem is None and found.format == "pdf" and found.text == ""
    assert len(found.images) == 2 and not found.truncated
    assert found.details | {"pages": 2, "pages_read": 2, "text_chars": 0} == found.details
    assert max(_decoded(found.images[0]).size) == excerpt.IMAGE_LONG_EDGE  # 縦の長辺を上限まで使う
    _within_limits(found)


def test_without_images_a_scanned_pdf_and_an_image_stay_as_before(tmp_path):
    """根拠を決めるためだけの抜粋（images=False）は画像を作らない。"""
    _scan(tmp_path / "scan.pdf", 2)
    _picture().save(tmp_path / "a.png")
    found = excerpt.excerpt(tmp_path / "scan.pdf")
    assert found.problem == "no_text_layer" and found.images == ()
    assert found.details == {"pages": 2, "pages_read": 2, "text_chars": 0}
    picture = excerpt.excerpt(tmp_path / "a.png")
    assert picture.problem == "unsupported_format" and picture.format == "image" and picture.images == ()


def test_ac4_a_pdf_with_a_text_layer_makes_no_image(tmp_path):
    _text_pdf(tmp_path / "report.pdf")
    assert excerpt.excerpt(tmp_path / "report.pdf", images=True) == excerpt.excerpt(tmp_path / "report.pdf")
    assert excerpt.excerpt(tmp_path / "report.pdf", images=True).images == ()


def test_ac5_a_long_scanned_pdf_gives_two_pages_and_is_partial(tmp_path):
    _scan(tmp_path / "scan.pdf", 3)
    found = excerpt.excerpt(tmp_path / "scan.pdf", images=True)
    assert len(found.images) == excerpt.IMAGE_PAGES == 2 and found.truncated
    assert data_tag.basis_of(found.problem, found.truncated) == "partial"


def test_ac5_an_encrypted_scanned_pdf_makes_no_image(tmp_path):
    _scan(tmp_path / "locked.pdf", 1, password="pw")
    found = excerpt.excerpt(tmp_path / "locked.pdf", images=True)
    assert found.problem == "encrypted" and found.images == ()


def test_a_page_that_cannot_be_drawn_is_broken(tmp_path, monkeypatch):
    _scan(tmp_path / "scan.pdf", 1)

    def fail(image):  # noqa: ANN001, ARG001
        raise ValueError("draw")

    monkeypatch.setattr(excerpt, "_jpeg", fail)
    found = excerpt.excerpt(tmp_path / "scan.pdf", images=True)
    assert found.problem == "broken" and found.images == () and found.details["error"] == "ValueError"


@pytest.mark.parametrize("name", ["a.png", "a.jpg", "a.jpeg", "a.gif", "a.webp", "a.bmp", "a.tif", "a.tiff"])
def test_ac3_an_image_file_becomes_one_image(tmp_path, name):
    _picture((800, 600)).save(tmp_path / name)
    found = excerpt.excerpt(tmp_path / name, images=True)
    assert found.problem is None and found.format == "image" and len(found.images) == 1 and not found.truncated
    assert found.details["image_pixels"] == 800 * 600
    assert _decoded(found.images[0]).size == (800, 600)  # 上限より小さい画像は拡大しない
    assert data_tag.basis_of(found.problem, found.truncated) == "read"


def test_ac5_a_very_large_image_is_shrunk_within_the_limits(tmp_path):
    _picture((6000, 4000)).save(tmp_path / "photo.jpg", quality=95)
    found = excerpt.excerpt(tmp_path / "photo.jpg", images=True)
    assert found.problem is None and found.details["image_pixels"] == 24_000_000
    assert max(_decoded(found.images[0]).size) == excerpt.IMAGE_LONG_EDGE
    _within_limits(found)


def test_a_transparent_image_is_put_on_white(tmp_path):
    _picture((400, 300), "RGBA").save(tmp_path / "logo.png")
    found = excerpt.excerpt(tmp_path / "logo.png", images=True)
    assert _decoded(found.images[0]).convert("L").getpixel((5, 5)) == 255  # 透明だった所は白


def test_a_multi_page_tiff_gives_its_first_two_frames(tmp_path):
    frames = [_picture((600, 800)) for _ in range(3)]
    frames[0].save(tmp_path / "fax.tif", save_all=True, append_images=frames[1:])
    found = excerpt.excerpt(tmp_path / "fax.tif", images=True)
    assert len(found.images) == 2 and found.truncated


@pytest.mark.parametrize(
    ("size", "error"),
    [((7000, 7000), None), ((10000, 10000), "DecompressionBombWarning")],
)
def test_ac5_an_image_with_too_many_pixels_is_not_read(tmp_path, size, error):
    """上限（4,000 万画素）を超える画像は画素を読まない。Pillow の爆弾の警告（約 8,900 万画素超）も止める。"""
    Image.new("1", size).save(tmp_path / "huge.png")
    found = excerpt.excerpt(tmp_path / "huge.png", images=True)
    assert found.problem == "too_large_to_excerpt" and found.images == ()
    assert found.details.get("error") == error
    if error is None:
        assert found.details["image_pixels"] == size[0] * size[1]


def test_ac5_an_image_file_over_the_size_limit_is_not_opened(tmp_path, monkeypatch):
    _picture((400, 300)).save(tmp_path / "a.png")
    monkeypatch.setattr(excerpt, "IMAGE_FILE_MAX_BYTES", 10)
    assert excerpt.excerpt(tmp_path / "a.png", images=True).problem == "too_large_to_excerpt"


def test_an_image_that_stays_too_large_after_shrinking_is_not_passed(tmp_path, monkeypatch):
    _picture((400, 300)).save(tmp_path / "a.png")
    _scan(tmp_path / "scan.pdf", 1)
    monkeypatch.setattr(excerpt, "IMAGE_MAX_BYTES", 10)
    assert excerpt.excerpt(tmp_path / "a.png", images=True).problem == "too_large_to_excerpt"
    assert excerpt.excerpt(tmp_path / "scan.pdf", images=True).problem == "too_large_to_excerpt"


def _cut_jpeg() -> bytes:
    buffer = io.BytesIO()
    _picture((800, 600)).save(buffer, "JPEG")
    return buffer.getvalue()[: len(buffer.getvalue()) // 2]


@pytest.mark.parametrize(
    ("name", "data", "error"),
    [
        ("head.png", b"\x89PNG", "UnidentifiedImageError"),
        ("text.jpg", "画像ではない文字".encode(), "UnidentifiedImageError"),
        ("cut.jpg", _cut_jpeg(), "OSError"),
    ],
    ids=["head.png", "text.jpg", "cut.jpg"],  # 画像のバイト列をテスト名に入れない（Windows の環境変数の上限を超える）
)
def test_ac5_a_broken_image_is_broken_not_unreadable(tmp_path, name, data, error):
    """Pillow の例外の多くは OSError の子なので、読み口で捕まえないと「開けなかった」に化ける。"""
    (tmp_path / name).write_bytes(data)
    found = excerpt.excerpt(tmp_path / name, images=True)
    assert found.problem == "broken" and found.images == () and found.details["error"] == error
    assert data_tag.basis_of(found.problem, found.truncated) == "name_only"


def test_ac8_making_images_writes_no_file(tmp_path, monkeypatch):
    data, scratch = tmp_path / "data", tmp_path / "tmp"
    data.mkdir()
    scratch.mkdir()
    _scan(data / "scan.pdf", 2)
    _picture((800, 600)).save(data / "a.png")
    before = sorted(data.iterdir())
    monkeypatch.setenv("TMPDIR", str(scratch))
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    assert len(excerpt.excerpt(data / "scan.pdf", images=True).images) == 2
    assert len(excerpt.excerpt(data / "a.png", images=True).images) == 1
    assert sorted(data.iterdir()) == before and list(scratch.iterdir()) == []


def test_ac7_new_reasons_and_details_are_in_the_tag_text_and_the_doctor_guide():
    for reason in ("image_unsupported", "image_rejected"):
        assert reason in data_tag.UNREAD_REASONS
        assert reason in (doctor.__doc__ or "")
    names, numbers, _files, _failed = doctor_data.VOCABULARY["data_tag_excerpted"]
    assert set(excerpt.LOGGED_DETAILS) <= set(names) | set(numbers)
    assert excerpt.FORMAT_LABELS["image"] == "画像"
