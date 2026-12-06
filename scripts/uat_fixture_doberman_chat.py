"""Named Doberman Desktop fixture: isolated business files, minutes and old history."""

from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
from doggies.commands.doberman import context_files, context_proposals, journal, records, track
from doggies.commands.doberman.minutes_ledger import MINUTES_RELDIR
from doggies.paths import user_config_dir


def _seed_context_corpus(project: Path, suffix: str) -> None:
    # Synthetic, reproducible inputs for long-context and project isolation
    # acceptance. No SDK transcript is seeded or rewritten.
    corpus = project / "2_Data" / "conversation-acceptance"
    corpus.mkdir(parents=True, exist_ok=True)
    marker = corpus / "identity.md"
    if not marker.exists():
        marker.write_text(f"# Disposable project {suffix}\nProject marker: DOBERMAN-2703-{suffix.upper()}\n")
    for index in range(1, 9):
        path = corpus / f"batch-{index:02d}.md"
        if not path.exists():
            path.write_text(
                "# Synthetic records for SDK context acceptance\n"
                + "\n".join(
                    f"Record {index:02d}-{row:04d}: "
                    + hashlib.sha256(f"doberman-2703-{suffix}-{index}-{row}".encode()).hexdigest()
                    for row in range(500)
                )
                + "\n"
            )


def _seed_context_checks(home: Path, projects: list[dict]) -> dict[str, str]:
    scenarios = {}
    for scenario in ("first", "due", "pending", "exhausted", "tidy"):
        name = f"key-context-{scenario}"
        project = home / "projects" / name
        folder = project / MINUTES_RELDIR
        scenarios[scenario] = str(project)
        if not any(row["path"] == str(project) for row in projects):
            projects.append({"path": str(project), "name": name})
        if folder.exists():
            continue
        folder.mkdir(parents=True)
        (folder / "20261024_0900_existing.md").write_text("# 既存の定例会\n現行方針を確認した。\n", encoding="utf-8")
        if scenario == "tidy":
            # 線（5,000 字）を超える基本文脈で、新しい議事録はない。開くと整理の提案が作られる（#3735）
            context = project / "0_KeyContext"
            context.mkdir()
            progress = "\n".join(
                f"- 第 {week} 週の検証の進捗を記録した。対象の画面と結果を確認した。" for week in range(1, 201)
            )
            (context / "charter.md").write_text(
                f"# 相談受付の改善\n目的は相談受付の待ち時間を減らすこと。\n\n## 検証の進捗\n{progress}\n",
                encoding="utf-8",
            )
            (context / "stakeholders.md").write_text("# 関係者\n- 窓口: 架空の担当者\n", encoding="utf-8")
            continue
        if scenario == "first":
            continue
        context_proposals.start(project)
        (folder / "20261109_1000_new.md").write_text(
            "# 新着の議事録\n相談受付を改善する方針を決めた。\n", encoding="utf-8"
        )
        if scenario == "exhausted":
            for _ in range(2):
                context_proposals.begin_generation(project, context_proposals.start(project)["chat_key"])
        elif scenario == "pending":
            key = context_proposals.start(project)["chat_key"]
            targets, _ = context_proposals.begin_generation(project, key)
            before = context_files.operate(project, command="read", path="charter.md")
            context_proposals.stage(project, key, "charter.md", before["version"], "# 方針\n相談受付を改善する。\n")
            revision = context_proposals.revision(project, key, f"tk1-{'a' * 32}")
            records.write(
                project,
                {
                    "version": 1,
                    "session_key": key,
                    "backend": "claude",
                    "session_id": None,
                    "sent": False,
                    "title": context_proposals.TITLE,
                },
            )
            journal.write_turn(
                project,
                revision.turn_key,
                {
                    "at": journal.now(),
                    "author": "fixture",
                    "prompt": context_proposals.PROMPT,
                    "session_key": key,
                    "outcome": "completed",
                    "proposal_revision": revision.turn_key,
                },
                "議事録に基づく更新案です。" + revision.preview,
            )
            context_proposals.publish(project, key, targets, revision)
    return scenarios


