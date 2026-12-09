"""案件の Ontology（案件にある Object の集まり）のファイル ``.doggies/ontology.yaml`` の形と読み書き（Issue #89）。

値の正本は各 Object のタグ（``domain/common/tags.py``）で、このファイルはタグを集めて作り直す一覧。人が直すときは
タグを直す。作るのは Doberman（Issue #90 の範囲）で、ここは形と読み書きの関数だけを持つ。依存は
``domain/common/object_types.py``（型の定義）だけ。

形（全体は YAML として読め、各 Object の行は JSON）::

    # 案件の Ontology。…
    minutes:
      - {"id": "minutes_…", "path": "1_Communication/Minutes/….md", "title": "定例", "topics": ["価格改定"]}
    work:
      - {"id": "work_…", "path": "3_Work/20261209_1030_価格調査", "date": "2026-12-09", "routine": "routine_…"}
    data: []
    routine: []

型は型の定義の順にすべて書き、Object の無い型は ``[]``。1 行に ID・今の場所（案件からの相対の ``path``）・値が
そろうので、ID でも場所でも値でも grep で 1 行が引ける。最新の印・切り詰めは持たない。
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence

from doggies.domain.common.object_types import (
    ID_KEY,
    PATH_KEY,
    ObjectType,
    ObjectTypes,
    Rejection,
    check_object,
    is_empty,
    json_value,
)
from doggies.utils.object_id import PREFIX_PATTERN, prefix_of

#: 案件の Ontology のファイル（案件のフォルダからの相対）。
ONTOLOGY_FILE = ".doggies/ontology.yaml"
_HEADER = "# 案件の Ontology。Doberman がタグを集めて作り直す。値の正本はタグで、直すときはタグを直す。\n"
_BOM = b"\xef\xbb\xbf"
_OBJECT_LINE = "  - "
_TYPE_LINE = re.compile(rf"({PREFIX_PATTERN}):(?: \[\])?")


def ontology_line(object_type: ObjectType, path: str, values: Mapping[str, object]) -> str:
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


def parse_ontology_line(line: str) -> tuple[str, dict] | None:
    """Object の行（``ontology_line`` の形）を ``(path, values)`` に読む。形が違えば ``None``。

    ``values`` は ``id`` と Property（``path`` を除く）。``ontology_line`` で書いた行は、読んで書き直すと同じ行になる。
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
    if not isinstance(path, str) or not isinstance(row[ID_KEY], str):
        return None
    return path, row


def ontology_file(types: ObjectTypes, objects: Mapping[str, Sequence[tuple[str, Mapping[str, object]]]]) -> bytes:
    """案件の Ontology のファイルのバイト列。``objects`` は型の名前 → ``(path, values)`` の並び（書く順はそのまま）。

    型は型の定義の順にすべて書く。知らない型の名前があれば ``ValueError``。
    """
    unknown = [name for name in objects if types.get(name) is None]
    if unknown:
        raise ValueError(f"知らない型です: {unknown[0]!r}")
    out = [_HEADER]
    for object_type in types.types:
        rows = objects.get(object_type.name, ())
        out.append(f"{object_type.name}:{'' if rows else ' []'}\n")
        out.extend(ontology_line(object_type, path, values) + "\n" for path, values in rows)
    return "".join(out).encode("utf-8")


def parse_ontology_file(data: bytes, types: ObjectTypes) -> dict[str, list[tuple[str, dict]]] | Rejection:
    """案件の Ontology のファイルを読む。型の名前 → ``(path, values)`` の並び（定義のすべての型を持つ）。

    ``ontology_file`` の形だけを受ける。空行と ``#`` の行のほかに形の違う行・知らない型・同じ型の 2 回目・型の外の
    行・型の定義に合わない値があれば、全体を拒む（理由の場所は ``行番号`` か ``行番号.キー``）。
    """
    try:
        text = data.removeprefix(_BOM).decode("utf-8")
    except UnicodeDecodeError:
        return Rejection("not_utf8")
    result: dict[str, list[tuple[str, dict]]] = {item.name: [] for item in types.types}
    seen: set[str] = set()
    current: str | None = None
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        if match := _TYPE_LINE.fullmatch(line):
            current = match[1]
            if current not in result or current in seen:
                return Rejection("unknown_type" if current not in result else "duplicate_key", location=str(number))
            seen.add(current)
            continue
        row = parse_ontology_line(line)
        if row is None or current is None:
            return Rejection("bad_line", location=str(number))
        if problems := check_object(types, current, row[1]):
            where = problems[0].location
            return Rejection(problems[0].reason, location=f"{number}.{where}" if where else str(number))
        result[current].append(row)
    return result
