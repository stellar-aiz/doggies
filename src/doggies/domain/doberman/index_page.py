"""``.doggies/index/`` の目次の名前と 1 行の上限（LLM 不使用、#3501・#3493・#11）。

データの目次・議事録の目次・作業の目次・ユースケースの目次は、対象ごとに 1 ファイルで、行数に上限を設けない（#11）。
犬は目次の全文を読まず、探す言葉で検索して当たった行だけを読む（各目次の頭の案内文と、目次を読む犬の宣言が指示する）。
1 行が上限を超えるときの列の切り方（``fit``）は、議事録と作業の目次が使う（#3569）。どの目次にも依らない。

以前は 1 枚の大きさで分け、``ALL_INDEX_2.md``・``ALL_INDEX_3.md`` と続けていた。``OLD_PAGE`` はその続きのページを
見分けて消すためにだけ持つ（``records.write_index``・``records.index_state``）。目次そのものは ``NAME`` だけで指す。
"""

from __future__ import annotations

import re
from collections.abc import Iterable

NAME = "ALL_INDEX.md"
#: 1 行の上限。議事録・作業の行はユースケースの目次にもそのまま載るので、どの目次も同じ値を使う。値は分けていた
#: ころの 1 行の上限（1 枚 32,000 バイトから続きのページの頭 1,024 と改行を引いた大きさ）のままにし、既存の行を
#: 変えない。テストが小さくできるよう、使う側は呼ぶたびにこの名前を引く。
MAX_LINE_BYTES = 30_975


#: 以前の続きのページの名前だけに当たる（group 1 が番号）。移行のために消す物を見分ける。目次そのものには当たらない。
OLD_PAGE = re.compile(r"ALL_INDEX_(\d+)\.md")
#: 各目次の頭の案内に入れる読み方（犬が目次を直接開いたときにも効くように、#11）。
READ_BY_SEARCH = (
    "この一覧は長くなるので、全文を読まないでください。探す言葉で検索して当たった行（必要なら前後数行）だけを読み、"
    "当たらなければ言葉を変えて検索し直してください。"
)


def assemble(head: str, lines: Iterable[str]) -> bytes:
    """頭と 1 行ずつの行をつないだ目次のバイト列（改行は LF）。"""
    return (head + "".join(line + "\n" for line in lines)).encode()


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
