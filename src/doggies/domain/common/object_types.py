"""型の定義（Object の型と Property）を読み、Object の値の組を検査する（Issue #89）。

言葉の使い分け:

- **Object** — 案件にある物 1 件（議事録 1 つ、作業 1 つ、データ 1 つ、ルーチン 1 つ）。すべて ID を持つ
- **タグ** — Object 1 件の値の正本。読み書きは ``domain/common/tags.py``
- **目次** — 案件にある Object の一覧。型ごとの ``ALL_INDEX.md`` で、タグを集めて作り直す写し。置き場と 1 行の形は
  ``domain/common/index.py``
- **型の定義** — Object の型ごとの表示名と Property（名前・表示名・値の形・上限）。設定であり、Object の一覧ではない。
  同梱は ``core/object_types.yaml``（``bundled_object_types``）。ここはこの読み方と、値の組の検査と、タグと目次が
  共有する小さな読み書きの規則（YAML の読み方・1 行の JSON）だけを持つ。``tags.py`` と ``index.py`` はここだけに
  依存し、互いに import しない

用語は ER モデルの一般的な意味で使う。型はエンティティ型、Property は属性、ID は主キー。値の形 ``id`` の Property
（前の作業など）は、ほかの Object の主キーを指す外部キーに当たる。

- ID は ``{型の名前}_{26 字}``（``utils/object_id.py``）。型の名前から ID の前の部分が決まるので、型の名前は変えない。
  タグのキーは ``id`` で、型の定義には書かない
- 誰が値を書くか（機械・作った者・整備の LLM・利用者）は型の定義に書かない。各犬のコードが持ち、整備の LLM に
  聞く Property は呼ぶ側が ``llm_output_schema`` に渡す

読み方は ``domain/doberman/definition.py`` の ``read_document`` と同じ方針にそろえる（犬の名前を持つ domain を
ここから import しないので、読み方はこのモジュールが自分で持つ）。

- YAML は ``BaseLoader`` で読む（値は文字列・一覧・mapping だけ。数の上限も文字列で読んで数にする）。
  アンカー・エイリアス・同じ mapping の中で重なったキーは、展開の前に拒否する（後の値で黙って上書きしない）
- 知らないキー・形の違う値・上限超えが 1 つでもあれば、全体を拒む（一部だけ使うことはしない）
- 拒否の理由は名前（``reason``・jsonschema の ``keyword``・``work.properties.2.type`` の形の場所）だけで返し、
  値や本文は含めない

ファイルを読むのは ``bundled_object_types`` だけで、ほかは純関数。
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from functools import cache

import jsonschema
import yaml

from doggies.assets import OBJECT_TYPES_PATH
from doggies.utils.object_id import PREFIX_PATTERN, prefix_of

#: Property の値の形。``name`` は 1 行の名前、``names`` は名前の一覧、``datetime`` は ISO 8601 の日付か日時、
#: ``id`` はほかの Object の ID（``target`` の型）。
VALUE_TYPES: tuple[str, ...] = ("name", "names", "datetime", "id")
#: タグをフォルダの中に置くファイルの名前。型の定義の ``tag`` がこれなら、タグはそのファイルにある。
TAG_NAME = "TAG.md"
#: 型の定義の ``tag``（タグの置き場）。``head`` は Object のファイルの先頭の塊（議事録）。
TAG_PLACES: tuple[str, ...] = ("head", TAG_NAME)
#: タグの中で Object の ID を書くキー。型の定義には書かない。
ID_KEY = "id"
#: 目次の行で Object の今の場所を書くキー。Property の名前に使わせない。
PATH_KEY = "path"
MAX_FILE_BYTES = 32 * 1024
MAX_TYPES = 20
MAX_PROPERTIES = 20
#: YAML の読み手によっては真偽値・null に化ける語。Property の名前に使わせない。
YAML_WORDS = frozenset(("true", "false", "null", "yes", "no", "on", "off", "y", "n"))

#: UTF-8 の BOM。型の定義とタグのファイルで同じように扱う。
BOM = b"\xef\xbb\xbf"
_NAME = r"^[a-z][a-z0-9_]{0,39}$"
_TYPE_NAME = f"^{PREFIX_PATTERN}$"
_LOCATION_KEY = re.compile(r"[A-Za-z0-9_-]{1,40}")
#: JSON の 1 行のまま残すと、YAML の読み手が改行と見なすか読めない文字。``\uXXXX`` に書き換える。
_YAML_UNSAFE = re.compile(r"[\x7f-\x9f\u2028\u2029\ud800-\udfff\ufeff\ufffe\uffff]")
#: 日時の書き方。日付だけ（``2026-12-09``）か、秒と時差は任意の日時
#: （``2026-12-09T10:30``・``2026-12-09T10:30:00+09:00``）。
_DATETIME = re.compile(r"\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:\d{2})?)?")
#: 値の形ごとに書く（書かないと拒む）キー。ほかの値の形に書いたら ``unexpected_key``。
_TYPE_KEYS = {"max_items": ("names",), "max_chars": ("name", "names"), "target": ("id",)}
_LIMIT = {"type": "string", "pattern": r"^[1-9][0-9]{0,3}$"}
_LABEL = {"type": "string", "minLength": 1, "maxLength": 40}
_SCHEMA = {
    "type": "object",
    "minProperties": 1,
    "maxProperties": MAX_TYPES,
    "propertyNames": {"pattern": _TYPE_NAME},
    "additionalProperties": {
        "type": "object",
        "additionalProperties": False,
        "required": ["label", "tag", "properties"],
        "properties": {
            "label": _LABEL,
            "tag": {"enum": list(TAG_PLACES)},
            "properties": {
                "type": "array",
                "minItems": 1,
                "maxItems": MAX_PROPERTIES,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["name", "label", "type"],
                    "properties": {
                        "name": {"type": "string", "pattern": _NAME},
                        "label": _LABEL,
                        "type": {"enum": list(VALUE_TYPES)},
                        "max_items": _LIMIT,
                        "max_chars": _LIMIT,
                        "target": {"type": "string", "pattern": _TYPE_NAME},
                    },
                },
            },
        },
    },
}


@dataclass(frozen=True)
class Property:
    """Object の値の項目 1 つ。上限は ``names``（件数と 1 件の字数）と ``name``（字数）、指す先は ``id`` だけが持つ。"""

    name: str
    label: str
    type: str  # VALUE_TYPES のどれか
    max_items: int | None = None
    max_chars: int | None = None
    target: str | None = None  # 値の形が ``id`` のとき、指す先の型の名前


@dataclass(frozen=True)
class ObjectType:
    """Object の型 1 つ。名前は ID の前の部分でもある。"""

    name: str
    label: str
    properties: tuple[Property, ...]
    in_tag_file: bool = False  # タグを ``TAG.md`` に置くか（型の定義の ``tag``）。偽ならファイルの先頭の塊

    @property
    def keys(self) -> tuple[str, ...]:
        """タグに書けるキー（書く順）: ``id``、続けて Property の順。"""
        return (ID_KEY, *(item.name for item in self.properties))

    def property(self, name: str) -> Property | None:
        return next((item for item in self.properties if item.name == name), None)


@dataclass(frozen=True)
class ObjectTypes:
    """型の定義の全体（書いた順）。"""

    types: tuple[ObjectType, ...]

    def get(self, name: str) -> ObjectType | None:
        return next((item for item in self.types if item.name == name), None)

    def type_for_id(self, text: str) -> ObjectType | None:
        """ID の前の部分から型を得る。形が違う・知らない型なら ``None``。前の部分のほかに意味を読まない。"""
        prefix = prefix_of(text)
        return self.get(prefix) if prefix else None


@dataclass(frozen=True)
class Rejection:
    reason: str  # 規則の名前。jsonschema で落ちたら ``schema``
    keyword: str | None = None  # jsonschema の規則名
    location: str | None = None  # ``work.properties.2.type`` や ``topics.5`` の形


def is_empty(value: object) -> bool:
    """値が空（「不明」）か。``None``（キーだけ）・空文字・空の一覧。

    ``BaseLoader`` が返す文字列 ``"null"`` は空ではない。
    """
    return value is None or value == "" or value == []


def breaks_line(text: str) -> bool:
    """1 行の値を壊す文字（制御文字・行区切り・段落区切り）を含むか。"""
    return any(unicodedata.category(char) == "Cc" or char in "\u2028\u2029" for char in text)


def json_value(value: object) -> str:
    """値の 1 行の JSON（``ensure_ascii=False``）。タグの行と目次の行で同じ書き方。

    JSON は YAML の部分集合なので、YAML の読み手でも同じ値に読み戻せる。YAML の読み手が改行と見なすか読めない文字
    （``U+2028`` など）は ``\\uXXXX`` にする（JSON としても同じ値）。
    """
    text = json.dumps(value, ensure_ascii=False)
    return _YAML_UNSAFE.sub(lambda match: f"\\u{ord(match[0]):04x}", text)


def key_location(key: str) -> str | None:
    """理由に添える場所としてのキー。名前の形でないキー（値が混ざりうる）は添えない。"""
    return key if _LOCATION_KEY.fullmatch(key) else None


def _schema_rejection(error: jsonschema.ValidationError) -> Rejection:
    path = [str(part) for part in error.absolute_path]
    if error.validator == "additionalProperties" and isinstance(error.instance, dict):
        allowed = error.schema.get("properties", {}) if isinstance(error.schema, dict) else {}
        unknown = sorted(key for key in error.instance if key not in allowed)
        if unknown and (key := key_location(str(unknown[0]))):
            path.append(key)
    return Rejection("schema", str(error.validator), ".".join(path) or None)


def _has_duplicate_key(node: yaml.Node | None) -> bool:
    if isinstance(node, yaml.MappingNode):
        keys = [key.value for key, _ in node.value]
        return len(keys) != len(set(keys)) or any(_has_duplicate_key(value) for _, value in node.value)
    if isinstance(node, yaml.SequenceNode):
        return any(_has_duplicate_key(item) for item in node.value)
    return False


def load_mapping(text: str) -> dict | Rejection:
    """YAML を ``BaseLoader`` で mapping として読む。型の定義とタグで同じ規則。

    アンカー・エイリアス・同じ mapping の中で重なったキーは、展開の前に拒む（後の値で黙って上書きしない）。
    空は空の mapping。
    """
    try:
        if any(isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None) for event in yaml.parse(text)):
            return Rejection("yaml_alias")
        if _has_duplicate_key(yaml.compose(text, Loader=yaml.BaseLoader)):
            return Rejection("duplicate_key")
        meta = yaml.load(text, Loader=yaml.BaseLoader)
    except yaml.YAMLError:
        return Rejection("invalid_yaml")
    if meta is None:
        return {}
    return meta if isinstance(meta, dict) else Rejection("not_mapping")


def _build_property(item: dict, where: str) -> Property | Rejection:
    name, label, value_type = item["name"], item["label"], item["type"]
    if name in YAML_WORDS or name in (ID_KEY, PATH_KEY):
        return Rejection("reserved_name", location=f"{where}.name")
    if breaks_line(label) or not label.strip():
        return Rejection("bad_label", location=f"{where}.label")
    for key, types in _TYPE_KEYS.items():
        if value_type in types and key not in item:
            return Rejection("target_missing" if key == "target" else "limit_missing", location=f"{where}.{key}")
        if value_type not in types and key in item:
            return Rejection("unexpected_key", location=f"{where}.{key}")
    max_items, max_chars = item.get("max_items"), item.get("max_chars")
    return Property(
        name=name,
        label=label.strip(),
        type=value_type,
        max_items=int(max_items) if max_items else None,
        max_chars=int(max_chars) if max_chars else None,
        target=item.get("target"),
    )


def _build_type(name: str, raw: dict) -> ObjectType | Rejection:
    label = raw["label"]
    if breaks_line(label) or not label.strip():
        return Rejection("bad_label", location=f"{name}.label")
    properties: list[Property] = []
    for index, item in enumerate(raw["properties"]):
        prop = _build_property(item, f"{name}.properties.{index}")
        if isinstance(prop, Rejection):
            return prop
        if any(other.name == prop.name for other in properties):
            return Rejection("duplicate_name", location=f"{name}.properties.{index}.name")
        properties.append(prop)
    return ObjectType(name, label.strip(), tuple(properties), in_tag_file=raw["tag"] == TAG_NAME)


def parse_object_types(data: bytes) -> ObjectTypes | Rejection:
    """型の定義（YAML）のバイト列を読む。通れば ``ObjectTypes``、落ちれば最初に見つけた ``Rejection``（全体を拒む）。"""
    if len(data) > MAX_FILE_BYTES:
        return Rejection("too_large")
    try:
        text = data.removeprefix(BOM).decode("utf-8")
    except UnicodeDecodeError:
        return Rejection("not_utf8")
    meta = load_mapping(text)
    if isinstance(meta, Rejection):
        return meta
    try:
        jsonschema.validate(instance=meta, schema=_SCHEMA)
    except jsonschema.ValidationError as exc:
        return _schema_rejection(exc)
    types: list[ObjectType] = []
    for name, raw in meta.items():
        object_type = _build_type(name, raw)
        if isinstance(object_type, Rejection):
            return object_type
        types.append(object_type)
    # 値の形が id の Property は、定義の中の型を指す（前にも後ろにも書ける）。
    names = {item.name for item in types}
    for object_type in types:
        for index, prop in enumerate(object_type.properties):
            if prop.target is not None and prop.target not in names:
                return Rejection("unknown_target", location=f"{object_type.name}.properties.{index}.target")
    return ObjectTypes(tuple(types))


@cache
def bundled_object_types() -> ObjectTypes:
    """同梱の型の定義（議事録・作業・データ・ルーチン）。同梱物が壊れていたら ``ValueError``。"""
    types = parse_object_types(OBJECT_TYPES_PATH.read_bytes())
    if isinstance(types, Rejection):
        raise ValueError(f"同梱の型の定義 {OBJECT_TYPES_PATH} を読めません: {types}")
    return types


def _check_text(prop: Property, item: object, at: str) -> Rejection | None:
    if not isinstance(item, str):
        return Rejection("not_text", location=at)
    if breaks_line(item):
        return Rejection("not_one_line", location=at)
    if not item.strip():
        return Rejection("blank", location=at)
    if prop.max_chars is not None and len(item) > prop.max_chars:
        return Rejection("too_long", location=at)
    return None


def _check_id(types: ObjectTypes, value: object, expected: str, reason: str, where: str) -> Rejection | None:
    """ID の形と、前の部分が ``expected`` の型か（自分の ID なら自分の型、値の形 ``id`` なら指す先の型）。"""
    if not isinstance(value, str) or prefix_of(value) is None:
        return Rejection("bad_id", location=where)
    owner = types.type_for_id(value)
    if owner is None or owner.name != expected:
        return Rejection(reason, location=where)
    return None


def _check_property(types: ObjectTypes, prop: Property, value: object) -> Rejection | None:
    where = prop.name
    if prop.type == "id":
        assert prop.target is not None  # 読むときに必須にしてある
        return _check_id(types, value, prop.target, "target_type_mismatch", where)
    if prop.type == "datetime":
        if not isinstance(value, str) or not _DATETIME.fullmatch(value):
            return Rejection("not_datetime", location=where)
        try:
            datetime.fromisoformat(value)
        except ValueError:
            return Rejection("not_datetime", location=where)
        return None
    if prop.type == "name":
        return _check_text(prop, value, where)
    if not isinstance(value, list):
        return Rejection("not_list", location=where)
    if prop.max_items is not None and len(value) > prop.max_items:
        return Rejection("too_many", location=where)
    return next(
        (problem for index, item in enumerate(value) if (problem := _check_text(prop, item, f"{where}.{index}"))),
        None,
    )


def check_object(types: ObjectTypes, type_name: str, values: Mapping[str, object]) -> tuple[Rejection, ...]:
    """Object の値の組（キー → 値。``id`` と Property）を型の定義に当てる。合えば空、合わなければ理由をすべて返す。

    値は YAML の ``BaseLoader`` で読んだ形（文字列・文字列の一覧・空）を受ける。空は ``None``・空文字・空の一覧で、
    「不明」を意味する（``BaseLoader`` は ``null`` を文字列のまま返すので、空にするなら値を書かない）。
    ``id`` は必須で、自分の型の ID であること。Property は欠けても空でもよい。値の形 ``id`` の Property は、
    指す先の型の ID であること。
    """
    object_type = types.get(type_name)
    if object_type is None:
        return (Rejection("unknown_type"),)
    keys = object_type.keys
    problems: list[Rejection | None] = [
        Rejection("unknown_key", location=key_location(str(key))) for key in values if str(key) not in keys
    ]
    if is_empty(values.get(ID_KEY)):
        problems.append(Rejection("missing_id", location=ID_KEY))
    else:
        problems.append(_check_id(types, values[ID_KEY], object_type.name, "id_type_mismatch", ID_KEY))
    for prop in object_type.properties:
        if not is_empty(value := values.get(prop.name)):
            problems.append(_check_property(types, prop, value))
    return tuple(problem for problem in problems if problem is not None)


def llm_output_schema(object_type: ObjectType, property_names: Iterable[str]) -> dict:
    """LLM に値を返させる出力の形（JSON Schema）。どの Property を聞くかは呼ぶ側が渡す（型の定義は書き手を持たない）。

    聞けるのは値の形が ``name``・``names`` の Property だけ（日時と ID は機械が書く）。知らない名前やほかの値の形を
    渡したら ``ValueError``。全項目を必須にし、ほかのキーは許さない。分からないときは空（空文字か空の一覧）を返させる
    （空は「不明」）。説明には Property の表示名を載せる。判断基準は stage の本文に書く。
    """
    schemas: dict[str, dict] = {}
    for name in property_names:
        prop = object_type.property(name)
        if prop is None or prop.type not in ("name", "names"):
            raise ValueError(f"LLM に聞けない Property です: {object_type.name}.{name}")
        text: dict = {"type": "string"}
        if prop.max_chars is not None:
            text["maxLength"] = prop.max_chars
        if prop.type == "names":
            schema: dict = {"type": "array", "items": {**text, "minLength": 1}}
            if prop.max_items is not None:
                schema["maxItems"] = prop.max_items
        else:
            schema = text
        schemas[prop.name] = {**schema, "description": prop.label}
    return {"type": "object", "additionalProperties": False, "required": list(schemas), "properties": schemas}
