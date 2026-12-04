"""A project whose tree has an ordinary folder and one named with a space and Japanese (#3184).

The tree folder button opens the folder's contents, so each folder holds a file to see in the window.
"""

import argparse
import json
from pathlib import Path

from uat_fixture_paths import fixture_home
from doggies.paths import user_config_dir

FOLDERS = ("2_Data", "資料 フォルダ")


def seed(home: Path) -> Path:
    home = fixture_home(home)
    project = home / "projects/20260101_tree-open-folder"
    for relative, body in (
        (".doggies/settings.json", "{}\n"),
        ("0_KeyContext/charter.md", "# Tree open folder UAT\n"),
        ("2_Data/inside-2_Data.md", "# 2_Data の中身\n"),
        ("資料 フォルダ/中身 メモ.md", "# 資料 フォルダ の中身\n"),
    ):
        target = project / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            target.write_text(body, encoding="utf-8")
    registry = user_config_dir(home) / "projects.json"
    data = json.loads(registry.read_text(encoding="utf-8"))
    if not any(Path(row["path"]).resolve() == project.resolve() for row in data["projects"]):
        data["projects"].append({"path": str(project), "name": "tree-open-folder"})
    registry.write_text(json.dumps(data, ensure_ascii=False) + "\n", encoding="utf-8")
    target = home / "tree-open-folder.json"
    target.write_text(
        json.dumps({"project": str(project), "folders": FOLDERS}, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True, type=Path)
    print(json.dumps({"fixture": "tree_open_folder", "path": str(seed(parser.parse_args().home))}))
