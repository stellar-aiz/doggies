"""``.doggies/index/`` の一覧のページ分け（LLM 不使用、#3501・#3493）。

データの目次・議事録の目次・作業の目次・ユースケースの目次が同じ大きさ・同じ詰め方でページを分ける。1 行が 1 枚に
収まらないときの列の切り方（``fit``）は、議事録と作業の目次が使う（#3569）。どの目次にも依らない。

1 行の上限（``line_limit``）は、続きのページの頭の上限 ``HEAD_ROOM`` を引いた大きさで、どの目次も同じ値を使う。
議事録・作業の行はユースケースの目次にもそのまま載るので、どの目次の続きのページに載っても 1 枚に収まる（#3572）。
各目次の続きのページの頭が ``HEAD_ROOM`` 以下であることは、その目次のテストが確かめる。
"""

from __future__ import annotations

import re
from collections.abc import Callable

NAME = "ALL_INDEX.md"
#: 1 枚の大きさの上限（犬の 1 回の読み取りに収める、#3500）。
MAX_PAGE_BYTES = 32_000
#: 続きのページ（2 枚目から）の頭の上限。ユースケースの目次の頭（名前 64 字・説明 100 字を含む）も収まる大きさ。
HEAD_ROOM = 1_024


#: ``page_name`` が作る名前に当たる（group 1 が番号、1 枚目は無し）。要らなくなった続きのページを見分ける。
PAGE = re.compile(r"ALL_INDEX(?:_(\d+))?\.md")


def page_name(number: int) -> str:
    """``number`` 枚目のファイル名（1 枚目は ``ALL_INDEX.md``）。"""
    return NAME if number == 1 else f"ALL_INDEX_{number}.md"


def line_limit() -> int:
    """1 行の上限（続きのページの頭と改行を合わせても ``MAX_PAGE_BYTES`` に収まる）。

    テストが ``MAX_PAGE_BYTES`` を小さくできるよう、呼ぶたびに計算する。
    """
    return MAX_PAGE_BYTES - HEAD_ROOM - 1


def paginate(head: Callable[[int], bytes], lines: list[str], limit: int | None = None) -> list[bytes]:
    """``head(n)`` で始まるページに行を詰める。1 枚が ``limit``（既定は ``MAX_PAGE_BYTES``）を超えたら次へ。

    行が無くても 1 枚目は作る。1 枚目の頭が長くて（ユースケースの目次）最初の行が入らず、続きのページなら入るときは、
    1 枚目を頭だけにして次へ送る。1 行だけで上限を超える行は、その行だけのページになる。
    """
    limit = MAX_PAGE_BYTES if limit is None else limit
    pages: list[bytes] = []
    current = head(1)
    for text in lines:
        line = (text + "\n").encode()
        if len(current) + len(line) > limit:
            bare = current == head(len(pages) + 1)
            if not bare or len(head(len(pages) + 2)) + len(line) <= limit:
                pages.append(current)
                current = head(len(pages) + 1)
        current += line
    return [*pages, current]


def _cut(text: str, size: int, mark: str) -> str:
    """``text`` を UTF-8 で ``size`` バイト以下に切り、印を付ける（印の分も ``size`` に含める）。"""
    room = max(size - len(mark.encode()), 0)
    return text.encode()[:room].decode("utf-8", "ignore") + mark


def fit(
    fixed: list[str], columns: list[tuple[str, str, str]], limit: int, mark: str, first: tuple[str, ...] = ()
) -> tuple[str, tuple[str, ...]]:
    """列を `` | `` でつないだ 1 行と、切った列の名前（切らなければ空）。

    ``fixed`` は切らない列（場所・日時）。``columns`` は ``(列の名前, 前置き, 値)`` で、前置きは切らない。行が
    ``limit`` バイトを超えるときは、``first`` の列を先に、次に残りの列を値の長い順に（同じ長さなら並び順）、列ごとに
    印 ``mark`` を付けて切る。印より短い値は、切っても短くならないので飛ばす。
    """
    columns = list(columns)

    def render() -> str:
        return " | ".join([*fixed, *(prefix + value for _, prefix, value in columns)])

    line, cut = render(), []
    order = sorted(range(len(columns)), key=lambda i: (columns[i][0] not in first, -len(columns[i][2].encode()), i))
    for index in order:
        excess = len(line.encode()) - limit
        if excess <= 0:
            break
        name, prefix, value = columns[index]
        if len(value.encode()) <= len(mark.encode()):
            continue
        columns[index] = (name, prefix, _cut(value, len(value.encode()) - excess, mark))
        cut.append(name)
        line = render()
    return line, tuple(cut)
