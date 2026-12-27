"""案件の利用状況。観測者の端末には集計に必要な項目だけを残す。"""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from itertools import pairwise
from pathlib import Path

import click

from doggies.commands import conversation_history, pinned_files, session_lock, usage
from doggies.paths import doggies_home
from doggies.services import confinement
from doggies.services.runlog import RunLog
from doggies.services.runlog_paths import project_storage_key

_FOLDER = Path("usage-reports")
_FIELDS = ("alias", "dog", "feature", "mode", "outcome", "artifact", "plugin", "skill")


def _collect(project: Path, start: date, end: date) -> dict:
    """共有元で消えた日の集計を保つ。同じ実績は同期・再走査で増えない。"""
    key = hashlib.sha256(project_storage_key(project).encode()).hexdigest()
    root = doggies_home()
    root.mkdir(mode=0o700, exist_ok=True)
    with session_lock.acquire_session_lock(root, key, dog="usage-report"):
        name = key + ".json"
        entries = pinned_files.read_document(root, _FOLDER, name) or {}
        before = len(entries)
        for row in usage.iter_events(project):
            day = datetime.fromisoformat(row["at"]).astimezone().date()
            if start <= day <= end:
                item = {"day": day.isoformat(), **{k: row[k] for k in _FIELDS}}
                if entries.setdefault(row["id"], item) != item:
                    raise ValueError("conflicting_event")
        if len(entries) != before:
            pinned_files.publish_document(root, _FOLDER, name, entries)
        return entries


def _summary(rows: list[dict]) -> dict:
    days = sorted({date.fromisoformat(r["day"]) for r in rows})
    return {
        "L1 案件を開いた回数": Counter(r["day"] for r in rows if r["feature"] == "project_open"),
        "L2 能動操作": sum(r["mode"] == "manual" and r["feature"] in ("chat", "record", "create") for r in rows),
        "L3 継続": {
            "利用日数": len(days),
            "利用週数": len({d.isocalendar()[:2] for d in days}),
            "最終利用日": str(days[-1]),
            "間隔（日）": [(b - a).days for a, b in pairwise(days)],
            "日別件数": Counter(r["day"] for r in rows),
        },
        "L4 内訳": {
            k: Counter(r[k] for r in rows if r[k]) for k in ("dog", "feature", "plugin", "skill", "mode", "outcome")
        },
        "L5 成果": Counter(
            r["artifact"] for r in rows if r["feature"] == "result" and r["artifact"] and r["outcome"] == "completed"
        ),
    }


def _gaps(days: set[date], start: date, end: date) -> list[list[str]]:
    missing = []
    cursor = start
    for day in sorted(days):
        if cursor < day:
            missing.append([str(cursor), str(day - timedelta(days=1))])
        if day == end:
            return missing
        cursor = day + timedelta(days=1)
    if cursor <= end:
        missing.append([str(cursor), str(end)])
    return missing


def _examples(project: Path, start: date, end: date) -> list[dict]:
    examples = []
    for dog, key, turn in conversation_history.period_turns(project, start, end):
        if turn["outcome"] != "completed" or not turn["prompt"].strip() or not turn["reply"].strip():
            continue
        request = turn["prompt"].strip()[:160]
        examples.append(
            {
                "業務の依頼（冒頭）": request,
                "再現手順": [
                    f"対象案件で {dog} の会話を開く",
                    f"「{request}」の資料・対象・期間を置き換えて依頼する",
                    "元の応答と比較し、依頼に含めた条件が反映されたか確認する",
                ],
                "応答（冒頭）": turn["reply"][:160],
                "根拠": {"犬": dog, "会話": key, "発言": turn["run_id"], "日時": turn["at"]},
            }
        )
    return examples


def report(project: Path, start: date, end: date) -> dict:
    if start > end:
        raise ValueError("invalid_period")
    people = defaultdict(list)
    days = set()
    for row in _collect(project, start, end).values():
        day = date.fromisoformat(row["day"])
        if start <= day <= end:
            days.add(day)
            people[row["alias"]].append(row)
    return {
        "期間": [str(start), str(end)],
        "未観測期間": _gaps(days, start, end),
        "範囲": "取得できた記録のみ。記録のない日は未観測。会話の抜粋は案件内限定で、効果や品質は未評価。",
        "利用者": {alias: _summary(rows) for alias, rows in sorted(people.items())},
        "活用事例": _examples(project, start, end),
    }


@click.command("usage-report")
@click.option("--dir", "project", required=True, type=click.Path(exists=True, file_okay=False, path_type=Path))
@click.option("--from", "start", type=click.DateTime(formats=["%Y-%m-%d"]), required=True)
@click.option("--to", "end", type=click.DateTime(formats=["%Y-%m-%d"]), required=True)
def usage_report_cmd(project: Path, start: datetime, end: datetime) -> None:
    """指定期間の案件内の利用状況と会話の抜粋を表示する。両端の日を含む。"""
    if confinement.is_confined():
        raise click.ClickException("観測者がホストで実行してください。")
    if start > end:
        raise click.UsageError("終了日は開始日以降を指定してください。")
    with RunLog(project, dog="usage", run_kind="report") as log:
        try:
            data = report(project, start.date(), end.date())
        except (OSError, RuntimeError, ValueError, KeyError, TypeError, OverflowError) as exc:
            reason = type(exc).__name__
            log.event_sync("usage_report_failed", level="error", reason=reason)
            raise click.ClickException(
                f"利用状況を集計できません（{reason}）。履歴と端末の保存先を確認してください。"
            ) from exc
        log.event_sync("usage_report_completed", people=len(data["利用者"]), examples=len(data["活用事例"]))
        click.echo(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True))
