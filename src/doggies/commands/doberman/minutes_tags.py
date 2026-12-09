"""``patrol --target minutes`` の札: 議事録の先頭の frontmatter に汎用の札を書く（#3206・Issue #90）。

tag はドッグタグ（迷子札）。議事録 1 件ごとに、宣言（``core/tags/generic.md`` の ``minutes``）の項目を書く。
手順は 3 つの対象で共通（``tags.py``）で、ここは議事録に固有のことだけを持つ:

- 走査（``scan``）: ``1_Communication/Minutes/`` の下の ``.md``（古い順）。frontmatter の無い議事録は札の無い物
- 新しい札の機械の値: 題名は本文の最初の H1（無ければファイル名）、日時はファイル名の先頭の ``YYYYMMDD[_HHMM]``
  （無ければ更新時刻）。参加者・話題は LLM（stage ``doberman-tag-minutes``）。資料は本文
- 書いた・ID を付け直した議事録が確認台帳に記録済みの内容だったら、新しい内容へ確認を引き継ぐ（``carry_over``）

書き込みは議事録のフォルダを掴んだ上で、リパースポイント・リンクを辿らずに開き、読んだときと同じバイト列のときだけ
置き換える（その間に人や Shepherd が直したら書かない）。in-flight の印は見ない（ハッシュの照合で代える）。
confined の子の中でだけ LLM を呼ぶ（``patrol.run_patrol`` が再実行する）。
"""

from __future__ import annotations

import re
from hashlib import sha256
from pathlib import Path, PurePosixPath

from doggies.commands.doberman import minutes_ledger, records, stages, tags
from doggies.commands.doberman.minutes_ledger import MINUTES_RELDIR, _minutes_files, order_key
from doggies.domain.doberman import minutes_index as paging
from doggies.domain.doberman import tag as rules
from doggies.services.llm.factory import resolve
from doggies.services.runlog import RunLog

_NAME = re.compile(r"[^\\/:*?\"<>|\x00-\x1f]+\.md")


def _minutes_name(name: str) -> None:
    """議事録のファイル名（日本語可）だけを通す。置き換えの一時ファイルは ``records`` の短い名前（#3255）。"""
    if not _NAME.fullmatch(name) or name.startswith(".") or name.removesuffix(".md").endswith((".", " ")):
        raise records.JournalError("invalid_filename")


def _carry_over(project: Path, unit: tags.Unit, before: bytes, after: bytes, log: RunLog) -> str | None:
    """確認台帳に記録済みの内容なら、新しい内容へ引き継ぐ。``carried_over``・``write_failed``・``None``。"""
    try:
        path = f"{unit.reldir}/{unit.name}"
        done = minutes_ledger.carry_over(
            project, path, sha256(before).hexdigest(), sha256(after).hexdigest(), run_id=log.run_id
        )
    except OSError as exc:
        log.event_sync("ledger_write_failed", stage="ledger", level="error", file=unit.name, reason=type(exc).__name__)
        return "write_failed"
    return "carried_over" if done else None


KIND = tags.Kind(
    kind=paging.TYPE,
    label="議事録",
    spec=stages.DOBERMAN_TAG_MINUTES,
    index_reldir=paging.RELDIR,
    log_root=paging.MINUTES_PREFIX,
    title=paging.TITLE,
    intro=paging.INTRO,
    resolve=lambda: resolve,  # 呼ぶときに引く（テストが差し替える）
    bare_is_absent=True,
    check_name=_minutes_name,
    after_write=_carry_over,
)
INDEX_PATH = tags.index_path(KIND)


def _machine(path: Path, data: bytes, tag: rules.Tag) -> dict:
    name = path.name
    body = data.removeprefix(b"\xef\xbb\xbf")[tag.end :].decode("utf-8", "replace")
    title = rules.heading(body) or rules.one_line(name.removesuffix(".md"), 200)
    date = rules.date_from_name(name) or rules.date_from_mtime(path.stat().st_mtime_ns)
    return {"title": title[:200], "date": date}


def scan(project: Path) -> tags.Found:
    """議事録の札の状態（古い順）。LLM を使わない。"""
    root = project / MINUTES_RELDIR
    units: list[tags.Unit] = []
    unreadable: list[dict] = []
    if not root.is_dir():
        return tags.Found(units, unreadable)
    for path in sorted(_minutes_files(root, project), key=lambda p: (order_key(p.name), p.as_posix())):
        rel = path.relative_to(project).as_posix()
        data, reason = tags.read_file(path)
        if reason is None and data is None:
            continue
        if reason is None:
            try:
                _minutes_name(path.name)
            except records.JournalError:
                reason = "invalid_name"
        if reason is not None or data is None:
            unreadable.append({"path": rel, "reason": reason})
            continue
        tag = rules.read(data, tags.declaration(), KIND.kind, bare_is_absent=True)
        machine = _machine(path, data, tag) if tag.state == "absent" else {}

        def material(name: str = path.name, text: bytes = data, end: int = tag.end) -> str:
            body = text.removeprefix(b"\xef\xbb\xbf")[end:].decode("utf-8", "replace")
            return f"ファイル名: {name}\n\n{body}"

        parent = PurePosixPath(rel).parent.as_posix()
        units.append(tags.Unit(rel, parent, path.name, data, tag, machine, material))
    return tags.Found(units, unreadable)


def run_tags(project: Path, log: RunLog, *, limit: int, backend_name: str) -> dict:
    """札の無い・欠けた議事録を ``limit`` 件まで書き、``--json`` の ``tag`` を返す。"""
    found = scan(project)
    tags.log_found(KIND, found, log)
    return tags.tag_units(project, KIND, found, log, limit=limit, backend_name=backend_name)


def regenerate_index(project: Path, log: RunLog, *, reissue: bool = True) -> dict:
    """今の場所で議事録を走査し、目次を作り直す。"""
    return tags.write_index(project, KIND, scan(project), log, reissue=reissue)
