"""markdown-to-pdf の画像（#3376）: 原稿のフォルダ基準の相対パスの PNG だけを描き、それ以外は縮退させる。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from doggies.commands.husky import doctor
from doggies.services import markdown_pdf
from doggies.services.markdown_pdf import parse_minutes, render_minutes_pdf
from tests.skills.test_markdown_to_pdf import invoke, project, worker  # noqa: F401 — pytest fixture
from tests.link_fixtures import make_dir_link, make_symlink


def _png(path: Path, size: tuple[int, int], color: str = "navy") -> Path:
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path, format="PNG")
    return path


def _pdf_layout(path: Path) -> list[dict]:
    """ページごとに、画像の外接矩形と目印の語の上端（y）と抽出文字列を返す。"""
    import pypdfium2 as pdfium
    import pypdfium2.raw as pdfium_c

    pages = []
    document = pdfium.PdfDocument(path)
    try:
        for page in document:
            text_page = page.get_textpage()
            text = text_page.get_text_range()
            words = {w: text_page.get_charbox(text.index(w))[3] for w in ("BEFORE", "BETWEEN", "AFTER") if w in text}
            images = [obj.get_bounds() for obj in page.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_IMAGE])]
            pages.append({"text": text.strip(), "words": words, "images": images, "size": page.get_size()})
            text_page.close()
            page.close()
    finally:
        document.close()
    return pages


def test_relative_pngs_in_same_and_sub_folder_are_drawn_in_place(project):  # noqa: F811
    """AC-1: 基準は写しではなく原稿のフォルダ。前後の文字は順番どおり残る。"""
    docs = project / "docs"
    _png(docs / "same.png", (400, 200))
    _png(docs / "figs/sub.png", (300, 300), "darkgreen")
    (docs / "minutes.md").write_text(
        "# T\n\nBEFORE text\n\n![same](same.png)\n\nBETWEEN ![sub](figs/sub.png) AFTER\n", encoding="utf-8"
    )
    rc, report = invoke(project, "docs/minutes.md")
    assert rc == 0, report
    assert report["images"] == 2
    assert report["degraded"] == []
    (page,) = _pdf_layout(project / report["output"])
    words, (same, sub) = page["words"], sorted(page["images"], key=lambda b: -b[3])
    # PDF の y は下から上。上から BEFORE → same → BETWEEN → sub → AFTER の順に並ぶ。
    assert words["BEFORE"] > same[3] and same[1] > words["BETWEEN"] > sub[3] and sub[1] > words["AFTER"]
    assert "same" not in page["text"] and "sub" not in page["text"]  # 描いた画像の代替文字は載せない
    assert doctor.inspect_run(project, project / report["runlog"])["pdf"]["images"] == 2


def test_wide_and_tall_images_near_page_end_move_whole_and_keep_aspect(project):  # noqa: F811
    """AC-2: 残りに入らない図は次のページへ送り、欠けず縦横比も保つ。縦長の図は画像だけのページになる。"""
    _png(project / "wide.png", (3000, 1000))
    _png(project / "tall.png", (1000, 3000), "maroon")
    filler = "\n\n".join(f"Line {n} body" for n in range(40))
    (project / "minutes.md").write_text(
        f"# T\n\n{filler}\n\n![wide](wide.png)\n\n![tall](tall.png)\n\nAFTER\n", encoding="utf-8"
    )
    rc, report = invoke(project)
    assert rc == 0, report
    pages = _pdf_layout(project / report["output"])
    found = [(index, bounds) for index, page in enumerate(pages) for bounds in page["images"]]
    (wide_page, wide), (tall_page, tall) = found
    assert wide_page >= 1 and tall_page > wide_page
    width, height = pages[0]["size"]
    for (left, bottom, right, top), ratio in ((wide, 3.0), (tall, 1 / 3)):
        assert 0 <= left < right <= width and 0 <= bottom < top <= height
        assert abs((right - left) / (top - bottom) - ratio) < 0.01
    assert pages[tall_page]["text"] == ""  # 画像だけのページ
    assert "AFTER" in pages[tall_page + 1]["text"]


def test_image_only_document_converts(project):  # noqa: F811
    _png(project / "fig.png", (200, 100))
    (project / "minutes.md").write_text("![](fig.png)\n", encoding="utf-8")
    rc, report = invoke(project)
    assert rc == 0, report
    assert report["images"] == 1
    assert _pdf_layout(project / report["output"])[0]["text"] == ""


def test_missing_png_is_located_by_line_and_other_images_still_draw(project):  # noqa: F811
    """AC-3: 消えた PNG は行番号で特定でき、代替文字を残して変換を続ける。"""
    _png(project / "ok.png", (100, 100))
    (project / "minutes.md").write_text("# T\n\n![ok](ok.png)\n\n![gone-alt](gone.png)\n", encoding="utf-8")
    rc, report = invoke(project)
    assert rc == 0, report
    assert report["images"] == 1
    assert report["degraded"] == [{"line": 5, "kind": "image"}]
    assert "gone-alt" in _pdf_layout(project / report["output"])[0]["text"]
    pdf = doctor.inspect_run(project, project / report["runlog"])["pdf"]
    assert pdf["degraded"] == [{"line": 5, "kind": "image"}]
    assert "gone" not in json.dumps(pdf)


def test_image_less_minutes_still_convert(project):  # noqa: F811
    rc, report = invoke(project)
    assert rc == 0, report
    assert report["images"] == 0 and report["degraded"] == []


@pytest.mark.parametrize(
    "src",
    [
        "https://example.com/a.png",
        "//server/share/a.png",
        "\\\\server\\share\\a.png",
        "C:/a.png",
        "/abs/a.png",
        "data:image/png;base64,AAAA",
        "a.jpg",
        "a.png?x=1",
    ],
)
def test_unsupported_and_network_refs_degrade_before_touching_the_filesystem(tmp_path, monkeypatch, src):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("filesystem access")

    monkeypatch.setattr(markdown_pdf, "_read_png", forbidden)
    parsed = parse_minutes(f"text\n\n![alt](<{src}>)\n", image_dirs=(tmp_path, tmp_path))
    assert parsed.images == 0
    assert parsed.degraded == [{"line": 3, "kind": "image"}]
    assert "alt" in "".join(parsed.fragments)


def test_file_scheme_is_not_even_an_image(tmp_path, monkeypatch):
    """markdown-it は ``file:`` を画像にせず原文の文字のまま残す。ファイルにも触れない。"""
    monkeypatch.setattr(markdown_pdf, "_read_png", lambda *_: pytest.fail("filesystem access"))
    parsed = parse_minutes("![alt](<file:///C:/a.png>)\n", image_dirs=(tmp_path, tmp_path))
    assert parsed.images == 0
    assert "file:///C:/a.png" in "".join(parsed.fragments)


@pytest.mark.parametrize("via", ["dotdot", "dir_link", "file_link"])
def test_refs_outside_the_project_never_read_the_outside_file(tmp_path, monkeypatch, via):
    root = tmp_path / "project"
    root.mkdir()
    outside = _png(tmp_path / "outside/secret.png", (10, 10)).parent
    ref = "../outside/secret.png"
    if via == "dir_link":
        make_dir_link(root / "link", outside)
        ref = "link/secret.png"
    elif via == "file_link":
        make_symlink(root / "secret.png", outside / "secret.png")
        ref = "secret.png"
    opened: list[Path] = []
    real_open = Path.open

    def spy(self, *args, **kwargs):
        opened.append(self)
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", spy)
    parsed = parse_minutes(f"text\n\n![alt]({ref})\n", image_dirs=(root, root))
    assert parsed.images == 0
    assert parsed.degraded == [{"line": 3, "kind": "image"}]
    assert not any(path.resolve().is_relative_to(outside.resolve()) for path in opened)


@pytest.mark.parametrize("problem", ["not_png", "corrupt", "too_many_pixels", "too_many_bytes"])
def test_invalid_or_oversized_png_degrades_with_bounded_decoding(tmp_path, monkeypatch, problem):
    from PIL import Image

    path = tmp_path / "fig.png"
    if problem == "not_png":
        Image.new("RGB", (10, 10)).save(path, format="JPEG")
    elif problem == "corrupt":
        _png(path, (50, 50))
        path.write_bytes(path.read_bytes()[:60])
    else:
        _png(path, (50, 50))
        limit = "MAX_IMAGE_PIXELS" if problem == "too_many_pixels" else "MAX_IMAGE_BYTES"
        monkeypatch.setattr(markdown_pdf, limit, 100)
    parsed = parse_minutes("![alt](fig.png)\n", image_dirs=(tmp_path, tmp_path))
    assert parsed.images == 0
    assert parsed.degraded == [{"line": 1, "kind": "image"}]


def test_images_inside_emphasis_tables_and_headings_keep_alt_text(tmp_path):
    _png(tmp_path / "fig.png", (10, 10))
    md = "# H ![h-alt](fig.png)\n\n**b ![b-alt](fig.png)**\n\n| A |\n|---|\n| ![t-alt](fig.png) |\n\n- ![l](fig.png)\n"
    parsed = parse_minutes(md, image_dirs=(tmp_path, tmp_path))
    assert parsed.images == 1  # 箇条書きの中の段落だけ描く
    text = "".join(parsed.fragments)
    assert all(alt in text for alt in ("h-alt", "b-alt", "t-alt"))
    assert {d["line"] for d in parsed.degraded} == {1, 3, 5}  # 表は表の先頭行で記録する（既存の規則）


def test_same_image_twice_is_read_once_and_drawn_twice(tmp_path, monkeypatch):
    _png(tmp_path / "fig.png", (10, 10))
    calls = []
    real = markdown_pdf._read_png
    monkeypatch.setattr(markdown_pdf, "_read_png", lambda *args: calls.append(args) or real(*args))
    parsed = parse_minutes("![a](fig.png)\n\n![b](fig.png)\n", image_dirs=(tmp_path, tmp_path))
    assert parsed.images == 2
    assert len(calls) == 1


def test_worker_rejects_image_folder_outside_project(tmp_path, capsys):
    root = tmp_path / "project"
    root.mkdir()
    (root / "minutes.md").write_text("text", encoding="utf-8")
    assert worker.run_worker(root, root / "minutes.md", root / "pending.pdf", tmp_path) == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "pdf_worker_outside_project"


def test_validation_rejects_lost_images(tmp_path):
    from doggies import assets

    _png(tmp_path / "fig.png", (100, 100))
    source = tmp_path / "minutes.md"
    source.write_text("text\n\n![](fig.png)\n", encoding="utf-8")
    parsed = parse_minutes(source.read_text(encoding="utf-8"), image_dirs=(tmp_path, tmp_path))
    output = tmp_path / "minutes.pdf"
    regular = assets.husky_pdf_fonts_dir() / "NotoSansJP-Regular.ttf"
    render_minutes_pdf(source, output, font_path=regular, strict=True, parsed=parsed)
    assert worker.validate_pdf(output, parsed.fragments, images=1) == 1
    with pytest.raises(worker.PdfFailure, match="pdf_image_missing"):
        worker.validate_pdf(output, parsed.fragments, images=2)
