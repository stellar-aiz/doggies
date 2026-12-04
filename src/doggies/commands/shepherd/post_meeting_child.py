"""議事録の子の RunLog を、会議後処理の親の RunLog から辿る（#2985）。

議事録は confined の子（``shepherd post-meeting-minutes``）が書き、保存先の記録
（``post_meeting_minutes_saved``）も子の RunLog に残る。子は自分の run_id を session の sidecar に書き、
親は子の終了後にそれを読んで ``post_meeting_minutes_child`` に残す。doctor はこれをたどって子の run を開く。
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path

from doggies.commands.shepherd.broadcast import _record_runlog


def minutes_run_sidecar_path(session_dir: Path) -> Path:
    """議事録の子が自分の RunLog の run_id を親へ返す sidecar（#2985）。"""
    return session_dir / ".post-meeting-minutes-run.json"


def write_minutes_run_id(session_dir: Path, run_id: str) -> None:
    """子の run_id を刻む。書けなくても議事録は止めない（親は「返らなかった」と残す）。"""
    with contextlib.suppress(OSError):
        minutes_run_sidecar_path(session_dir).write_text(json.dumps({"run_id": run_id}), encoding="utf-8")


def record_minutes_child(session_dir: Path, exit_code: int | None) -> None:
    """議事録の子の RunLog を、親の RunLog から辿れるようにする（#2985）。

    議事録の保存先（``post_meeting_minutes_saved``）は子の RunLog に残るので、doctor はこの記録から
    子の run を開く。sidecar は spawn 前に消しているので、読めた run_id は今回の子が書いたもの。
    ``exit_code`` が ``None`` なのは子の起動・待機が例外で終わった場合。
    """
    try:
        payload = json.loads(minutes_run_sidecar_path(session_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        payload = None
    run_id = payload.get("run_id") if isinstance(payload, dict) else None
    if isinstance(run_id, str) and run_id:
        _record_runlog("post_meeting_minutes_child", stage="post_meeting", child_run_id=run_id, exit_code=exit_code)
        return
    _record_runlog(
        "post_meeting_minutes_child",
        stage="post_meeting",
        level="warn",
        exit_code=exit_code,
        reason="child_run_id_not_written",
    )
