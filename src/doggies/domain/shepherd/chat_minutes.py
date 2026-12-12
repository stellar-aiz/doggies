"""チャットの会話から作る、1 日 1 つの議事録（#161）。

``doggies connector fetch`` が案件に取り込んだ会話（``services/connector_conversations.read_fetched``）を、発言の日付で
分けて議事録にする。LLM に任せるのは本文と話題だけで、日の分け方・名前・参加者・保存先・作り直しの判定は機械が決める。

- **日の分け方**（:func:`split_days`）: その日に発言があったスレッドを集める。スレッドにそれより前の発言があれば
  「これまでの経緯」として添える。後の日の発言は入れない
- **作り直しの判定**（``Day.digest``）: その日の発言だけから作る指紋が、前に作ったときと違えば作り直す。経緯と発言者の
  表示名は入れない（以前の日の編集や改名で、ほかの日の議事録が変わらないようにするため）
- **状態**（:data:`STATE_RELPATH`）: 日ごとの指紋・議事録の ID・結果。議事録は利用者の改名や Doberman の整理で場所が
  変わるので、場所ではなく ID で探す（:func:`minutes_paths`）。会議の議事録と見分けるのも、この ID で行う
- **名前**: ``YYYYMMDD_チャット.md``。LLM の題名に左右されると、作り直すたびに同じ日の議事録が増える
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from doggies import paths
from doggies.domain.common.tags import read_tag
from doggies.domain.shepherd.minutes import (
    MINUTES_TYPE,
    frontmatter_end,
    inherited_or_new_id,
    iter_minutes,
    minutes_tag,
    object_types,
    read_minutes_id,
)
from doggies.domain.shepherd.parsers import MinutesFields, parse_minutes_fields
from doggies.domain.shepherd.session import _split_minutes_fields, _strip_code_fence

STATE_RELPATH = Path(".doggies") / "shepherd" / "chat-minutes.json"
#: 決定も依頼も無い日に、LLM が本文の代わりに返す 1 行。
NOTHING = "<!-- CHAT-MINUTES:NOTHING -->"
#: 議事録の冒頭に書く断り。同じ名前のファイルが自動で作った物かどうかも、これで見分ける。
NOTICE = (
    "> このファイルは、チャットの会話から自動で作りました。"
    "この日の発言が増えると作り直すので、書き足した内容は残りません。"
)
_STEM = "チャット"
#: 自分の通知の表示名。投稿先と取り込み元が同じなので会話に混ざるが、参加者ではない。
_SELF = "Shepherd"
#: LLM に聞く Property。参加者は発言者の名前から機械が入れる。
_FIELDS = ("topics",)
_H1 = re.compile(r"^#\s", re.MULTILINE)
_H2 = re.compile(r"^##\s+\S", re.MULTILINE)


@dataclass(frozen=True)
class DayThread:
    """その日に発言があった 1 スレッド。``earlier`` はそれより前の日の発言、``messages`` はその日の発言。"""

    source: str
    earlier: list[dict[str, Any]]
    messages: list[dict[str, Any]]


@dataclass(frozen=True)
class Day:
    date: str  # YYYY-MM-DD
    threads: list[DayThread]

    @property
    def message_count(self) -> int:
        return sum(len(thread.messages) for thread in self.threads)

    @property
    def earlier_count(self) -> int:
        return sum(len(thread.earlier) for thread in self.threads)

    @property
    def participants(self) -> list[str]:
        """その日の発言者の名前（出てきた順、重複なし）。名前の分からない発言者と自分の通知は入れない。"""
        names = (" ".join(m["author"]["name"].split()) for t in self.threads for m in t.messages)
        return list(dict.fromkeys(name for name in names if name and name != _SELF))

    @property
    def digest(self) -> str:
        """その日の発言の指紋。取り込んだ順に左右されないよう、並べ替えてから取る。"""
        rows = sorted(
            [t.source, m["id"], m["author"]["id"], m["text"], [f["name"] for f in m["files"]]]
            for t in self.threads
            for m in t.messages
        )
        return hashlib.sha256(json.dumps(rows).encode("ascii")).hexdigest()


def split_days(threads: Iterable[tuple[str, dict[str, Any]]]) -> list[Day]:
    """``(connector の名前, スレッド)`` を、発言のあった日ごとに分ける。古い日から順に返す。"""
    days: dict[str, list[DayThread]] = {}
    for source, row in sorted(threads, key=lambda item: (item[1]["started_on"], item[0], item[1]["thread"])):
        messages = row["messages"]
        for date in {m["on"] for m in messages}:
            days.setdefault(date, []).append(
                DayThread(source, [m for m in messages if m["on"] < date], [m for m in messages if m["on"] == date])
            )
    return [Day(date, days[date]) for date in sorted(days)]


def render_conversation(day: Day) -> str:
    """LLM に渡す会話。1 発言を 1 行の JSON にする（本文の改行や見出しが、依頼の区切りに化けないように）。"""

    def line(message: dict[str, Any], *, dated: bool) -> str:
        shown: dict[str, Any] = {"date": message["on"]} if dated else {}
        shown |= {"name": message["author"]["name"], "text": message["text"]}
        if files := [f["name"] for f in message["files"]]:
            shown["files"] = files
        return "- " + json.dumps(shown, ensure_ascii=False)

    parts = []
    for number, thread in enumerate(day.threads, start=1):
        lines = [f"### スレッド {number}"]
        if thread.earlier:
            lines += ["これまでの経緯（前の日までの発言）:", *(line(m, dated=True) for m in thread.earlier)]
        lines += ["この日の発言:", *(line(m, dated=False) for m in thread.messages)]
        parts.append("\n".join(lines))
    return "\n\n".join(parts)


@dataclass(frozen=True)
class Draft:
    """LLM の応答。``body`` は話題ごとの見出しの本文で、決定も依頼も無い日は ``None``。"""

    body: str | None
    fields: MinutesFields


class InvalidDraft(ValueError):
    """議事録にできない応答。``reason`` は ``empty`` / ``no_topic_heading`` / ``has_title``。"""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def parse_draft(response: str) -> Draft:
    text = _strip_code_fence(response).strip()
    if not text:
        raise InvalidDraft("empty")
    rest, block = _split_minutes_fields(text)
    body = rest.strip()
    if NOTHING in body and not _H2.search(body):
        return Draft(None, parse_minutes_fields(None, _FIELDS))
    body = body[frontmatter_end(body) :].strip()
    if _H1.search(body):
        raise InvalidDraft("has_title")  # 見出しは機械が付ける。2 つになると題名を取り違える
    if not _H2.search(body):
        raise InvalidDraft("no_topic_heading")
    return Draft(body, parse_minutes_fields(block, _FIELDS))


def compose(day: Day, body: str, fields: Mapping[str, list], existing: bytes | None) -> tuple[bytes, dict[str, object]]:
    """議事録のバイト列と、RunLog に残すタグの内訳（``minutes_id`` を含む。名前や話題の値は含まない）。"""
    minutes_id, id_report = inherited_or_new_id(existing)
    title = f"{_STEM} {day.date}"
    participants = day.participants
    head, report = minutes_tag(
        {"id": minutes_id, "title": title, "date": day.date, "participants": participants, **fields}
    )
    lines = [f"# {title}", "", NOTICE, ""]
    if participants:
        lines += [f"**参加者**: {'、'.join(participants)}", ""]
    text = head + "\n".join([*lines, body]) + "\n"
    return text.encode("utf-8", "replace"), {"minutes_id": minutes_id, **report, **id_report}


def new_path(project: Path, date: str) -> Path:
    """新しく作るときの保存先。同じ名前の、自動で作った物でないファイルは上書きせず、番号を付ける。

    自動で作った物が既にあるのは、状態を失ったとき。同じファイルを作り直し、ID も引き継ぐ。
    """
    folder = project / "1_Communication" / "Minutes"
    if not folder.resolve().is_relative_to(project.resolve()):
        raise PermissionError("Minutes が案件の外を指しています")
    stem = f"{date.replace('-', '')}_{_STEM}"
    number = 1
    while True:
        path = folder / (f"{stem}.md" if number == 1 else f"{stem}_{number}.md")
        if not paths.is_link(path) and (not path.exists() or NOTICE.encode() in path.read_bytes()):
            return path
        number += 1


@dataclass
class State:
    """日ごとの状態。``days`` は日付ごとの ``{digest, minutes_id, outcome}``。

    ``status`` は ``read`` / ``absent`` / ``unreadable``。
    """

    days: dict[str, dict[str, Any]] = field(default_factory=dict)
    status: str = "absent"

    @property
    def ids(self) -> set[str]:
        return {entry["minutes_id"] for entry in self.days.values() if entry.get("minutes_id")}


def read_state(project: Path) -> State:
    """日ごとの状態。読めなければ空にする（全部の日を作り直す。同じ名前の自動で作ったファイルは引き継ぐ）。"""
    path = project / STATE_RELPATH
    if any(paths.is_link(part) for part in (path.parent.parent, path.parent, path)):
        return State(status="unreadable")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        days = data["days"]
        if not all(isinstance(entry["digest"], str) for entry in days.values()):
            raise ValueError
    except FileNotFoundError:
        return State()
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return State(status="unreadable")
    return State(days, "read")


def minutes_paths(project: Path, ids: set[str]) -> tuple[dict[str, Path], list[str]]:
    """``ids`` の議事録が今ある場所と、読めなかった議事録のファイル名。``ids`` が空なら 1 つも開かない。"""
    found: dict[str, Path] = {}
    unreadable: list[str] = []
    for path in sorted(iter_minutes(project)) if ids else []:
        try:
            minutes_id = read_minutes_id(path.read_bytes())
        except OSError:
            unreadable.append(path.name)
            continue
        if minutes_id in ids:
            found.setdefault(minutes_id, path)
    return found, unreadable


def chat_minutes_files(project: Path) -> set[Path]:
    """チャットから作った議事録のファイル（会議だけを想定した読み手が、候補から外すため）。"""
    return set(minutes_paths(project, read_state(project).ids)[0].values())


def chat_topics(project: Path) -> list[str]:
    """チャットから作った議事録に付いている話題（新しい日から）。

    目次は Doberman が整備するまで古いので、同じ実行で前の日に付けた話題もここから渡す。日をまたぐ議論に同じ名前が付く。
    """
    topics: dict[str, None] = {}
    state = read_state(project)
    found, _unreadable = minutes_paths(project, state.ids)
    for _date, entry in sorted(state.days.items(), reverse=True):
        if path := found.get(entry.get("minutes_id") or ""):
            tag = read_tag(path.read_bytes(), object_types(), MINUTES_TYPE)
            topics |= dict.fromkeys(tag.values.get("topics") or ())
    return list(topics)
