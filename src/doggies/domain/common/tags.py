"""札（タグ）の型・項目の宣言を読み、宣言から札の検査・LLM に聞く項目・目次の列を導く（Issue #89）。

議事録・作業・データ・ルーチンの 4 つの型は、同梱の汎用の宣言 ``core/tags/generic.md`` に書く
（``generic_declaration``）。ユースケースの宣言（Issue #93）も同じ書式で読む前提で、``prefix`` を持たない型
（ID を振らない抽象の物）を書けるようにしてある。

書式は先頭の項目の塊（YAML）で、読み方は ``domain/doberman/definition.py`` の ``read_document`` と同じ方針に
そろえる。犬の名前を持つ domain をここから import しないので、読み方はこのモジュールが自分で持つ。

- YAML は ``BaseLoader`` で読む（値は文字列・一覧・mapping だけ。数の上限も文字列で読んで数にする）。
  アンカー・エイリアス・同じ mapping の中で重なったキーは、展開の前に拒否する（後の値で黙って上書きしない）
- 知らないキー・形の違う値・上限超えが 1 つでもあれば、宣言の全体を拒む（一部だけ使うことはしない）
- 拒否の理由は名前（``reason``・jsonschema の ``keyword``・``types.0.fields.2.type`` の形の場所）だけで返し、
  値や本文は含めない

宣言に書くのは型（名前・表示名・ID の接頭辞・項目）と、項目（名前・表示名・値の形・書き手・上限・Link の先）
だけ。値の得方（抜粋の作り方、管理用の値）は型ごとのコードに残す。

ファイルを読むのは ``generic_declaration`` だけで、ほかは純関数。札の読み書きと目次は Issue #90 以降で、
ここは使われる側だけを持つ。
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
import json
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from datetime import datetime
from functools import cache

import jsonschema
import yaml

from doggies.assets import TAGS_DIR
from doggies.utils.tag_id import PREFIX_PATTERN, prefix_of

#: 値の形。``id`` は ID、``name`` は 1 行の名前、``names`` は名前の一覧、``datetime`` は ISO 8601 の日付か
#: 日時、``link`` は ``target`` の型の ID。
VALUE_TYPES: tuple[str, ...] = ("id", "name", "names", "datetime", "link")
#: 書き手。``maker_or_maintenance`` は作った者が書き、空なら整備の LLM が埋める。``user`` は利用者に聞き、
#: 整備では埋めない。
WRITERS: tuple[str, ...] = ("machine", "maker", "maker_or_maintenance", "user")
MAX_FILE_BYTES = 32 * 1024
MAX_TYPES = 20
MAX_FIELDS = 20
#: YAML の読み手によっては真偽値・null に化ける語。項目名に使わせない。
YAML_WORDS = frozenset(("true", "false", "null", "yes", "no", "on", "off", "y", "n"))
GENERIC_PATH = TAGS_DIR / "generic.md"

_BOM = b"\xef\xbb\xbf"
_OPEN = re.compile(r"---[ \t]*")
_CLOSE = re.compile(r"(?:---|\.\.\.)[ \t]*")
_NAME = r"^[a-z][a-z0-9_]{0,39}$"
_LOCATION_KEY = re.compile(r"[A-Za-z0-9_-]{1,40}")
#: 日時の書き方。日付だけ（``2026-12-09``）か、秒と時差は任意の日時
#: （``2026-12-09T10:30``・``2026-12-09T10:30:00+09:00``）。
_DATETIME = re.compile(r"\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:\d{2})?)?")
#: 値の形ごとに書く（書かないと拒む）キーと、欠けたときの理由。ほかの値の形に書いたら ``unexpected_key``。
_TYPE_KEYS = {
    "max_items": (("names",), "limit_missing"),
    "max_chars": (("name", "names"), "limit_missing"),
    "target": (("link",), "target_missing"),
}
#: ID・Link・日時は機械だけが書く。人と LLM に任せるのは名前と名前の一覧だけ。
_MACHINE_ONLY = ("id", "link", "datetime")
_LIMIT = {"type": "string", "pattern": r"^[1-9][0-9]{0,3}$"}
_LABEL = {"type": "string", "minLength": 1, "maxLength": 40}
_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["types"],
    "properties": {
        "types": {
            "type": "array",
            "minItems": 1,
            "maxItems": MAX_TYPES,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["name", "label", "fields"],
                "properties": {
                    "name": {"type": "string", "pattern": _NAME},
                    "label": _LABEL,
                    "prefix": {"type": "string", "pattern": f"^{PREFIX_PATTERN}$"},
                    "fields": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": MAX_FIELDS,
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["name", "label", "type", "writer"],
                            "properties": {
                                "name": {"type": "string", "pattern": _NAME},
                                "label": _LABEL,
                                "type": {"enum": list(VALUE_TYPES)},
                                "writer": {"enum": list(WRITERS)},
                                "max_items": _LIMIT,
                                "max_chars": _LIMIT,
                                "target": {"type": "string", "pattern": _NAME},
                            },
                        },
                    },
                },
            },
        }
    },
}


@dataclass(frozen=True)
class Field:
    """札の項目 1 つ。上限は値の形が ``names``（件数と 1 件の字数）と ``name``（字数）のときだけ持つ。"""

    name: str
    label: str
    type: str  # VALUE_TYPES のどれか
    writer: str  # WRITERS のどれか
    max_items: int | None = None
    max_chars: int | None = None
    target: str | None = None  # 値の形が link のとき、指す先の型の名前


@dataclass(frozen=True)
class TagType:
    name: str
    label: str
    prefix: str | None  # ID の接頭辞（``_`` を除く）。ID を持たない型は None
    fields: tuple[Field, ...]

    def field(self, name: str) -> Field | None:
        return next((field for field in self.fields if field.name == name), None)


@dataclass(frozen=True)
class Declaration:
    types: tuple[TagType, ...]

    def type(self, name: str) -> TagType | None:
        return next((tag_type for tag_type in self.types if tag_type.name == name), None)

    def type_for_id(self, text: str) -> TagType | None:
        """ID の接頭辞から型を得る。形が違う・知らない接頭辞なら ``None``。接頭辞のほかに意味を読まない。"""
        prefix = prefix_of(text)
        return next((tag_type for tag_type in self.types if prefix and tag_type.prefix == prefix), None)


@dataclass(frozen=True)
class Rejection:
    reason: str  # 規則の名前。jsonschema で落ちたら ``schema``
    keyword: str | None = None  # jsonschema の規則名
    location: str | None = None  # ``types.0.fields.2.type`` や ``topics.5`` の形


def _breaks_line(text: str) -> bool:
    return any(unicodedata.category(char) == "Cc" or char in "\u2028\u2029" for char in text)


def _schema_rejection(error: jsonschema.ValidationError) -> Rejection:
    path = [str(part) for part in error.absolute_path]
    if error.validator == "additionalProperties" and isinstance(error.instance, dict):
        allowed = error.schema.get("properties", {}) if isinstance(error.schema, dict) else {}
        unknown = sorted(key for key in error.instance if key not in allowed)
        if unknown and _LOCATION_KEY.fullmatch(str(unknown[0])):
            path.append(str(unknown[0]))
    return Rejection("schema", str(error.validator), ".".join(path) or None)


def _has_duplicate_key(node: yaml.Node | None) -> bool:
    if isinstance(node, yaml.MappingNode):
        keys = [key.value for key, _ in node.value]
        return len(keys) != len(set(keys)) or any(_has_duplicate_key(value) for _, value in node.value)
    if isinstance(node, yaml.SequenceNode):
        return any(_has_duplicate_key(item) for item in node.value)
    return False


def _load_mapping(head: str) -> dict | Rejection:
    """先頭の塊の中身（``---`` の間）を ``BaseLoader`` で mapping として読む。宣言と札で同じ規則。

    アンカー・エイリアス・同じ mapping の中で重なったキーは、展開の前に拒む（後の値で黙って上書きしない）。
    空の塊は空の mapping。
    """
    try:
        if any(isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None) for event in yaml.parse(head)):
            return Rejection("yaml_alias")
        if _has_duplicate_key(yaml.compose(head, Loader=yaml.BaseLoader)):
            return Rejection("duplicate_key")
        meta = yaml.load(head, Loader=yaml.BaseLoader)
    except yaml.YAMLError:
        return Rejection("invalid_yaml")
    if meta is None:
        return {}
    return meta if isinstance(meta, dict) else Rejection("not_mapping")


def _read_head(data: bytes) -> dict | Rejection:
    if len(data) > MAX_FILE_BYTES:
        return Rejection("too_large")
    try:
        text = data.removeprefix(_BOM).decode("utf-8")
    except UnicodeDecodeError:
        return Rejection("not_utf8")
    lines = text.replace("\r\n", "\n").split("\n")
    if not _OPEN.fullmatch(lines[0]):
        return Rejection("no_frontmatter")
    end = next((index for index, line in enumerate(lines[1:], 1) if _CLOSE.fullmatch(line)), None)
    if end is None:
        return Rejection("unterminated")
    meta = _load_mapping("\n".join(lines[1:end]))
    if isinstance(meta, Rejection):
        return meta
    try:
        jsonschema.validate(instance=meta, schema=_SCHEMA)
    except jsonschema.ValidationError as exc:
        return _schema_rejection(exc)
    return meta


def _label(raw: dict, where: str) -> str | Rejection:
    label = raw["label"]
    if _breaks_line(label) or not label.strip():
        return Rejection("bad_label", location=f"{where}.label")
    return label.strip()


def _build_field(item: dict, where: str) -> Field | Rejection:
    label = _label(item, where)
    if isinstance(label, Rejection):
        return label
    if item["name"] in YAML_WORDS:
        return Rejection("reserved_name", location=f"{where}.name")
    value_type, writer = item["type"], item["writer"]
    for key, (types, missing) in _TYPE_KEYS.items():
        if value_type in types and key not in item:
            return Rejection(missing, location=f"{where}.{key}")
        if value_type not in types and key in item:
            return Rejection("unexpected_key", location=f"{where}.{key}")
    if value_type in _MACHINE_ONLY and writer != "machine":
        return Rejection("machine_only", location=f"{where}.writer")
    max_items, max_chars = item.get("max_items"), item.get("max_chars")
    return Field(
        name=item["name"],
        label=label,
        type=value_type,
        writer=writer,
        max_items=int(max_items) if max_items else None,
        max_chars=int(max_chars) if max_chars else None,
        target=item.get("target"),
    )


def _build_type(raw: dict, where: str, earlier: list[TagType]) -> TagType | Rejection:
    label = _label(raw, where)
    if isinstance(label, Rejection):
        return label
    if any(tag_type.name == raw["name"] for tag_type in earlier):
        return Rejection("duplicate_name", location=f"{where}.name")
    prefix = raw.get("prefix")
    if prefix is not None and any(tag_type.prefix == prefix for tag_type in earlier):
        return Rejection("duplicate_prefix", location=f"{where}.prefix")
    fields: list[Field] = []
    for index, item in enumerate(raw["fields"]):
        field = _build_field(item, f"{where}.fields.{index}")
        if isinstance(field, Rejection):
            return field
        if any(other.name == field.name for other in fields):
            return Rejection("duplicate_name", location=f"{where}.fields.{index}.name")
        fields.append(field)
    # ID を持つ型（接頭辞あり）は ID の項目をちょうど 1 つ、持たない型は 0 個。
    if sum(field.type == "id" for field in fields) != (1 if prefix else 0):
        return Rejection("id_field", location=where)
    return TagType(raw["name"], label, prefix, tuple(fields))


def parse_declaration(data: bytes) -> Declaration | Rejection:
    """宣言のバイト列を読む。通れば ``Declaration``、落ちれば最初に見つけた ``Rejection``（全体を拒む）。"""
    meta = _read_head(data)
    if isinstance(meta, Rejection):
        return meta
    types: list[TagType] = []
    for index, raw in enumerate(meta["types"]):
        tag_type = _build_type(raw, f"types.{index}", types)
        if isinstance(tag_type, Rejection):
            return tag_type
        types.append(tag_type)
    # Link の先は、宣言の中の ID を持つ型だけ（前にも後ろにも書ける）。
    with_id = {tag_type.name for tag_type in types if tag_type.prefix}
    for type_index, tag_type in enumerate(types):
        for field_index, field in enumerate(tag_type.fields):
            if field.type == "link" and field.target not in with_id:
                return Rejection("unknown_target", location=f"types.{type_index}.fields.{field_index}.target")
    return Declaration(tuple(types))


@cache
def generic_declaration() -> Declaration:
    """同梱の汎用の宣言（議事録・作業・データ・ルーチン）。同梱物が壊れていたら ``ValueError``。"""
    declaration = parse_declaration(GENERIC_PATH.read_bytes())
    if isinstance(declaration, Rejection):
        raise ValueError(f"同梱の札の宣言 {GENERIC_PATH} を読めません: {declaration}")
    return declaration


def _key_location(key: str) -> str | None:
    """理由に添える場所としてのキー。名前の形でないキー（値が混ざりうる）は添えない。"""
    return key if _LOCATION_KEY.fullmatch(key) else None


def _check_text(field: Field, item: object, at: str) -> Rejection | None:
    if not isinstance(item, str):
        return Rejection("not_text", location=at)
    if _breaks_line(item):
        return Rejection("not_one_line", location=at)
    if not item.strip():
        return Rejection("blank", location=at)
    if field.max_chars is not None and len(item) > field.max_chars:
        return Rejection("too_long", location=at)
    return None


def _check_value(field: Field, value: object, tag_type: TagType, declaration: Declaration) -> Rejection | None:
    where = field.name
    if field.type in ("id", "link"):
        if not isinstance(value, str) or prefix_of(value) is None:
            return Rejection("bad_id", location=where)
        owner = declaration.type_for_id(value)
        expected = tag_type.name if field.type == "id" else field.target
        if owner is None or owner.name != expected:
            return Rejection(f"{field.type}_type_mismatch", location=where)
        return None
    if field.type == "datetime":
        if not isinstance(value, str) or not _DATETIME.fullmatch(value):
            return Rejection("not_datetime", location=where)
        try:
            datetime.fromisoformat(value)
        except ValueError:
            return Rejection("not_datetime", location=where)
        return None
    if field.type == "name":
        return _check_text(field, value, where)
    if not isinstance(value, list):
        return Rejection("not_list", location=where)
    if field.max_items is not None and len(value) > field.max_items:
        return Rejection("too_many", location=where)
    return next(
        (problem for index, item in enumerate(value) if (problem := _check_text(field, item, f"{where}.{index}"))),
        None,
    )


def check_values(declaration: Declaration, type_name: str, values: Mapping[str, object]) -> tuple[Rejection, ...]:
    """札の値の組（項目名 → 値）を宣言に当てる。合えば空、合わなければ見つけた理由をすべて返す。

    値は YAML の ``BaseLoader`` で読んだ形（文字列・文字列の一覧・空）を受ける。空は ``None``・空文字・空の一覧で、
    「不明」を意味する（``BaseLoader`` は ``null`` を文字列のまま返すので、空にするなら値を書かない）。
    ID を持つ型では ID が必須で、ほかの項目は欠けても空でもよい。
    """
    tag_type = declaration.type(type_name)
    if tag_type is None:
        return (Rejection("unknown_type"),)
    problems: list[Rejection] = []
    for key in values:
        if tag_type.field(str(key)) is None:
            problems.append(Rejection("unknown_field", location=_key_location(str(key))))
    for field in tag_type.fields:
        value = values.get(field.name)
        if not value:  # None・空文字・空の一覧は「不明」
            if field.type == "id":
                problems.append(Rejection("missing_id", location=field.name))
            continue
        problem = _check_value(field, value, tag_type, declaration)
        if problem is not None:
            problems.append(problem)
    return tuple(problems)


def llm_fields(tag_type: TagType) -> tuple[Field, ...]:
    """整備の LLM に聞く項目（書き手が ``maker_or_maintenance`` のものだけ。宣言の順）。"""
    return tuple(field for field in tag_type.fields if field.writer == "maker_or_maintenance")


def llm_output_schema(tag_type: TagType) -> dict:
    """``llm_fields`` の値を返させる出力の形（JSON Schema）。全項目を必須にし、ほかのキーは許さない。

    分からないときは空の一覧を返させる（空は「不明」）。説明には項目の表示名を載せる。判断基準は stage の本文に書く。
    """
    properties: dict[str, dict] = {}
    for field in llm_fields(tag_type):
        text: dict = {"type": "string", "minLength": 1}
        if field.max_chars is not None:
            text["maxLength"] = field.max_chars
        if field.type == "names":
            schema: dict = {"type": "array", "items": text}
            if field.max_items is not None:
                schema["maxItems"] = field.max_items
        else:
            schema = text
        properties[field.name] = {**schema, "description": field.label}
    return {
        "type": "object",
        "additionalProperties": False,
        "required": list(properties),
        "properties": properties,
    }


def index_columns(tag_type: TagType) -> tuple[Field, ...]:
    """目次の列の並び（宣言の項目の順）。場所の列は宣言の項目ではないので、目次を作る側が足す。"""
    return tag_type.fields


# ---------------------------------------------------------------------------
# 札のファイルの読み書きと、目次の 1 行（Issue #89 の追加）
#
# 札の置き場（議事録はファイルの先頭、作業・データは ``TAG.md``）・最新の印の付け方・LLM に渡す抜粋・管理用の値は
# 型ごとのコードに残す。ここは、どの犬が書いても同じバイト列になる書き方と、その読み方だけを持つ。
# ---------------------------------------------------------------------------

# 先頭の塊（frontmatter）の認識規則。``domain/shepherd/minutes.py`` の ``frontmatter_end`` と同じ規則
# （1 行目が ``---``、閉じが ``---`` か ``...``、中身の 1 行目が ``key:`` の行で、全行が mapping らしい形）。
# 本文が水平線 ``---`` で始まる文書を誤って札として読まないため。
_FM_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*:(?:[ \t][^\n]*)?")
_FM_LINE = re.compile(
    r"[A-Za-z_][A-Za-z0-9_-]*:(?:[ \t][^\n]*)?|[ \t]*-(?:[ \t][^\n]*)?|[ \t]+[^ \t\n][^\n]*|[ \t]*#[^\n]*|[ \t]*"
)
_TOP_KEY = re.compile(r"([A-Za-z_][A-Za-z0-9_-]*):")
_FM_INNER = re.compile(r"[ \t]+[^ \t\n][^\n]*|[ \t]*-(?:[ \t][^\n]*)?")

#: 目次の 1 行の上限（バイト）。超える行は、場所と ID 以外の列を長い順に切って印を付ける。
MAX_INDEX_LINE_BYTES = 30_975
#: 目次で一覧の値をつなぐ文字。一覧の要素の中で空白と隣り合う ``/`` は全角の ``／`` にする（分け直せるように）。
LIST_JOIN = " / "
_LIST_SLASH = re.compile(r"(?<= )/|/(?= )")
#: 目次の列を切ったときに、その列の末尾に付ける印。
TRUNCATED = "…（長いので以降を省きました。全文は札にあります）"
#: 目次の 1 行の形を壊す文字（改行・制御文字・行区切り）。
_LINE_BREAKS = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")
_INDEX_ROW = re.compile(rf"- (.+?) \| id: ({PREFIX_PATTERN}_[0-9a-z]{{26}})(?: \| (.*))?")


def is_empty(value: object) -> bool:
    """札の値が空（「不明」）か。``None``（キーだけ）・空文字・空の一覧。``BaseLoader`` の ``"null"`` は空ではない。"""
    return value is None or value == "" or value == []


@dataclass(frozen=True)
class TagFile:
    """札のファイル 1 つを読んだ結果。位置はすべて ``data`` の中のバイト位置（BOM を含む）。

    ``state``:

    - ``missing`` — ファイルが無い（``data`` が ``None``）
    - ``no_head`` — 先頭の塊が無い（1 行目が ``---`` でない）。議事録なら本文の前に札を足せる
    - ``rejected`` — 先頭の塊はあるが、読めないか宣言に合わない（``problems`` に理由。値は含めない）。書き換えない
    - ``ok`` — 宣言に合う。``empty`` の項目（キーが無いか空）は埋められる。ID もキーが無いか空なら埋める対象
    """

    state: str
    values: dict = dataclass_field(default_factory=dict)  # 先頭の塊の値（BaseLoader）
    problems: tuple[Rejection, ...] = ()
    empty: tuple[str, ...] = ()  # 宣言の項目のうち、キーが無いか空のもの（宣言の順）
    spans: dict[str, tuple[int, int]] = dataclass_field(default_factory=dict)  # 項目 → その行々の (始まり, 終わり)
    head_end: int = 0  # 先頭の塊の終わり（閉じの行の改行の直後）。塊が無ければ BOM の直後
    close_start: int = 0  # 閉じの行の始まり。塊が無ければ BOM の直後
    newline: str = "\n"  # ファイルの改行（最初の行の改行に合わせる）
    bom: bool = False

    @property
    def id(self) -> str | None:
        value = self.values.get("id")
        return value if isinstance(value, str) and value else None


def _frontmatter_lines(text: str) -> list[tuple[int, int, str]] | None:
    """先頭の塊の行 ``(始まり, 終わり（改行の直後）, 改行を除いた行)``（開きと閉じの行を含む）。無ければ ``None``。"""
    lines: list[tuple[int, int, str]] = []
    pos = 0
    while pos < len(text):
        newline = text.find("\n", pos)
        end = len(text) if newline == -1 else newline + 1
        line = text[pos:end].removesuffix("\n").removesuffix("\r")
        if not lines:
            if not _OPEN.fullmatch(line):
                return None
        elif _CLOSE.fullmatch(line):
            block = [item for _, _, item in lines[1:]]
            if block and _FM_KEY.fullmatch(block[0]) and all(_FM_LINE.fullmatch(item) for item in block):
                return [*lines, (pos, end, line)]
            return None
        lines.append((pos, end, line))
        pos = end
    return None


def _spans(lines: list[tuple[int, int, str]]) -> dict[str, tuple[int, int]]:
    """各キーの行々（キーの行から、字下げした続きと ``- `` の行まで）の ``(始まり, 終わり)``（文字の位置）。"""
    spans: dict[str, tuple[int, int]] = {}
    key: str | None = None
    for start, end, line in lines[1:-1]:
        if key is not None and _FM_INNER.fullmatch(line):
            spans[key] = (spans[key][0], end)
            continue
        found = _TOP_KEY.match(line)
        key = found[1] if found else None
        if key is not None:
            spans[key] = (start, end)
    return spans


def read_tag(data: bytes | None, declaration: Declaration, type_name: str) -> TagFile:
    """札のファイル（無ければ ``None``）を読む。

    先頭の塊の YAML の読み方は宣言と同じ（``BaseLoader``、アンカー・重複キーを拒む）。値は ``check_values`` で宣言に
    当て、ID が無いか空なことだけは合わない理由にしない（埋める対象として ``empty`` に入れる）。
    """
    tag_type = declaration.type(type_name)
    if tag_type is None:
        return TagFile("rejected", problems=(Rejection("unknown_type"),))
    if data is None:
        return TagFile("missing", empty=tuple(item.name for item in tag_type.fields))
    bom = data.startswith(_BOM)
    offset = len(_BOM) if bom else 0
    try:
        text = data[offset:].decode("utf-8")
    except UnicodeDecodeError:
        return TagFile("rejected", problems=(Rejection("not_utf8"),), bom=bom)
    first = text.split("\n", 1)[0]
    newline = "\r\n" if first.endswith("\r") else "\n"
    lines = _frontmatter_lines(text)
    if lines is None:
        if _OPEN.fullmatch(first.removesuffix("\r")):
            # ``---`` で始まるが先頭の塊として読めない（閉じが無い・mapping の形でない）。
            return TagFile("rejected", problems=(Rejection("invalid_frontmatter"),), bom=bom)
        empty = tuple(item.name for item in tag_type.fields)
        return TagFile("no_head", empty=empty, head_end=offset, close_start=offset, newline=newline, bom=bom)

    def at(char: int) -> int:
        return offset + len(text[:char].encode("utf-8"))

    values = _load_mapping("\n".join(line for _, _, line in lines[1:-1]))
    if isinstance(values, Rejection):
        return TagFile("rejected", problems=(values,), bom=bom)
    problems = tuple(item for item in check_values(declaration, type_name, values) if item.reason != "missing_id")
    spans = {key: (at(start), at(end)) for key, (start, end) in _spans(lines).items()}
    empty = tuple(item.name for item in tag_type.fields if is_empty(values.get(item.name)))
    return TagFile(
        "rejected" if problems else "ok",
        values,
        problems,
        () if problems else empty,
        spans,
        head_end=at(lines[-1][1]),
        close_start=at(lines[-1][0]),
        newline=newline,
        bom=bom,
    )


def tag_line(name: str, value: object, newline: str = "\n") -> str:
    """札の 1 項目の行。値は JSON で書く（JSON は YAML の部分集合なので ``BaseLoader`` で同じ値に読み戻せる）。

    文字列は必ず ``"…"`` で囲み、一覧は ``["a", "b"]`` の 1 行にする。``:``・``#``・先頭の ``-`` などを含む名前でも
    YAML の解釈で値が変わらず、1 項目が必ず 1 行になる。
    """
    return f"{name}: {json.dumps(value, ensure_ascii=False)}{newline}"


def write_tag(
    data: bytes | None, declaration: Declaration, type_name: str, values: Mapping[str, object]
) -> bytes | Rejection:
    """札を書いたバイト列。書けなければ理由（値は含めない）。

    - 札が無い（``missing``・``no_head``）: ``values`` のうち値のある項目を宣言の順に書いた先頭の塊を、本文の前に置く
    - 札がある（``ok``）: キーが無いか空の項目（``empty``）のうち、``values`` に値のあるものだけを書く。空のキーの
      行々は置き換え、無いキーは閉じの行の直前に足す。値のある項目（ID を含む）は ``values`` に何があっても変えない
    - 宣言に合わない札（``rejected``）は書かない

    本文・ほかの行・改行・BOM のバイト列は変えない。書いた結果を ``read_tag`` で読み戻し、宣言に合うこと・値のあった
    項目が同じこと・本文が同じことを確かめる。埋めるものが無ければ ``data`` をそのまま返す。
    """
    tag = read_tag(data, declaration, type_name)
    if tag.state == "rejected":
        return tag.problems[0]
    tag_type = declaration.type(type_name)
    assert tag_type is not None  # 知らない型は read_tag が rejected にする
    unknown = [key for key in values if tag_type.field(key) is None]
    if unknown:
        return Rejection("unknown_field", location=_key_location(unknown[0]))
    filled = {key: values[key] for key in tag.empty if not is_empty(values.get(key))}
    problems = check_values(declaration, type_name, {**tag.values, **filled, "id": filled.get("id", tag.id)})
    if problems:
        return problems[0]
    if not filled:
        return data if data is not None else b""
    original = data or b""
    lines = {key: tag_line(key, value, tag.newline).encode("utf-8") for key, value in filled.items()}
    if tag.state in ("missing", "no_head"):
        bom = original[: tag.head_end]
        head = f"---{tag.newline}".encode() + b"".join(lines.values()) + f"---{tag.newline}".encode()
        new = bom + head + original[tag.head_end :]
    else:
        edits = [(tag.spans[key], lines[key]) for key in filled if key in tag.spans]
        added = b"".join(lines[key] for key in filled if key not in tag.spans)
        edits.append(((tag.close_start, tag.close_start), added))
        new = original
        for (start, end), text in sorted(edits, key=lambda edit: edit[0], reverse=True):
            new = new[:start] + text + new[end:]
    after = read_tag(new, declaration, type_name)
    kept = {key: value for key, value in tag.values.items() if not is_empty(value)}
    if (
        after.state != "ok"
        or any(after.values.get(key) != value for key, value in {**kept, **filled}.items())
        or new[after.head_end :] != original[tag.head_end :]
    ):
        return Rejection("write_check")
    return new


def _cell(text: str) -> str:
    """目次の 1 列の値: 改行・制御文字を空白にまとめ、``|`` を全角にする。"""
    return " ".join(_LINE_BREAKS.sub(" ", text).split()).replace("|", "\uff5c")


def index_value(value: object) -> str | list[str]:
    """目次に書く形にそろえた値。改行・制御文字・続く空白は 1 つの空白に、``|`` は全角に、一覧の要素の中で空白と
    隣り合う ``/`` は全角にする。空の要素は落とす。

    ``parse_index_row`` が返すのはこの形で、``index_row`` → ``parse_index_row`` はこの形について恒等になる。
    """
    if isinstance(value, list):
        return [text for item in value if isinstance(item, str) and (text := _LIST_SLASH.sub("／", _cell(item)))]
    return _cell(value) if isinstance(value, str) else ""


def index_location(location: str) -> str:
    """目次に書く場所（行の形を壊す ``|``・改行・制御文字を ``U+FFFD`` に。空白はそのまま）。"""
    return _LINE_BREAKS.sub("\ufffd", location).replace("|", "\ufffd")


def _cut(text: str, size: int) -> str:
    room = max(size - len(TRUNCATED.encode()), 0)
    return text.encode()[:room].decode("utf-8", "ignore") + TRUNCATED


def index_row(
    tag_type: TagType,
    location: str,
    values: Mapping[str, object],
    extra: Sequence[tuple[str, object]] = (),
    *,
    limit: int = MAX_INDEX_LINE_BYTES,
) -> tuple[str, tuple[str, ...]]:
    """目次の 1 行と、切った列の名前（切らなければ空）。

    形は ``- {場所} | id: {ID} | {項目名}: {値} | … | {付加の列名}: {値}``。

    - 列は宣言の項目の順（``index_columns``）で、列名は項目の名前。値の無い項目は列ごと書かない
    - 一覧は ``LIST_JOIN`` でつなぐ。Link は指す先の ID
    - ``extra`` は型ごとのコードが付ける列（最新の印など）。宣言の項目の後ろに、渡した順で置く。値は文字列か一覧
    - 行が ``limit`` バイトを超えるときだけ、場所と ID 以外の列を値の長い順に切り、切った列の末尾に ``TRUNCATED``
      （印より短い列は切らない。短い列しか無ければ ``limit`` を超えたまま返る。宣言の上限の中では起きない大きさ）
    """
    tag_id = values.get("id")
    if not isinstance(tag_id, str) or prefix_of(tag_id) is None:
        raise ValueError("目次の行には ID が要ります")
    names = {item.name for item in tag_type.fields}
    clash = [name for name, _ in extra if name in names or not _TOP_KEY.fullmatch(f"{name}:")]
    if clash:
        raise ValueError(f"付加の列の名前が使えません: {clash}")

    def text(value: object) -> str:
        shaped = index_value(value)
        return LIST_JOIN.join(shaped) if isinstance(shaped, list) else shaped

    fixed = [f"- {index_location(location)}", f"id: {tag_id}"]
    columns = [
        (item.name, value)
        for item in index_columns(tag_type)
        if item.type != "id" and (value := text(values.get(item.name)))
    ]
    columns += [(name, value) for name, raw in extra if (value := text(raw))]

    def render() -> str:
        return " | ".join([*fixed, *(f"{name}: {value}" for name, value in columns)])

    line, cut = render(), []
    if len(line.encode()) <= limit:
        return line, ()
    for index in sorted(range(len(columns)), key=lambda i: (-len(columns[i][1].encode()), i)):
        excess = len(line.encode()) - limit
        if excess <= 0:
            break
        name, value = columns[index]
        if len(value.encode()) <= len(TRUNCATED.encode()):
            continue
        columns[index] = (name, _cut(value, len(value.encode()) - excess))
        cut.append(name)
        line = render()
    return line, tuple(cut)


@dataclass(frozen=True)
class IndexRow:
    """目次の 1 行を読んだ結果。``values`` は宣言の項目（一覧は分けた形）、``extra`` は付加の列（文字列のまま）。"""

    location: str
    id: str
    values: dict[str, str | list[str]]
    extra: dict[str, str]
    truncated: tuple[str, ...] = ()  # 印を付けて切った列の名前（値からは印を除いてある）


def parse_index_row(tag_type: TagType, line: str) -> IndexRow | None:
    """目次の 1 行（``index_row`` の形）を読む。形が違えば ``None``。

    切った列は印を除いた値を返し、名前を ``truncated`` に挙げる。宣言に無い列（最新の印など）は ``extra`` に入れ、
    宣言の項目の値を壊さない。一覧の項目は ``LIST_JOIN`` で分ける。
    """
    match = _INDEX_ROW.fullmatch(line.rstrip("\r\n"))
    if match is None:
        return None
    values: dict[str, str | list[str]] = {"id": match[2]}
    extra: dict[str, str] = {}
    truncated: list[str] = []
    for part in (match[3] or "").split(" | "):
        name, sep, value = part.partition(": ")
        if not sep:
            continue
        if value.endswith(TRUNCATED):
            value = value.removesuffix(TRUNCATED)
            truncated.append(name)
        item = tag_type.field(name)
        if item is None or item.type == "id":
            extra[name] = value
        elif item.type == "names":
            values[name] = [piece for piece in value.split(LIST_JOIN) if piece]
        else:
            values[name] = value
    return IndexRow(match[1], match[2], values, extra, tuple(truncated))
