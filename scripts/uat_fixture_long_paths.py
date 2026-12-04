"""A project whose work folder holds a file with a full path over 260 characters (#3667).

The last automatic maintenance finished (``done``) before the input checkpoints existed, so opening the project
in Desktop asks whether maintenance is due and should answer ``due``. Before #3667 the check failed on the deep
folder and maintenance never started; the work folder was also missing from the work index.
"""

import argparse
import json
import shutil
from pathlib import Path

from uat_fixture_paths import fixture_home, fresh_project
from doggies.paths import long_path, user_config_dir

NAME = "20260101_long-paths"
WORK = "20261110_1000_長いパスの作業"
#: フルパスがこの文字数を超えるまでフォルダを重ねる（Windows の通常の綴りの上限は 260）。
LENGTH = 280


def seed(home: Path) -> Path:
    home = fixture_home(home)
    previous = home / "projects" / NAME
    if previous.is_dir() and not previous.is_symlink():
        shutil.rmtree(long_path(previous))  # 深いファイルは通常の綴りでは消せない
    project = fresh_project(home, NAME)
    for relative, body in (
        (".doggies/settings.json", "{}\n"),
        ("0_KeyContext/charter.md", "# Long paths UAT\n"),
        ("1_Communication/Minutes/20261110_1000_定例.md", "# 定例\n長いパスの作業を確認した。\n"),
        (f"3_Work/{WORK}/v1/outputs/summary.md", "# 概要\n深いフォルダに成果物がある。\n"),
    ):
        target = project / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
    folder = project / "3_Work" / WORK / "v1" / "outputs" / "extracted"
    while len(str(folder)) < LENGTH:
        folder /= "nested_folder_for_long_path"
    deep = folder / "deep_result.md"
    Path(long_path(folder)).mkdir(parents=True)
    Path(long_path(deep)).write_text("# 深い場所の成果物\n", encoding="utf-8")
    ledger = project / ".doggies/doberman/patrol.json"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    done = {"state": "done", "batches": 1, "processed": 0, "written": 0, "failed": 0, "remaining": 0}
    last = {
        "run_id": "20261127-085018-patrol-all",
        "outcome": "done",
        "reason": None,
        "started_at": "2026-11-27T08:50:18+09:00",
        "finished_at": "2026-11-27T09:35:34+09:00",
        "stopped_at": None,
        "targets": {target: dict(done) for target in ("minutes", "work", "data")},
    }
    ledger.write_text(json.dumps({"format": 1, "last": last}, ensure_ascii=False) + "\n", encoding="utf-8")
    registry = user_config_dir(home) / "projects.json"
    data = json.loads(registry.read_text(encoding="utf-8"))
    if not any(Path(row["path"]).resolve() == project.resolve() for row in data["projects"]):
        data["projects"].append({"path": str(project), "name": "long-paths"})
    registry.write_text(json.dumps(data, ensure_ascii=False) + "\n", encoding="utf-8")
    target = home / "long-paths.json"
    target.write_text(
        json.dumps(
            {"project": str(project), "work": WORK, "deep": str(deep), "deep_length": len(str(deep))},
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True, type=Path)
    print(json.dumps({"fixture": "long_paths", "path": str(seed(parser.parse_args().home))}))
