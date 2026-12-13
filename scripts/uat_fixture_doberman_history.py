"""Doberman 履歴 UI 用の隔離 project A/B を作る（#2633）。

旧形式（会話の鍵の無い）成功ターンと破損記録に加え、現行形式の会話として、題名つき・無題・
会話記録（再開情報）の欠けた会話を A に置く（#180）。旧形式は一覧に出ず、ファイルは残る。

#183 の年月まとめ用に、provision した日を基準に当月・先月・前年・月越しの会話と、先々月に始まって返事待ちの
更新案を置く project（months）と、性能比較用の 300 会話・3,000 ターンの project（large）を足す。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from uat_fixture_paths import fixture_home

from datetime import datetime, timedelta

from doggies.commands.doberman import context_files, context_proposals
from doggies.commands.doberman import records as chat_records
from doggies.commands.doberman.minutes_ledger import MINUTES_RELDIR
from doggies.commands.doberman.journal import TURNS_RELDIR, write_turn
from doggies.paths import user_config_dir


def _seed_current(project: Path) -> dict[str, tuple[str, str | None, str]]:
    """現行形式の会話（題名つき・無題・会話記録の欠けた会話）を置く（#180）。"""
    current = {
        "titled": ("sk1-" + "1" * 32, "題名つきの会話", "2026-10-22T10:00:00+09:00"),
        "untitled": ("sk1-" + "2" * 32, None, "2026-10-22T11:00:00+09:00"),
        "record_missing": ("sk1-" + "3" * 32, "記録が欠けた会話", "2026-10-22T12:00:00+09:00"),
    }
    for name, (key, title, at) in current.items():
        run_id = "tk1-" + key[-32:]
        if not (project / TURNS_RELDIR / f"{run_id}.md").exists():
            write_turn(
                project,
                run_id,
                {
                    "at": at,
                    "author": "alice",
                    "prompt": f"{name} の依頼",
                    "session_key": key,
                    "session_id": f"fixture-{name}",
                    "outcome": "completed",
                },
                f"{name} の回答",
            )
        if name != "record_missing" and chat_records.read(project, key) is None:
            record = {"version": 1, "session_key": key, "backend": "claude", "session_id": f"fixture-{name}"}
            chat_records.write(project, record | {"title": title, "sent": True})
    return current


def _register(home: Path, registry: Path, name: str) -> Path:
    project = home / "projects" / name
    for relative, text in {
        ".doggies/settings.json": "{}\n",
        "0_KeyContext/charter.md": f"# {name}\n架空の UAT 用プロジェクト。\n",
        "0_KeyContext/stakeholders.md": "# 関係者\n- テスト担当のみ\n",
    }.items():
        path = project / relative
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
    entries = json.loads(registry.read_text(encoding="utf-8"))
    if not any(item["path"] == str(project) for item in entries["projects"]):
        entries["projects"].append({"path": str(project), "name": name})
        registry.write_text(json.dumps(entries, ensure_ascii=False) + "\n", encoding="utf-8")
    return project


def _save(project: Path, key: str, run_id: str, at: datetime, prompt: str, reply: str, *, title: str | None) -> None:
    if not (project / TURNS_RELDIR / f"{run_id}.md").exists():
        fields: dict[str, object] = {"at": at.isoformat(timespec="seconds"), "author": "alice", "prompt": prompt}
        fields["session_key"] = key
        write_turn(project, run_id, fields | {"session_id": f"fixture-{key[-6:]}", "outcome": "completed"}, reply)
    if title and chat_records.read(project, key) is None:
        record = {"version": 1, "session_key": key, "backend": "claude", "session_id": f"fixture-{key[-6:]}"}
        chat_records.write(project, record | {"title": title, "sent": True})


