"""タグ（Object の値の正本）の書き方と読み方（Issue #89）。

タグは Object 1 件の ID と値を、その Object と一緒に置いたもの。議事録はファイルの先頭の塊（frontmatter）、
作業・データ・ルーチンは ``TAG.md`` の先頭の塊。フォルダを動かしても ID と値が一緒に動く。目次（型ごとの
``ALL_INDEX.md``）はタグを集めて作り直す写しで、その 1 行の形は ``domain/common/index.py``。

どの犬が書いても同じバイト列になる書き方と、その読み方だけを持つ。タグの置き場・最新の印・LLM に渡す抜粋・管理用の
値・誰が値を書くかは、型ごと・犬ごとのコードに残す。依存は ``domain/common/object_types.py``（型の定義）だけ。
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field as dataclass_field

from doggies.domain.common.object_types import (
    BOM,
    ID_KEY,
    TAG_NAME,
    ObjectTypes,
    Rejection,
    check_object,
    is_empty,
    json_value,
    key_location,
    load_mapping,
)

__all__ = ["MAX_TAG_BYTES", "TAG_NAME", "TOO_LARGE", "TagFile", "read_tag", "replace_id", "tag_line", "write_tag"]

#: ``TAG.md`` の大きさの上限。タグを ``TAG.md`` に置く型（型の定義の ``tag``）だけに当てる。議事録は本文ごとの
#: ファイルなので当てない。
MAX_TAG_BYTES = 256 * 1024
#: 上限を超えたときの理由の名前。
TOO_LARGE = "too_large"

_OPEN = re.compile(r"---[ \t]*")
_CLOSE = re.compile(r"(?:---|\.\.\.)[ \t]*")
# 先頭の塊（frontmatter）の認識規則。``domain/shepherd/minutes.py`` の ``frontmatter_end`` と同じ規則
# （1 行目が ``---``、閉じが ``---`` か ``...``、中身の 1 行目が ``key:`` の行で、全行が mapping らしい形）。
# 本文が水平線 ``---`` で始まる文書を誤ってタグとして読まないため。
_FM_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*:(?:[ \t][^\n]*)?")
_FM_LINE = re.compile(
    r"[A-Za-z_][A-Za-z0-9_-]*:(?:[ \t][^\n]*)?|[ \t]*-(?:[ \t][^\n]*)?|[ \t]+[^ \t\n][^\n]*|[ \t]*#[^\n]*|[ \t]*"
)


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

    タグを ``TAG.md`` に置く型（``ObjectType.in_tag_file``）は、``MAX_TAG_BYTES`` より大きい入力を解析せず
    ``rejected``（``too_large``）にする。

    先頭の塊の YAML の読み方は型の定義と同じ（``BaseLoader``、アンカー・重複キーを拒む）。値は ``check_object`` で
    型の定義に当て、ID が無いか空なことだけは合わない理由にしない（埋める対象として ``empty`` に入れる）。
    """
    object_type = types.get(type_name)
    if object_type is None:
        return TagFile("rejected", problems=(Rejection("unknown_type"),))
    if data is None:
        return TagFile("missing", empty=object_type.keys)
    if object_type.in_tag_file and len(data) > MAX_TAG_BYTES:
        return TagFile("rejected", problems=(Rejection(TOO_LARGE),))
    bom = data.startswith(BOM)
    offset = len(BOM) if bom else 0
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
    return f"{name}: {json_value(value)}{newline}"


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
    return _with_head(data or b"", tag, merged)


def _with_head(data: bytes, tag: TagFile, values: Mapping[str, object]) -> bytes:
    """先頭の塊を ``values``（型の定義の順に並べ済み、値のあるキーだけ）で書き直す。本文・改行・BOM は変えない。"""
    lines = "".join(tag_line(key, value, tag.newline) for key, value in values.items())
    head = f"---{tag.newline}{lines}---{tag.newline}".encode()
    return (BOM if tag.bom else b"") + head + data[tag.head_end :]


def replace_id(data: bytes, types: ObjectTypes, type_name: str, object_id: str) -> bytes | Rejection:
    """タグの ID を ``object_id`` に置き換えたバイト列。置き換えられなければ理由（値は含めない）。

    ``write_tag`` は値のあるキーを変えないので、ID を変える道はここだけ。使うのは、同じ ID が 2 か所にできたときの
    付け直しと、機械のほかが書き換えた ID を元に戻すとき。ほかの値・本文・改行・BOM は変えず、先頭の塊は
    ``write_tag`` と同じく型の定義の順に書き直す。ID がもう ``object_id`` なら ``data`` をそのまま返す。

    いまの ID の形が違う・ほかの型の ID・無い、は置き換えの対象なので拒まない。先頭の塊が無い（``no_tag``）・
    ID のほかが型の定義に合わないタグ・``object_id`` がこの型の ID でない（``bad_id``・``id_type_mismatch``）は
    書かない。
    """
    tag = read_tag(data, types, type_name)
    if tag.state in ("missing", "no_head"):
        return Rejection("no_tag")
    others = [item for item in tag.problems if item.location != ID_KEY]
    if others:
        return others[0]
    object_type = types.get(type_name)
    assert object_type is not None  # 知らない型は read_tag が場所の無い理由で rejected にし、上で返る
    if tag.values.get(ID_KEY) == object_id:
        return data
    merged = {
        key: value
        for key in object_type.keys
        if not is_empty(value := object_id if key == ID_KEY else tag.values.get(key))
    }
    if problems := check_object(types, type_name, merged):
        return problems[0]
    return _with_head(data, tag, merged)
