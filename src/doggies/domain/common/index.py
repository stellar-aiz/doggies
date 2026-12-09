"""目次（型ごとの ``ALL_INDEX.md``）の置き場と、1 行の形と読み書き（Issue #89）。

目次は案件にある Object の一覧で、型ごとに 1 ファイル（``.doggies/index/{型の名前}/ALL_INDEX.md``）。値の正本は
各 Object のタグ（``domain/common/tags.py``）で、目次はタグを集めて作り直す写し。人が直すときはタグを直す。

ここが持つのは、書く犬（Doberman）と読む犬（Shepherd・``work find`` など）が同じ形を使うための、置き場と 1 行の
形だけ。目次の頭（生成の印・読み方の案内）、行の並べ方、既存の目次を上書きするかの判定は、作る側（Doberman、
Issue #90）が持つ。依存は ``domain/common/object_types.py``（型の定義）だけ。

行の形（Object 1 件が 1 行。Markdown の箇条書きで、中身は JSON）::

    - {"id": "work_…", "path": "3_Work/20261209_1030_価格調査", "date": "2026-12-09", "topics": ["価格改定"]}

``id``・``path``（案件からの相対の今の場所）・Property の順で、値のある Property だけを書く。1 行に ID・場所・値が
そろうので、ID でも場所でも値でも grep で 1 行が引ける。最新の印・切り詰めは持たない（上限は型の定義が持つ）。
"""

from __future__ import annotations

import json
from collections.abc import Mapping

from doggies.domain.common.object_types import (
    ID_KEY,
    PATH_KEY,
    ObjectType,
    ObjectTypes,
    check_object,
    is_empty,
    json_value,
)
from doggies.utils.object_id import prefix_of

#: 目次のファイルの名前。
INDEX_NAME = "ALL_INDEX.md"
_OBJECT_LINE = "- "


def index_path(object_type: ObjectType) -> str:
    """その型の目次の場所（案件のフォルダからの相対）。"""
    return f".doggies/index/{object_type.name}/{INDEX_NAME}"


def index_line(object_type: ObjectType, path: str, values: Mapping[str, object]) -> str:
    """Object 1 件の行（改行を含まない）。``{"id", "path", Property…}`` の順で、値のある Property だけを書く。

    ``values`` はタグの値（``id`` と Property）。``id`` が ``object_type`` の ID でない・``path`` が空・型に無い
    キーがあれば ``ValueError``（値の検査はタグを読むときに済んでいる前提）。
    """
    object_id = values.get(ID_KEY)
    if not isinstance(object_id, str) or prefix_of(object_id) != object_type.name:
        raise ValueError(f"{object_type.name} の ID ではありません")
    if not path:
        raise ValueError("場所が空です")
    unknown = [key for key in values if key not in object_type.keys]
    if unknown:
        raise ValueError(f"{object_type.name} に無いキーです: {unknown[0]!r}")
    row: dict[str, object] = {ID_KEY: object_id, PATH_KEY: path}
    row |= {item.name: value for item in object_type.properties if not is_empty(value := values.get(item.name))}
    return _OBJECT_LINE + json_value(row)


def parse_index_line(line: str) -> tuple[str, dict] | None:
    """Object の行（``index_line`` の形）を ``(path, values)`` に読む。形が違えば ``None``。

    ``values`` は ``id`` と Property（``path`` を除く）。``index_line`` で書いた行は、読んで書き直すと同じ行になる。
    """
    if not line.startswith(_OBJECT_LINE + "{"):
        return None
    try:
        row = json.loads(line.removeprefix(_OBJECT_LINE))
    except ValueError:
        return None
    if not isinstance(row, dict) or list(row)[:2] != [ID_KEY, PATH_KEY]:
        return None
    path = row.pop(PATH_KEY)
    if not isinstance(path, str) or not path or not isinstance(row[ID_KEY], str):
        return None
    return path, row


def index_rows(text: str, types: ObjectTypes, type_name: str) -> tuple[list[tuple[str, dict]], int]:
    """目次の本文から、型の定義に合う Object の行を ``(path, values)`` の並びで返す。2 つ目は読み飛ばした行の数。

    読む側の入口。頭・空行・箇条書きでない行は行ではないので数えない。``- {`` で始まるのに ``index_line`` の形でない
    行と、値が型の定義に合わない行は使わず、数だけ返す（古い形の目次の行 ``- 3_Work/… | …`` は ``- {`` で始まらない
    ので数えない）。目次は写しなので、1 行が合わなくても全体は拒まない。
    """
    rows: list[tuple[str, dict]] = []
    skipped = 0
    for line in text.splitlines():
        if not line.startswith(_OBJECT_LINE + "{"):
            continue
        row = parse_index_line(line)
        if row is None or check_object(types, type_name, row[1]):
            skipped += 1
        else:
            rows.append(row)
    return rows, skipped
