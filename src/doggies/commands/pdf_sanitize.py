"""``doggies file sanitize-pdf`` — desktop の共通の画面に見せる前に、PDF の中の「動くもの」を取り除く（#3140 / #3337）。

desktop（``desktop/src-tauri/src/pdf_preview.rs``）が、project の中から読んだ PDF のバイト列を OS の一時フォルダに書き、
このコマンドに渡す。このコマンドは project の中のファイルを読み書きしない（入力も出力も一時フォルダ）。project は
端末上の RunLog の案件を識別するためだけに使う。

標準出力には結果を 1 行の JSON で出す（``{"outcome": ..., "kind": ...}``）。終了コードは成功で 0、失敗で 1。
RunLog（``~/.doggies/logs/projects/<案件キー>/file/<時刻>-sanitize-pdf``）に ``pdf_sanitize`` の記録を 1 件残す。
ファイル名や中身は残さない。
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from doggies.commands.jsonl_wire import write_utf8_line
from doggies.services.pdf_sanitize import PdfSanitizeError, sanitize, scan
from doggies.services.runlog import RunLog

#: desktop の PDF の上限（``fsread.rs`` の ``PDF_PREVIEW_MAX_BYTES``）と同じ。
MAX_INPUT_BYTES = 20 * 1024 * 1024


def run_sanitize_pdf(project_dir: str, input_path: str, output_path: str) -> int:
    project = Path(project_dir)
    source, target = Path(input_path), Path(output_path)
    record: dict = {
        "outcome": None,
        "kind": None,
        "bytes_in": None,
        "bytes_out": None,
        "before": None,
        "encrypted": None,
        "truncated": None,
        "duration_ms": None,
    }
    started = time.monotonic()
    with RunLog(cwd=project, dog="file", run_kind="sanitize-pdf") as runlog:
        try:
            if target.exists():
                raise PdfSanitizeError("output_exists", "output already exists")
            size = source.stat().st_size
            record["bytes_in"] = size
            if size > MAX_INPUT_BYTES:
                raise PdfSanitizeError("too_large", f"{size} bytes")
            data = source.read_bytes()
            before = scan(data)
            record.update(before=before.active, encrypted=before.encrypted, truncated=before.truncated)
            output, info = sanitize(data)
            record.update(info)
            # 既存を上書きしない（呼び出し側が作った空でない一時フォルダの中の、まだ無い名前にだけ書く）。
            with target.open("xb") as handle:
                handle.write(output)
            record.update(outcome="sanitized", bytes_out=len(output))
        except PdfSanitizeError as exc:
            record.update(outcome="failed", kind=exc.kind)
        except OSError as exc:
            record.update(outcome="failed", kind="io", error=type(exc).__name__)
        finally:
            record["duration_ms"] = round((time.monotonic() - started) * 1000)
            runlog.event_sync("pdf_sanitize", stage="file", **record)
            if record["outcome"] != "sanitized":
                runlog.mark_failed(record["kind"] or "crashed")
    write_utf8_line(sys.stdout, json.dumps({"outcome": record["outcome"], "kind": record["kind"]}, ensure_ascii=False))
    return 0 if record["outcome"] == "sanitized" else 1
