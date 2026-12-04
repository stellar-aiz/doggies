"""markdown-to-pdf の入口: 検査してから、一度だけ上書きせずに保存する固定の変換手順。

``"${DOGGIES_BIN:-doggies}" tool exec --python <このフォルダ>/convert.py <project> <入力.md> --output <出力.pdf>``
で 1 回呼ぶ。会話の檻の中で動き、自分を檻の中で実行し直さない。project の外の入力・出力と
symlink は、ここ（と ``pdf_worker.py``）の検査が拒む。Windows の tool-gate ではシェルの
ファイルアクセスを OS が隔離しないので、この検査がその経路の唯一の歯止めになる。

変換は ``pdf_worker.py`` を同じ doggies の ``tool exec --python`` で別プロセスとして起動し、30 秒で
打ち切る。記録は ``.doggies/logs/husky/{日時}-markdown-to-pdf/`` に残り、``doggies doctor husky`` が読む
（出来事 ``pdf_start``・``pdf_phase``・``pdf_worker``・``pdf_result``）。原稿の文字は記録しない。
"""

from __future__ import annotations

import argparse
import ctypes
import errno
import hashlib
import json
import math
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from doggies.services import confinement
from doggies.services.husky_markdown_pdf import safe_font_checks, safe_lines_and_degraded
from doggies.services.runlog import RunLog

from pdf_worker import METHOD, PdfFailure

TIMEOUT_SECONDS = 30
CLEANUP_SECONDS = 5
WORKER = Path(__file__).resolve().with_name("pdf_worker.py")


def worker_command() -> list[str]:
    """Call the same doggies runtime on both frozen and development installations."""
    entry = confinement.frozen_dog_entrypoint()
    if entry is None:
        local = Path(sys.executable).with_name("doggies.exe" if os.name == "nt" else "doggies")
        if not local.is_file():
            raise PdfFailure("pdf_runtime_entry_unavailable")
        entry = [str(local)]
    return [*entry, "tool", "exec", "--python", str(WORKER)]


def _kill_worker(process: subprocess.Popen) -> None:
    deadline = time.monotonic() + CLEANUP_SECONDS
    if os.name == "posix":
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    else:
        # Windows' /T includes descendants; keep termination within the cleanup deadline.
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(process.pid)],
            capture_output=True,
            timeout=CLEANUP_SECONDS,
            check=False,
        )
    process.wait(timeout=max(0.01, deadline - time.monotonic()))