def _month_start(today: datetime, back: int) -> datetime:
    """``back`` か月前の 1 日の 10 時。"""
    months = today.year * 12 + today.month - 1 - back
    return today.replace(year=months // 12, month=months % 12 + 1, day=1, hour=10, minute=0, second=0, microsecond=0)


def _seed_waiting_proposal(project: Path, at: datetime) -> str:
    """返事待ちの更新案を 1 件置き、その会話の鍵を返す。既にあればそれを返す（#183）。"""
    waiting = [row for row in context_proposals.sniff_status(project).get("waiting", []) if row["kind"] == "proposal"]
    if waiting:
        return waiting[0]["chat_key"]
    minutes = project / MINUTES_RELDIR
    minutes.mkdir(parents=True, exist_ok=True)
    (minutes / "20260101_0900_existing.md").write_text("# 既存の定例会\n現行方針を確認した。\n", encoding="utf-8")
    context_proposals.start(project)
    (minutes / "20260102_1000_new.md").write_text("# 新着の議事録\n方針を更新した。\n", encoding="utf-8")
    key = context_proposals.start(project)["chat_key"]
    targets, _ = context_proposals.begin_generation(project, key)
    before = context_files.operate(project, command="read", path="charter.md")
    context_proposals.stage(project, key, "charter.md", before["version"], "# 方針\n先々月の更新案。\n")
    revision = context_proposals.revision(project, key, "tk1-" + "8" * 32)
    record = {"version": 1, "session_key": key, "backend": "claude", "session_id": None, "sent": False}
    chat_records.write(project, record | {"title": context_proposals.TITLE})
    fields: dict[str, object] = {"at": at.isoformat(timespec="seconds"), "author": "fixture"}
    fields["prompt"] = context_proposals.PROMPT
    fields |= {"session_key": key, "outcome": "completed", "proposal_revision": revision.turn_key}
    write_turn(project, revision.turn_key, fields, "議事録に基づく更新案です。" + revision.preview)
    context_proposals.publish(project, key, targets, revision)
    return key


def _seed_months(project: Path, today: datetime) -> dict[str, str]:
    """当月・先月・前年・月越し（先月末に始まり当月に続く）の会話と、先々月に始まった返事待ちの更新案（#183）。"""
    this_month = _month_start(today, 0)
    keys = {"current": "4", "last_month": "5", "last_year": "6", "crossing": "7"}
    keys = {name: "sk1-" + digit * 32 for name, digit in keys.items()}
    _save(project, keys["current"], "tk1-" + "4" * 32, this_month, "当月の依頼", "当月の回答", title="当月の会話")
    last_month = _month_start(today, 1) + timedelta(days=9)
    _save(project, keys["last_month"], "tk1-" + "5" * 32, last_month, "先月の依頼", "先月の回答", title="先月の会話")
    last_year = this_month.replace(year=this_month.year - 1, month=11)
    _save(project, keys["last_year"], "tk1-" + "6" * 32, last_year, "前年の依頼", "前年の回答", title="前年の会話")
    month_end = this_month - timedelta(hours=11)  # 前月末日の 23 時
    _save(project, keys["crossing"], "tk1-7" + "0" * 31, month_end, "月末の依頼", "月末の回答", title="月越しの会話")
    next_day = this_month + timedelta(hours=1)
    _save(project, keys["crossing"], "tk1-7" + "1" * 31, next_day, "翌月の続き", "翌月の回答", title="月越しの会話")
    keys["waiting"] = _seed_waiting_proposal(project, _month_start(today, 2) + timedelta(days=4))
    return keys


def _seed_large(project: Path, today: datetime, conversations: int = 300, turns: int = 10) -> None:
    """性能比較用の合成履歴（既定 300 会話・3,000 ターン、#183）。日付は過去 24 か月に散らす。"""
    reply = "合成の回答です。" + "本文の段落。" * 200
    for index in range(conversations):
        key = f"sk1-{index:032x}"
        started = _month_start(today, index % 24) + timedelta(days=index % 20)
        for turn in range(turns):
            at = started + timedelta(hours=turn)
            prompt = f"合成の依頼 {index}-{turn}"
            _save(project, key, f"tk1-{index:016x}{turn:016x}", at, prompt, reply, title=f"合成の会話 {index:03d}")


def seed(home: Path) -> Path:
    home = fixture_home(home)
    registry = user_config_dir(home) / "projects.json"
    if not registry.is_file():
        raise ValueError("fixture_registry_missing")
    project_a = home / "projects/20260101_uat-dummy"
    project_b = home / "projects/20261021_doberman-history-b"
    (project_b / "0_KeyContext").mkdir(parents=True, exist_ok=True)
    (project_b / ".doggies").mkdir(parents=True, exist_ok=True)
    (project_b / ".doggies/settings.json").write_text("{}\n", encoding="utf-8")
    for name in ("charter.md", "stakeholders.md"):
        path = project_b / "0_KeyContext" / name
        if not path.exists():
            path.write_text(f"# B {name}\n", encoding="utf-8")

    entries = json.loads(registry.read_text(encoding="utf-8"))
    if not any(item["path"] == str(project_b) for item in entries["projects"]):
        entries["projects"].append({"path": str(project_b), "name": "doberman-history-b"})
        registry.write_text(json.dumps(entries, ensure_ascii=False) + "\n", encoding="utf-8")

    records = [
        (
            project_a,
            "20261021-100000-reframe",
            "2026-10-21T10:00:00+09:00",
            "alice",
            "a1",
            None,
            "最初の文脈確認",
            "一回目の回答",
            True,
        ),
        (
            project_a,
            "20261021-110000-reframe",
            "2026-10-21T11:00:00+09:00",
            "alice",
            "a2",
            "a1",
            "続きの確認",
            "二回目の回答",
            False,
        ),
        (
            project_a,
            "20261021-120000-reframe",
            "2026-10-21T12:00:00+09:00",
            "alice",
            "a3",
            "a2",
            "最後の確認",
            "三回目の回答",
            None,
        ),
        (
            project_a,
            "20261021-130000-reframe",
            "2026-10-21T13:00:00+09:00",
            None,
            None,
            None,
            "別の会話",
            "別会話の回答",
            False,
        ),
        (
            project_b,
            "20261021-140000-reframe",
            "2026-10-21T14:00:00+09:00",
            "bob",
            None,
            None,
            "B の会話",
            "B の回答",
            False,
        ),
    ]
    for project, run_id, at, author, session, resume, prompt, reply, changed in records:
        if not (project / TURNS_RELDIR / f"{run_id}.md").exists():
            write_turn(
                project,
                run_id,
                {
                    "at": at,
                    "author": author,
                    "origin": "manual",
                    "session_id": session,
                    "resume_session_id": resume,
                    "prompt": prompt,
                    "key_context_changed": changed,
                    "memory_changed": False,
                },
                reply,
            )
    current = _seed_current(project_a)
    today = datetime.now().astimezone()
    project_months = _register(home, registry, "20260101_doberman-history-months")
    month_keys = _seed_months(project_months, today)
    project_large = _register(home, registry, "20260101_doberman-history-large")
    _seed_large(project_large, today)
    corrupt = project_a / TURNS_RELDIR / "20261021-150000-reframe.md"
    if not corrupt.exists():
        corrupt.write_text("broken", encoding="utf-8")
    manifest = home / "doberman-history.json"
    manifest.write_text(
        json.dumps(
            {
                "project_a": str(project_a),
                "project_b": str(project_b),
                "current_chat_keys": {name: key for name, (key, _, _) in current.items()},
                "project_months": str(project_months),
                "month_chat_keys": month_keys,
                "project_large": str(project_large),
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True, type=Path)
    print(json.dumps({"fixture": "doberman-history", "path": str(seed(parser.parse_args().home))}))
