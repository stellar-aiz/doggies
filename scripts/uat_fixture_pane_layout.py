"""Pane layout UAT: deterministic long rows, restored history, no LLM (#2519)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from uat_fixture_paths import fixture_home

from doggies.commands.conversation_history import append_turn, now, read_turns
from doggies.paths import user_config_dir


def seed(home: Path) -> Path:
    home = fixture_home(home)
    project = home / "projects/20260101_uat-dummy"
    if not (user_config_dir(home) / "projects.json").is_file():
        raise ValueError("fixture_registry_missing")
    for index in range(30):
        name = f"20261017_{index:04d}_" + "幅変更とスクロール検証_" * 5
        for directory in ("1_Communication/Minutes", "2_Data"):
            target = project / directory / f"{name}.md"
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.exists():
                target.write_text("# Pane 検証\n\nテスト専用の資料です。\n", encoding="utf-8")
        run_id = "tk1-" + f"{index + 251900:032x}"
        chat_key = "sk1-" + f"{index + 251900:032x}"
        # 履歴は 1 会話 1 JSONL への追記（Issue #384）。作り直すたびに重ねない
        if not read_turns(project, "husky", chat_key)[0]:
            row = {
                "run_id": run_id,
                "at": now(),
                "outcome": "completed",
                "prompt": f"Pane検証 {index:02d} " + "長い名前の会話を横スクロールで確認する。" * 6,
                "reply": "検証用の復元済み会話です。",
            }
            append_turn(project, "husky", chat_key, row)
    # Husky bubble resizing (#2525): restored messages need no backend turn.
    bubble_prompts = {
        "ascii": "a" * 200,
        "path": "/project/" + "very_long_directory_name/" * 15 + "report.md",
        "short_ja": "確認しました。",
        "long_ja": "パネルの幅に合わせて文章を表示します。" * 30,
    }
    for index, prompt in enumerate(bubble_prompts.values()):
        run_id = "tk1-" + f"{index + 252500:032x}"
        bubbles = "sk1-" + f"{252500:032x}"
        if run_id not in {turn["run_id"] for turn in read_turns(project, "husky", bubbles)[0]}:
            row = {
                "run_id": run_id,
                "at": now(),
                "outcome": "completed",
                "prompt": prompt,
                "reply": "吹き出しの幅を確認するための復元済み会話です。",
            }
            append_turn(project, "husky", bubbles, row)
    manifest = home / "pane-layout.json"
    payload = {
        "project": str(project),
        "rows": 30,
        "browser_path": "/uat/window-layout.html",
        "chat_bubbles": bubble_prompts,
        "attachment": "0_KeyContext/charter.md",
    }
    manifest.write_text(json.dumps(payload, ensure_ascii=False) + "\n", encoding="utf-8")
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True, type=Path)
    print(json.dumps({"fixture": "pane-layout", "path": str(seed(parser.parse_args().home))}))