def execute_worker(project: Path, source: Path, destination: Path, image_dir: Path) -> dict:
    """Bound capability checks, conversion and raster validation with one 30-second deadline."""
    started = time.monotonic()
    process = subprocess.Popen(
        [*worker_command(), str(project), str(source), str(destination), str(image_dir)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=os.name == "posix",
    )
    try:
        stdout, _ = process.communicate(timeout=TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        try:
            _kill_worker(process)
        except (OSError, subprocess.TimeoutExpired):
            return {
                "status": "failed",
                "method": METHOD,
                "reason": "pdf_worker_cleanup_failed",
                "worker_seconds": time.monotonic() - started,
                "exit_code": process.returncode,
            }
        if process.stdout is not None:
            process.stdout.close()
        return {
            "status": "failed",
            "method": METHOD,
            "reason": "pdf_worker_timeout",
            "failed_phase": "worker",
            "worker_seconds": time.monotonic() - started,
            "exit_code": process.returncode,
        }
    try:
        if len(stdout) > 8192:
            raise ValueError
        report: dict = _safe_report(json.loads(stdout))
    except (ValueError, UnicodeDecodeError):
        report = {"status": "failed", "reason": "pdf_worker_report_invalid"}
    if process.returncode and report.get("status") == "completed":
        report.update(status="failed", reason="pdf_worker_exit_failed")
    report.update(method=METHOD, exit_code=process.returncode, worker_seconds=time.monotonic() - started)
    return report


def _safe_report(value: object) -> dict:
    if not isinstance(value, dict) or value.get("status") not in ("completed", "failed"):
        raise ValueError("pdf_worker_report_invalid")
    result: dict = {"status": value["status"]}
    if "font_checks" in value:
        result["font_checks"] = safe_font_checks(value["font_checks"])
    result.update(safe_lines_and_degraded(value))
    for key in ("reason", "failed_phase", "error_type", "font"):
        item = value.get(key)
        if isinstance(item, str) and re.fullmatch(r"[A-Za-z][A-Za-z_]{0,99}", item):
            result[key] = item
    if result["status"] == "failed":
        result.setdefault("reason", "pdf_worker_failed")
    pages = value.get("pages")
    if type(pages) is int and pages > 0:
        result["pages"] = pages
    images = value.get("images")
    if type(images) is int and images >= 0:
        result["images"] = images
    phases = value.get("phases")
    if isinstance(phases, dict):
        result["phases"] = {
            key: number
            for key, number in phases.items()
            if key in ("preflight", "render", "validate")
            and isinstance(number, (int, float))
            and not isinstance(number, bool)
            and math.isfinite(number)
            and number >= 0
        }
    if result["status"] == "completed" and ("pages" not in result or "phases" not in result):
        raise ValueError("pdf_worker_report_invalid")
    return result


def publish_pdf(pending: Path, output: Path) -> None:
    """Atomically rename without replacement; hard links are forbidden by confinement."""
    if os.name == "nt":
        os.rename(pending, output)  # Windows MoveFile semantics reject an existing target.
        return
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin":
        rename = libc.renamex_np
        rename.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
        result = rename(os.fsencode(pending), os.fsencode(output), 4)  # RENAME_EXCL
    else:
        rename = getattr(libc, "renameat2", None)
        if rename is None:
            raise PdfFailure("pdf_atomic_publication_unavailable", phase="publish")
        rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        result = rename(-100, os.fsencode(pending), -100, os.fsencode(output), 1)  # AT_FDCWD, RENAME_NOREPLACE
    if result != 0:
        number = ctypes.get_errno()
        if number == errno.EEXIST:
            raise FileExistsError(number, "pdf_output_exists")
        raise OSError(number, "pdf_publication_failed")


def _project_path(project: Path, name: str, role: str) -> Path:
    path = project / name
    if not path.resolve().is_relative_to(project):
        raise PdfFailure(f"pdf_{role}_outside_project")
    return path


def _prepare(project: Path, source_name: str, output_name: str) -> tuple[Path, Path, bytes]:
    source = _project_path(project, source_name, "input")
    output = _project_path(project, output_name, "output")
    if not source.is_file() or source.suffix.lower() != ".md":
        raise PdfFailure("pdf_input_invalid")
    if output.suffix.lower() != ".pdf":
        raise PdfFailure("pdf_output_invalid")
    if output.exists() or output.is_symlink():
        raise PdfFailure("pdf_output_exists")
    with source.open("rb") as handle:
        content = handle.read(1_000_001)
    if len(content) > 1_000_000:
        raise PdfFailure("pdf_input_too_large")
    output.parent.mkdir(parents=True, exist_ok=True)
    _project_path(project, output_name, "output")
    if not output.parent.is_dir():
        raise PdfFailure("pdf_output_directory_invalid")
    return source, output, content


def _convert(project: Path, source_name: str, output_name: str, log: RunLog) -> dict:
    started = time.monotonic()
    source, output, content = _prepare(project, source_name, output_name)
    with tempfile.TemporaryDirectory(prefix=".markdown-pdf-", dir=output.parent) as temporary:
        root = Path(temporary)
        snapshot = root / source.name
        snapshot.write_bytes(content)
        pending = root / "pending.pdf"
        log.event_sync("pdf_phase", phase="prepare", seconds=time.monotonic() - started, method=METHOD)
        # 相対パスの画像は、写しではなく原稿のフォルダを基準に解決する。
        report = execute_worker(project, snapshot, pending, source.parent)
        log.event_sync("pdf_worker", **report)
        if report["status"] != "completed":
            log.write_summary(**report, error=report["reason"])
            log.mark_failed(report["reason"])
            return report
        started = time.monotonic()
        if hashlib.sha256(source.read_bytes()).digest() != hashlib.sha256(content).digest():
            raise PdfFailure("pdf_input_changed", phase="publish")
        _project_path(project, output_name, "output")
        if not pending.is_file():
            raise PdfFailure("pdf_output_missing", phase="publish")
        # Platform no-replace rename preserves the sandbox prohibition on hard links.
        try:
            publish_pdf(pending, output)
        except FileExistsError as exc:
            raise PdfFailure("pdf_output_exists", phase="publish") from exc
        except OSError as exc:
            raise PdfFailure("pdf_publication_failed", phase="publish") from exc
        report["output"] = str(output.relative_to(project))
        log.event_sync("pdf_phase", phase="publish", seconds=time.monotonic() - started, method=METHOD)
        return report


def run_markdown_pdf(dir: str, source: str, output: str) -> int:
    project = Path(dir).resolve()
    if not project.is_dir():
        print(json.dumps({"status": "failed", "reason": "project_directory_missing"}))
        return 1
    source_name = os.path.relpath(project / source, project)
    output_name = os.path.relpath(project / output, project)
    if not (project / ".doggies/logs/husky").resolve().is_relative_to(project):
        print(json.dumps({"status": "failed", "reason": "pdf_log_outside_project"}))
        return 1
    started = time.monotonic()
    with RunLog(cwd=project, dog="husky", run_kind="markdown-to-pdf") as log:
        log.event_sync("pdf_start", method=METHOD, timeout_seconds=TIMEOUT_SECONDS)
        try:
            report: dict = _convert(project, source_name, output_name, log)
        except Exception as exc:  # noqa: BLE001 — never log raw I/O or renderer messages
            reason = str(exc) if isinstance(exc, PdfFailure) else "pdf_command_failed"
            report = {
                "status": "failed",
                "method": METHOD,
                "reason": reason,
                "error_type": type(exc).__name__,
                "failed_phase": exc.phase if isinstance(exc, PdfFailure) else "command",
            }
            log.mark_failed(reason)
            log.write_summary(error=reason)
        report.update(runlog=str(log.dir.relative_to(project)), total_seconds=time.monotonic() - started)
        log.event_sync("pdf_result", **report)
        log.write_summary(**{key: value for key, value in report.items() if key != "status"})
    print(json.dumps(report, ensure_ascii=False))
    return int(report["status"] != "completed")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="convert.py", description="日本語Markdown議事録を固定手順でPDF化する。")
    parser.add_argument("dir", help="project のディレクトリ（会話の cwd なら .）")
    parser.add_argument("source", help="project 内の .md")
    parser.add_argument("--output", required=True, help="project 内の新しい PDF の出力パス。既存は上書きしない。")
    args = parser.parse_args(argv)
    return run_markdown_pdf(args.dir, args.source, args.output)


if __name__ == "__main__":
    raise SystemExit(main())
