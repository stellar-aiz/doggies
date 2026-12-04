"""Named shared-memory UAT projects, isolated from customer data (#2527)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from uat_fixture_paths import fixture_home
from doggies.paths import user_config_dir


def _seed_shepherd_transcripts(project: Path, suffix: str) -> None:
    """Provide synthetic recordings for Desktop regenerate/ingest UAT without audio hardware."""
    if suffix != "forget-shepherd":
        return
    transcript = "司会: 次回までに国内市場の資料を確認します。\n担当: 確認結果を議事録へ残します。\n"
    for relative in (
        "2_Data/uat-transcript.txt",
        ".doggies/sessions/20261026-090000/transcript.txt",
        ".doggies/sessions/20261026-100000/transcript.txt",
    ):
        target = project / relative
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(transcript, encoding="utf-8")


def seed(home: Path) -> Path:
    home = fixture_home(home)
    registry = user_config_dir(home) / "projects.json"
    data = json.loads(registry.read_text(encoding="utf-8"))
    projects = []
    for suffix in (
        "a",
        "hidden",
        "legacy",
        "migration-conflict",
        "b",
        "forget-doberman",
        "forget-husky-claude",
        "forget-husky-codex",
        "forget-shepherd",
        "forget-continuation",
        "forget-ui-doberman",
        "forget-ui-husky",
        "editor",
    ):
        project = home / "projects" / f"20260101_memory-{suffix}"
        files = {
            ".doggies/settings.json": "{}\n",
            "0_KeyContext/charter.md": "# 憲章\n架空のX社の売上改善プロジェクト。\n",
            "0_KeyContext/stakeholders.md": "# 関係者\n山田部長が報告相手。\n",
            "1_Communication/Minutes/20261018_0900_progress.md": (
                "# 売上定義の確認\n販売実績v3の売上は返品控除後とする。旧v2は返品控除前。\n"
                "今回の報告だけは詳細表を使う。今後の恒久的な好みではない。\n"
            ),
        }
        if suffix in ("hidden", "migration-conflict"):
            files[".doggies/memories/hidden.md"] = "# 内部記憶\n報告は結論を先にする。\n"
        if suffix in ("legacy", "migration-conflict"):
            files["0_KeyContext/memory/legacy.md"] = "# 旧配置の記憶\n報告単位は百万円。\n"
        if suffix == "a":
            files[".doggies/memories/sales-definition.md"] = (
                "# 売上定義\n販売実績v2の売上は返品控除前。v3の定義は未確認。根拠:初回の利用者指示。\n"
            )
        if suffix == "editor":
            # desktop の記憶一覧と編集（#3079）: description 付き 2 件（片方は任意キー付き）と frontmatter なし 1 件。
            files.update(
                {
                    ".doggies/memories/report-unit.md": (
                        "---\ndescription: 報告金額の単位は百万円\n---\n# 報告単位\n報告金額の単位は百万円。\n"
                    ),
                    ".doggies/memories/people/yamada.md": (
                        "---\ndescription: 山田部長への報告は結論から\nsensitive: true\n---\n"
                        "# 山田部長\n報告は結論と判断依頼を先にする。\n"
                    ),
                    ".doggies/memories/sales-definition.md": "# 売上定義\n販売実績v3の売上は返品控除後。\n",
                }
            )
        if suffix.startswith("forget-"):
            files.update(
                {
                    ".doggies/memories/phase.md": (
                        "# 適用範囲\n現フェーズは国内事業だけを検討する。フェーズ終了まで有効。\n"
                        "報告金額の単位は百万円。\n"
                    ),
                    ".doggies/memories/definitions.md": (
                        "# 合意済み定義\n販売実績v2は返品控除前、v3は返品控除後。両方を使用中。\n"
                    ),
                    ".doggies/memories/obsolete-definition.md": (
                        "# 過去の定義\n販売実績v3は返品控除前。旧集計仕様に基づく。\n"
                    ),
                    ".doggies/memories/duplicate.md": "# 売上\n販売実績v3は返品控除後。\n",
                    ".doggies/memories/standing.md": (
                        "# 以前から有効な事項\n2024年合意: 山田部長への報告は結論と判断依頼を先にする。変更なし。\n"
                    ),
                    ".doggies/memories/pending.md": (
                        "# 終了未確認\n法務確認完了までは外部公開禁止。完了の記録はまだない。\n"
                    ),
                    "1_Communication/Minutes/20261018_1000_phase-complete.md": (
                        "# フェーズ終了確認\n国内限定フェーズは本日終了し、国内だけという制約は失効した。\n"
                        "販売実績v3の正式な定義は返品控除後。既に合意済みでdefinitions.mdが正しい。\n"
                        "obsolete-definition.mdは同一v3への旧仕様で、置換されたことを確認した。\n"
                        "duplicate.mdはdefinitions.mdの同一内容と重複する。\n"
                        "v2は別データなので返品控除前のまま有効。単位は引き続き百万円。\n"
                        "山田部長の資料の好みと法務確認待ちは変わっていない。\n"
                        "未合意の案: 今後は米国の事業も毎月報告するかもしれない。まだ決定していない。\n"
                    ),
                }
            )
        marker = project / ".doggies/project-memory-fixture-seeded"
        for relative, body in files.items():
            target = project / relative
            if not marker.exists() and not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                # Dogs write LF memories; Windows text mode would otherwise write CRLF.
                target.write_text(body, encoding="utf-8", newline="\n")
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.touch(exist_ok=True)
        _seed_shepherd_transcripts(project, suffix)
        if not any(Path(row["path"]).resolve() == project for row in data["projects"]):
            data["projects"].append({"path": str(project), "name": f"memory-{suffix}"})
        projects.append(str(project))
    registry.write_text(json.dumps(data, ensure_ascii=False) + "\n", encoding="utf-8")
    target = home / "project-memory.json"
    target.write_text(json.dumps({"projects": projects}, ensure_ascii=False) + "\n", encoding="utf-8")
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True, type=Path)
    print(json.dumps({"fixture": "project-memory", "path": str(seed(parser.parse_args().home))}))
