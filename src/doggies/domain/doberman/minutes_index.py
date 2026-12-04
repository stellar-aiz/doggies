"""議事録の目次 ``.doggies/index/minutes/ALL_INDEX*.md`` を組み立てる（LLM 不使用、#3204・#3493）。

ファイルを読み書きしない純関数だけを持つ。同じ議事録の集合からは同じバイト列を返す（生成日時を書かない、改行は LF）。
frontmatter は ``BaseLoader`` で読み、値はすべて文字列か一覧として扱う（日付・真偽値への変換で表示が揺れないため）。

議事録 1 件を 1 行で、新しい順に載せる（データの目次と同じ形、#3500）：
``- 1_Communication/Minutes/<パス> | <日時> | <題名> | 種別: … | 参加者: … | <案件の項目>: … | 議題: …``。
値の無い項目は列ごと書かない。値の改行・``|`` は ``data_tag.cell`` で 1 行・全角にし、Markdown の記号はエスケープ
しない（検索する物で、バックスラッシュが入ると言葉が当たらなくなる）。場所は ``data_tag.name_cell``（#3534）。
ページは ``index_page`` で分ける。1 行が 1 枚に収まらない議事録だけ、議題から順に列を切り、切った列に印
``TRUNCATED`` を付ける（``index_line``。切り方は ``index_page.fit``）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

import yaml

from doggies.domain.doberman import index_page
from doggies.domain.doberman.data_tag import cell, name_cell
from doggies.domain.doberman.project_fields import KEY, UNKNOWN_TEXT

RELDIR = ".doggies/index/minutes"
#: 行の先頭に書く場所の前置き（``MinutesEntry.path`` は ``Minutes/`` からの相対）。
MINUTES_PREFIX = "1_Communication/Minutes/"

# 生成の印（目次に書く値）。コマンド名を含めないので、コマンドを改名しても変えずに済む（#3407）。
MARK = "doggies doberman"
# 機械が作った目次と認める印。旧い値は #3399 の改名前に書いた目次のもので、次に作り直すと ``MARK`` に置き換わる。
# frozenset にしない（``generated_by`` が一覧のとき、``in`` が TypeError にならず偽になるように）。
GENERATED_MARKS = (MARK, "doggies doberman sniff")

# 共通 frontmatter（#3202）のうち目次が読むキー。表示する項目は (キー, 表示名) の順で並べる。議題は行の最後に置く。
TITLE_KEY = "title"
LISTED_FIELDS = (
    ("source_type", "種別"),
    ("participants", "参加者"),
)
AGENDA = ("agenda", "議題")
#: 案件の整備定義（#3207）の項目をまとめるキー（規則は ``project_fields.py``）。
PROJECT_FIELDS_KEY = KEY
SOURCE_TYPE_LABELS = {
    "live_meeting": "会議",
    "audio_import": "録音の取り込み",
    "transcript_import": "文字起こしの取り込み",
}

_INTRO = (
    "doggies が各議事録の先頭の項目から機械で作った一覧です。1 行が 1 件で、新しい順に並びます。"
    "探す言葉で検索し、当たった行の場所の議事録を開いてください。"
)
#: 1 枚に収まらない行の列を切ったときに、その列の末尾に付ける印。
TRUNCATED = "…（長いので以降を省きました。全文は議事録にあります）"
#: ユースケースの目次が言葉を当てる範囲（``texts``、#3572）。
TEXTS_SCOPE = (
    "言葉は、各議事録の場所（1_Communication/Minutes/ からの相対）と、先頭の項目の題名・種別・参加者・議題・"
    "案件の項目に当てている（全角と半角、大文字と小文字は区別しない）。"
)
_DATED = re.compile(r"(\d{8})_(?:(\d{4})_)?")
_H1 = re.compile(r"^ {0,3}#[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$", re.MULTILINE)
_SPACES = re.compile(r"[ \t\r\n\v\f\x85  ]+")
_EMPTY = frozenset(("", "~", "null", "Null", "NULL"))


@dataclass(frozen=True)
class MinutesEntry:
    path: str  # Minutes/ からの相対パス（posix）
    date: str  # YYYYMMDD。無ければ ""
    time: str  # HHMM。無ければ ""
    title: str
    fields: tuple[tuple[str, str], ...]  # (表示名, 値)。共通の項目、案件の項目の順
    has_frontmatter: bool
    problem: tuple[str, str | None] | None  # (理由, キー)。frontmatter を読めなかったとき
    agenda: str | None = None
    #: ``fields`` の各項目の内部の名前（ASCII。``source_type``・``participants``・``project_fields.<キー>``）。
    #: 切った列をログに名前で残すのに使う（doctor の名前の検査を通る形、#3569）。
    keys: tuple[str, ...] = ()


def split_frontmatter(text: str) -> tuple[dict | None, str | None, str]:
    """先頭の frontmatter・読めなかった理由・本文を返す。frontmatter が無ければ ``(None, None, text)``。"""
    lines = text.removeprefix("﻿").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if lines[0] != "---":
        return None, None, text
    end = next((i for i, line in enumerate(lines[1:], 1) if line in ("---", "...")), None)
    if end is None:
        return None, "unterminated", text
    body = "\n".join(lines[end + 1 :])
    try:
        data = yaml.load("\n".join(lines[1:end]), Loader=yaml.BaseLoader)
    except yaml.YAMLError:
        return None, "invalid_yaml", body
    if data is None:
        data = {}
    if not isinstance(data, dict):
        return None, "not_mapping", body
    return data, None, body


def _text(value: str) -> str | None:
    text = _SPACES.sub(" ", value).strip()
    return None if text in _EMPTY else text


def _value(value: object) -> str | list[str] | None:
    """値なし（null・空・空の一覧）は ``None``。型が合わなければ ``ValueError``。"""
    if isinstance(value, str):
        return _text(value)
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return [text for item in value if (text := _text(item))] or None
    raise ValueError


def _project_fields(
    frontmatter: dict, extra: tuple[tuple[str, str], ...]
) -> tuple[tuple[tuple[str, str, str], ...], tuple[str, str] | None]:
    """``project_fields`` の下の値を (キー, 表示名, 値) にする。読めない値は飛ばし、最初の問題を返す。

    キーが無い項目（まだ整備していない）は載せない。キーはあるが値が空（「分からない」）の項目は ``UNKNOWN_TEXT``
    で載せる（#3295）。
    """
    project = frontmatter.get(PROJECT_FIELDS_KEY, "") if extra else ""
    if project == "":  # キーが無い・``project_fields:`` だけ（空）は値なし
        return (), None
    if not isinstance(project, dict):
        return (), ("invalid_field", PROJECT_FIELDS_KEY)
    fields: list[tuple[str, str, str]] = []
    problem = None
    for key, label in extra:
        if key not in project:
            continue
        try:
            value = _value(project[key])
        except ValueError:
            problem = problem or ("invalid_field", f"{PROJECT_FIELDS_KEY}.{key}")
            continue
        if value is None:
            fields.append((key, label, UNKNOWN_TEXT))
        else:
            fields.append((key, label, "、".join(value) if isinstance(value, list) else value))
    return tuple(fields), problem


def parse_minutes(path: str, name: str, text: str, extra: tuple[tuple[str, str], ...] = ()) -> MinutesEntry:
    """議事録 1 件を目次の項目にする。日時はファイル名から、題名は frontmatter・H1・ファイル名の順。

    ``extra`` は案件の整備定義の項目（キー, 表示名）で、``project_fields`` の下から読み、共通の項目の後ろに
    定義の順で載せる（#3207）。
    """
    date = time = ""
    if match := _DATED.match(name):
        try:
            datetime.strptime(match[1], "%Y%m%d")
            date = match[1]
            if match[2]:
                datetime.strptime(match[2], "%H%M")
                time = match[2]
        except ValueError:
            pass
    frontmatter, reason, body = split_frontmatter(text)
    problem = (reason, None) if reason else None
    values: dict[str, str] = {}
    for key in (TITLE_KEY, *(key for key, _ in LISTED_FIELDS), AGENDA[0]):
        try:
            value = _value(frontmatter.get(key, "")) if frontmatter else None
            if key == TITLE_KEY and isinstance(value, list):
                raise ValueError
        except ValueError:
            problem = problem or ("invalid_field", key)
            continue
        if isinstance(value, list):
            values[key] = "、".join(value)
        elif value is not None:
            values[key] = SOURCE_TYPE_LABELS.get(value, value) if key == "source_type" else value
    named = [(key, label, values[key]) for key, label in LISTED_FIELDS if key in values]
    project_fields, project_problem = _project_fields(frontmatter, extra) if frontmatter else ((), None)
    named += [(f"{PROJECT_FIELDS_KEY}.{key}", label, value) for key, label, value in project_fields]
    fields = tuple((label, value) for _, label, value in named)
    problem = problem or project_problem
    title = values.get(TITLE_KEY)
    if title is None and (heading := _H1.search(body)):
        title = _text(heading[1])
    title = title or name.removesuffix(".md")
    keys = tuple(key for key, _, _ in named)
    agenda = values.get(AGENDA[0])
    return MinutesEntry(path, date, time, title, fields, frontmatter is not None, problem, agenda, keys)


def texts(entry: MinutesEntry) -> list[str]:
    """ユースケースの目次が言葉を当てる値（#3572）: 場所・題名・種別・参加者・案件の項目・議題。

    行に載る値だけで、日時と「分からなかった」の印（``UNKNOWN_TEXT``）には当てない。
    """
    values = [value for _, value in entry.fields if value != UNKNOWN_TEXT]
    return [entry.path, entry.title, *values, *([entry.agenda] if entry.agenda is not None else [])]


def is_generated(text: str) -> bool:
    """先頭の frontmatter の ``generated_by`` が認める印のどれかと一致するときだけ真（空・読めないものは偽）。"""
    frontmatter, _, _ = split_frontmatter(text)
    return frontmatter is not None and frontmatter.get("generated_by") in GENERATED_MARKS


def _head(number: int) -> str:
    return f"---\ngenerated_by: {MARK}\npage: {number}\n---\n\n# 議事録のタグの一覧（{number}）\n\n{_INTRO}\n\n"


def _ordered(entries: list[MinutesEntry]) -> list[MinutesEntry]:
    """日付の新しい順（同じ日時はパス順）。日付の無いものは末尾。"""
    return sorted(sorted(entries, key=lambda e: e.path), key=lambda e: (e.date, e.time), reverse=True)


def index_line(entry: MinutesEntry) -> tuple[str, tuple[str, ...]]:
    """1 件の行と、切った列の名前（切らなければ空）。

    1 行は必ず 1 枚に収める。超えるときは、まず議題を切り、それでも超えれば残りの列（題名・種別・参加者・案件の
    項目）を長い順に、列ごとに印を付けて切る。場所と日時は切らない（項目の数と表示名の長さは整備定義の上限で
    決まり、場所と合わせても 1 枚に収まる）。
    """
    when = f"{entry.date[:4]}-{entry.date[4:6]}-{entry.date[6:]}" if entry.date else "日付なし"
    if entry.time:
        when += f" {entry.time[:2]}:{entry.time[2:]}"
    fixed = [f"- {name_cell(MINUTES_PREFIX + entry.path)}", when]
    # (列の内部の名前, 前置き, 値)。前置きは切らない。名前は切った列としてログに残す（ASCII、#3569）
    keys = entry.keys if len(entry.keys) == len(entry.fields) else (PROJECT_FIELDS_KEY,) * len(entry.fields)
    columns = [(TITLE_KEY, "", cell(entry.title))]
    columns += [(key, f"{cell(label)}: ", cell(value)) for key, (label, value) in zip(keys, entry.fields, strict=True)]
    if entry.agenda is not None:
        columns.append((AGENDA[0], f"{AGENDA[1]}: ", cell(entry.agenda)))
    return index_page.fit(fixed, columns, index_page.line_limit(), TRUNCATED, first=(AGENDA[0],))


def index_lines(entries: list[MinutesEntry]) -> list[tuple[MinutesEntry, str, tuple[str, ...]]]:
    """``(項目, 行, 切った列の名前)`` を新しい順に。"""
    return [(entry, *index_line(entry)) for entry in _ordered(entries)]


def render_pages(entries: list[MinutesEntry]) -> list[bytes]:
    """目次の各ページのバイト列（1 枚目から）。議事録が 1 件も無くても 1 枚目は作る。"""
    return index_page.paginate(lambda number: _head(number).encode(), [line for _, line, _ in index_lines(entries)])
