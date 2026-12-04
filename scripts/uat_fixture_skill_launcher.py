"""Named Desktop UAT fixture for the basic skill launcher (#2793).

Creates only disposable data under the provisioner's fixture HOME. Run after
``scripts/env-provision provision <id>`` with ``--home fixtures.desktop_home.path``.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from pptx import Presentation


def seed(home: Path) -> None:
    plugins = home / ".doggies" / "plugins"
    for name, title, launcher in (
        ("launcher_copy", "文言あり Plugin", {"question": "何を調べますか？", "placeholder": "例: 市場規模"}),
        ("launcher_plain", "文言なし Plugin", None),
    ):
        root = plugins / name
        skill = root / "skills" / "sample"
        skill.mkdir(parents=True, exist_ok=True)
        (skill / "SKILL.md").write_text(
            "---\nname: sample\ndescription: UAT 専用の空スキル\n---\n実行しない。\n", encoding="utf-8"
        )
        card: dict[str, object] = {"skill": "sample", "title": title, "hint": "起動カードの検証用"}
        if launcher is not None:
            card["launcher"] = launcher
        manifest = {
            "name": name,
            "version": "0.1.0",
            "requires": {"doggies": ">=0.20.0", "plugin_api": 3},
            "families": [{"name": "sample", "skills": "skills", "cards": [card]}],
        }
        target = root / ".doggies-plugin" / "manifest.json"
        target.parent.mkdir(exist_ok=True)
        target.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

    project = home / "projects" / "20260101_uat-dummy"
    data = project / "2_Data"
    data.mkdir(parents=True, exist_ok=True)
    (data / "launcher-notes.md").write_text("# 起動カードの任意添付\n", encoding="utf-8")
    deck = Presentation()
    deck.slides.add_slide(deck.slide_layouts[6])
    deck.save(str(data / "launcher-review.pptx"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--home", type=Path, required=True)
    seed(parser.parse_args().home)
