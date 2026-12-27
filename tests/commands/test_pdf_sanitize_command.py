"""``doggies file sanitize-pdf``（#3140 / #3337）。入出力は一時フォルダ、RunLog は project。"""

from __future__ import annotations

import json
from pathlib import Path

from click.testing import CliRunner

from doggies.services.runlog_paths import project_logs
from doggies.cli import cli
from doggies.services.pdf_sanitize import scan

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "pdf"


def _records(project: Path) -> list[dict]:
    runs = sorted((project_logs(project) / "file").iterdir())
    assert runs and runs[-1].name.endswith("sanitize-pdf")
    lines = []
    for path in runs[-1].rglob("*.jsonl"):
        lines += [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [line for line in lines if line.get("event") == "pdf_sanitize"]


def test_writes_a_sanitized_pdf_and_records_it(tmp_path: Path) -> None:
    project, work = tmp_path / "proj", tmp_path / "work"
    project.mkdir()
    work.mkdir()
    out = work / "out.pdf"
    result = CliRunner().invoke(
        cli, ["file", "sanitize-pdf", str(project), str(FIXTURES / "js_launch_uri.pdf"), "--output", str(out)]
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.output.strip().splitlines()[-1]) == {"outcome": "sanitized", "kind": None}
    assert scan(out.read_bytes()).active == {}
    record = _records(project)[-1]["payload"]
    assert record["outcome"] == "sanitized"
    assert record["before"] == {"JavaScript": 3, "JS": 2, "Launch": 1}
    assert "js_launch_uri" not in json.dumps(record)  # ファイル名は残さない


def test_fails_without_writing_when_pdfium_cannot_read(tmp_path: Path) -> None:
    project, work = tmp_path / "proj", tmp_path / "work"
    project.mkdir()
    work.mkdir()
    out = work / "out.pdf"
    result = CliRunner().invoke(
        cli, ["file", "sanitize-pdf", str(project), str(FIXTURES / "fake_html.pdf"), "--output", str(out)]
    )
    assert result.exit_code == 1
    assert json.loads(result.output.strip().splitlines()[-1]) == {"outcome": "failed", "kind": "unreadable"}
    assert not out.exists()
    assert _records(project)[-1]["payload"]["kind"] == "unreadable"


def test_does_not_overwrite_an_existing_output(tmp_path: Path) -> None:
    project, work = tmp_path / "proj", tmp_path / "work"
    project.mkdir()
    work.mkdir()
    out = work / "out.pdf"
    out.write_bytes(b"keep")
    result = CliRunner().invoke(
        cli, ["file", "sanitize-pdf", str(project), str(FIXTURES / "clean_pages5.pdf"), "--output", str(out)]
    )
    assert result.exit_code == 1
    assert json.loads(result.output.strip().splitlines()[-1])["kind"] == "output_exists"
    assert out.read_bytes() == b"keep"
