"""Shepherd's minutes: discovery including archived months (#3201) and the common frontmatter (#3202).

新しく作る議事録は先頭に共通の frontmatter（YAML）を持つ。キーは ``FRONTMATTER_KEYS`` の 8 つでこの順に書き、
名前は Doberman（目次・既存分の補完）が読む契約なので変えない。値を決めるのは機械で、LLM は
参加者・議題の値だけを返す（``parsers.parse_minutes_fields``）。分からない値は推測で埋めず、
null か空の一覧にする。本文（``# 題名`` や ``**参加者**:`` の行）は変えない。

| キー | 値 |
|---|---|
| ``title`` | 本文の最初の H1 の文字列 |
| ``started_at`` | ``session_ts`` を時差なしの ISO 8601 にしたもの（どの PC で作り直しても同じ値） |
| ``duration_minutes`` | manifest の音源の開始〜終了（分）。記録が無ければ null |
| ``source_type`` | ``live_meeting`` / ``audio_import`` / ``transcript_import``。記録が無ければ null |
| ``participants`` / ``agenda`` | LLM が文字起こしから返した一覧。返せなければ ``[]`` |
| ``language`` | manifest の会議の言語。無ければ既定の言語 |
| ``session_id`` | ``session_ts``（``.doggies/sessions/{session_id}/``） |
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

import yaml

from doggies.paths import is_link

FRONTMATTER_KEYS: tuple[str, ...] = (
    "title",
    "started_at",
    "duration_minutes",
    "source_type",
    "participants",
    "agenda",
    "language",
    "session_id",
)

# 先頭の frontmatter の認識規則。desktop（lib/markdown-frontmatter.ts）と PDF 化（services/markdown_pdf.py）に
# 同じ規則の複製があるので、変えるときは 3 か所と各テストの例を揃える。
# 1 行目が ``---``、閉じが ``---`` か ``...`` の行。中身の 1 行目が ``key:`` の行で、全行が YAML の mapping らしい
# 形（``key:`` / ``- 要素`` / 字下げした続き / ``#`` の注釈 / 空行）のときだけ frontmatter とみなす。
# 本文が水平線 ``---`` で始まり、もう 1 本の ``---`` までに普通の文がある文書を誤って剥がさないため。
_FM_OPEN = re.compile(r"---[ \t]*")
_FM_CLOSE = re.compile(r"(?:---|\.\.\.)[ \t]*")
_FM_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*:(?:[ \t][^\n]*)?")
_FM_LINE = re.compile(
    r"[A-Za-z_][A-Za-z0-9_-]*:(?:[ \t][^\n]*)?|[ \t]*-(?:[ \t][^\n]*)?|[ \t]+[^ \t\n][^\n]*|[ \t]*#[^\n]*|[ \t]*"
)


def iter_minutes(project: Path) -> Iterator[Path]:
    """Walk visible directories without following links outside Minutes."""
    root = project / "1_Communication" / "Minutes"
    if not root.resolve().is_relative_to(project.resolve()):
        return
    for directory, folders, files in root.walk():
        folders[:] = [name for name in folders if not name.startswith(".") and not is_link(directory / name)]
        for name in files:
            path = directory / name
            if name.endswith(".md") and not name.startswith(".") and path.resolve().is_relative_to(root.resolve()):
                if not is_generated_file(path):
                    yield path


#: 生成の印を調べるときに読む先頭のバイト数。印は先頭の短い frontmatter にある。
GENERATED_HEAD_BYTES = 4096
_GENERATED_KEY = re.compile(r"generated_by:")


def is_generated_file(path: Path) -> bool:
    """先頭の frontmatter に ``generated_by`` を持つ ``.md``（機械が書いた目次など）か（#24）。

    議事録は ``FRONTMATTER_KEYS`` の 8 つだけを持ち ``generated_by`` は持たないので、持つものは議事録ではない。
    名前（``INDEX.md``）では判定せず、場所によらない。他の犬の印の値は知らない。読めないものは偽（議事録として扱う）。
    """
    try:
        with path.open("rb") as stream:
            head = stream.read(GENERATED_HEAD_BYTES).decode("utf-8", errors="replace")
    except OSError:
        return False
    end = frontmatter_end(head.removeprefix("\ufeff"))
    return any(_GENERATED_KEY.match(line) for line in head.removeprefix("\ufeff")[:end].splitlines())


def frontmatter_end(text: str) -> int:
    """先頭の frontmatter の終わり（閉じの行の改行の直後）の位置。frontmatter が無ければ 0。"""
    lines: list[str] = []
    pos = 0
    while pos < len(text):
        newline = text.find("\n", pos)
        end = len(text) if newline == -1 else newline + 1
        line = text[pos:end].removesuffix("\n").removesuffix("\r")
        if not lines:
            if not _FM_OPEN.fullmatch(line):
                return 0
        elif _FM_CLOSE.fullmatch(line):
            block = lines[1:]
            if block and _FM_KEY.fullmatch(block[0]) and all(_FM_LINE.fullmatch(item) for item in block):
                return end
            return 0
        lines.append(line)
        pos = end
    return 0


def _started_at(session_ts: str) -> str | None:
    try:
        return datetime.strptime(session_ts, "%Y%m%d-%H%M%S").isoformat()
    except ValueError:
        return None


def _duration_minutes(session_dir: Path) -> tuple[int | None, str | None]:
    """音源の記録から会議の長さ（分）と、出せなかった理由（出せたら ``None``）。"""
    from doggies.services import shepherd_session_manifest

    sources, _legacy = shepherd_session_manifest.read_section(session_dir, "sources")
    states = [state for state in sources.values() if isinstance(state, dict)]
    starts = [s["started_at"] for s in states if isinstance(s.get("started_at"), (int, float))]
    ends = [s["ended_at"] for s in states if isinstance(s.get("ended_at"), (int, float))]
    if not starts:
        return None, "no_sources"
    if not ends:
        return None, "no_end"
    seconds = max(ends) - min(starts)
    return (round(seconds / 60), None) if seconds >= 0 else (None, "negative")


def build_frontmatter(
    title: str, session_dir: Path, session_ts: str, fields: dict[str, list[str]]
) -> tuple[str, dict[str, object]]:
    """議事録の先頭に付ける frontmatter と、RunLog に残す内訳（値は残さない）を返す。"""
    from doggies.services import shepherd_session_manifest

    language, language_reason = shepherd_session_manifest.session_language(session_dir)
    source_type = shepherd_session_manifest.read(session_dir).get("source_type")
    duration, duration_reason = _duration_minutes(session_dir)
    values: dict[str, object] = {
        "title": title,
        "started_at": _started_at(session_ts),
        "duration_minutes": duration,
        "source_type": source_type if isinstance(source_type, str) and source_type else None,
        "participants": list(fields.get("participants", [])),
        "agenda": list(fields.get("agenda", [])),
        "language": language,
        "session_id": session_ts,
    }
    # width を大きく取り、値を折り返さない（どの値も 1 行。`# ` で始まる行を作らない）。
    text = yaml.safe_dump(values, allow_unicode=True, sort_keys=False, width=1 << 30)
    report = {
        "keys": list(values),
        "empty": [key for key, value in values.items() if value is None or value == []],
        "duration_reason": duration_reason,
        "language_source": "manifest" if language_reason is None else "default",
    }
    return f"---\n{text}---\n", report
