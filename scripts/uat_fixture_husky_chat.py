"""New conversation records and independent projects for Desktop chat UAT (#2686)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from doggies.commands.husky.journal import SESSIONS_RELDIR, write_chat_record, write_turn
from doggies.paths import user_config_dir


# 根拠の Web リンク（Markdown リンク・裸の URL）と成果物リンクを 1 つの回答に並べる（#155）。
# クエリとフラグメントが既定のブラウザまで保たれるかを見るため、両方を付ける。
_EVIDENCE_REPORT = "3_Work/20261023_0900_根拠確認/v1/report.md"
_SAVED_REPLY = (
    "検証用の保存済み応答です。\n\n"
    "根拠: [出典ページ](https://example.com/evidence?source=uat&page=2#section-3)\n\n"
    "参考: https://example.org/report?id=155#summary\n\n"
    f"成果物: [{_EVIDENCE_REPORT}]({_EVIDENCE_REPORT})\n"
)


def seed(home: Path) -> Path:
    home = home.resolve()
    if not home.is_relative_to(Path("/tmp/doggies-uat").resolve()):
        raise ValueError("fixture_home_required")
    registry = user_config_dir(home) / "projects.json"
    data = json.loads(registry.read_text())
    projects = []
    for suffix in ("a", "b"):
        project = home / "projects" / f"20261023_chat-{suffix}"
        (project / ".doggies").mkdir(parents=True, exist_ok=True)
        (project / ".doggies/settings.json").write_text("{}\n")
        (project / "notes.md").write_text("# 検証資料\n合言葉は青いハスキーです。\n")
        if not any(Path(row["path"]).resolve() == project for row in data["projects"]):
            data["projects"].append({"path": str(project), "name": f"chat-{suffix}"})
        projects.append(str(project))
    project = Path(projects[0])
    report = project / _EVIDENCE_REPORT
    report.parent.mkdir(parents=True, exist_ok=True)
    if not report.exists():
        report.write_text("# 根拠の確認\n検証用の成果物です。\n")
    keys = {}
    # 「保存済み会話」は本文があり再開 ID の無い会話、「再開可能な会話」「無題の会話」は再開 ID を持つ現行形式の
    # 会話（後者は題名なし）。閲覧と再開の分離（#174）の検証に使う。
    labels = ("保存済み会話", "未送信の会話", "壊れた会話", "削除中の会話", "再開可能な会話", "無題の会話")
    for index, label in enumerate(labels, 268600):
        key = "sk1-" + f"{index:032x}"
        keys[label] = key
        path = project / SESSIONS_RELDIR / f"{key}.json"
        if path.exists():
            continue
        resumable = label in ("再開可能な会話", "無題の会話")
        session_id = f"00000000-0000-4000-8000-{index:012x}" if resumable else None
        write_chat_record(project, chat_key=key, session_id=session_id, title=None if label == "無題の会話" else label)
        if label == "保存済み会話" or resumable:
            write_turn(
                project,
                chat_key=key,
                run_id="tk1-" + f"{index:032x}",
                prompt="検証用の依頼" if label == "保存済み会話" else f"{label}の本文の先頭",
                reply=_SAVED_REPLY,
                session_id=session_id,
                resume_session_id=None,
            )
        if label == "壊れた会話":
            path.write_text("{broken\n")
        if label == "削除中の会話":
            value = json.loads(path.read_text())
            path.write_text(json.dumps({**value, "deleting": True}) + "\n")
    _seed_old_artifacts(project)
    registry.write_text(json.dumps(data, ensure_ascii=False) + "\n")
    target = home / "husky-chat.json"
    target.write_text(json.dumps({"projects": projects, "records": keys}, ensure_ascii=False) + "\n")
    return target


def _seed_old_artifacts(project: Path) -> None:
    # Deliberately invalid old artifacts must never be opened by the new path.
    for name in ("conversations", "titles", "in-flight", "stop", "delete-ops"):
        old = project / ".doggies/chat/husky" / name / "legacy.json"
        old.parent.mkdir(parents=True, exist_ok=True)
        if not old.exists():
            old.write_text("invalid old state: do not read\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True, type=Path)
    print(json.dumps({"fixture": "husky-chat", "path": str(seed(parser.parse_args().home))}))
