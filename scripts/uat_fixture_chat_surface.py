"""Named long-chat fixture for display/submit scroll acceptance (#2878), no LLM."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from uat_fixture_paths import fixture_home
from doggies.commands.husky import journal as husky
from doggies.commands.doberman import journal as doberman, records
from doggies.paths import user_config_dir


def seed(home: Path) -> Path:
    home = fixture_home(home)
    registry = user_config_dir(home) / "projects.json"
    data = json.loads(registry.read_text(encoding="utf-8"))
    projects = []
    for project_index in range(2):
        project = home / "projects" / f"20261030_chat-scroll-{project_index}"
        projects.append(str(project))
        (project / ".doggies").mkdir(parents=True, exist_ok=True)
        settings = project / ".doggies/settings.json"
        if not settings.exists():
            settings.write_text("{}\n", encoding="utf-8")
        charter = project / "0_KeyContext/charter.md"
        charter.parent.mkdir(parents=True, exist_ok=True)
        if not charter.exists():
            charter.write_text("# Chat scroll acceptance\nDisposable fixture, no client data.\n", encoding="utf-8")
        if not any(item["path"] == str(project) for item in data["projects"]):
            data["projects"].append({"path": str(project), "name": f"chat-scroll-{project_index}"})
        _seed_conversations(project)
    registry.write_text(json.dumps(data, ensure_ascii=False) + "\n", encoding="utf-8")
    # In-memory meeting snapshot for native UI replay; no recording or process starts.
    snapshot = {
        "projectDir": projects[0],
        "projectName": "chat-scroll-0",
        "phase": "live",
        "liveStatus": "listening",
        "statusLine": None,
        "errorMsg": None,
        "transcript": [],
        "rootQuestion": "Scroll acceptance",
        "startedAt": None,
        "stopRequested": False,
        "minutes": None,
        "processExited": False,
        "warnings": [],
        "chatAvailable": False,
        "chatMessages": [{"id": i, "role": "assistant", "text": f"Meeting reply {i}"} for i in range(30)],
    }
    (home / "chat-surface-shepherd.json").write_text(json.dumps({projects[0]: snapshot}) + "\n", encoding="utf-8")
    manifest = home / "chat-surface.json"
    manifest.write_text(
        json.dumps(
            {
                "projects": projects,
                "chats": ["sk1-" + f"{287800 + i:032x}" for i in range(2)],
                "last_line": "LATEST END",
                "shepherd_snapshot": str(home / "chat-surface-shepherd.json"),
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    return manifest


def _seed_conversations(project: Path) -> None:
    for chat in range(2):
        key = "sk1-" + f"{287800 + chat:032x}"
        title = f"Scroll conversation {chat + 1}"
        for turn in range(3):
            run_id = "tk1-" + f"{287800 + chat * 10 + turn:032x}"
            reply = "\n\n".join(f"{title} / turn {turn + 1} / line {line + 1}" for line in range(35)) + "\n\nLATEST END"
            prompt = f"{title}: request {turn + 1}"
            # 履歴は 1 会話 1 JSONL への追記（Issue #384）。作り直すたびに重ねない
            if run_id not in {turn["run_id"] for turn in husky.read_history(project, key)[0]}:
                husky.write_turn(
                    project,
                    run_id=run_id,
                    chat_key=key,
                    prompt=prompt,
                    reply=reply,
                    session_id=None,
                    resume_session_id=None,
                )
            if run_id not in {turn["run_id"] for turn in doberman.turns_of(project, key)}:
                doberman.write_turn(
                    project,
                    run_id,
                    {
                        "session_key": key,
                        "at": f"2026-10-30T08:{chat}{turn}:00+09:00",
                        "prompt": prompt,
                        "outcome": "completed",
                    },
                    reply,
                )
        if not (project / husky.SESSIONS_RELDIR / f"{key}.json").exists():
            husky.write_chat_record(project, chat_key=key, session_id=None, title=title)
        if not (project / records.SESSIONS_RELDIR / f"{key}.json").exists():
            records.write(
                project,
                {
                    "version": 1,
                    "session_key": key,
                    "backend": "claude",
                    "session_id": None,
                    "sent": False,
                    "title": title,
                },
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True, type=Path)
    print(json.dumps({"fixture": "chat_surface", "path": str(seed(parser.parse_args().home))}))
