"""Compatibility shim for callers that still import legacy Claude helpers.

The SDK plumbing now lives in ``services/llm/backend/claude.ClaudeBackend``.
This module keeps a narrow set of utilities and re-exports so the rest of
the codebase (mostly husky / shepherd / display modules) can continue to
import the legacy symbols.

What this module exports:

- ``PostMeetingMetrics`` / ``ListenResult`` — re-exports of ``TurnMetrics`` /
  ``TurnResult``. Retire the aliases once display / telemetry / domain
  ports migrate to the canonical names.
- ``debug_log_path`` — resolves the SDK ``debug-file`` target to the current
  ``RunLog`` directory (or a timestamped fallback when no RunLog is active).
  The Claude backend uses it while building SDK options.
- ``project_display_name`` — small helper used by shepherd UI; not
  SDK-related, just lives here historically.
- ``_rel_posix`` — path normalisation helper required by husky's OneDrive
  workaround (NFD ↔ NFC mismatch on Japanese paths).
- ``_extract_json_block`` — compatibility alias for the domain JSON extractor.
"""

from __future__ import annotations

from pathlib import Path

from doggies.domain.common.json_text import extract_json_block as _extract_json_block
from doggies.domain.common.ports import ListenResult, PostMeetingMetrics, TurnMetrics, TurnResult
from doggies.paths import LOGS_DIR

__all__ = [
    "ListenResult",
    "PostMeetingMetrics",
    "TurnMetrics",
    "TurnResult",
    "debug_log_path",
    "project_display_name",
    "_rel_posix",
    "_extract_json_block",
]


def project_display_name(dir_path: Path) -> str:
    """Return the project's human-readable name, which is just its directory name."""
    return dir_path.name


def debug_log_path(cwd: Path) -> Path:
    """Return the SDK ``debug-file`` target for the current run.

    Inside a ``RunLog`` context (husky take / shepherd listen / ...), returns
    the run-scoped path ``{run_dir}/claude-debug.log`` so every artefact of a
    run lives in one directory. Outside any ``RunLog`` (commands not yet
    migrated to the unified runlog), falls back to a legacy per-call
    timestamped path directly under ``.doggies/logs/``.
    """
    from datetime import datetime

    from doggies.services.runlog import current_runlog

    runlog = current_runlog()
    if runlog is not None and hasattr(runlog, "debug_path"):
        runlog.ensure_dir()
        return runlog.debug_path  # record scope（plugin の turn）の中なら turn ごとのファイル（#2313）

    log_dir = cwd / LOGS_DIR
    log_dir.mkdir(parents=True, exist_ok=True)
    return log_dir / f"claude-debug-{datetime.now().strftime('%Y%m%d-%H%M%S')}.log"


def _rel_posix(p: Path, cwd: Path) -> str:
    """Return ``p`` as a POSIX string relative to ``cwd`` when possible.

    Why: OneDrive 配下では Python の ``Path.__str__()`` が NFD（分解済み）で返す
    日本語パスを LLM が NFC（合成済み）で再生成してしまい、Claude Code の Read/
    Write が別ファイルに解決されて「File does not exist」や `research_is_complete`
    の誤判定を引き起こす。プロンプト上のパスを cwd 相対に揃えれば正規化不一致の
    ある親ディレクトリ部分をエージェントが組み立てずに済む。
    """
    try:
        return p.resolve().relative_to(cwd.resolve()).as_posix()
    except ValueError:
        return p.as_posix()
