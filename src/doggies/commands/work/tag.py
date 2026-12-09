"""作業とルーチンの札を、共有の宣言（``core/tags/generic.md``）どおりに読み書きする（Issue #91）。

Doberman の札の形式（``domain/doberman/work_tag``）は使わず、宣言（``domain/common/tags.py``）と ID の発行
（``utils/tag_id.py``）だけで組む（犬同士は import しない）。

- 作業の札 ``3_Work/<作業>/TAG.md``: ``work start`` が宣言の作業の 6 項目を毎回全部書く。空は ``""``・``[]``
  （宣言では空は「不明」）。値は JSON の二重引用（YAML として読める）で 1 項目 1 行に書く
- ルーチンの定義 ``3_Work/Routine/<名前>/SKILL.md``: 先頭の項目の塊に ``id`` が無ければ発行して足す。本文は変えない
- 既にある札に足すときは、空の値の 1 行だけを置き換える（キーが無ければ閉じの行の前に足す）。ほかの行・宣言に
  無いキー・本文は 1 バイトも変えない。足した結果を読み直し、足した値のほかが変わっていれば書かない
- 宣言に合わない札（古い形を含む）は書き換えず、理由の名前を返す
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import yaml

from doggies.commands.doberman import records
from doggies.commands.session_lock import SessionLockError, pinned_directory
from doggies.assets import SKILL_LEAF_RE
from doggies.domain.common.tags import check_values, generic_declaration
from doggies.paths import WORK_DIR
from doggies.utils.tag_id import new_id

TAG_NAME = "TAG.md"
ROUTINE_FILE = "SKILL.md"
ROUTINE_DIR = WORK_DIR / "Routine"
MAX_BYTES = 256 * 1024
_BOM = b"\xef\xbb\xbf"
_OPEN = re.compile(rb"---[ \t]*")
_CLOSE = re.compile(rb"(?:---|\.\.\.)[ \t]*")


@dataclass(frozen=True)
class Head:
    """frontmatter を読んだ結果。``lines`` はファイル全体の行（改行つき）、``close`` は閉じの行の番号。"""

    values: dict
    lines: list[bytes]
    close: int


def read_head(data: bytes) -> Head | str:
    """frontmatter を読む。読めなければ理由の名前。YAML の値は ``BaseLoader`` で文字列のまま読む。

    拒む規則は ``domain/common/tags.py`` の宣言の読み方（非公開の ``_read_head``）と同じ。あちらは値しか返さず、
    ここは空の 1 行だけを置き換えるのに行の位置が要るので別に持つ。1 本にするなら共有の側に行の位置を返す読み方を足す。
    """
    if len(data) > MAX_BYTES:
        return "too_large"
    lines = data.splitlines(keepends=True)
    if not lines or not _OPEN.fullmatch(lines[0].removeprefix(_BOM).rstrip(b"\r\n")):
        return "no_frontmatter"
    close = next((i for i, line in enumerate(lines[1:], 1) if _CLOSE.fullmatch(line.rstrip(b"\r\n"))), None)
    if close is None:
        return "unterminated"
    try:
        head = b"".join(lines[1:close]).decode("utf-8")
    except UnicodeDecodeError:
        return "not_utf8"
    try:
        if any(isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None) for event in yaml.parse(head)):
            return "yaml_alias"
        node = yaml.compose(head, Loader=yaml.BaseLoader)
        values = yaml.load(head, Loader=yaml.BaseLoader)
    except yaml.YAMLError:
        return "invalid_yaml"
    if values is None:
        values = {}
    if not isinstance(values, dict):
        return "not_mapping"
    if isinstance(node, yaml.MappingNode) and len({key.value for key, _ in node.value}) != len(node.value):
        return "duplicate_key"
    return Head(values, lines, close)


def problem(type_name: str, head: Head) -> str | None:
    """宣言に合わなければ最初の理由の名前（古い形は ``missing_id``）。

    宣言に無いキーはほかの持ち主（整備など）のもので、検査も変更もしない。
    """
    tag_type = generic_declaration().type(type_name)
    if tag_type is None:
        return "unknown_type"
    values = {key: value for key, value in head.values.items() if tag_type.field(str(key))}
    found = check_values(generic_declaration(), type_name, values)
    return found[0].reason if found else None


def _line(key: str, value: object, newline: bytes) -> bytes:
    return f"{key}: {json.dumps(value, ensure_ascii=False)}".encode() + newline


def compose_work(values: dict) -> bytes:
    """新しい作業の札。宣言の項目の順に全部書く（空は ``""``・``[]``）。"""
    work = generic_declaration().type("work")
    assert work is not None
    body = b"".join(
        _line(field.name, values.get(field.name) or ([] if field.type == "names" else ""), b"\n")
        for field in work.fields
    )
    return b"---\n" + body + b"---\n"


def started_at(stamp: str) -> str:
    """刻印 ``YYYYMMDD_HHMM`` を地方時として、時差つきの日時にする（宣言の日時の書き方）。"""
    return datetime.strptime(stamp, "%Y%m%d_%H%M").astimezone().isoformat(timespec="minutes")


def fill(head: Head, additions: dict) -> bytes | None:
    """空の項目にだけ値を足した全体のバイト列。足す物が無ければ元のまま。安全に足せなければ ``None``。"""
    lines = list(head.lines)
    newline = b"\r\n" if lines[0].endswith(b"\r\n") else b"\n"
    close = head.close
    wanted = {key: value for key, value in additions.items() if value and not head.values.get(key)}
    for key, value in wanted.items():
        found = [i for i in range(1, close) if re.match(rb"%s[ \t]*:" % re.escape(key.encode()), lines[i])]
        if not found:
            lines.insert(close, _line(key, value, newline))
            close += 1
            continue
        index = found[0]
        following = lines[index + 1] if index + 1 < close else b""
        if following[:1] in (b" ", b"\t", b"-"):  # 値が次の行へ続く形は置き換えない
            return None
        lines[index] = _line(key, value, lines[index][len(lines[index].rstrip(b"\r\n")) :] or newline)
    new = b"".join(lines)
    after = read_head(new)
    if isinstance(after, str) or after.values != {**head.values, **wanted}:
        return None
    return new


# ---- ルーチンの ID ---------------------------------------------------------------------------


def issue_id(type_name: str) -> str:
    """宣言の型の接頭辞で新しい ID を発行する（LLM には発行させない）。"""
    tag_type = generic_declaration().type(type_name)
    if tag_type is None or tag_type.prefix is None:
        raise ValueError(f"ID を持たない型: {type_name}")
    return new_id(tag_type.prefix)


def routine_id(project: Path, name: str, *, issue: bool) -> tuple[str | None, str]:
    """ルーチンの定義の ID と結果の名前。

    結果は ``kept``（もう ID がある）/ ``created``（発行して書いた。``issue`` のときだけ）/ ``absent``（ID が無く
    書かなかった）/ ``invalid_routine_name`` / ``missing``（定義が無い）/ ``bad_id``（ID が宣言に合わない。
    書き換えない）/ 読めない理由（``no_frontmatter`` など）/ ``unsafe``（足すと他の値が変わる形）/
    ``tag_changed``（読んだ後に書き換えられた。書かない）/ ``SessionLockError`` などの例外の型。
    """
    if not SKILL_LEAF_RE.fullmatch(name):
        return None, "invalid_routine_name"
    try:
        with pinned_directory(project, ROUTINE_DIR / name) as (directory, dir_fd):
            data = records.read_optional(directory, dir_fd, ROUTINE_FILE)
            head = "missing" if data is None else read_head(data)
            if isinstance(head, str):
                return None, head
            current = head.values.get("id")
            if current:
                bad = check_values(generic_declaration(), "routine", {"id": current})
                return (None, "bad_id") if bad else (current, "kept")
            if not issue:
                return None, "absent"
            issued = issue_id("routine")
            new = fill(head, {"id": issued})
            # 読んだ後に誰かが書き換えていたら書かない（同時に 2 つ発行して先の ID を消さない）
            refused = (
                "unsafe" if new is None else records.replace_if_unchanged(directory, dir_fd, ROUTINE_FILE, data, new)
            )
            return (issued, "created") if refused is None else (None, refused)
    except FileNotFoundError:
        return None, "missing"
    except (SessionLockError, records.JournalError, OSError) as exc:
        return None, type(exc).__name__


def run_routine_id(name: str) -> dict:
    """``doggies work routine-id`` の 1 回。結果は RunLog の ``work_routine_id`` に残す。"""
    from doggies.services.runlog import RunLog

    project = Path.cwd()
    with RunLog(cwd=project, dog="work", run_kind="routine-id") as log:
        issued, result = routine_id(project, name, issue=True)
        log.event_sync("work_routine_id", stage="work", result=result, id=issued)
        if issued is None:
            log.mark_failed(result)
    return {"routine": name, "id": issued, "result": result}
