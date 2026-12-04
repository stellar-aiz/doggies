"""markdown-to-pdf の別プロセス側: 1 つの描画器、フォントの埋め込み、実行時のインストールなし。

``convert.py`` が ``doggies tool exec --python pdf_worker.py <project> <写し> <pending> <原稿のフォルダ>``
で起動し、30 秒で打ち切る。このプロセスは project 内の一時フォルダにだけ書く。stdout は小さな
メタデータの報告だけで、原稿の文字と例外の文言は報告に載せない。
"""

from __future__ import annotations

import hashlib
import importlib
import json
import re
import sys
import time
from contextlib import closing
from pathlib import Path
from typing import Any

from doggies import assets
from doggies.services.husky_markdown_pdf import MAX_DEGRADED, MAX_REASON_LINES
from doggies.services.markdown_pdf import (
    MinutesPdfError,
    check_embedded_font,
    parse_minutes,
    render_minutes_pdf,
)

METHOD = "reportlab_embedded"


class PdfFailure(ValueError):
    """Named errors are safe to log; never attach document text or an exception message."""

    def __init__(self, reason: str, *, phase: str = "prepare"):
        super().__init__(reason)
        self.phase = phase


def font_candidates(project: Path, *, bold: bool = False) -> tuple[Path, ...]:
    """Explicit project override, otherwise the same packaged static Noto font on every OS."""
    local = project / (".doggies/fonts/markdown-pdf-bold.ttf" if bold else ".doggies/fonts/markdown-pdf.ttf")
    return local, assets.husky_pdf_fonts_dir() / ("NotoSansJP-Bold.ttf" if bold else "NotoSansJP-Regular.ttf")


def select_font(project: Path, *, bold: bool = False) -> Path:
    for index, path in enumerate(font_candidates(project, bold=bold)):
        if index == 0 and not path.resolve().is_relative_to(project):
            raise PdfFailure("pdf_font_outside_project")
        try:
            with path.open("rb") as handle:
                handle.read(4)
        except (FileNotFoundError, PermissionError):
            if index == 0 and (path.exists() or path.is_symlink()):
                raise PdfFailure("pdf_bold_font_unavailable" if bold else "pdf_font_unavailable") from None
            continue
        return path
    raise PdfFailure("pdf_bold_font_unavailable" if bold else "pdf_font_unavailable")


def _prepare_font(project: Path, required: set[int], checks: list[dict], *, bold: bool = False) -> Path:
    style = "bold" if bold else "regular"
    diagnostic: dict = {
        "font_id": f"noto_sans_jp_{style}",
        "version": "unavailable",
        "style": style,
        "result": "unavailable",
    }
    local = font_candidates(project, bold=bold)[0]
    if local.exists() or local.is_symlink():
        diagnostic.update(font_id=f"project_{style}", version="project")
    checks.append(diagnostic)
    path = select_font(project, bold=bold)
    if not path.is_relative_to(project):
        try:
            manifest = json.loads((assets.husky_pdf_fonts_dir() / "manifest.json").read_text(encoding="utf-8"))
            entry = manifest["fonts"][style]
            if hashlib.sha256(path.read_bytes()).hexdigest() != entry["sha256"]:
                raise ValueError
            diagnostic["version"] = manifest["version"]
        except (OSError, ValueError, KeyError, TypeError) as exc:
            diagnostic["result"] = "invalid"
            raise PdfFailure("pdf_font_asset_invalid") from exc
    try:
        _, observed = check_embedded_font(path, required, bold=bold)
    except MinutesPdfError as exc:
        diagnostic.update(exc.diagnostic or {})
        raise
    diagnostic.update(observed)
    return path


def _missing_lines(md: str, diagnostic: dict | None) -> list[int]:
    """1-based source lines that contain a code point the font lacks (names only, no text)."""
    codes = {int(c[2:], 16) for c in (diagnostic or {}).get("missing_codepoints", [])}
    if not codes:
        return []
    lines = [n for n, line in enumerate(md.splitlines(), 1) if any(ord(char) in codes for char in line)]
    return lines[:MAX_REASON_LINES]


def _normalized(text: str) -> str:
    return "".join(char for char in text if not char.isspace())


def _has_ordered_text(expected: str, actual: str) -> bool:
    """Allow generated bullets and repeated table headers between source characters."""
    stream = iter(actual)
    return all(any(char == candidate for candidate in stream) for char in expected)


