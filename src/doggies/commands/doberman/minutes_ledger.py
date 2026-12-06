"""議事録の確認台帳（LLM 不使用、#2583）。未反映の議事録は ``doberman sniff``（``sniff.py``）が返す。

確認した議事録の内容 1 件につき 1 ファイル（``<sha256>.md``）を ``.doggies/doberman/minutes-reviewed/``
に置く。OneDrive の書き込み競合を避けるため 1 記録 = 1 ファイルにする（``services/inflight.py`` と同じ）。
frontmatter の値は JSON で書き、機械が読み書きする。本文は人が読む 1 行。

未反映 = ``1_Communication/Minutes/**/*.md`` のうち現在の内容のハッシュが台帳に無いもの。改名だけなら
ハッシュが同じなので数えない。同じパスに別ハッシュの記録があれば ``revised``、無ければ ``new``。
目次は ``.doggies/index/minutes/`` にだけ置くので、``Minutes/`` の中の ``.md`` はどの名前でも議事録として数える
（#3493・#20）。ただし直下の ``MAINTENANCE.md``（大文字と小文字を区別しない）はフォルダ構成で、これも数えない（#3393）。
Doberman の生成の印（``generated_by``）を先頭に持つ ``.md`` も、場所と名前によらず数えない（以前の Doberman が書いた
目次 ``Minutes/INDEX.md`` を、消し忘れても議事録と取り違えないため、#29）。議事録にしない理由は ``minutes_exclusion`` が
1 か所で決め、移動の側（``minutes_bury``・``bury``）も同じ理由を使う。
外したものは ``minutes_generated_skipped`` に名前で残す。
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

from doggies.commands.doberman import event_handlers, records
from doggies.commands.doberman.chat_lock import SessionLockError, pinned_directory
from doggies.domain.doberman.maintenance import is_file_name as is_maintenance_file
from doggies.domain.doberman.minutes_tag import frontmatter_end
from doggies.paths import is_link
from doggies.services.runlog import RunLog, current_runlog

MINUTES_RELDIR = Path("1_Communication") / "Minutes"
LEDGER_RELDIR = Path(".doggies") / "doberman" / "minutes-reviewed"

_DATED = re.compile(r"(\d{8})_(?:(\d{4})_)?")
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


def order_key(name: str) -> tuple:
    """古い順の並び。日付・時刻で並べ、時刻の無い旧形式は同日の前、日付の無い名前は最も新しい扱い。"""
    match = _DATED.match(name)
    if match is None:
        return (1, "", "", name)
    return (0, match[1], match[2] or "", name)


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
    generated: list[str] = []
    files = sorted(_minutes_files(minutes_dir, project, generated), key=lambda p: (order_key(p.name), p.as_posix()))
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
    if generated and (log := current_runlog()) is not None:
        log.event_sync("minutes_generated_skipped", stage="ledger", files=generated)
    return found


def minutes_exclusion(path: Path, *, top: bool) -> str | None:
    """議事録の候補にしないファイルの理由の名前（``Minutes/`` を歩く側と移動の側が共有する、#29）。候補なら ``None``。

    ``maintenance_file``（直下の ``MAINTENANCE.md``、#3393）・``not_minutes``（``.md`` でない）・``generated``
    （Doberman の生成の印を先頭に持つ。以前の目次 ``INDEX.md`` など）。ドットで始まるもの・リンク・フォルダと、
    議事録の隣の PDF は、扱いが呼び出し側で違うので先に扱ってから呼ぶ。
    """
    if top and is_maintenance_file(path.name):
        return "maintenance_file"
    if not path.name.endswith(".md"):
        return "not_minutes"
    if records.is_generated_file(path):
        return "generated"
    return None


def _minutes_files(root: Path, project: Path, generated: list[str] | None = None):
    """Discover archived minutes, pruning hidden directories, directory links, MAINTENANCE.md and Doberman's own
    generated files (#29). ``generated`` collects the skipped ones (relative to ``root``, posix)."""
    if not root.resolve().is_relative_to(project.resolve()):
        return
    for directory, folders, names in root.walk():
        folders[:] = [name for name in folders if not name.startswith(".") and not is_link(directory / name)]
        for name in names:
            path = directory / name
            if name.startswith(".") or not path.resolve().is_relative_to(root.resolve()):
                continue
            if (reason := minutes_exclusion(path, top=directory == root)) is None:
                yield path
            elif reason == "generated" and generated is not None:
                generated.append(path.relative_to(root).as_posix())


def current_bodies(project: Path) -> list[Minutes]:
    """List the versions used for consideration, excluding minutes metadata."""
    root = project / MINUTES_RELDIR
    found: list[Minutes] = []
    for path in sorted(_minutes_files(root, project), key=lambda p: (order_key(p.name), p.as_posix())):
        try:
            fingerprint = body_digest(path)
        except (OSError, UnicodeError):
            if (log := current_runlog()) is not None:
                log.event_sync("minutes_unreadable", stage="ledger", level="warning", files=[path.name])
            continue
        found.append(Minutes(path.relative_to(project).as_posix(), fingerprint, "new"))
    return found


def read_source(project: Path, relative: str) -> dict:
    path = Path(relative)
    if not path.is_relative_to(MINUTES_RELDIR) or ".." in path.parts:
        return {"ok": False, "reason": "path_outside_minutes"}
    if path.suffix != ".md" or is_maintenance_file(path.name):
        return {"ok": False, "reason": "not_minutes"}
    try:
        with pinned_directory(project, path.parent) as (directory, fd):
            # Existing minutes names may be Japanese. The filename is a single
            # component and the opened file must be regular with no links.
            with os.fdopen(
                records._open_file(directory, fd, path.name, os.O_RDONLY, check=lambda _: None), "rb"
            ) as stream:
                data = stream.read(128 * 1024 + 1)
        if len(data) > 128 * 1024:
            return {"ok": False, "reason": "minutes_too_large"}
        if records.has_generated_mark(data[: records.GENERATED_HEAD_BYTES]):
            return {"ok": False, "reason": "generated"}  # 以前の Doberman が書いた目次など（#29）
        return {"ok": True, "path": relative, "text": data.decode("utf-8-sig")}
    except (OSError, ValueError, records.JournalError, SessionLockError) as exc:
        return {"ok": False, "reason": type(exc).__name__}


def body_digest(path: Path) -> str:
    text = path.read_text(encoding="utf-8-sig")
    body = text[frontmatter_end(text) :]
    return sha256(body.encode("utf-8")).hexdigest()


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
