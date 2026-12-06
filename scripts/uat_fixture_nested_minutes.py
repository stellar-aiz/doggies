"""Three archived minutes and a routine for desktop UAT (#3201).

#3223 adds the root minutes index and a minuted meeting whose minutes were moved to a month folder.
#3493: the machine index lives in .doggies/index/minutes/, so the root INDEX.md is a hand-written one.
Issue #35: outside .doggies/ an INDEX.md is just a Markdown file, so the root INDEX.md is listed as minutes.
"""

import argparse
import json
from pathlib import Path

from uat_fixture_paths import fixture_home

from doggies.paths import user_config_dir

MINUTES = (
    "20261101_1000_current.md",
    "202610/20261020_1000_month.md",
    "2026/202610/20261010_1000_year.md",
)
MOVED_SESSION = "20261020-100000"


def _minutes_body(name: str) -> str:
    return f"# {Path(name).stem}\n\nArchived minutes fixture: {name}\n"


# A hand-written index without the generated mark: patrol keeps it, and it is listed as minutes (#3493, Issue #35).
INDEX_BODY = "# 議事録の一覧\n\n人が書いた目次です。\n"


def seed(home: Path) -> Path:
    home = fixture_home(home)
    project = home / "projects/20260101_nested-minutes"
    for relative, body in (
        (".doggies/settings.json", "{}\n"),
        ("0_KeyContext/charter.md", "# Nested minutes UAT\n"),
        (
            "3_Work/Routine/review/SKILL.md",
            "---\nname: review\ndescription: 議事録の決定事項を整理する\n---\n# Review\n議事録の決定事項を整理する。\n",
        ),
        *((f"1_Communication/Minutes/{name}", _minutes_body(name)) for name in MINUTES),
        # Issue #35: the root INDEX.md is listed as minutes like any other Markdown file.
        ("1_Communication/Minutes/INDEX.md", INDEX_BODY),
        # #3223: a minuted meeting whose record still points at the pre-move location.
        (f".doggies/sessions/{MOVED_SESSION}/transcript.txt", "[onsite] Monthly review fixture.\n"),
        (
            f".doggies/sessions/{MOVED_SESSION}/.post-meeting-result.json",
            json.dumps({"minutes_rel": "1_Communication/Minutes/20261020_1000_month.md", "summary_text": "fixture"})
            + "\n",
        ),
    ):
        target = project / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            target.write_text(body, encoding="utf-8")
    registry = user_config_dir(home) / "projects.json"
    data = json.loads(registry.read_text(encoding="utf-8"))
    if not any(Path(row["path"]).resolve() == project.resolve() for row in data["projects"]):
        data["projects"].append({"path": str(project), "name": "nested-minutes"})
    registry.write_text(json.dumps(data, ensure_ascii=False) + "\n", encoding="utf-8")
    target = home / "nested-minutes.json"
    target.write_text(json.dumps({"project": str(project), "minutes": MINUTES}) + "\n", encoding="utf-8")
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True, type=Path)
    print(json.dumps({"fixture": "nested_minutes", "path": str(seed(parser.parse_args().home))}))
