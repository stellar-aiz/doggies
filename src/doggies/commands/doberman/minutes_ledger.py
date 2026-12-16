"""議事録の確認台帳（LLM 不使用、#2583）。未反映の議事録は ``doberman sniff``（``sniff.py``）が返す。

確認した議事録の内容 1 件につき 1 ファイル（``<sha256>.md``）を ``.doggies/doberman/minutes-reviewed/``
に置く。OneDrive の書き込み競合を避けるため 1 記録 = 1 ファイルにする（``services/inflight.py`` と同じ）。
frontmatter の値は JSON で書き、機械が読み書きする。本文は人が読む 1 行。

未反映 = ``1_Communication/Minutes/**/*.md`` のうち現在の内容のハッシュが台帳に無いもの。改名だけなら
ハッシュが同じなので数えない。同じパスに別ハッシュの記録があれば ``revised``、無ければ ``new``。
議事録として数えるファイルの条件・並び順・原文の読み取りは ``minutes_files.py`` が持つ。
``outcome`` が ``skipped`` の記録（#2669 で撤去した起点選択が残したもの）も確認済みとして読む。
``patrol`` が確認済みの議事録に frontmatter を足したときは、新しい内容の記録を ``outcome: carried_over`` で
書き足す（#3206。読み手は ``outcome`` を見ない）。
frontmatter が読めない・``sha256`` がファイル名と一致しない記録は無効として無視し、
``ledger_unreadable`` を残す（黙って確認済みにしない）。
"""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from rich.console import Console

from doggies.commands.doberman import event_handlers
from doggies.commands.doberman.minutes_files import MINUTES_RELDIR, body_version, find_minutes, order_key
from doggies.services.runlog import RunLog, current_runlog

LEDGER_RELDIR = Path(".doggies") / "doberman" / "minutes-reviewed"

_SHA = re.compile(r"[0-9a-f]{64}\Z")


@dataclass(frozen=True)
class Minutes:
    path: str  # project 相対（posix）
    sha256: str
    kind: str  # "new" | "revised"

    @property
    def name(self) -> str:
        return self.path.rsplit("/", 1)[-1]

    @property
    def kind_label(self) -> str:
        return "修正あり" if self.kind == "revised" else "新規"


