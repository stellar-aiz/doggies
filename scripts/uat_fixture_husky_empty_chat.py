"""空チャット再利用（#2512）の名前付きUI fixture。顧客データ・LLMは使わない。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from uat_fixture_paths import fixture_home
from doggies.paths import user_config_dir


def seed(home: Path) -> Path:
    home = fixture_home(home)
    registry = user_config_dir(home) / "projects.json"
    data = json.loads(registry.read_text(encoding="utf-8"))
    projects = []
    for suffix in ("a", "b"):
        project = home / "projects" / f"20260101_empty-chat-{suffix}"
        (project / ".doggies").mkdir(parents=True, exist_ok=True)
        (project / ".doggies/settings.json").write_text("{}\n", encoding="utf-8")
        (project / "notes.md").write_text("# 空チャット検証用の資料\n", encoding="utf-8")
        if not any(Path(row["path"]).resolve() == project for row in data["projects"]):
            data["projects"].append({"path": str(project), "name": f"empty-chat-{suffix}"})
        projects.append(str(project))
    registry.write_text(json.dumps(data, ensure_ascii=False) + "\n", encoding="utf-8")
    target = home / "husky-empty-chat.json"
    target.write_text(json.dumps({"projects": projects}, ensure_ascii=False) + "\n", encoding="utf-8")
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True, type=Path)
    print(json.dumps({"fixture": "husky-empty-chat", "path": str(seed(parser.parse_args().home))}))
