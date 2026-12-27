"""markdown-to-pdf スキルの固定の変換手順（#3421 で doggies のコマンドからスキルのスクリプトへ移した）。

project の境界、上書きしない保存、30 秒で打ち切る別プロセス、記録と ``doggies doctor husky`` の読み方を固定する。
手順の大半は同じプロセスで ``convert.main`` を呼んで確かめ（差し替えが要るため）、本番と同じ
``doggies tool exec --python`` 経由の一連の流れも subprocess で 1 本通す。
"""

from __future__ import annotations

import importlib
import io
import json
import os
import subprocess
import sys
import time
from contextlib import redirect_stdout
from pathlib import Path

import pytest
import reportlab
from click.testing import CliRunner

from doggies.services.runlog_paths import project_logs
from doggies.cli import cli
from doggies.commands.husky import doctor
from doggies.services.husky_markdown_pdf import safe_font_checks
from doggies.services.markdown_pdf import parse_minutes, render_minutes_pdf

from tests.link_fixtures import make_dir_link, make_symlink

SKILL = Path(__file__).resolve().parents[2] / "core/skills/husky/basic/markdown-to-pdf"
MINUTES = Path(__file__).parents[1] / "fixtures/husky_pdf_minutes.md"
DOGGIES = Path(sys.executable).parent / ("doggies.exe" if os.name == "nt" else "doggies")


def _load_scripts():
    """``tool exec --python`` と同じく、スクリプトのフォルダを import の先頭に置いて読み込む。"""
    if str(SKILL) not in sys.path:
        sys.path.insert(0, str(SKILL))
    return importlib.import_module("convert"), importlib.import_module("pdf_worker")


command, worker = _load_scripts()


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "minutes.md").write_text("# Example\n\nText preserved.\n", encoding="utf-8")
    font = Path(reportlab.__file__).parent / "fonts/Vera.ttf"
    # Worker uses a separate process; provide actual project-scoped font prerequisites.
    fonts = root / ".doggies/fonts"
    fonts.mkdir(parents=True)
    import shutil

    shutil.copyfile(font, fonts / "markdown-pdf.ttf")
    shutil.copyfile(font.with_name("VeraBd.ttf"), fonts / "markdown-pdf-bold.ttf")
    return root


def invoke(project, source="minutes.md", output="outputs/new.pdf"):
    captured = io.StringIO()
    with redirect_stdout(captured):
        rc = command.main([str(project), source, "--output", output])
    return rc, json.loads(captured.getvalue())


def _tool_exec(project: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(DOGGIES), "tool", "exec", "--python", str(SKILL / "convert.py"), *args],
        cwd=project,
        capture_output=True,
        encoding="utf-8",
        check=False,
    )


def test_commands_are_gone_from_husky():
    """AC-1: 公開コマンドと内部用の worker は無く、一覧にも出ない。"""
    for name in ("markdown-to-pdf", "_pdf-worker"):
        result = CliRunner().invoke(cli, ["husky", name])
        assert result.exit_code != 0
        assert "No such command" in result.output
    listing = CliRunner().invoke(cli, ["husky", "--help"])
    assert listing.exit_code == 0
    assert "markdown-to-pdf" not in listing.output


