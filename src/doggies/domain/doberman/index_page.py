"""``.doggies/index/`` の 4 つの目次（議事録・作業・データ・ルーチン）の頭・並び・照合（LLM 不使用、Issue #90）。

目次は型ごとの ``ALL_INDEX.md`` で、置き場（``index_path``）と 1 行の形（``index_line``）と読み方（``index_rows``）は
共有の ``domain/common/index.py`` が持つ。行は Object 1 件が 1 行の JSON（``- {"id": …, "path": …, Property…}``）で、
タグに合う物（ID を持つもの）だけを載せる。ここは目次を作る側（Doberman）が持つことだけを持つ:

- 目次ごとの頭の文（``PAGES``。題・案内・ユースケースの目次が言葉を当てる範囲）。4 つの目次の違いはこの表だけ
- 頭（``head``）: 生成の印（``generated_by: doggies doberman``）・題・案内・行の読み方（型の定義の Property の名前と
  表示名から）。生成の印のある目次だけを機械の物として置き換える（``is_generated``。人が書いた目次は上書きしない、#11）
- 並び（``ordered``）: 日時の新しい順（日時の無い行は最後、同じなら場所の順）。最新の印は持たない（並びで表す）
- 同じ ID が 2 か所にあるときの決め方（``duplicates``）と、ID の Property の指す先が無い参照（``broken_links``）

ファイルを読み書きしない純関数だけを持つ。同じタグの集合からは同じバイト列を返す（生成日時を書かない、改行は LF）。
目次は型ごとに 1 ファイルで、行数に上限を設けない（#11）。犬は目次の全文を読まず、探す言葉で検索して当たった行だけを
読む（各目次の頭の案内文と、目次を読む犬の宣言が指示する）。以前の形の目次（縦棒で区切る行、``ALL_INDEX_2.md`` などの
続きのページ）は読まない。生成の印があれば、次に作り直すときに新しい行の形で書き換わる。
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from doggies.domain.common.index import INDEX_NAME, index_line, index_path, index_rows
from doggies.domain.common.object_types import ID_KEY, PATH_KEY, ObjectType, ObjectTypes, bundled_object_types

NAME = INDEX_NAME
#: 生成の印（目次に書く値）。コマンド名を含めないので、コマンドを改名しても変えずに済む（#3407）。
MARK = "doggies doberman"
#: 機械が作った目次と認める印。旧い値は #3399 の改名前に書いた目次のもので、次に作り直すと ``MARK`` に置き換わる。
GENERATED_MARKS = (MARK, "doggies doberman sniff")

#: 各目次の頭の案内に入れる読み方（犬が目次を直接開いたときにも効くように、#11）。
READ_BY_SEARCH = (
    "この一覧は長くなるので、全文を読まないでください。探す言葉で検索して当たった行（必要なら前後数行）だけを読み、"
    "当たらなければ言葉を変えて検索し直してください。"
)


@dataclass(frozen=True)
class Page:
    """目次ごとの頭の文。``scope`` はユースケースの目次が言葉を当てる範囲の文（#3572。ルーチンは対象外で空）。"""

    title: str
    intro: str
    scope: str = ""


#: 型の名前 → 目次の頭の文。4 つの目次の違いはここだけにある（置き場は共有の ``index_path``）。
PAGES: dict[str, Page] = {
    "minutes": Page(
        "議事録のタグの一覧",
        "doggies が各議事録の先頭のタグから機械で作った一覧です。1 行が 1 件で、新しい順に並びます。"
        "探す言葉で検索し、当たった行の場所の議事録を開いてください。",
        "言葉は、各議事録の場所と、先頭のタグの値（題名・参加者・話題など）に当てている"
        "（全角と半角、大文字と小文字は区別しない）。",
    ),
    "work": Page(
        "作業のタグの一覧",
        "doggies が 3_Work/ の各作業フォルダの TAG.md から機械で作った一覧です。1 行が 1 作業で、新しい順に並びます。"
        "探す言葉で検索し、当たった行の作業フォルダの TAG.md と成果物を開いてください。",
        "言葉は、各作業フォルダの場所と、TAG.md の値（報告対象・話題など）に当てている"
        "（全角と半角、大文字と小文字は区別しない）。",
    ),
    "data": Page(
        "2_Data のタグの一覧",
        "doggies が 2_Data/ の各フォルダの TAG.md から機械で作った一覧です。1 行が 1 フォルダで、新しい順に並びます。"
        "探す言葉で検索し、当たったフォルダを開いてください。",
        "言葉は、各フォルダの場所と、TAG.md の値（名前・話題など）に当てている"
        "（全角と半角、大文字と小文字は区別しない）。",
    ),
    "routine": Page(
        "ルーチンのタグの一覧",
        "doggies が 3_Work/Routine/ の各ルーチンのフォルダの TAG.md から機械で作った一覧です。1 行が 1 ルーチンです。"
        "探す言葉や ID で検索し、当たった行のフォルダの SKILL.md を開いてください。",
    ),
}