def validate_pdf(path: Path, fragments: list[str], images: int = 0) -> int:
    """Open, extract and rasterize every page; reject lost text, lost images and blank CJK glyphs."""
    import pypdfium2 as pdfium
    import pypdfium2.raw as pdfium_c

    try:
        with closing(pdfium.PdfDocument(path)) as document:
            if not len(document):
                raise PdfFailure("pdf_no_pages")
            texts = []
            drawn = 0
            for page in document:
                try:
                    if images:
                        drawn += sum(1 for _ in page.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_IMAGE]))
                    with closing(page.get_textpage()) as text_page:
                        texts.append(text_page.get_text_range())
                        bitmap = page.render(scale=1.5)  # pyright: ignore[reportArgumentType] — PDFium accepts fractional scales
                        try:
                            image = bitmap.to_pil().convert("L")
                            if image.getextrema()[0] >= 245:
                                raise PdfFailure("pdf_page_blank")
                            _validate_cjk_ink(text_page, image, page.get_height())
                        finally:
                            bitmap.close()
                finally:
                    page.close()
            if not _has_ordered_text(_normalized("".join(fragments)), _normalized("".join(texts))):
                raise PdfFailure("pdf_text_missing")
            if drawn < images:
                raise PdfFailure("pdf_image_missing")
            return len(document)
    except PdfFailure:
        raise
    except Exception as exc:  # noqa: BLE001 — only a named error crosses the process boundary
        raise PdfFailure("pdf_validation_failed") from exc


def _validate_cjk_ink(text_page: Any, image: Any, height: float) -> None:
    for index in range(text_page.count_chars()):
        char = text_page.get_text_range(index, 1)
        if not char or not ("　" < char < "ꀀ" or "豈" <= char <= "﫿"):
            continue
        left, bottom, right, top = text_page.get_charbox(index)
        box = (int(left * 1.5), int((height - top) * 1.5), int(right * 1.5 + 1), int((height - bottom) * 1.5 + 1))
        if right <= left or top <= bottom or image.crop(box).getextrema()[0] >= 245:
            raise PdfFailure("pdf_glyph_blank")


def _check_runtime() -> None:
    for module, reason in (("reportlab", "pdf_renderer_unavailable"), ("pypdfium2", "pdf_validation_unavailable")):
        try:
            importlib.import_module(module)
        except (ImportError, OSError) as exc:
            raise PdfFailure(reason) from exc


def run_worker(project: Path, source: Path, destination: Path, image_dir: Path) -> int:
    """``image_dir`` is the original source folder: ``convert.py`` converts a snapshot elsewhere."""
    phases: dict[str, float] = {}
    phase = "preflight"
    started = time.monotonic()
    checks: list[dict] = []
    report: dict[str, Any] = {"method": METHOD, "phases": phases, "font_checks": checks}
    md = ""
    try:
        if any(not path.resolve().is_relative_to(project.resolve()) for path in (source, destination, image_dir)):
            raise PdfFailure("pdf_worker_outside_project")
        _check_runtime()
        md = source.read_text(encoding="utf-8")
        parsed = parse_minutes(md, image_dirs=(image_dir.resolve(), project.resolve()))
        fragments, required = parsed.fragments, parsed.required
        report["degraded"] = parsed.degraded[:MAX_DEGRADED]
        report["degraded_count"] = len(parsed.degraded)
        report["images"] = parsed.images
        font = _prepare_font(project.resolve(), required["regular"], checks)
        bold_font = _prepare_font(project.resolve(), required["bold"], checks, bold=True) if required["bold"] else None
        phases[phase] = time.monotonic() - started
        phase, started = "render", time.monotonic()
        render_minutes_pdf(source, destination, font_path=font, bold_font_path=bold_font, strict=True, parsed=parsed)
        phases[phase] = time.monotonic() - started
        phase, started = "validate", time.monotonic()
        report["pages"] = validate_pdf(destination, fragments, parsed.images)
        report["font"] = "project_font" if font.is_relative_to(project.resolve()) else "bundled_font"
        report["status"] = "completed"
        rc = 0
    except Exception as exc:  # noqa: BLE001 — turn all worker failures into bounded safe diagnostics
        reason = str(exc) if isinstance(exc, (PdfFailure, MinutesPdfError)) else "pdf_worker_failed"
        # Renderer exceptions can contain document text; only our bounded names are retained.
        report.update(
            status="failed",
            reason=reason if re.fullmatch(r"[a-z]+(?:_[a-z]+)+", reason) else "pdf_worker_failed",
            error_type=type(exc).__name__,
            failed_phase=phase,
        )
        if isinstance(exc, MinutesPdfError):
            report["reason_lines"] = _missing_lines(md, exc.diagnostic)
        rc = 1
    phases[phase] = time.monotonic() - started
    print(json.dumps(report))
    return rc


def main(argv: list[str]) -> int:
    if len(argv) != 4:
        print("usage: pdf_worker.py <project> <source> <destination> <image_dir>", file=sys.stderr)
        return 2
    project, source, destination, image_dir = (Path(value) for value in argv)
    return run_worker(project, source, destination, image_dir)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
