"""Named Doberman Desktop fixture: isolated business files, minutes and old history."""

from __future__ import annotations
import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
from doggies.commands.doberman import context_files, context_proposals, journal, records
from doggies.commands.doberman.minutes_ledger import MINUTES_RELDIR
from doggies.paths import user_config_dir


#: Issue #113 で消した探し方の機能が案件に残したファイル。今の doggies は読まず、書き換えず、消さない。
_REMOVED_FEATURE_FILES = {
    ".doggies/doberman/definitions/usecases/decisions.md": (
        "---\ndescription: 定例会の決定事項\nfind:\n  - target: minutes\n    any: [決定]\n---\n"
    ),
    ".doggies/index/decisions_INDEX.md": "# 定例会の決定事項\n\n（削除前の版が作った目次）\n",
    ".doggies/doberman/track.json": json.dumps(
        {"format": 1, "read": None, "declined": [], "candidates": [], "reviews": []}, ensure_ascii=False
    )
    + "\n",
}


def _seed_removed_feature_files(project: Path) -> None:
    for rel, text in _REMOVED_FEATURE_FILES.items():
        path = project / rel
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")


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


def _seed_patrol_failure(project: Path) -> None:
    # #317 自動整備で上書きせず、直近の一括整備で残った失敗を確認する。
    fixture = Path(__file__).resolve().parents[1] / "desktop/src/lib/doberman-patrol-output.fixture.jsonl"
    last = json.loads(fixture.read_text(encoding="utf-8").splitlines()[0])["payload"]
    root = project / ".doggies"
    (root / "doberman").mkdir(parents=True, exist_ok=True)
    (root / "settings.json").write_text('{"doberman":{"auto_patrol":false}}\n', encoding="utf-8")
    (root / "doberman/patrol.json").write_text(json.dumps({"format": 1, "last": last}) + "\n", encoding="utf-8")


def _seed_tidy_request(project: Path) -> None:
    # #317 更新案・整理案が同時に返事待ちになった案件を再現する。
    tidy = f"sk1-{'b' * 32}"
    records.write(
        project,
        {
            "version": 1,
            "session_key": tidy,
            "backend": "claude",
            "session_id": None,
            "sent": False,
            "title": "基本文脈の整理案",
        },
    )
    journal.write_turn(
        project,
        f"tk1-{'c' * 32}",
        {
            "at": journal.now(),
            "author": "fixture",
            "prompt": "基本文脈を整理してください。",
            "session_key": tidy,
            "outcome": "completed",
        },
        "検証の進捗を履歴に移しますか？",
    )
    state = context_proposals._load(project)
    assert state is not None
    state.setdefault("arrivals", {})["tidy"] = {
        "key": context_proposals._key_context(project)[1],
        "chat_key": tidy,
        "turns": 1,
        "proposed": True,
    }
    context_proposals._save(project, state)


def _seed_on_demand(home: Path, projects: list[dict]) -> str:
    """#321 保存前だけ整理案が現在の基本文脈と一致する。"""
    project = home / "projects" / "key-context-on-demand"
    if not any(row["path"] == str(project) for row in projects):
        projects.append({"path": str(project), "name": project.name})
    if project.exists():
        return str(project)
    (project / MINUTES_RELDIR).mkdir(parents=True)
    for path, text in {
        "0_KeyContext/charter.md": "# 相談受付の改善",
        "0_KeyContext/stakeholders.md": "# 関係者",
        ".doggies/index/work/ALL_INDEX.md": "# 作業の目次",
        ".doggies/memories/report.md": "---\ndescription: 週次報告の形式\n---\n結論から報告する。",
    }.items():
        (project / path).parent.mkdir(parents=True, exist_ok=True)
        (project / path).write_text(text, encoding="utf-8")
    context_proposals.start(project)
    _seed_tidy_request(project)
    return str(project)


def _seed_context_checks(home: Path, projects: list[dict]) -> dict[str, str]:
    scenarios = {}
    restore = ("disabled", "stopped_today", "recently_checked")
    for scenario in ("first", "due", "pending", "both", "failure", "exhausted", "tidy", *restore):
        name = f"key-context-{scenario}"
        project = home / "projects" / name
        folder = project / MINUTES_RELDIR
        scenarios[scenario] = str(project)
        if not any(row["path"] == str(project) for row in projects):
            projects.append({"path": str(project), "name": name})
        if folder.exists():
            continue
        folder.mkdir(parents=True)
        if scenario == "failure":
            _seed_patrol_failure(project)
            continue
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
        elif scenario in ("pending", "both", *restore):
            _seed_update_request(project, with_tidy=scenario == "both")
            _seed_skipped_check(project, scenario)
    return scenarios


def _seed_skipped_check(project: Path, reason: str) -> None:
    """#322 新しい提案を判定しない案件にも、前回の未回答案がある。"""
    root = project / ".doggies"
    now = datetime.now().astimezone().isoformat()
    if reason == "disabled":
        path = root / "settings.json"
        document = {"doberman": {"auto_patrol": False}}
    elif reason == "stopped_today":
        path = root / "doberman/patrol.json"
        document = {"format": 1, "last": {"targets": {}, "outcome": "stopped_by_user", "stopped_at": now}}
    elif reason == "recently_checked":
        path = root / "doberman/patrol-check.json"
        document = {"format": 1, "reason": "not_yet", "checked_at": now}
    else:
        return
    path.write_text(json.dumps(document) + "\n", encoding="utf-8")


def _seed_update_request(project: Path, *, with_tidy: bool) -> None:
    key = context_proposals.start(project)["chat_key"]
    targets = context_proposals.begin_generation(project, key)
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
    if with_tidy:
        _seed_tidy_request(project)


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
            _seed_removed_feature_files(project)
    context_checks = _seed_context_checks(home, data["projects"])
    context_checks["on-demand"] = _seed_on_demand(home, data["projects"])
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
