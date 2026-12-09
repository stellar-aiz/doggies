"""タグ（Object の値の正本）と、案件の Ontology のファイル（``.doggies/ontology.yaml``）の書き方と読み方（Issue #89）。

- **タグ** — Object 1 件の ID と値を、その Object と一緒に置いたもの。議事録はファイルの先頭の塊（frontmatter）、
  作業・データ・ルーチンは ``TAG.md`` の先頭の塊。フォルダを動かしても ID と値が一緒に動く。値の正本はここ
- **案件の Ontology** — 案件にある Object の集まり。``.doggies/ontology.yaml`` に、型ごとに 1 Object = 1 行で書く。
  Doberman がタグを集めて作り直すもので、人が直すときはタグを直す（作るのは Issue #90 の範囲。ここは形と読み書き
  の関数だけを持つ）

どの犬が書いても同じバイト列になる書き方と、その読み方だけを持つ。タグの置き場・最新の印・LLM に渡す抜粋・管理用の
値・誰が値を書くかは、型ごと・犬ごとのコードに残す。依存は ``domain/common/ontology.py``（型の定義）だけ。
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from dataclasses import field as dataclass_field

from doggies.domain.common.ontology import (
    ID_KEY,
    PATH_KEY,
    ObjectType,
    ObjectTypes,
    Rejection,
    check_object,
    is_empty,
    key_location,
    load_mapping,
)
from doggies.utils.object_id import PREFIX_PATTERN, prefix_of

__all__ = [
    "ONTOLOGY_FILE",
    "TagFile",
    "is_empty",
    "ontology_file",
    "ontology_line",
    "parse_ontology_file",
    "parse_ontology_line",
    "read_tag",
    "tag_line",
    "write_tag",
]

#: 案件の Ontology のファイル（案件のフォルダからの相対）。
ONTOLOGY_FILE = ".doggies/ontology.yaml"
_ONTOLOGY_HEADER = "# 案件の Ontology。Doberman がタグを集めて作り直す。値の正本はタグで、直すときはタグを直す。\n"

_BOM = b"\xef\xbb\xbf"
_OPEN = re.compile(r"---[ \t]*")
_CLOSE = re.compile(r"(?:---|\.\.\.)[ \t]*")
# 先頭の塊（frontmatter）の認識規則。``domain/shepherd/minutes.py`` の ``frontmatter_end`` と同じ規則
# （1 行目が ``---``、閉じが ``---`` か ``...``、中身の 1 行目が ``key:`` の行で、全行が mapping らしい形）。
# 本文が水平線 ``---`` で始まる文書を誤ってタグとして読まないため。
_FM_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*:(?:[ \t][^\n]*)?")
_FM_LINE = re.compile(
    r"[A-Za-z_][A-Za-z0-9_-]*:(?:[ \t][^\n]*)?|[ \t]*-(?:[ \t][^\n]*)?|[ \t]+[^ \t\n][^\n]*|[ \t]*#[^\n]*|[ \t]*"
)
#: JSON の 1 行のまま残すと、YAML の読み手が改行と見なすか読めない文字。``\uXXXX`` に書き換える。
_YAML_UNSAFE = re.compile(r"[\x7f-\x9f\u2028\u2029\ud800-\udfff\ufeff\ufffe\uffff]")
_OBJECT_LINE = "  - "
_TYPE_LINE = re.compile(rf"({PREFIX_PATTERN}):(?: \[\])?")


@dataclass(frozen=True)
class TagFile:
    """タグのファイル 1 つを読んだ結果。``head_end`` は ``data`` の中のバイト位置（BOM を含む）。

    ``state``:

    - ``missing`` — ファイルが無い（``data`` が ``None``）
    - ``no_head`` — 先頭の塊が無い（1 行目が ``---`` でない）。議事録なら本文の前にタグを足せる
    - ``rejected`` — 先頭の塊はあるが、読めないか型の定義に合わない（``problems`` に理由。値は含めない）。書き換えない
    - ``ok`` — 型の定義に合う。``empty`` のキー（無いか空）は埋められる。ID もキーが無いか空なら埋める対象
    """

    state: str
    values: dict = dataclass_field(default_factory=dict)  # 先頭の塊の値（BaseLoader）
    problems: tuple[Rejection, ...] = ()
    empty: tuple[str, ...] = ()  # 型のキー（id・Property）のうち、無いか空のもの（``ObjectType.keys`` の順）
    head_end: int = 0  # 先頭の塊の終わり（閉じの行の改行の直後）。塊が無ければ BOM の直後
    newline: str = "\n"  # ファイルの改行（最初の行の改行に合わせる）
    bom: bool = False

    @property
    def id(self) -> str | None:
        value = self.values.get(ID_KEY)
        return value if isinstance(value, str) and value else None


def _frontmatter(text: str) -> tuple[str, int] | None:
    """先頭の塊の中身（``---`` の間の行を改行でつないだもの）と、閉じの行の終わり（文字の位置）。

    先頭の塊として読めなければ ``None``。
    """
    lines: list[str] = []
    pos = 0
    while pos < len(text):
        newline = text.find("\n", pos)
        end = len(text) if newline == -1 else newline + 1
        line = text[pos:end].removesuffix("\n").removesuffix("\r")
        if pos == 0:
            if not _OPEN.fullmatch(line):
                return None
        elif _CLOSE.fullmatch(line):
            if lines and _FM_KEY.fullmatch(lines[0]) and all(_FM_LINE.fullmatch(item) for item in lines):
                return "\n".join(lines), end
            return None
        else:
            lines.append(line)
        pos = end
    return None


def read_tag(data: bytes | None, types: ObjectTypes, type_name: str) -> TagFile:
    """タグのファイル（無ければ ``None``）を読む。

    先頭の塊の YAML の読み方は型の定義と同じ（``BaseLoader``、アンカー・重複キーを拒む）。値は ``check_object`` で
    型の定義に当て、ID が無いか空なことだけは合わない理由にしない（埋める対象として ``empty`` に入れる）。
    """
    object_type = types.get(type_name)
    if object_type is None:
        return TagFile("rejected", problems=(Rejection("unknown_type"),))
    if data is None:
        return TagFile("missing", empty=object_type.keys)
    bom = data.startswith(_BOM)
    offset = len(_BOM) if bom else 0
    try:
        text = data[offset:].decode("utf-8")
    except UnicodeDecodeError:
        return TagFile("rejected", problems=(Rejection("not_utf8"),), bom=bom)
    first = text.split("\n", 1)[0]
    newline = "\r\n" if first.endswith("\r") else "\n"
    found = _frontmatter(text)
    if found is None:
        if _OPEN.fullmatch(first.removesuffix("\r")):
            # ``---`` で始まるが先頭の塊として読めない（閉じが無い・mapping の形でない）。
            return TagFile("rejected", problems=(Rejection("invalid_frontmatter"),), bom=bom)
        return TagFile("no_head", empty=object_type.keys, head_end=offset, newline=newline, bom=bom)
    head, end = found
    values = load_mapping(head)
    if isinstance(values, Rejection):
        return TagFile("rejected", problems=(values,), bom=bom)
    problems = tuple(item for item in check_object(types, type_name, values) if item.reason != "missing_id")
    empty = tuple(key for key in object_type.keys if is_empty(values.get(key)))
    head_end = offset + len(text[:end].encode("utf-8"))
    return TagFile(
        "rejected" if problems else "ok",
        values,
        problems,
        () if problems else empty,
        head_end=head_end,
        newline=newline,
        bom=bom,
    )


def tag_line(name: str, value: object, newline: str = "\n") -> str:
    """タグの 1 キーの行。値は JSON で書く（JSON は YAML の部分集合なので ``BaseLoader`` で同じ値に読み戻せる）。

    文字列は必ず ``"…"`` で囲み、一覧は ``["a", "b"]`` の 1 行にする。``:``・``#``・先頭の ``-`` などを含む名前でも
    YAML の解釈で値が変わらず、1 キーが必ず 1 行になる。
    """
    return f"{name}: {_json(value)}{newline}"


def write_tag(
    data: bytes | None, types: ObjectTypes, type_name: str, values: Mapping[str, object]
) -> bytes | Rejection:
    """タグを書いたバイト列。書けなければ理由（値は含めない）。

    無いか空のキー（``empty``）に、``values`` の値のあるものを入れる。値のあるキー（ID を含む）は ``values`` に
    何があっても変えない。埋めるものがあれば、先頭の塊をいつも型の定義の順（``id``・Property）に書き直す
    （値のあるキーだけを 1 キー 1 行の ``key: <JSON>`` で書く。先頭の塊の中の注釈の行は残らない）。
    タグが無ければ（``missing``・``no_head``）本文の前に置く。本文・改行・BOM のバイト列は変えない。

    合わないタグ（``rejected``）・ID の無い結果・型の定義に合わない値は書かない。埋めるものが無ければ ``data`` を
    そのまま返す。
    """
    tag = read_tag(data, types, type_name)
    if tag.state == "rejected":
        return tag.problems[0]
    object_type = types.get(type_name)
    assert object_type is not None  # 知らない型は read_tag が rejected にする
    unknown = [key for key in values if key not in object_type.keys]
    if unknown:
        return Rejection("unknown_key", location=key_location(unknown[0]))
    filled = {key: values[key] for key in tag.empty if not is_empty(values.get(key))}
    merged = {key: value for key in object_type.keys if not is_empty(value := filled.get(key, tag.values.get(key)))}
    if problems := check_object(types, type_name, merged):
        return problems[0]
    if not filled:
        return data if data is not None else b""
    original = data or b""
    lines = "".join(tag_line(key, value, tag.newline) for key, value in merged.items())
    head = f"---{tag.newline}{lines}---{tag.newline}".encode()
    return (_BOM if tag.bom else b"") + head + original[tag.head_end :]


# ---------------------------------------------------------------------------
# 案件の Ontology のファイル（.doggies/ontology.yaml）
#
# 形（全体は YAML として読め、各 Object の行は JSON）:
#
#     # 案件の Ontology。…
#     minutes:
#       - {"id": "minutes_…", "path": "1_Communication/Minutes/….md", "title": "定例", "topics": ["価格改定"]}
#     work:
#       - {"id": "work_…", "path": "3_Work/20261209_1030_価格調査", "date": "2026-12-09", "routine": "routine_…"}
#     data: []
#     routine: []
#
# 型は型の定義の順にすべて書き、Object の無い型は ``[]``。1 行に ID・今の場所（案件からの相対の ``path``）・値が
# そろうので、ID でも場所でも値でも grep で 1 行が引ける。最新の印・切り詰めは持たない。
# ---------------------------------------------------------------------------


def _json(value: object) -> str:
    """1 行の JSON。YAML の読み手が改行と見なすか読めない文字は ``\\uXXXX`` にする（JSON としても同じ値）。"""
    text = json.dumps(value, ensure_ascii=False)
    return _YAML_UNSAFE.sub(lambda match: f"\\u{ord(match[0]):04x}", text)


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
    return _OBJECT_LINE + _json(row)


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
    out = [_ONTOLOGY_HEADER]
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