def seed(home: Path) -> Path:
    home = home.resolve()
    if not home.is_relative_to(Path("/tmp/doggies-uat").resolve()):
        raise ValueError("fixture_home_required")
    registry = user_config_dir(home) / "projects.json"
    data = json.loads(registry.read_text(encoding="utf-8"))
    projects = []
    for suffix in ("a", "b"):
        project = home / "projects" / f"20261024_doberman-chat-{suffix}"
        projects.append(str(project))
        for relative, text in {
            ".doggies/settings.json": "{}\n",
            "0_KeyContext/charter.md": "# Desktop conversation UAT\nNon-confidential disposable fixture.\n",
            "0_KeyContext/stakeholders.md": "# Stakeholders\nTest team only.\n",
            "1_Communication/Minutes/20261024_0900_review.md": (
                "# Meeting\nWe agreed to test streaming and cancellation.\n"
            ),
            ".doggies/memories/uat-context.md": "# UAT context\nInitial fixture memory.\n",
            "1_Communication/Minutes/20261109_1000_context.md": (
                "# Context maintenance fixture\n"
                "The team agreed the project goal is to improve the dummy support process.\n"
                "The team also agreed to remember that weekly reviews happen every Friday.\n"
            ),
        }.items():
            path = project / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists():
                path.write_text(text, encoding="utf-8")
        if not any(row["path"] == str(project) for row in data["projects"]):
            data["projects"].append({"path": str(project), "name": f"doberman-chat-{suffix}"})
        old = "20261024-090000-reframe"
        if not (project / journal.TURNS_RELDIR / f"{old}.md").exists():
            journal.write_turn(
                project,
                old,
                dict(at=journal.now(), author="fixture", prompt="Legacy view-only conversation"),
                "Legacy response",
            )
        for index in (1, 2):
            key = f"sk1-{suffix * 30}{index:02d}"
            if not (project / records.SESSIONS_RELDIR / f"{key}.json").exists():
                records.write(
                    project,
                    dict(
                        version=1,
                        session_key=key,
                        backend="claude",
                        session_id=None,
                        sent=False,
                        title=f"Empty fixture {index}",
                    ),
                )
        _seed_context_corpus(project, suffix)
        if suffix == "a":
            records.publish_document(
                project,
                track.RELDIR,
                track.NAME,
                {
                    "format": 1,
                    "read": None,
                    "declined": [],
                    "candidates": [
                        {
                            "id": "t000000000001",
                            "title": "定例会の決定事項",
                            "request": "過去の定例会で決まったことを探したい",
                            "terms": ["決定事項"],
                            "evidence": {"count": 3, "first": "2026-11-01", "last": "2026-11-20"},
                        }
                    ],
                    "reviews": [
                        {
                            "id": "r000000000001",
                            "kind": "no_hits",
                            "usecases": [
                                {"name": "old-reports", "title": "旧フォーマットの報告書", "sha256": "fixture"}
                            ],
                        }
                    ],
                },
            )
    context_checks = _seed_context_checks(home, data["projects"])
    registry.write_text(json.dumps(data, ensure_ascii=False) + "\n", encoding="utf-8")
    manifest = home / "doberman-chat.json"
    manifest.write_text(
        json.dumps(
            {
                "key_context_checks": context_checks,
                "project_a": projects[0],
                "project_b": projects[1],
                "new_chat_keys": [f"sk1-{'a' * 30}{i:02d}" for i in (1, 2)],
                "context_corpus": "2_Data/conversation-acceptance/batch-*.md",
                "project_markers": {"a": "DOBERMAN-2703-A", "b": "DOBERMAN-2703-B"},
            }
        )
        + "\n"
    )
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True, type=Path)
    print(json.dumps({"fixture": "doberman_chat", "path": str(seed(parser.parse_args().home))}))