def page_path(type_name: str) -> str:
    """同梱の型の定義の型の目次の場所（案件からの相対。共有の ``index_path``）。"""
    object_type = bundled_object_types().get(type_name)
    assert object_type is not None, type_name
    return index_path(object_type)


@dataclass(frozen=True)
class Row:
    """目次の 1 行の元: タグの場所（プロジェクトからの相対。フォルダは ``/`` で終わる）と、タグの値。"""

    location: str
    values: dict

    @property
    def id(self) -> str:
        return str(self.values[ID_KEY])

    @property
    def path(self) -> str:
        """目次に書く場所（フォルダの末尾の ``/`` を除く）。"""
        return self.location.rstrip("/")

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


def head(object_type: ObjectType, title: str, intro: str) -> str:
    """目次の頭: 生成の印・題・案内・行の読み方（型の定義の Property の名前と表示名から）。"""
    keys = "・".join(
        [f"{ID_KEY}（ID）", f"{PATH_KEY}（場所）", *(f"{item.name}（{item.label}）" for item in object_type.properties)]
    )
    reading = (
        f"1 行が 1 件で、「- 」に続けて JSON を 1 行で書きます。キーは {keys} の順で、値の無いキーは書きません。"
        "ID で検索すると、その物の行と、それを指す行（前の作業・使ったルーチンなど）が当たります。"
    )
    return f"---\ngenerated_by: {MARK}\n---\n\n# {title}\n\n{intro}{READ_BY_SEARCH}\n\n{reading}\n\n"


def ordered(rows: list[Row]) -> list[Row]:
    """日時の新しい順（日時の無い行は最後、同じなら場所の順）。"""
    by_place = sorted(rows, key=lambda row: row.path)
    return sorted(by_place, key=lambda row: (bool(row.date), row.date), reverse=True)


def lines(object_type: ObjectType, rows: list[Row]) -> list[tuple[Row, str]]:
    """``(行の元, 行)`` を並びの順に。"""
    return [(row, index_line(object_type, row.path, row.values)) for row in ordered(rows)]


def render(object_type: ObjectType, rows: list[Row], title: str, intro: str) -> bytes:
    """目次のバイト列。行が 1 つも無くても作る。"""
    return assemble(head(object_type, title, intro), (line for _, line in lines(object_type, rows)))


def previous_places(text: str, types: ObjectTypes, type_name: str) -> dict[str, list[str]]:
    """書き換える前の目次の ID → 場所。生成の印の無い目次（人が書いた物）は読まない。形の合わない行は使わない。"""
    if not is_generated(text):
        return {}
    places: dict[str, list[str]] = {}
    for path, values in index_rows(text, types, type_name)[0]:
        places.setdefault(str(values[ID_KEY]), []).append(path)
    return places


def duplicates(rows: list[Row], previous: dict[str, list[str]]) -> tuple[dict[str, str], list[tuple[str, list[str]]]]:
    """同じ ID が 2 か所以上にあるタグの決め方: ``(ID を付け直す場所 → 元の ID, 決められない (ID, 場所の一覧))``。

    ``previous`` は前回の目次の ID → 場所の一覧。前回その ID が 1 か所だけに載っていて、今その場所にある側が元。
    ほかの場所に新しい ID を付け直す。前回と同じ場所の側が無い（どちらも動いた・前回の目次に無い）、または前回も
    2 か所以上に載っていた（前回決められなかった）なら決めずに報告する（片方だけを後で動かしても、複製を元と
    認めない）。場所は目次に書いた形（``Row.path``）で比べる。
    """
    places: dict[str, list[Row]] = {}
    for row in rows:
        places.setdefault(row.id, []).append(row)
    reissue: dict[str, str] = {}
    undecided: list[tuple[str, list[str]]] = []
    for object_id, found in sorted(places.items()):
        if len(found) < 2:
            continue
        before = set(previous.get(object_id, ()))
        kept = [row for row in found if row.path in before] if len(before) == 1 else []
        if len(kept) == 1:
            reissue |= {row.location: object_id for row in found if row is not kept[0]}
        else:
            undecided.append((object_id, sorted(row.location for row in found)))
    return reissue, undecided


def broken_links(object_type: ObjectType, rows: list[Row], known: dict[str, set[str]]) -> list[tuple[str, str, str]]:
    """``(場所, Property の名前, 指す先の ID)``: 値の形 ``id`` の Property の指す先が ``known`` に無いもの。

    ``known`` は型の名前 → その型の目次に載る ID。作業の前の作業は作業の目次、使ったルーチンはルーチンの目次と照らす。
    ``known`` に無い型を指す Property は調べない。
    """
    found = []
    for row in rows:
        for item in object_type.properties:
            target = row.values.get(item.name)
            if item.type != "id" or item.target not in known or not isinstance(target, str) or not target:
                continue
            if target not in known[item.target]:
                found.append((row.location, item.name, target))
    return found