def test_skill_runs_through_tool_exec_and_never_overwrites(tmp_path):
    """本番と同じ ``doggies tool exec --python`` で変換し、同じ出力先の 2 回目と project の外を拒む。"""
    root = tmp_path / "project"
    root.mkdir()
    (root / "minutes.md").write_bytes(MINUTES.read_bytes())
    first = _tool_exec(root, ".", "minutes.md", "--output", "outputs/minutes.pdf")
    assert first.returncode == 0, first.stderr
    report = json.loads(first.stdout)
    assert report["status"] == "completed" and report["pages"] >= 1
    pdf = root / report["output"]
    before = pdf.read_bytes()
    assert before.startswith(b"%PDF")
    assert (root / report["runlog"]).name.endswith("-markdown-to-pdf")
    second = _tool_exec(root, ".", "minutes.md", "--output", "outputs/minutes.pdf")
    assert second.returncode == 1
    assert json.loads(second.stdout)["reason"] == "pdf_output_exists"
    assert pdf.read_bytes() == before
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "minutes.md").write_text("# Private\n", encoding="utf-8")
    for args, reason in (
        ((str(outside / "minutes.md"), "--output", "outputs/other.pdf"), "pdf_input_outside_project"),
        (("minutes.md", "--output", str(outside / "new.pdf")), "pdf_output_outside_project"),
    ):
        result = _tool_exec(root, ".", *args)
        assert result.returncode == 1
        assert json.loads(result.stdout)["reason"] == reason
    assert not (root / "outputs/other.pdf").exists()
    assert not (outside / "new.pdf").exists()


def test_converts_without_mutating_source_and_doctor_reads_all_phases(project):
    original = (project / "minutes.md").read_bytes()
    rc, report = invoke(project)
    assert rc == 0, report
    assert report["pages"] >= 1
    assert (project / "minutes.md").read_bytes() == original
    assert (project / report["output"]).read_bytes().startswith(b"%PDF")
    run = project / report["runlog"]
    diagnosis = doctor.inspect_run(project, run)
    assert diagnosis["pdf"]["method"] == worker.METHOD
    assert set(diagnosis["pdf"]["phases"]) == {"prepare", "preflight", "render", "validate", "publish"}
    logs = (run / "events.jsonl").read_text(encoding="utf-8") + (run / "summary.json").read_text(encoding="utf-8")
    assert "Text preserved" not in logs
    response = CliRunner().invoke(cli, ["doctor", "husky", str(project), "--json"])
    assert response.exit_code == 0, response.output
    assert json.loads(response.output)["runs"][0]["pdf"]["pages"] >= 1
    assert not list((project / "outputs").glob(".markdown-pdf-*"))


@pytest.mark.parametrize("role", ["input", "output", "input_link", "output_link"])
def test_rejects_outside_paths_and_symlinks(project, role):
    outside = project.parent / "outside"
    outside.mkdir()
    source, output = "minutes.md", "outputs/new.pdf"
    (outside / "minutes.md").write_text("# Private\n", encoding="utf-8")
    if role == "input":
        source = str(outside / "minutes.md")
    elif role == "output":
        output = str(outside / "new.pdf")
    elif role == "input_link":
        make_symlink(project / "link.md", outside / "minutes.md")
        source = "link.md"
    else:
        make_dir_link(project / "link", outside)
        output = "link/new.pdf"
    before = (outside / "minutes.md").read_bytes()
    rc, report = invoke(project, source, output)
    assert rc == 1
    assert report["reason"] in ("pdf_input_outside_project", "pdf_output_outside_project")
    assert (outside / "minutes.md").read_bytes() == before
    assert not (outside / "new.pdf").exists()


def test_existing_pdf_is_not_modified(project):
    (project / "old.pdf").write_bytes(b"existing")
    rc, report = invoke(project, output="old.pdf")
    assert rc == 1
    assert report["reason"] == "pdf_output_exists"
    assert (project / "old.pdf").read_bytes() == b"existing"


@pytest.mark.parametrize(
    "md",
    [
        "1. item\n2. next",
        "[link](https://example.com)",
        "```python\ncode_with_under_score\n```",
        "<b>HTML</b> and <span>inline</span>",
        "#### title",
        "- parent\n    - skipped level",
        "| A | B |\n|---|---|\n| C |",
        "*italic* and snake_case and [ ] and \\* and > quote",
        "> quote\n> - nested",
        "![alt](a.png)",
    ],
)
def test_any_markdown_converts_without_losing_text(project, md):
    (project / "minutes.md").write_text(md, encoding="utf-8")
    rc, report = invoke(project)
    assert rc == 0, report
    assert (project / report["output"]).read_bytes().startswith(b"%PDF")