def _digest(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def _read_record(path: Path) -> dict | None:
    """有効な記録なら frontmatter を返す。読めない・壊れている・名前と ``sha256`` が違うなら ``None``。"""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
        if lines[:1] != ["---"]:
            return None
        end = lines.index("---", 1)
        record = {key: json.loads(value) for key, _, value in (line.partition(": ") for line in lines[1:end])}
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    if record.get("sha256") != path.stem or not isinstance(record.get("path"), str):
        return None
    return record


def _ledger(project: Path) -> tuple[dict[str, dict], list[str]]:
    """``sha256 → 記録`` と、無効だった記録のファイル名。"""
    records: dict[str, dict] = {}
    unreadable: list[str] = []
    root = project / LEDGER_RELDIR
    if not root.is_dir():
        return records, unreadable
    for path in sorted(root.glob("*.md")):
        record = _read_record(path) if _SHA.fullmatch(path.stem) else None
        if record is None:
            unreadable.append(path.name)
        else:
            records[path.stem] = record
    return records, unreadable


def unreviewed(project: Path) -> list[Minutes]:
    """未反映の議事録を古い順に返す。無効な記録があれば今の RunLog に ``ledger_unreadable`` を残す。

    読めない議事録は飛ばして ``minutes_unreadable`` を残す（1 件で全体を止めない、#2669）。
    """
    records, unreadable = _ledger(project)
    if unreadable and (log := current_runlog()) is not None:
        log.event_sync("ledger_unreadable", stage="ledger", level="warning", files=unreadable)
    reviewed_paths = {record["path"] for record in records.values()}
    found = []
    skipped: list[str] = []
    minutes_dir = project / MINUTES_RELDIR
    files = sorted(find_minutes(minutes_dir, project), key=lambda p: (order_key(p.name), p.as_posix()))
    for path in files:
        if not path.is_file():
            continue
        try:
            digest = _digest(path)
        except OSError:
            skipped.append(path.name)
            continue
        if digest in records:
            continue
        rel = path.relative_to(project).as_posix()
        found.append(Minutes(rel, digest, "revised" if rel in reviewed_paths else "new"))
    if skipped and (log := current_runlog()) is not None:
        log.event_sync("minutes_unreadable", stage="ledger", level="warning", files=skipped)
    return found


def current_bodies(project: Path) -> list[Minutes]:
    """List the versions used for consideration, excluding minutes metadata."""
    root = project / MINUTES_RELDIR
    found: list[Minutes] = []
    for path in sorted(find_minutes(root, project), key=lambda p: (order_key(p.name), p.as_posix())):
        try:
            fingerprint = body_version(path.read_bytes())
        except (OSError, UnicodeError):
            if (log := current_runlog()) is not None:
                log.event_sync("minutes_unreadable", stage="ledger", level="warning", files=[path.name])
            continue
        found.append(Minutes(path.relative_to(project).as_posix(), fingerprint, "new"))
    return found


def is_current(project: Path, minutes: Minutes) -> bool:
    """選んだときから内容が変わっていないか。"""
    try:
        return _digest(project / minutes.path) == minutes.sha256
    except OSError:
        return False


def write_record(project: Path, minutes: Minutes, *, run_id: str, outcome: str = "reviewed", **extra: str) -> None:
    """1 件を台帳に書く。同じ内容の記録が既にあれば上書きしない。"""
    root = project / LEDGER_RELDIR
    target = root / f"{minutes.sha256}.md"
    if _read_record(target) is not None:
        return
    root.mkdir(parents=True, exist_ok=True)
    now = datetime.now().astimezone()
    fields = {
        "sha256": minutes.sha256,
        "path": minutes.path,
        "reviewed_at": now.isoformat(timespec="seconds"),
        "run_id": run_id,
        "outcome": outcome,
        **extra,
    }
    body = "\n".join(
        ["---", *(f"{key}: {json.dumps(value, ensure_ascii=False)}" for key, value in fields.items()), "---", ""]
    )
    if outcome == "carried_over":
        body += f"`{minutes.name}` の確認を、frontmatter を足した内容へ {now:%Y-%m-%d} に引き継ぎ\n"
    else:
        body += f"`{minutes.name}` を {now:%Y-%m-%d} に確認\n"
    # 一時ファイルは元の名前より短くする（長いパスの上限に先に当たらないように、#3255）。
    tmp = target.with_name(f".{os.getpid()}-{uuid4().hex[:8]}.tmp")
    tmp.write_text(body, encoding="utf-8")
    tmp.replace(target)


def carry_over(project: Path, path: str, before: str, after: str, *, run_id: str) -> bool:
    """``before`` の内容が確認済みなら、frontmatter を足した ``after`` も確認済みにする（#3206）。

    台帳に有効な記録が無い（確認していない）内容は引き継がない。引き継いだら真。
    """
    if _read_record(project / LEDGER_RELDIR / f"{before}.md") is None:
        return False
    write_record(project, Minutes(path, after, "new"), run_id=run_id, outcome="carried_over", previous_sha256=before)
    return True


def record_reviewed(project: Path, targets: list[Minutes], log: RunLog) -> None:
    """成功したターンの対象を記録する。ターンの間に内容が変わったものは記録しない。"""
    recorded, changed = [], []
    for minutes in targets:
        if not is_current(project, minutes):
            changed.append(minutes.name)
            continue
        try:
            write_record(project, minutes, run_id=log.run_id)
        except OSError as exc:
            log.event_sync(
                "ledger_write_failed", stage="ledger", level="error", file=minutes.name, reason=type(exc).__name__
            )
            continue
        recorded.append(minutes.name)
    log.event_sync("minutes_reviewed", stage="ledger", files=recorded, count=len(recorded), changed_during_turn=changed)


def _emit(event: str, payload: dict, *, json_output: bool, level: str = "info") -> None:
    if json_output:
        event_handlers.write_jsonl_line(sys.stdout, event_handlers.envelope(event, payload, level=level))


def _project(dir: str, json_output: bool) -> Path:
    project = Path(dir).resolve()
    if not project.is_dir():
        _emit("error", {"message": f"directory not found: {dir}"}, json_output=json_output, level="error")
        Console(stderr=True).print(f"[red]directory not found: {dir}[/]")
        sys.exit(1)
    return project
