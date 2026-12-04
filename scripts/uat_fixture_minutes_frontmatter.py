"""Minutes with and without the common frontmatter for desktop UAT (#3202).

frontmatter 付きの議事録は本番の書き込み（``_write_minutes_md``）で作るので、Shepherd が書く形そのものになる。
LLM は使わない。
"""

import argparse
import json
from pathlib import Path

from uat_fixture_paths import fixture_home

from doggies.domain.shepherd.parsers import parse_minutes_fields
from doggies.domain.shepherd.session import _write_minutes_md
from doggies.services import shepherd_session_manifest
from doggies.paths import user_config_dir

SESSION = "20261114-103000"
LEGACY = "20261101_1000_旧形式の定例.md"
BODY = """# 定例: 予算 #2 "見直し"

**日時**: 2026/11/14 10:30 - 11:15
**参加者**: 山田、佐藤

---

## 要点

- 来期の予算案を承認した

## 議事詳細

### 1. 予算の見直し

来期の予算案について議論し、承認した。
"""
FIELDS = {"participants": ["山田", "佐藤"], "agenda": ["予算の見直し"]}


def seed(home: Path) -> Path:
    home = fixture_home(home)
    project = home / "projects/20260101_minutes-frontmatter"
    for relative, body in (
        (".doggies/settings.json", "{}\n"),
        ("0_KeyContext/charter.md", "# Minutes frontmatter UAT\n"),
        (f"1_Communication/Minutes/{LEGACY}", "# 旧形式の定例\n\n**参加者**: 山田\n\n本文（frontmatter なし）\n"),
    ):
        target = project / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            target.write_text(body, encoding="utf-8")
    session = project / ".doggies/sessions" / SESSION
    session.mkdir(parents=True, exist_ok=True)
    shepherd_session_manifest.record_language(session, "ja")
    shepherd_session_manifest.record_source_type(session, "live_meeting")
    shepherd_session_manifest.update(
        session, sources={"mic": {"started_at": 1000.0, "ended_at": 3700.0, "frames": 1, "incomplete": False}}
    )
    minutes = _write_minutes_md(BODY, project, SESSION, parse_minutes_fields(json.dumps(FIELDS)))
    assert minutes is not None
    registry = user_config_dir(home) / "projects.json"
    data = json.loads(registry.read_text(encoding="utf-8"))
    if not any(Path(row["path"]).resolve() == project.resolve() for row in data["projects"]):
        data["projects"].append({"path": str(project), "name": "minutes-frontmatter"})
    registry.write_text(json.dumps(data, ensure_ascii=False) + "\n", encoding="utf-8")
    target = home / "minutes-frontmatter.json"
    payload = {"project": str(project), "with_frontmatter": minutes.name, "without_frontmatter": LEGACY}
    target.write_text(json.dumps(payload, ensure_ascii=False) + "\n", encoding="utf-8")
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True, type=Path)
    print(json.dumps({"fixture": "minutes_frontmatter", "path": str(seed(parser.parse_args().home))}))
