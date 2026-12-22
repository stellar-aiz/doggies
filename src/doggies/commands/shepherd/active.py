"""``doggies shepherd active``: 今この端末で録音中の会議を返す（Issue #306）。

desktop の画面が読み込み直されると、録音の子のハンドルを失い、録音だけが裏で続く。desktop が続いている録音を
見つけ直して止めるための読み取り経路。会議後処理・作り直し・取り込み・異常終了の残骸は録音中に数えない。
保存済みの録音をやり直す ``recordings.py`` とは関心が別（こちらは今動いている録音だけを見る）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import click

if TYPE_CHECKING:
    from pathlib import Path


def active_recordings(project_dir: "Path") -> tuple[list[dict], bool]:
    """``project_dir`` で今録音中の会議を新しい順で返す（Issue #306）。2 つ目は全セッションを確かめられたか。

    録音中 = 録音中の目印（``listen.recording``）があり、目印に書かれた録音の pid が生きていて、かつその
    セッションのロック（#2893）が持たれている。目印は録音中だけ置かれるので会議後処理を除け、pid は異常終了の
    残骸を除ける（残骸のセッションを作り直し・取り込みがロックしていても、録音の pid は死んでいる）。
    ロックは目印のあるセッションだけ確かめる（作り直しを一瞬断る範囲を狭める。#2931）。
    確かめられないセッションは録音中にせず、``False`` を返す（呼ぶ側が「録音が終わった」と取り違えないため）。
    ``stop_requested`` は停止の目印が書かれた後、録音を畳み終えるまでの間。
    """
    import sys

    from doggies.commands.shepherd.listen_ipc import HOST_STOP_SENTINEL_FILENAME, LISTEN_RECORDING_FILENAME
    from doggies.commands.shepherd.session_guard import session_busy
    from doggies.paths import SESSIONS_DIR
    from doggies.services.scope_lock import process_alive

    def unknown(session_ts: str, cause: str) -> None:
        # 理由は stderr（desktop 経由なら applog）に残す。
        print(
            f"doggies: shepherd active: セッション {session_ts} の録音中を確かめられません（{cause}）",
            file=sys.stderr,
        )

    sessions_root = project_dir / SESSIONS_DIR
    if not sessions_root.is_dir():
        return [], True
    active: list[dict] = []
    checked = True
    for session_dir in sorted(sessions_root.iterdir(), key=lambda d: d.name, reverse=True):
        marker = session_dir / LISTEN_RECORDING_FILENAME
        try:
            pid_text = marker.read_text(encoding="utf-8")
        except FileNotFoundError:
            continue
        except OSError as exc:
            unknown(session_dir.name, type(exc).__name__)
            checked = False
            continue
        if not pid_text.strip().isdigit() or not process_alive(int(pid_text)):
            continue
        busy, cause = session_busy(project_dir, session_dir.name)
        if busy is None:
            unknown(session_dir.name, str(cause))
            checked = False
        if not busy:
            continue
        active.append(
            {
                "session_ts": session_dir.name,
                "stop_requested": (session_dir / HOST_STOP_SENTINEL_FILENAME).exists(),
            }
        )
    return active, checked


def run_active(project_dirs: "tuple[str, ...]", *, json_output: bool = False) -> None:
    """``shepherd active`` の本体（Issue #306）。案件ごとの録音中の会議を 1 度だけ出す。

    desktop は起動時に登録済みの全案件を 1 回で問い合わせる（案件の数だけ Python を起動しない）。
    存在しない案件は空として返す（登録済みの案件が消えていても、他の案件の発見を止めない）。
    読めなかった案件は ``checked: false`` で返す。
    """
    import json
    import sys
    from datetime import datetime
    from pathlib import Path

    from doggies.commands.jsonl_wire import write_utf8_line

    projects = []
    for project_dir in project_dirs:
        try:
            abs_dir = Path(project_dir).resolve()
            recordings, checked = active_recordings(abs_dir) if abs_dir.is_dir() else ([], True)
        except OSError as exc:
            # 読めない案件が 1 つあっても、他の案件の録音は見つけ直す。理由名だけを stderr（applog）に残す。
            print(f"doggies: shepherd active: 案件を確かめられません（{type(exc).__name__}）", file=sys.stderr)
            recordings, checked = [], False
        # checked=false は「録音が無い」ではなく「確かめられなかった」（一時的に読めない OneDrive 等）。
        projects.append({"project_dir": project_dir, "checked": checked, "recordings": recordings})

    if json_output:
        envelope = {
            "ts": datetime.now().isoformat(timespec="milliseconds"),
            "level": "info",
            "stage": None,
            "event": "active_recordings",
            "payload": {"projects": projects},
        }
        write_utf8_line(sys.stdout, json.dumps(envelope, ensure_ascii=False))
        return
    for project in projects:
        for rec in project["recordings"]:
            state = "停止要求済み" if rec["stop_requested"] else "録音中"
            print(f"{project['project_dir']}  {rec['session_ts']}  [{state}]")


@click.command("active")
@click.argument("dirs", nargs=-1, required=True)
@click.option(
    "--json",
    "json_output",
    is_flag=True,
    default=False,
    help="Emit a single active_recordings JSON Lines envelope on stdout instead of a human list.",
)
def active_cmd(dirs: tuple[str, ...], json_output: bool) -> None:
    """今この端末で録音中の会議を案件ごとに返す（Issue #306）。

    画面が読み込み直された desktop が、続いている録音を見つけ直して止めるための読み取り経路。
    会議後処理・作り直し・取り込み中や、異常終了で残ったセッションは含めない。
    """
    run_active(dirs, json_output=json_output)
