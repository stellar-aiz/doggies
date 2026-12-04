"""Named disposable Desktop fixture for the files launcher (#2809) and routine definitions (#3381)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def seed(home: Path) -> None:
    project = home / "projects" / "20260101_uat-dummy"
    data = project / "2_Data"
    data.mkdir(parents=True, exist_ok=True)
    (data / "INDEX.md").write_text("# UAT データ索引\n\n- ランチャーの表示確認用。\n", encoding="utf-8")
    works = project / "3_Work"
    # #3381: a routine definition, a definition whose folder name breaks the naming rule, a stray .md directly
    # under Routine/, and a legacy instruction that must be neither a candidate nor a warning.
    for relative, body in (
        (
            "Routine/sample-routine/SKILL.md",
            "---\nname: sample-routine\ndescription: UAT 用のルーチン。議事録の決定事項を一覧にする\n---\n"
            "# サンプルルーチン\n\n## 目的\nUAT 用。\n\n## インプット\n- 直近の議事録\n\n## 進め方\n"
            "1. 決定事項を拾う\n\n## アウトプット\n- **形式**: Markdown\n- **保存先**: decisions.md\n"
            "- **内容**: 決定事項の一覧\n\n## 留意事項\n特になし\n",
        ),
        ("Routine/日本語の名前/SKILL.md", "---\nname: 日本語の名前\ndescription: 命名違反の例\n---\n# 命名違反\n"),
        ("Routine/memo.md", "# Routine 直下に置かれたメモ\n"),
        ("20261101_1000_旧形式/INSTRUCTION.md", "# 旧形式\n\nUAT 用の旧形式の指示書。実行しない。\n"),
    ):
        target = works / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")

    plugins = home / ".doggies" / "plugins"
    for name, required in (("launcher_files_required", True), ("launcher_files_optional", False)):
        root = plugins / name
        skill = root / "skills" / "sample"
        skill.mkdir(parents=True, exist_ok=True)
        (skill / "SKILL.md").write_text(
            "---\nname: sample\ndescription: UAT 専用の空スキル\n---\n実行しない。\n",
            encoding="utf-8",
        )
        card = {
            "skill": "sample",
            "title": "ファイル選択が必要" if required else "ファイル確認のみ",
            "hint": "files 型ランチャーの検証用",
            "launcher": {
                "type": "files",
                "files": {
                    "folder": "3_Work",
                    "filename": "INSTRUCTION.md",
                    "scope": "children",
                    "selectionRequired": required,
                },
            },
        }
        manifest = {
            "name": name,
            "version": "0.1.0",
            "requires": {"doggies": ">=0.20.0", "plugin_api": 3},
            "families": [{"name": "sample", "skills": "skills", "cards": [card]}],
        }
        target = root / ".doggies-plugin" / "manifest.json"
        target.parent.mkdir(exist_ok=True)
        target.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--home", type=Path, required=True)
    seed(parser.parse_args().home)
