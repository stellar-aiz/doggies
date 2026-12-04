"""Doberman 履歴 UI 用の隔離 project A/B と既存形式の成功ターンを作る（#2633）。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from uat_fixture_paths import fixture_home

from doggies.commands.doberman.journal import TURNS_RELDIR, write_turn
from doggies.paths import user_config_dir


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
    corrupt = project_a / TURNS_RELDIR / "20261021-150000-reframe.md"
    if not corrupt.exists():
        corrupt.write_text("broken", encoding="utf-8")
    manifest = home / "doberman-history.json"
    manifest.write_text(
        json.dumps({"project_a": str(project_a), "project_b": str(project_b)}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True, type=Path)
    print(json.dumps({"fixture": "doberman-history", "path": str(seed(parser.parse_args().home))}))
