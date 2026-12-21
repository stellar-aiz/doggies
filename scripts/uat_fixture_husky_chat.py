"""New conversation records and independent projects for Desktop chat UAT (#2686, #173 の年月まとめ)."""

from __future__ import annotations

from doggies.commands import conversation_history

import argparse
import json
from datetime import datetime, timedelta
from pathlib import Path

from doggies.commands.conversation_history import append_turn, now
from doggies.commands.husky.journal import HISTORY_RELDIR, SESSIONS_RELDIR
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
        resumable = label in ("再開可能な会話", "無題の会話")
        session_id = f"00000000-0000-4000-8000-{index:012x}" if resumable else None
        # 記録と履歴を別々に確かめる（履歴の形が変わる前の env でも、会話の履歴を置き直す、Issue #384）
        if (label == "保存済み会話" or resumable) and not _saved(project, key):
            row = {
                "run_id": "tk1-" + f"{index:032x}",
                "at": now(),
                "outcome": "completed",
                "prompt": "検証用の依頼" if label == "保存済み会話" else f"{label}の本文の先頭",
                "reply": _SAVED_REPLY,
            }
            append_turn(project, "husky", key, row)
        if path.exists():
            continue
        conversation_history.write_record(
            project,
            "husky",
            key,
            {
                "title": None if label == "無題の会話" else label,
                "backend": "claude",
                "session_id": session_id,
                "client_id": None,
            },
        )
        if label == "壊れた会話":
            path.write_text("{broken\n")
        if label == "削除中の会話":
            value = json.loads(path.read_text())
            path.write_text(json.dumps({**value, "deleting": True}) + "\n")
    keys.update(_seed_history_months(project, datetime.now()))
    _seed_old_artifacts(project)
    registry.write_text(json.dumps(data, ensure_ascii=False) + "\n")
    target = home / "husky-chat.json"
    target.write_text(json.dumps({"projects": projects, "records": keys}, ensure_ascii=False) + "\n")
    return target


# 年月まとめと本文の遅延取得の検証用（#173）。当月・過去月・前年、添付つき（ある / 消えた）、
# タイトルなし、月をまたいで続いた会話。開始時刻は provision した日から決める。
_ATTACHMENT_ID = "17300000-0000-4000-8000-000000000173"
_MISSING_ID = "17300000-0000-4000-8000-000000000174"


def _attachment_prompt(text: str, *paths: str) -> str:
    listed = "\n".join(f"- {path}" for path in paths)
    return f"{text}\n\n対象パス:\n{listed}\n\n添付ファイルを読んでから回答してください。"


def _seed_history_months(project: Path, now: datetime) -> dict[str, str]:
    this_month = now.replace(day=1, hour=9, minute=0, second=0, microsecond=0)
    last_month_end = this_month - timedelta(days=1)
    past_month = (last_month_end.replace(day=1) - timedelta(days=1)).replace(day=10, hour=9)
    previous_year = this_month.replace(year=this_month.year - 1, month=6, day=15)
    attachment = f"2_Data/ChatAttachments/{_ATTACHMENT_ID}/売上表.csv"
    (project / attachment).parent.mkdir(parents=True, exist_ok=True)
    (project / attachment).write_text("月,売上\n1月,100\n", encoding="utf-8")
    missing = f"2_Data/ChatAttachments/{_MISSING_ID}/消えた資料.pdf"
    chats: list[tuple[str, str | None, list[tuple[datetime, str]]]] = [
        ("当月の会話", "当月の会話", [(this_month.replace(day=2), "当月の依頼")]),
        (
            "添付つきの会話",
            "添付つきの会話",
            [(this_month.replace(day=3), _attachment_prompt("添付の売上を要約して", attachment, missing))],
        ),
        ("タイトルなしの会話", None, [(this_month.replace(day=4), "タイトルの無い会話の最初の依頼")]),
        (
            "月越しの会話",
            "月越しの会話",
            [
                (last_month_end.replace(hour=23, minute=50), "月末に始めた依頼"),
                (this_month.replace(hour=0, minute=10), "月初に続けた依頼"),
            ],
        ),
        ("過去月の会話", "過去月の会話", [(past_month, "過去月の依頼")]),
        ("前年の会話", "前年の会話", [(previous_year, "前年の依頼")]),
    ]
    keys = {}
    for index, (label, title, turns) in enumerate(chats, 173000):
        key = "sk1-" + f"{index:032x}"
        keys[label] = key
        if not (project / SESSIONS_RELDIR / f"{key}.json").exists():
            conversation_history.write_record(
                project, "husky", key, {"title": title, "backend": "claude", "session_id": None, "client_id": None}
            )
        if _saved(project, key):
            continue
        for number, (at, prompt) in enumerate(turns):
            row = {
                "run_id": "tk1-" + f"{index:028x}{number:04x}",
                "at": at.astimezone().isoformat(timespec="seconds"),
                "outcome": "completed",
                "prompt": prompt,
                "reply": f"{label}の保存済み応答 {number + 1}",
            }
            append_turn(project, "husky", key, row)
    return keys


def _saved(project: Path, key: str) -> bool:
    return (project / HISTORY_RELDIR / f"{key}.jsonl").exists()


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
