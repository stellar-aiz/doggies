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
from collections.abc import Mapping
from dataclasses import dataclass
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
    return any(unicodedata.category(char) == "Cc" or char in "  " for char in text)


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
    head = "\n".join(lines[1:end])
    try:
        if any(isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None) for event in yaml.parse(head)):
            return Rejection("yaml_alias")
        if _has_duplicate_key(yaml.compose(head, Loader=yaml.BaseLoader)):
            return Rejection("duplicate_key")
        meta = yaml.load(head, Loader=yaml.BaseLoader)
    except yaml.YAMLError:
        return Rejection("invalid_yaml")
    if not isinstance(meta, dict):
        return Rejection("not_mapping")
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
            location = str(key) if _LOCATION_KEY.fullmatch(str(key)) else None
            problems.append(Rejection("unknown_field", location=location))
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