def test_empty_markdown_still_stops_before_writing(project):
    (project / "minutes.md").write_text("\n\n", encoding="utf-8")
    rc, report = invoke(project)
    assert rc == 1
    assert report["reason"] == "markdown_empty"
    assert not (project / "outputs/new.pdf").exists()


def test_degraded_constructs_are_reported_by_line_and_kind_only(project):
    (project / "minutes.md").write_text(
        "# T\n\n[secretlink](https://example.com/x)\n\n<b>tag</b>\n\n#### deep\n", encoding="utf-8"
    )
    rc, report = invoke(project)
    assert rc == 0, report
    assert {(d["line"], d["kind"]) for d in report["degraded"]} == {(3, "link"), (5, "html"), (7, "heading_level")}
    assert report["degraded_count"] == 3
    assert "secret" not in json.dumps(report["degraded"])
    run = next((project_logs(project) / "husky").iterdir())
    pdf = doctor.inspect_run(project, run)["pdf"]
    assert pdf["degraded_count"] == 3
    assert {d["kind"] for d in pdf["degraded"]} == {"link", "html", "heading_level"}


def test_leading_frontmatter_is_not_rendered_and_lines_point_to_the_source(project):
    """#3202: 先頭の frontmatter は PDF に出さず、可視文字の検査は本文だけを対象にする。縮退の行は原稿の行。"""
    (project / "minutes.md").write_text(
        "---\ntitle: T\nparticipants:\n- Alice Example\n---\n# T\n\n[secretlink](https://example.com/x)\n",
        encoding="utf-8",
    )
    rc, report = invoke(project)
    assert rc == 0, report
    assert {(d["line"], d["kind"]) for d in report["degraded"]} == {(8, "link")}
    from contextlib import closing

    import pypdfium2 as pdfium

    with closing(pdfium.PdfDocument(project / "outputs/new.pdf")) as document:
        with closing(document[0]) as page, closing(page.get_textpage()) as text_page:
            text = text_page.get_text_range()
    assert "secretlink" in text and "Alice Example" not in text and "participants" not in text


def test_control_character_is_still_rejected(project):
    (project / "minutes.md").write_text("# T\n\nbad\x07text\n", encoding="utf-8")
    rc, report = invoke(project)
    assert rc == 1
    assert report["reason"] == "markdown_control_character"


def test_atomic_publication_rejects_race_and_preserves_both_files(tmp_path):
    pending, final = tmp_path / "pending", tmp_path / "final"
    pending.write_bytes(b"new")
    final.write_bytes(b"old")
    with pytest.raises(FileExistsError):
        command.publish_pdf(pending, final)
    assert pending.read_bytes() == b"new"
    assert final.read_bytes() == b"old"
    final.unlink()
    command.publish_pdf(pending, final)
    assert final.read_bytes() == b"new"
    assert not pending.exists()


@pytest.mark.parametrize("mode", ["malformed", "missing_text"])
def test_rc_zero_renderer_output_is_still_rejected(project, monkeypatch, capsys, mode):
    def bad_render(_source, destination, **_kwargs):
        if mode == "malformed":
            destination.write_bytes(b"not a PDF")
        else:
            from reportlab.pdfgen.canvas import Canvas

            canvas = Canvas(str(destination))
            canvas.drawString(20, 20, "Wrong text")
            canvas.save()
        return destination

    monkeypatch.setattr(worker, "render_minutes_pdf", bad_render)
    assert worker.run_worker(project, project / "minutes.md", project / "pending.pdf", project) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["reason"] in ("pdf_validation_failed", "pdf_text_missing")


