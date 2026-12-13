"""Doberman 履歴 UI 用の隔離 project A/B を作る（#2633）。

旧形式（会話の鍵の無い）成功ターンと破損記録に加え、現行形式の会話として、題名つき・無題・
会話記録（再開情報）の欠けた会話を A に置く（#180）。旧形式は一覧に出ず、ファイルは残る。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from uat_fixture_paths import fixture_home

from doggies.commands.doberman import records as chat_records
from doggies.commands.doberman.journal import TURNS_RELDIR, write_turn
from doggies.paths import user_config_dir


def _seed_current(project: Path) -> dict[str, tuple[str, str | None, str]]:
    """現行形式の会話（題名つき・無題・会話記録の欠けた会話）を置く（#180）。"""
    current = {
        "titled": ("sk1-" + "1" * 32, "題名つきの会話", "2026-10-22T10:00:00+09:00"),
        "untitled": ("sk1-" + "2" * 32, None, "2026-10-22T11:00:00+09:00"),
        "record_missing": ("sk1-" + "3" * 32, "記録が欠けた会話", "2026-10-22T12:00:00+09:00"),
    }
    for name, (key, title, at) in current.items():
        run_id = "tk1-" + key[-32:]
        if not (project / TURNS_RELDIR / f"{run_id}.md").exists():
            write_turn(
                project,
                run_id,
                {
                    "at": at,
                    "author": "alice",
                    "prompt": f"{name} の依頼",
                    "session_key": key,
                    "session_id": f"fixture-{name}",
                    "outcome": "completed",
                },
                f"{name} の回答",
            )
        if name != "record_missing" and chat_records.read(project, key) is None:
            record = {"version": 1, "session_key": key, "backend": "claude", "session_id": f"fixture-{name}"}
            chat_records.write(project, record | {"title": title, "sent": True})
    return current


def seed(home: Path) -> Path:
    home = fixture_home(home)
    registry = user_config_dir(home) / "projects.json"
    if not registry.is_file():
        raise ValueError("fixture_registry_missing")
    project_a = home / "projects/20260101_uat-dummy"
    project_b = home / "projects/20261021_doberman-history-b"
    (project_b / "0_KeyContext").mkdir(parents=True, exist_ok=True)
    (project_b / ".doggies").mkdir(parents=True, exist_ok=True)
    (project_b / ".doggies/settings.json").write_text("{}\n", encoding="utf-8")
    for name in ("charter.md", "stakeholders.md"):
        path = project_b / "0_KeyContext" / name
        if not path.exists():
            path.write_text(f"# B {name}\n", encoding="utf-8")

    entries = json.loads(registry.read_text(encoding="utf-8"))
    if not any(item["path"] == str(project_b) for item in entries["projects"]):
        entries["projects"].append({"path": str(project_b), "name": "doberman-history-b"})
        registry.write_text(json.dumps(entries, ensure_ascii=False) + "\n", encoding="utf-8")

    records = [
        (
            project_a,
            "20261021-100000-reframe",
            "2026-10-21T10:00:00+09:00",
            "alice",
            "a1",
            None,
            "最初の文脈確認",
            "一回目の回答",
            True,
        ),
        (
            project_a,
            "20261021-110000-reframe",
            "2026-10-21T11:00:00+09:00",
            "alice",
            "a2",
            "a1",
            "続きの確認",
            "二回目の回答",
            False,
        ),
        (
            project_a,
            "20261021-120000-reframe",
            "2026-10-21T12:00:00+09:00",
            "alice",
            "a3",
            "a2",
            "最後の確認",
            "三回目の回答",
            None,
        ),
        (
            project_a,
            "20261021-130000-reframe",
            "2026-10-21T13:00:00+09:00",
            None,
            None,
            None,
            "別の会話",
            "別会話の回答",
            False,
        ),
        (
            project_b,
            "20261021-140000-reframe",
            "2026-10-21T14:00:00+09:00",
            "bob",
            None,
            None,
            "B の会話",
            "B の回答",
            False,
        ),
    ]
    for project, run_id, at, author, session, resume, prompt, reply, changed in records:
        if not (project / TURNS_RELDIR / f"{run_id}.md").exists():
            write_turn(
                project,
                run_id,
                {
                    "at": at,
                    "author": author,
                    "origin": "manual",
                    "session_id": session,
                    "resume_session_id": resume,
                    "prompt": prompt,
                    "key_context_changed": changed,
                    "memory_changed": False,
                },
                reply,
            )
    current = _seed_current(project_a)
    corrupt = project_a / TURNS_RELDIR / "20261021-150000-reframe.md"
    if not corrupt.exists():
        corrupt.write_text("broken", encoding="utf-8")
    manifest = home / "doberman-history.json"
    manifest.write_text(
        json.dumps(
            {
                "project_a": str(project_a),
                "project_b": str(project_b),
                "current_chat_keys": {name: key for name, (key, _, _) in current.items()},
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True, type=Path)
    print(json.dumps({"fixture": "doberman-history", "path": str(seed(parser.parse_args().home))}))
