"""``.doggies/index/`` の 3 つの目次（議事録・作業・データ）の行の形と、行から読む規則（LLM 不使用、Issue #90）。

ファイルを読み書きしない純関数だけを持つ。同じ札の集合からは同じバイト列を返す（生成日時を書かない、改行は LF）。
目次は対象ごとに 1 ファイルで、行数に上限を設けない（#11）。犬は目次の全文を読まず、探す言葉で検索して当たった行
だけを読む（各目次の頭の案内文と、目次を読む犬の宣言が指示する）。

**行の形**（3 つの目次で同じ）。札 1 枚が 1 行で、宣言に合う札（ID を持つもの）だけを載せる::

    - {場所} | id: {ID} | {項目名}: {値} | … | latest: {話題} / {話題}

- 場所はプロジェクトからの相対パス（``1_Communication/Minutes/…md``・``3_Work/…/``・``2_Data/…/``）。行の先頭に置き、
  `` | `` で区切る。値の中の ``|``・改行は ``cell`` で置き換えるので、`` | `` で割れば列に戻る
- 列は宣言の ``index_columns``（項目の宣言の順）で、列名は項目の名前（``TAG.md`` のキーと同じ）。3 つの型に共通の
  ``id``・``date``・``topics`` は、どの目次でもこの順に並ぶ。値の無い項目は列ごと書かない
- 一覧の値（話題・参加者）は `` / `` でつなぐ（``LIST_JOIN``）。Link（前の作業・使ったルーチン）は指す先の ID
- ``latest`` は機械が付ける印で、この行が最新である話題を挙げる。最新は目次ごとに、同じ話題を持つ行のうち
  （日時, ID, 場所）が最も大きい行（日時の無い行は最新にならない。決められない重複でも 1 行に決まる）
- 並びは日時の新しい順（日時の無い行は最後、同じなら場所の順）
- 1 行が ``MAX_LINE_BYTES`` を超えるときだけ、場所と ID 以外の列を長い順に切り、切った列の末尾に印を付ける（``fit``）

頭（``head``）には、型の表示名と列の読み方（宣言の項目の名前と表示名）を宣言から書く。
以前は 1 枚の大きさで分け、``ALL_INDEX_2.md``・``ALL_INDEX_3.md`` と続けていた。残っていても目次として扱わず、消しも
しない（#20。利用者が手で消す）。目次は ``NAME`` だけで指す。
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from doggies.domain.common.tags import TagType, index_columns
from doggies.domain.doberman.data_tag import cell, name_cell
from doggies.utils.tag_id import ALPHABET, BODY_CHARS, PREFIX_PATTERN

NAME = "ALL_INDEX.md"
#: 生成の印（目次に書く値）。コマンド名を含めないので、コマンドを改名しても変えずに済む（#3407）。
MARK = "doggies doberman"
#: 機械が作った目次と認める印。旧い値は #3399 の改名前に書いた目次のもので、次に作り直すと ``MARK`` に置き換わる。
GENERATED_MARKS = (MARK, "doggies doberman sniff")
#: 1 行の上限。値は分けていたころの 1 行の上限（1 枚 32,000 バイトから続きのページの頭 1,024 と改行を引いた大きさ）の
#: まま。テストが小さくできるよう、使う側は呼ぶたびにこの名前を引く。
MAX_LINE_BYTES = 30_975
#: 一覧の値をつなぐ文字。
LIST_JOIN = " / "
#: 最新の印の列名（宣言の項目ではない）。
LATEST = "latest"
#: 1 行の上限を超える行の列を切ったときに、その列の末尾に付ける印。
TRUNCATED = "…（長いので以降を省きました。全文は札にあります）"

#: 各目次の頭の案内に入れる読み方（犬が目次を直接開いたときにも効くように、#11）。
READ_BY_SEARCH = (
    "この一覧は長くなるので、全文を読まないでください。探す言葉で検索して当たった行（必要なら前後数行）だけを読み、"
    "当たらなければ言葉を変えて検索し直してください。"
)
_ROW = re.compile(rf"- (.+?) \| id: ({PREFIX_PATTERN}_[{ALPHABET}]{{{BODY_CHARS}}})(?: \| (.*))?")


@dataclass(frozen=True)
class Row:
    """目次の 1 行の元: 札の場所（プロジェクトからの相対）と、札の値（BaseLoader で読んだ形）。"""

    location: str
    values: dict

    @property
    def id(self) -> str:
        return str(self.values["id"])

    @property
    def date(self) -> str:
        value = self.values.get("date")
        return value if isinstance(value, str) else ""

    @property
    def topics(self) -> list[str]:
        value = self.values.get("topics")
        return [item for item in value if isinstance(item, str) and item] if isinstance(value, list) else []


def assemble(head: str, lines: Iterable[str]) -> bytes:
    """頭と 1 行ずつの行をつないだ目次のバイト列（改行は LF）。"""
    return (head + "".join(line + "\n" for line in lines)).encode()


def is_generated(text: str) -> bool:
    """先頭の frontmatter の ``generated_by`` が認める印（``GENERATED_MARKS``）のどれかか。"""
    lines = text.removeprefix("﻿").replace("\r\n", "\n").split("\n")
    if lines[0] != "---":
        return False
    end = next((i for i, line in enumerate(lines[1:], 1) if line in ("---", "...")), None)
    return end is not None and any(f"generated_by: {mark}" in lines[1:end] for mark in GENERATED_MARKS)


def head(tag_type: TagType, title: str, intro: str) -> str:
    """目次の頭: 生成の印・題・案内・列の読み方（宣言の項目の名前と表示名から）。"""
    columns = " | ".join(f"{item.name}（{item.label}）" for item in index_columns(tag_type))
    reading = (
        f"列: 場所 | {columns} | {LATEST}（この行がその話題の最新）。値の無い列は書きません。"
        f"一覧の値は「{LIST_JOIN.strip()}」で区切ります。前の作業・使ったルーチンなどは指す先の ID で、"
        "ID で検索すると、その物の行と、それを指す行が当たります。"
    )
    return f"---\ngenerated_by: {MARK}\n---\n\n# {title}\n\n{intro}{READ_BY_SEARCH}\n\n{reading}\n\n"


def latest_marks(rows: list[Row]) -> dict[str, tuple[str, ...]]:
    """場所 → その行が最新である話題（話題の並びは行の中の順）。最新は（日時, ID, 場所）が最も大きい行。"""
    best: dict[str, Row] = {}
    for row in rows:
        if not row.date:
            continue
        for topic in row.topics:
            current = best.get(topic)
            if current is None or (row.date, row.id, row.location) > (current.date, current.id, current.location):
                best[topic] = row
    return {
        row.location: marks for row in rows if (marks := tuple(topic for topic in row.topics if best.get(topic) is row))
    }


def ordered(rows: list[Row]) -> list[Row]:
    """日時の新しい順（日時の無い行は最後、同じなら場所の順）。"""
    by_place = sorted(rows, key=lambda row: row.location)
    return sorted(by_place, key=lambda row: (bool(row.date), row.date), reverse=True)


def _value(value: object) -> str:
    if isinstance(value, list):
        return LIST_JOIN.join(cell(item) for item in value if isinstance(item, str) and item)
    return cell(value) if isinstance(value, str) else ""


def _cut(text: str, size: int, mark: str) -> str:
    """``text`` を UTF-8 で ``size`` バイト以下に切り、印を付ける（印の分も ``size`` に含める）。"""
    room = max(size - len(mark.encode()), 0)
    return text.encode()[:room].decode("utf-8", "ignore") + mark


def fit(fixed: list[str], columns: list[tuple[str, str]], limit: int, mark: str) -> tuple[str, tuple[str, ...]]:
    """列を `` | `` でつないだ 1 行と、切った列の名前（切らなければ空）。

    ``fixed`` は切らない列（場所・ID）。``columns`` は ``(列の名前, 値)`` で、列名の前置き ``名前: `` は切らない。行が
    ``limit`` バイトを超えるときは、値の長い順に（同じ長さなら並び順）、列ごとに印 ``mark`` を付けて切る。
    """
    columns = list(columns)

    def render() -> str:
        return " | ".join([*fixed, *(f"{name}: {value}" for name, value in columns)])

    line, cut = render(), []
    order = sorted(range(len(columns)), key=lambda i: (-len(columns[i][1].encode()), i))
    for index in order:
        excess = len(line.encode()) - limit
        if excess <= 0:
            break
        name, value = columns[index]
        if len(value.encode()) <= len(mark.encode()):
            continue
        columns[index] = (name, _cut(value, len(value.encode()) - excess, mark))
        cut.append(name)
        line = render()
    return line, tuple(cut)


def index_line(tag_type: TagType, row: Row, latest: tuple[str, ...] = ()) -> tuple[str, tuple[str, ...]]:
    """1 行と、切った列の名前（切らなければ空）。"""
    fixed = [f"- {name_cell(row.location)}", f"id: {row.id}"]
    columns = [
        (item.name, text)
        for item in index_columns(tag_type)
        if item.name != "id" and (text := _value(row.values.get(item.name)))
    ]
    if latest:
        columns.append((LATEST, LIST_JOIN.join(cell(topic) for topic in latest)))
    return fit(fixed, columns, MAX_LINE_BYTES, TRUNCATED)


def index_lines(tag_type: TagType, rows: list[Row]) -> list[tuple[Row, str, tuple[str, ...]]]:
    """``(行の元, 行, 切った列の名前)`` を並びの順に。最新は ``rows`` 全体で決める。"""
    marks = latest_marks(rows)
    return [(row, *index_line(tag_type, row, marks.get(row.location, ()))) for row in ordered(rows)]


def render(tag_type: TagType, rows: list[Row], title: str, intro: str) -> bytes:
    """目次のバイト列。行が 1 つも無くても作る。"""
    return assemble(head(tag_type, title, intro), (line for _, line, _ in index_lines(tag_type, rows)))


def parse_line(line: str) -> tuple[str, str, dict[str, str]] | None:
    """目次の 1 行から ``(場所, ID, 列名 → 値)``。目次の行の形でなければ ``None``（切った列はそのまま返す）。"""
    match = _ROW.fullmatch(line.rstrip("\r\n"))
    if match is None:
        return None
    columns: dict[str, str] = {}
    for part in (match[3] or "").split(" | "):
        name, sep, value = part.partition(": ")
        if sep:
            columns[name] = value
    return match[1], match[2], columns


def parse(text: str) -> list[tuple[str, str, dict[str, str]]]:
    """生成の印のある目次の行（``parse_line``）を順に。印の無い目次（人が書いた物）は読まない。"""
    if not is_generated(text):
        return []
    return [found for line in text.splitlines() if line.startswith("- ") and (found := parse_line(line))]


def split_list(value: str) -> list[str]:
    """一覧の列の値を名前に戻す。"""
    return [item for item in value.split(LIST_JOIN) if item]


def duplicates(rows: list[Row], previous: dict[str, list[str]]) -> tuple[dict[str, str], list[tuple[str, list[str]]]]:
    """同じ ID が 2 か所以上にある札の決め方: ``(ID を付け直す場所 → 元の ID, 決められない (ID, 場所の一覧))``。

    ``previous`` は前回の目次の ID → 場所の一覧。前回その ID が 1 か所だけに載っていて、今その場所にある側が元。
    ほかの場所に新しい ID を付け直す。前回と同じ場所の側が無い（どちらも動いた・前回の目次に無い）、または前回も
    2 か所以上に載っていた（前回決められなかった）なら決めずに報告する（片方だけを後で動かしても、複製を元と
    認めない）。場所は目次に書いた形（``name_cell``）で比べる。
    """
    places: dict[str, list[str]] = {}
    for row in rows:
        places.setdefault(row.id, []).append(row.location)
    reissue: dict[str, str] = {}
    undecided: list[tuple[str, list[str]]] = []
    for tag_id, found in sorted(places.items()):
        if len(found) < 2:
            continue
        before = set(previous.get(tag_id, ()))
        kept = [place for place in found if name_cell(place) in before] if len(before) == 1 else []
        if len(kept) == 1:
            reissue |= {place: tag_id for place in found if place != kept[0]}
        else:
            undecided.append((tag_id, sorted(found)))
    return reissue, undecided


def broken_links(tag_type: TagType, rows: list[Row], known: set[str]) -> list[tuple[str, str, str]]:
    """``(場所, 項目名, 指す先の ID)``: 同じ型を指す Link（作業の前の作業）の先の ID が ``known`` に無いもの。

    ほかの型を指す Link（使ったルーチン）は、その型の目次が無いので調べない。
    """
    found = []
    for row in rows:
        for item in tag_type.fields:
            target = row.values.get(item.name)
            if item.type != "link" or not isinstance(target, str) or not target:
                continue
            if item.target == tag_type.name and target not in known:
                found.append((row.location, item.name, target))
    return found