def test_font_missing_or_incomplete_is_named(project, monkeypatch, capsys):
    monkeypatch.setattr(worker, "font_candidates", lambda _project, **_kwargs: (project / "absent.ttf",))
    assert worker.run_worker(project, project / "minutes.md", project / "pending.pdf", project) == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "pdf_font_unavailable"
    font = project / ".doggies/fonts/markdown-pdf.ttf"
    monkeypatch.setattr(worker, "font_candidates", lambda _project, **_kwargs: (font,))
    (project / "minutes.md").write_text("日本語\n", encoding="utf-8")
    assert worker.run_worker(project, project / "minutes.md", project / "pending.pdf", project) == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "pdf_font_missing_glyph"
    assert not (project / "pending.pdf").exists()


def test_source_change_during_conversion_is_not_published(project, monkeypatch):
    def changed(_project, source, destination, _image_dir):
        (project / "minutes.md").write_text("changed", encoding="utf-8")
        destination.write_bytes(b"%PDF fake")
        return {"status": "completed"}

    monkeypatch.setattr(command, "execute_worker", changed)
    rc, report = invoke(project)
    assert rc == 1
    assert report["reason"] == "pdf_input_changed"
    assert not (project / "outputs/new.pdf").exists()


def test_worker_abnormal_exit_is_named_and_doctor_records_failure(project, monkeypatch):
    monkeypatch.setattr(command, "worker_command", lambda: [sys.executable, "-c", "raise SystemExit(7)"])
    rc, report = invoke(project)
    assert rc == 1
    assert report["exit_code"] == 7
    assert report["reason"] == "pdf_worker_report_invalid"
    assert doctor.inspect_run(project, project / report["runlog"])["pdf"]["exit_code"] == 7
    assert not (project / "outputs/new.pdf").exists()


def test_worker_deadline_kills_descendants_and_leaves_no_pdf(project, monkeypatch):
    # A real 30-second hang verifies the production bound, not only a mocked timeout.
    flag = project / "survivor"
    script = "import subprocess,sys,time; subprocess.Popen([sys.executable,'-c',sys.argv[1]]); time.sleep(90)"
    child = f"import time; from pathlib import Path; time.sleep(31); Path({str(flag)!r}).write_text('alive')"
    monkeypatch.setattr(command, "worker_command", lambda: [sys.executable, "-c", script, child])
    started = time.monotonic()
    rc, report = invoke(project)
    elapsed = time.monotonic() - started
    assert rc == 1
    assert report["reason"] == "pdf_worker_timeout"
    assert 30 <= elapsed <= 35
    time.sleep(1.5)
    assert not flag.exists()
    assert not (project / "outputs/new.pdf").exists()
    diagnosis = doctor.inspect_run(project, project / report["runlog"])
    assert diagnosis["pdf"]["reason"] == "pdf_worker_timeout"
    assert diagnosis["pdf"]["worker_seconds"] >= 30


def test_frozen_worker_uses_current_sidecar(monkeypatch):
    monkeypatch.setattr(command.confinement, "frozen_dog_entrypoint", lambda: ["/runtime/doggies"])
    assert command.worker_command() == ["/runtime/doggies", "tool", "exec", "--python", str(SKILL / "pdf_worker.py")]


def test_worker_report_whitelists_metadata():
    report = command._safe_report(
        {
            "status": "failed",
            "reason": "pdf_worker_failed",
            "content": "secret",
            "phases": {"render": 0.1, "secret": 3},
            "error_type": "秘密",
        }
    )
    assert "secret" not in json.dumps(report)
    assert report["phases"] == {"render": 0.1}


def test_fixture_is_valid_and_has_required_structure():
    md = MINUTES.read_text(encoding="utf-8")
    assert 22000 <= len(md.encode()) <= 23000
    assert "### " in md and "**" in md and "    - " in md and "|---|" in md
    assert parse_minutes(md).fragments


