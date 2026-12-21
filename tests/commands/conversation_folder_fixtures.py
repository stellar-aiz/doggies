"""会話の記録と会話用フォルダを作るテストの部品（#3364）。記録と履歴は本物の書き手で書き、形を本物に揃える。"""

from __future__ import annotations

import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from doggies.commands import conversation_folders, conversation_history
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


# 両犬で同じ形の会話の記録（Issue #412）。最後に使った日時はターンの日時から決まる。
RECORD = {"title": None, "backend": "claude", "session_id": "sid", "client_id": None}


def save_turn(
    project: Path,
    dog: str,
    key: str,
    *,
    prompt: str = "p",
    reply: str = "r",
    outcome: str = "completed",
    at: datetime | None = None,
    **fields: object,
) -> str:
    """両犬で同じ形の履歴の 1 行を本物の書き手で足し、ターンの鍵を返す（Issue #412）。"""
    turn = f"tk1-{uuid4().hex}"
    row = {
        "run_id": turn,
        "at": (at or datetime.now()).astimezone().isoformat(timespec="seconds"),
        "outcome": outcome,
        "prompt": prompt,
        "reply": reply,
        **fields,
    }
    conversation_history.append_turn(project, dog, key, row)
    return turn


def _conversation(dog: str, project: Path, now: datetime, days: float) -> str:
    key = f"sk1-{uuid4().hex}"
    conversation_history.write_record(project, dog, key, RECORD)
    save_turn(project, dog, key, at=now - timedelta(days=days))
    return key


def husky_conversation(project: Path, now: datetime, days: float) -> str:
    """``days`` 日前に最後のターンがあった会話。"""
    return _conversation("husky", project, now, days)


def doberman_conversation(project: Path, now: datetime, days: float) -> str:
    """``days`` 日前に最後のターンがあった会話。"""
    return _conversation("doberman", project, now, days)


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
