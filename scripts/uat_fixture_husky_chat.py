"""New conversation records and independent projects for Desktop chat UAT (#2686)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from doggies.commands.husky.journal import SESSIONS_RELDIR, write_chat_record, write_turn
from doggies.paths import user_config_dir


def seed(home: Path) -> Path:
    home = home.resolve()
    if not home.is_relative_to(Path("/tmp/doggies-uat").resolve()):
        raise ValueError("fixture_home_required")
    registry = user_config_dir(home) / "projects.json"
    data = json.loads(registry.read_text())
    projects = []
    for suffix in ("a", "b"):
        project = home / "projects" / f"20261023_chat-{suffix}"
        (project / ".doggies").mkdir(parents=True, exist_ok=True)
        (project / ".doggies/settings.json").write_text("{}\n")
        (project / "notes.md").write_text("# 検証資料\n合言葉は青いハスキーです。\n")
        if not any(Path(row["path"]).resolve() == project for row in data["projects"]):
            data["projects"].append({"path": str(project), "name": f"chat-{suffix}"})
        projects.append(str(project))
    project = Path(projects[0])
    keys = {}
    for index, label in enumerate(("保存済み会話", "未送信の会話", "壊れた会話", "削除中の会話"), 268600):
        key = "sk1-" + f"{index:032x}"
        keys[label] = key
        path = project / SESSIONS_RELDIR / f"{key}.json"
        if path.exists():
            continue
        write_chat_record(project, chat_key=key, session_id=None, title=label)
        if label == "保存済み会話":
            write_turn(
                project,
                chat_key=key,
                run_id="tk1-" + f"{index:032x}",
                prompt="検証用の依頼",
                reply="検証用の保存済み応答です。",
                session_id=None,
                resume_session_id=None,
            )
        if label == "壊れた会話":
            path.write_text("{broken\n")
        if label == "削除中の会話":
            value = json.loads(path.read_text())
            path.write_text(json.dumps({**value, "deleting": True}) + "\n")
    _seed_old_artifacts(project)
    registry.write_text(json.dumps(data, ensure_ascii=False) + "\n")
    target = home / "husky-chat.json"
    target.write_text(json.dumps({"projects": projects, "records": keys}, ensure_ascii=False) + "\n")
    return target


def _seed_old_artifacts(project: Path) -> None:
    # Deliberately invalid old artifacts must never be opened by the new path.
    for name in ("conversations", "titles", "in-flight", "stop", "delete-ops"):
        old = project / ".doggies/chat/husky" / name / "legacy.json"
        old.parent.mkdir(parents=True, exist_ok=True)
        if not old.exists():
            old.write_text("invalid old state: do not read\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True, type=Path)
    print(json.dumps({"fixture": "husky-chat", "path": str(seed(parser.parse_args().home))}))