def test_real_japanese_fixture_preserves_text_hierarchy_and_multiple_pages(tmp_path):
    from doggies import assets

    regular = assets.husky_pdf_fonts_dir() / "NotoSansJP-Regular.ttf"
    bold = assets.husky_pdf_fonts_dir() / "NotoSansJP-Bold.ttf"
    output = tmp_path / "minutes.pdf"
    original = MINUTES.read_bytes()
    render_minutes_pdf(MINUTES, output, font_path=regular, bold_font_path=bold, strict=True)
    assert worker.validate_pdf(output, parse_minutes(MINUTES.read_text(encoding="utf-8")).fragments) > 1
    assert MINUTES.read_bytes() == original
    import pypdfium2 as pdfium

    document = pdfium.PdfDocument(output)
    try:
        page = document[0]
        text = page.get_textpage()
        try:
            full = text.get_text_range()
            levels = ["方針", "各担当者", "次回会議"]
            lefts = [text.get_charbox(full.index(word))[0] for word in levels]
            assert lefts[0] < lefts[1] < lefts[2]
        finally:
            text.close()
            page.close()
    finally:
        document.close()


def test_skill_is_distributed_for_both_husky_project_types(tmp_path):
    from doggies import assets

    for project_type in ("strategy", "software_dev"):
        target = tmp_path / project_type
        assets._install_skills(target, "husky-chat", project_type)
        for name in ("SKILL.md", "convert.py", "pdf_worker.py"):
            assert (target / "markdown-to-pdf" / name).is_file()
        assert "markdown-to-pdf" in assets.declared_skill_names("husky-chat")


def test_blank_cjk_render_is_rejected_even_with_extractable_text():
    from PIL import Image

    class TextPage:
        def count_chars(self):
            return 1

        def get_text_range(self, _index, _count):
            return "日"

        def get_charbox(self, _index):
            return (10, 10, 20, 20)

    with pytest.raises(worker.PdfFailure, match="pdf_glyph_blank"):
        worker._validate_cjk_ink(TextPage(), Image.new("L", (150, 150), 255), 100)


def test_long_table_cells_split_without_losing_text(tmp_path):
    font = Path(reportlab.__file__).parent / "fonts/Vera.ttf"
    md = "# Long table\n\n| Label | Detail |\n|---|---|\n| Item | " + ("Long information. " * 400) + " |\n"
    source, output = tmp_path / "source.md", tmp_path / "output.pdf"
    source.write_text(md, encoding="utf-8")
    render_minutes_pdf(source, output, font_path=font, bold_font_path=font.with_name("VeraBd.ttf"), strict=True)
    assert worker.validate_pdf(output, parse_minutes(md).fragments) > 1


def test_missing_validation_runtime_stops_before_rendering(project, monkeypatch, capsys):
    original = worker.importlib.import_module

    def missing(module):
        if module == "pypdfium2":
            raise ImportError("private import message")
        return original(module)

    monkeypatch.setattr(worker.importlib, "import_module", missing)
    assert worker.run_worker(project, project / "minutes.md", project / "pending.pdf", project) == 1
    report = capsys.readouterr().out
    assert json.loads(report)["reason"] == "pdf_validation_unavailable"
    assert "private" not in report
    assert not (project / "pending.pdf").exists()


def test_standard_fonts_cover_business_text_and_real_weights(tmp_path, capsys):
    from doggies import assets
    from reportlab.pdfbase.ttfonts import TTFont

    source = tmp_path / "minutes.md"
    md = "# 日本語 Business 2026\n\n288,300円×6ヶ月 △ ✓㍻㌔⇒\n\n**太字 709,907円×6ヶ月 △ ✓㍻㌔⇒**\n\n- 箇条書き\n"
    source.write_text(md, encoding="utf-8")
    output = tmp_path / "minutes.pdf"
    assert worker.run_worker(tmp_path, source, output, tmp_path) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["font"] == "bundled_font"
    assert [(d["style"], d["weight"], d["version"]) for d in report["font_checks"]] == [
        ("regular", 400, "2.004"),
        ("bold", 700, "2.004"),
    ]
    assert source.read_text(encoding="utf-8") == md
    data = output.read_bytes()
    assert b"NotoSansJP-Regular" in data and b"NotoSansJP-Bold" in data
    manifest = json.loads((assets.husky_pdf_fonts_dir() / "manifest.json").read_text(encoding="utf-8"))
    for style, entry in manifest["fonts"].items():
        font = TTFont(f"Check{style}", str(assets.husky_pdf_fonts_dir() / entry["file"]))
        assert int.from_bytes(font.face.get_table("OS/2")[4:6], "big") == entry["weight"]
        assert all(font.face.charToGlyph.get(ord(c)) for c in "△×•✓㍻㌔⇒日本語0123456789")


