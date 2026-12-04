"""A roster folder outside the projects, and two projects for importing it into 0_KeyContext/team.md (#3621).

The roster folder (`portal/people`) stands for a team's synced folder: `members.md`, a partner file with people as
`##` headings, a partner file with no `##` heading (one choice as a whole), and a partner file in the shape of the
template that the retired roster editor wrote (its `##` sections are not people, yet each becomes one choice).
Project A has no team.md. Project B has a team.md that the import did not write. Everything is rebuilt on every
provision, because importing writes team.md. All names are fictitious.
"""

import argparse
import json
import shutil
from pathlib import Path

from uat_fixture_paths import fixture_home, fresh_project
from doggies.paths import user_config_dir

PARTNER = "サンプルコンサルティング"
PROJECTS = (("20260101_roster-import-a", "roster-import-a"), ("20260101_roster-import-b", "roster-import-b"))
ROSTER = {
    "members.md": (
        '---\ndescription: "自社の概要と人物（UAT ダミー）"\n---\n\n# 株式会社UATサンプル\n\n'
        "AI を使った戦略コンサルティングの会社（UAT ダミー）。案件では「サンプル社」と呼ぶ。\n\n"
        "## 青木 一\n\n代表。提案と最終レビューを担当。\n\n"
        "## 石川 二葉\n\nマネージャー。製造業の案件を担当。\n\n"
        "## 上田 三郎\n\nコンサルタント。データ分析を担当。\n"
    ),
    f"partners/{PARTNER}.md": (
        f'---\ndescription: "協業先（UAT ダミー）"\n---\n\n# {PARTNER}\n\n'
        "製造業の案件で協業する会社（UAT ダミー）。\n\n"
        "## 佐藤 花子\n\nパートナー。製造業を担当。\n\n## 鈴木 一郎\n\nプリンシパル。調達改革に詳しい。\n"
    ),
    "partners/subcontracts.md": "# 業務委託の方々\n\n- 田中 次郎 — 調査担当\n- 山本 四季 — 資料作成\n",
    "partners/旧雛形の書き方.md": (
        '---\ndescription: "パートナー企業: 旧雛形の書き方"\n---\n\n# 旧雛形の書き方\n\n'
        "## 会社の概要\n\n- 開発の委託先（UAT ダミー）\n\n## 人物\n\n- 高橋 五月 — 開発責任者\n"
    ),
}
FOREIGN_TEAM = "# チーム\n\n案件の担当者が手で書いたメモ（UAT ダミー）。\n"


def seed(home: Path) -> Path:
    home = fixture_home(home)
    roster = home / "portal" / "people"
    shutil.rmtree(roster, ignore_errors=True)
    for relative, body in ROSTER.items():
        target = roster / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
    registry = user_config_dir(home) / "projects.json"
    data = json.loads(registry.read_text(encoding="utf-8"))
    created = []
    for folder, name in PROJECTS:
        project = fresh_project(home, folder)
        (project / ".doggies").mkdir()
        (project / ".doggies/settings.json").write_text("{}\n", encoding="utf-8")
        (project / "0_KeyContext").mkdir()
        (project / "0_KeyContext/charter.md").write_text(f"# {name}（UAT ダミー）\n", encoding="utf-8")
        data["projects"] = [row for row in data["projects"] if Path(row["path"]).resolve() != project.resolve()]
        data["projects"].append({"path": str(project), "name": name, "org_id": ""})
        created.append({"path": str(project), "name": name})
    (Path(created[1]["path"]) / "0_KeyContext/team.md").write_text(FOREIGN_TEAM, encoding="utf-8")
    registry.write_text(json.dumps(data, ensure_ascii=False) + "\n", encoding="utf-8")
    target = home / "roster-import.json"
    target.write_text(
        json.dumps({"projects": created, "roster_dir": str(roster), "partner": PARTNER}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True, type=Path)
    print(json.dumps({"fixture": "roster_import", "path": str(seed(parser.parse_args().home))}))
