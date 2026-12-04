"""desktop の plugin おすすめ操作（family ごとのグループ）を確認する fixture（#2375、#3274）。

``--home`` に env-provision の ``fixtures.desktop_home.path`` を渡す。LLM を起動せず、fixture HOME の
``~/.doggies/plugins/`` に plugin を 2 つ置く。

- ``uat-families``: Claude Code 向けの repo と同じ並べ方（``.claude-plugin/marketplace.json`` と
  ``skills/<family>/<skill>/``）に宣言を 1 つ足した物。family は 2 つで、1 つ目は並べる skill と起動前の
  質問カードを宣言し、2 つ目は宣言しない（葉がすべてカードになる）。
- ``uat_single``: family を 1 つだけ宣言した物（family の段を省かないことの確認用）。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

FAMILIES = "uat-families"
SINGLE = "uat_single"


def _skill(skills: Path, leaf: str, description: str) -> None:
    folder = skills / leaf
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {leaf}\ndescription: {description}\n---\nUAT デモを受け取りました、とだけ返してください。\n",
        encoding="utf-8",
    )


def _manifest(root: Path, data: dict) -> None:
    target = root / ".doggies-plugin" / "manifest.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def write(home: Path) -> list[Path]:
    """fixture HOME に plugin を置く。利用者の HOME は対象にしない。"""
    if home.resolve() == Path.home().resolve():
        raise ValueError("利用者の HOME ではなく env-provision の fixture HOME を指定してください")
    plugins = home / ".doggies" / "plugins"

    families = plugins / FAMILIES
    (families / ".claude-plugin").mkdir(parents=True, exist_ok=True)
    (families / ".claude-plugin" / "marketplace.json").write_text(
        json.dumps({"name": FAMILIES, "plugins": [{"name": "research", "source": "./"}]}) + "\n", encoding="utf-8"
    )
    _skill(families / "skills" / "research", "echo", "UAT 用の短い応答")
    _skill(families / "skills" / "research", "not-listed", "宣言していないので出ない skill")
    _skill(
        families / "skills" / "ops",
        "long-description",
        "LLM 向けに書かれた長い説明の例です。いつ使うか、何を入力に取るか、何を出力するか、どんな場合に使わないかまでを"
        "1 つの段落に詰め込んでいるので、カードでは 2 行で切れて見えるはずです。",
    )
    _skill(families / "skills" / "ops", "short", "短い説明")
    _manifest(
        families,
        {
            "name": FAMILIES,
            "version": "0.0.1",
            "requires": {"doggies": ">=0.14", "plugin_api": 3},
            "families": [
                {
                    "name": "research",
                    "title": "調べる",
                    "skills": "skills/research",
                    "cards": [
                        {
                            "skill": "echo",
                            "title": "UAT デモ",
                            "hint": "plugin のおすすめ操作",
                            "launcher": {"question": "何を調べますか？", "placeholder": "例: 市場規模"},
                        }
                    ],
                },
                {"name": "ops", "skills": "skills/ops"},
            ],
        },
    )

    single = plugins / SINGLE
    _skill(single / "skills", "solo", "family が 1 つだけの plugin の skill")
    _manifest(
        single,
        {
            "name": SINGLE,
            "version": "0.0.1",
            "requires": {"doggies": ">=0.14", "plugin_api": 3},
            "families": [{"name": "main", "title": "ひとつだけ", "skills": "skills"}],
        },
    )
    return [families, single]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True, type=Path, help="env-provision の fixture HOME")
    args = parser.parse_args()
    for path in write(args.home):
        print(path)


if __name__ == "__main__":
    main()
