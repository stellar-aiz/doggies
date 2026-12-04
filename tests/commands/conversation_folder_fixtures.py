"""会話の記録と会話用フォルダを作るテストの部品（#3364）。記録は各犬の書き手で書き、形を本物に揃える。"""

from __future__ import annotations

import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from doggies.commands import conversation_folders
from doggies.commands.doberman import journal as doberman_journal
from doggies.commands.doberman import records as doberman_records
from doggies.commands.husky import journal as husky_journal
from doggies.paths import long_path


def isolate_temp(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """会話用フォルダの置き場を、テストごとの空のフォルダとして返す（#3590）。

    置き場は enforcement で違う（seatbelt は ``~/.doggies/conversations``、bwrap・windows-tool-gate は一時領域）ので、
    HOME と一時領域の両方をテストの中へ向け、``folders_parent()`` の戻りを返す。
    """
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))  # Windows の ``Path.home()``
    assert Path.home().resolve() == home.resolve()  # 実際の HOME ではなく、テストの中へ向いている
    root = tmp_path / "temp"
    root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(root))
    parent = conversation_folders.folders_parent()
    assert parent is not None
    return parent


def husky_conversation(project: Path, now: datetime, days: float, *, resume: bool = True) -> str:
    """``days`` 日前に最後のターンがあった会話。``resume`` なら最新のターンの再開用の記録を置く。"""
    key, turn = f"sk1-{uuid4().hex}", f"tk1-{uuid4().hex}"
    at = now - timedelta(days=days)
    husky_journal.write_chat_record(
        project, chat_key=key, session_id="sid", title=None, backend="claude", now=at - timedelta(hours=1)
    )
    husky_journal.write_turn(
        project, run_id=turn, prompt="p", reply="r", session_id="sid", resume_session_id=None, now=at, chat_key=key
    )
    if resume:
        folder = project / ".doggies/chat/husky/resume"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{key}-{turn}.json").write_text("{}", encoding="utf-8")
    return key


def husky_requests(
    project: Path, requests: list[tuple[datetime, str]], *, title: str | None = None, reply: str = "r"
) -> str:
    """利用者の発言 ``(日時, 本文)`` の並んだ会話（#3551）。応答はどれも ``reply``。"""
    key = f"sk1-{uuid4().hex}"
    husky_journal.write_chat_record(
        project, chat_key=key, session_id="sid", title=title, backend="claude", now=requests[0][0]
    )
    for at, prompt in requests:
        husky_journal.write_turn(
            project, run_id=f"tk1-{uuid4().hex}", prompt=prompt, reply=reply, session_id="sid",
            resume_session_id=None, now=at, chat_key=key,
        )  # fmt: skip
    return key


def doberman_conversation(project: Path, now: datetime, days: float, prompt: str = "p") -> str:
    """``days`` 日前に最後のターンがあった会話（ターンの日時はタイムゾーンつき）。"""
    key, turn = f"sk1-{uuid4().hex}", f"tk1-{uuid4().hex}"
    at = now - timedelta(days=days)
    record = {
        "version": 1,
        "session_key": key,
        "backend": "claude",
        "session_id": "sid",
        "title": None,
        "sent": True,
        "run_id": (at - timedelta(hours=1)).strftime("%Y%m%d-%H%M%S") + "-chat",
    }
    doberman_records.write(project, record, exclusive=True)
    fields = {
        "at": at.astimezone().isoformat(timespec="seconds"),
        "author": None,
        "prompt": prompt,
        "session_key": key,
        "session_id": "sid",
        "resume_session_id": None,
        "outcome": "completed",
    }
    doberman_journal.write_turn(project, turn, fields, "r")
    return key


def make_folder(kind: str, project: Path, key: str, form: str = conversation_folders.PLAIN, size: int = 1000) -> Path:
    """会話を始めた側と同じ識別子で会話用フォルダを作り、中身を置く。"""
    folder = conversation_folders.conversation_folder(kind, project, key, form)
    assert folder is not None
    home = folder / "doggies-claude-home"
    home.mkdir(exist_ok=True)
    (home / "transcript.jsonl").write_bytes(b"x" * size)
    return folder


def exists(folder: Path) -> bool:
    return Path(long_path(folder)).exists()