def test_required_glyphs_follow_actual_styles_and_bullets():
    required = parse_minutes("# Heading\n\nRegular **Bold**\n\n| Text | **Cell** |\n|---|---|\n| R | B |\n").required
    assert ord("H") in required["bold"] and ord("H") not in required["regular"]
    assert ord("C") in required["bold"] and ord("C") not in required["regular"]
    assert ord("T") in required["regular"] and ord("T") not in required["bold"]
    assert 0x2022 not in required["regular"]
    assert 0x2022 in parse_minutes("- bullet").required["regular"]


def test_bold_does_not_require_regular_only_glyph(tmp_path):
    from doggies import assets
    from doggies.services.markdown_pdf import check_embedded_font

    # Japanese is in normal text; the Latin-only bold override need only cover the heading and span.
    md = "# Heading\n\n日本語\n\n**Bold**\n"
    required = parse_minutes(md).required
    bold = Path(reportlab.__file__).parent / "fonts/VeraBd.ttf"
    check_embedded_font(bold, required["bold"], bold=True)
    source = tmp_path / "minutes.md"
    source.write_text(md, encoding="utf-8")
    output = tmp_path / "minutes.pdf"
    render_minutes_pdf(
        source,
        output,
        font_path=assets.husky_pdf_fonts_dir() / "NotoSansJP-Regular.ttf",
        bold_font_path=bold,
        strict=True,
    )
    assert worker.validate_pdf(output, parse_minutes(md).fragments) == 1


def test_missing_symbol_is_reported_by_doctor_without_source_text(tmp_path):
    (tmp_path / "minutes.md").write_text("# Heading\n\nSensitive context ☑\n", encoding="utf-8")
    rc, report = invoke(tmp_path)
    assert rc == 1
    assert report["reason"] == "pdf_font_missing_glyph" and report["failed_phase"] == "preflight"
    assert report["font_checks"][0]["missing_codepoints"] == ["U+2611"]
    diagnosis = doctor.inspect_run(tmp_path, tmp_path / report["runlog"])
    assert diagnosis["pdf"]["font_checks"] == report["font_checks"]
    assert report["reason_lines"] == [3] and diagnosis["pdf"]["reason_lines"] == [3]
    logs = (tmp_path / report["runlog"] / "events.jsonl").read_text(encoding="utf-8")
    assert "Sensitive" not in logs and "☑" not in logs
    assert not (tmp_path / "outputs/new.pdf").exists()


@pytest.mark.parametrize("mode", ["invalid", "symlink", "missing_glyph", "weight"])
def test_project_override_failures_do_not_fall_back(tmp_path, capsys, mode):
    import shutil

    fonts = tmp_path / ".doggies/fonts"
    fonts.mkdir(parents=True)
    path = fonts / "markdown-pdf.ttf"
    vera = Path(reportlab.__file__).parent / "fonts/Vera.ttf"
    (tmp_path / "minutes.md").write_text("日本語", encoding="utf-8")
    if mode == "invalid":
        path.write_bytes(b"invalid font")
        expected = "pdf_font_invalid"
    elif mode == "symlink":
        make_symlink(path, vera)
        expected = "pdf_font_outside_project"
    else:
        shutil.copyfile(vera, path)
        expected = "pdf_font_missing_glyph"
        if mode == "weight":
            shutil.copyfile(vera, fonts / "markdown-pdf-bold.ttf")
            (tmp_path / "minutes.md").write_text("# Heading", encoding="utf-8")
            expected = "pdf_bold_font_weight_mismatch"
    assert worker.run_worker(tmp_path, tmp_path / "minutes.md", tmp_path / "output.pdf", tmp_path) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["reason"] == expected
    assert report["font_checks"][0]["font_id"] == "project_regular"
    assert not (tmp_path / "output.pdf").exists()


def test_missing_glyph_diagnostic_is_sorted_and_bounded(tmp_path):
    from doggies.services.markdown_pdf import MinutesPdfError, check_embedded_font

    path = Path(reportlab.__file__).parent / "fonts/Vera.ttf"
    with pytest.raises(MinutesPdfError) as caught:
        check_embedded_font(path, set(range(0x4E00, 0x4E30)))
    assert caught.value.diagnostic is not None
    diagnostic = {"font_id": "project_regular", "version": "project", **caught.value.diagnostic}
    assert diagnostic["missing_count"] == 48 and diagnostic["omitted_count"] == 16
    assert diagnostic["missing_codepoints"] == [f"U+{code:04X}" for code in range(0x4E00, 0x4E20)]
    assert safe_font_checks([diagnostic]) == [diagnostic]
    assert len(json.dumps({"font_checks": [diagnostic]}).encode()) < 8192


@pytest.mark.parametrize(
    "bad",
    [
        {"missing_count": "secret"},
        {"missing_codepoints": ["秘密"]},
        {"weight": True},
        {"version": "/private/path"},
        {"result": "secret"},
        {"extra": "secret"},
        {"missing_codepoints": ["U+110000"], "missing_count": 1, "omitted_count": 0},
        {"missing_codepoints": ["U+2611"] * 33, "missing_count": 33, "omitted_count": 0},
        {"missing_codepoints": ["U+2612", "U+2611"], "missing_count": 2, "omitted_count": 0},
    ],
)
def test_font_metadata_rejects_unsafe_or_malformed_values(bad):
    value = {"font_id": "project_regular", "version": "project", "style": "regular", "result": "invalid", **bad}
    with pytest.raises(ValueError):
        command._safe_report({"status": "failed", "font_checks": [value]})
    assert doctor._pdf_font_diagnostics({"font_checks": [value]}) == {
        "font_diagnostics_error": "pdf_font_diagnostics_invalid"
    }


@pytest.mark.parametrize("platform", ["darwin", "win32", "linux"])
def test_standard_font_candidates_are_os_independent(tmp_path, monkeypatch, platform):
    from doggies import assets

    monkeypatch.setattr(worker.sys, "platform", platform)
    assert worker.select_font(tmp_path) == assets.husky_pdf_fonts_dir() / "NotoSansJP-Regular.ttf"
    assert worker.select_font(tmp_path, bold=True) == assets.husky_pdf_fonts_dir() / "NotoSansJP-Bold.ttf"


@pytest.mark.parametrize("mode", ["absent", "tampered"])
def test_standard_asset_failures_are_named(tmp_path, monkeypatch, capsys, mode):
    import shutil
    from doggies import assets

    root = tmp_path / "runtime/fonts"
    shutil.copytree(assets.husky_pdf_fonts_dir(), root)
    # Put the document in a sibling project so runtime assets stay distinguishable from overrides.
    project_root = tmp_path / "project"
    project_root.mkdir()
    (project_root / "minutes.md").write_text("Document", encoding="utf-8")
    monkeypatch.setattr(assets, "husky_pdf_fonts_dir", lambda: root)
    font = root / "NotoSansJP-Regular.ttf"
    if mode == "absent":
        font.unlink()
    else:
        font.write_bytes(b"tampered")
    assert worker.run_worker(project_root, project_root / "minutes.md", project_root / "pending.pdf", project_root) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["reason"] == ("pdf_font_unavailable" if mode == "absent" else "pdf_font_asset_invalid")
    assert report["font_checks"][0]["font_id"] == "noto_sans_jp_regular"
    assert not (project_root / "pending.pdf").exists()
