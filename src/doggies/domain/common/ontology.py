"""Ontology（Object Type・Property・Link Type の宣言）を読み、そこからタグの検査・LLM に聞く Property・目次の列を導く
（Issue #89）。

用語は ER モデルと OWL の一般的な意味で使う。

- **Object Type** — 物の種類（議事録・作業・データ・ルーチン）。ER モデルのエンティティ型、OWL のクラスに当たる。
  ``prefix`` を持つ型は ID を主キーに持つ（``utils/object_id.py`` が発行する ``{prefix}_{26 字}``）。ID は Property
  ではなく型の性質なので、``properties`` には書かない。タグの中のキーは ``id``
- **Property** — 値の項目（題名・日時・参加者・話題など）。ER モデルの属性、OWL のデータ型プロパティに当たる。
  値の形（``name``・``names``・``datetime``）・書き手・上限を持つ
- **Link Type** — ほかの Object を ID で指す関係（前の作業・使ったルーチン）。ER モデルの関連、OWL のオブジェクト
  プロパティに当たる。指す先は ID を持つ Object Type だけ。値の形を持たず、値は指す先の ID
- **型をまたいで共通の Property** — Ontology の上位（``shared_properties``）で 1 回だけ定義し、各型は名前で参照する
  （``shared: [topics]``）。話題が議事録・作業・データで同じ定義であることを、書式の構造で保証する
- **Object** — 1 つの物（議事録 1 件など）。クラスは作らず、値の組（キー → 値）で扱う。値の組を書き留める場所が
  タグ（議事録はファイルの先頭、作業とデータは ``TAG.md``）

同梱の Ontology は ``core/ontology.md``（``bundled_ontology``）。ユースケースの宣言（Issue #93）も同じ書式で読む
前提で、``prefix`` を持たない型（ID を振らない抽象の物）を書けるようにしてある。

書式は先頭の項目の塊（YAML）で、読み方は ``domain/doberman/definition.py`` の ``read_document`` と同じ方針に
そろえる。犬の名前を持つ domain をここから import しないので、読み方はこのモジュールが自分で持つ。

- YAML は ``BaseLoader`` で読む（値は文字列・一覧・mapping だけ。数の上限も文字列で読んで数にする）。
  アンカー・エイリアス・同じ mapping の中で重なったキーは、展開の前に拒否する（後の値で黙って上書きしない）
- 知らないキー・形の違う値・上限超えが 1 つでもあれば、全体を拒む（一部だけ使うことはしない）
- 拒否の理由は名前（``reason``・jsonschema の ``keyword``・``object_types.0.properties.2.type`` の形の場所）だけで
  返し、値や本文は含めない

値の得方（抜粋の作り方、管理用の値）・最新の印の付け方・LLM に渡す抜粋は型ごとのコードに残す。

ファイルを読むのは ``bundled_ontology`` だけで、ほかは純関数。既存のタグの読み書きと目次は Issue #90 以降で
これに寄せる。ここは使われる側だけを持つ。
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from datetime import datetime
from functools import cache

import jsonschema
import yaml

from doggies.assets import ONTOLOGY_PATH
from doggies.utils.object_id import PREFIX_PATTERN, prefix_of

#: Property の値の形。``name`` は 1 行の名前、``names`` は名前の一覧、``datetime`` は ISO 8601 の日付か日時。
VALUE_TYPES: tuple[str, ...] = ("name", "names", "datetime")
#: 書き手。``maker_or_maintenance`` は作った者が書き、空なら整備の LLM が埋める。``user`` は利用者に聞き、
#: 整備では埋めない。
WRITERS: tuple[str, ...] = ("machine", "maker", "maker_or_maintenance", "user")
#: タグの中で ID を書くキー（主キー。Property でも Link でもない）。
ID_KEY = "id"
MAX_FILE_BYTES = 32 * 1024
MAX_TYPES = 20
MAX_PROPERTIES = 20
MAX_LINKS = 20
#: YAML の読み手によっては真偽値・null に化ける語。Property と Link の名前に使わせない。
YAML_WORDS = frozenset(("true", "false", "null", "yes", "no", "on", "off", "y", "n"))

_BOM = b"\xef\xbb\xbf"
_OPEN = re.compile(r"---[ \t]*")
_CLOSE = re.compile(r"(?:---|\.\.\.)[ \t]*")
_NAME = r"^[a-z][a-z0-9_]{0,39}$"
_LOCATION_KEY = re.compile(r"[A-Za-z0-9_-]{1,40}")
#: 日時の書き方。日付だけ（``2026-12-09``）か、秒と時差は任意の日時
#: （``2026-12-09T10:30``・``2026-12-09T10:30:00+09:00``）。
_DATETIME = re.compile(r"\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:\d{2})?)?")
#: 値の形ごとに書く（書かないと拒む）上限。ほかの値の形に書いたら ``unexpected_key``。
_LIMIT_KEYS = {"max_items": ("names",), "max_chars": ("name", "names")}
#: 日時と Link は機械だけが書く。人と LLM に任せるのは名前と名前の一覧だけ。
_MACHINE_ONLY = ("datetime",)
_LIMIT = {"type": "string", "pattern": r"^[1-9][0-9]{0,3}$"}
_LABEL = {"type": "string", "minLength": 1, "maxLength": 40}
_PROPERTY = {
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
    },
}
_LINK = {
    "type": "object",
    "additionalProperties": False,
    "required": ["name", "label", "target", "writer"],
    "properties": {
        "name": {"type": "string", "pattern": _NAME},
        "label": _LABEL,
        "target": {"type": "string", "pattern": _NAME},
        "writer": {"enum": list(WRITERS)},
    },
}
_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["object_types"],
    "properties": {
        "shared_properties": {"type": "array", "maxItems": MAX_PROPERTIES, "items": _PROPERTY},
        "object_types": {
            "type": "array",
            "minItems": 1,
            "maxItems": MAX_TYPES,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["name", "label"],
                "properties": {
                    "name": {"type": "string", "pattern": _NAME},
                    "label": _LABEL,
                    "prefix": {"type": "string", "pattern": f"^{PREFIX_PATTERN}$"},
                    "properties": {"type": "array", "maxItems": MAX_PROPERTIES, "items": _PROPERTY},
                    "shared": {
                        "type": "array",
                        "maxItems": MAX_PROPERTIES,
                        "items": {"type": "string", "pattern": _NAME},
                    },
                    "links": {"type": "array", "maxItems": MAX_LINKS, "items": _LINK},
                },
            },
        },
    },
}


@dataclass(frozen=True)
class Property:
    """値の項目 1 つ。上限は値の形が ``names``（件数と 1 件の字数）と ``name``（字数）のときだけ持つ。"""

    name: str
    label: str
    type: str  # VALUE_TYPES のどれか
    writer: str  # WRITERS のどれか
    max_items: int | None = None
    max_chars: int | None = None


@dataclass(frozen=True)
class LinkType:
    """ほかの Object を ID で指す関係 1 つ。値は ``target`` の型の ID。書き手は機械だけ。"""

    name: str
    label: str
    target: str  # 指す先の Object Type の名前（ID を持つ型）
    writer: str


@dataclass(frozen=True)
class ObjectType:
    """物の種類 1 つ。``properties`` は型の Property のあとに、参照した型をまたいで共通の Property を並べたもの。"""

    name: str
    label: str
    prefix: str | None  # ID（主キー）の接頭辞（``_`` を除く）。ID を持たない型は None
    properties: tuple[Property, ...]
    links: tuple[LinkType, ...] = ()

    # ``keys`` は ``property`` メソッドより前に置く（後に置くと、組み込みの ``property`` が隠れる）。
    @property
    def keys(self) -> tuple[str, ...]:
        """タグに書けるキー（書く順）: ID（主キーを持つ型だけ）、Property、Link。"""
        head = (ID_KEY,) if self.prefix else ()
        return (*head, *(item.name for item in self.properties), *(item.name for item in self.links))

    def property(self, name: str) -> Property | None:
        return next((item for item in self.properties if item.name == name), None)

    def link(self, name: str) -> LinkType | None:
        return next((item for item in self.links if item.name == name), None)


@dataclass(frozen=True)
class Ontology:
    object_types: tuple[ObjectType, ...]
    shared_properties: tuple[Property, ...] = ()  # 型をまたいで共通の Property

    def object_type(self, name: str) -> ObjectType | None:
        return next((item for item in self.object_types if item.name == name), None)

    def type_for_id(self, text: str) -> ObjectType | None:
        """ID の接頭辞から Object Type を得る。形が違う・知らない接頭辞なら ``None``。接頭辞のほかに意味を読まない。"""
        prefix = prefix_of(text)
        return next((item for item in self.object_types if prefix and item.prefix == prefix), None)


@dataclass(frozen=True)
class Rejection:
    reason: str  # 規則の名前。jsonschema で落ちたら ``schema``
    keyword: str | None = None  # jsonschema の規則名
    location: str | None = None  # ``object_types.0.properties.2.type`` や ``topics.5`` の形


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


def _load_mapping(head: str) -> dict | Rejection:
    """先頭の塊の中身（``---`` の間）を ``BaseLoader`` で mapping として読む。Ontology とタグで同じ規則。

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


def _name(raw: dict, where: str) -> Rejection | None:
    """Property と Link の名前の予約語（YAML の語と、主キーの ``id``）。"""
    if raw["name"] in YAML_WORDS or raw["name"] == ID_KEY:
        return Rejection("reserved_name", location=f"{where}.name")
    return None


def _build_property(item: dict, where: str) -> Property | Rejection:
    label = _label(item, where)
    if isinstance(label, Rejection):
        return label
    if reserved := _name(item, where):
        return reserved
    value_type, writer = item["type"], item["writer"]
    for key, types in _LIMIT_KEYS.items():
        if value_type in types and key not in item:
            return Rejection("limit_missing", location=f"{where}.{key}")
        if value_type not in types and key in item:
            return Rejection("unexpected_key", location=f"{where}.{key}")
    if value_type in _MACHINE_ONLY and writer != "machine":
        return Rejection("machine_only", location=f"{where}.writer")
    max_items, max_chars = item.get("max_items"), item.get("max_chars")
    return Property(
        name=item["name"],
        label=label,
        type=value_type,
        writer=writer,
        max_items=int(max_items) if max_items else None,
        max_chars=int(max_chars) if max_chars else None,
    )


def _build_link(item: dict, where: str) -> LinkType | Rejection:
    label = _label(item, where)
    if isinstance(label, Rejection):
        return label
    if reserved := _name(item, where):
        return reserved
    # Link の値は ID。ID は機械だけが発行し、LLM には書かせない。
    if item["writer"] != "machine":
        return Rejection("machine_only", location=f"{where}.writer")
    return LinkType(item["name"], label, item["target"], item["writer"])


def _build_properties(raw: list, where: str) -> list[Property] | Rejection:
    built: list[Property] = []
    for index, item in enumerate(raw):
        prop = _build_property(item, f"{where}.{index}")
        if isinstance(prop, Rejection):
            return prop
        if any(other.name == prop.name for other in built):
            return Rejection("duplicate_name", location=f"{where}.{index}.name")
        built.append(prop)
    return built


def _resolve_shared(raw: list, where: str, own: list[Property], shared: list[Property]) -> list[Property] | Rejection:
    """型が参照する、型をまたいで共通の Property（Ontology の上位の定義そのもの）。"""
    resolved: list[Property] = []
    names = {item.name for item in own}
    for index, name in enumerate(raw):
        common = next((item for item in shared if item.name == name), None)
        if common is None:
            return Rejection("unknown_shared", location=f"{where}.{index}")
        if name in names:
            return Rejection("duplicate_name", location=f"{where}.{index}")
        resolved.append(common)
        names.add(name)
    return resolved


def _build_links(raw: list, where: str, taken: set[str]) -> list[LinkType] | Rejection:
    links: list[LinkType] = []
    for index, item in enumerate(raw):
        link = _build_link(item, f"{where}.{index}")
        if isinstance(link, Rejection):
            return link
        if link.name in taken or any(other.name == link.name for other in links):
            return Rejection("duplicate_name", location=f"{where}.{index}.name")
        links.append(link)
    return links


def _build_type(raw: dict, where: str, earlier: list[ObjectType], shared: list[Property]) -> ObjectType | Rejection:
    label = _label(raw, where)
    if isinstance(label, Rejection):
        return label
    if any(item.name == raw["name"] for item in earlier):
        return Rejection("duplicate_name", location=f"{where}.name")
    prefix = raw.get("prefix")
    if prefix is not None and any(item.prefix == prefix for item in earlier):
        return Rejection("duplicate_prefix", location=f"{where}.prefix")
    own = _build_properties(raw.get("properties", []), f"{where}.properties")
    if isinstance(own, Rejection):
        return own
    common = _resolve_shared(raw.get("shared", []), f"{where}.shared", own, shared)
    if isinstance(common, Rejection):
        return common
    properties = (*own, *common)
    links = _build_links(raw.get("links", []), f"{where}.links", {item.name for item in properties})
    if isinstance(links, Rejection):
        return links
    if not properties and not links:
        return Rejection("no_property", location=where)
    return ObjectType(raw["name"], label, prefix, properties, tuple(links))


def parse_ontology(data: bytes) -> Ontology | Rejection:
    """Ontology のバイト列を読む。通れば ``Ontology``、落ちれば最初に見つけた ``Rejection``（全体を拒む）。"""
    meta = _read_head(data)
    if isinstance(meta, Rejection):
        return meta
    shared = _build_properties(meta.get("shared_properties", []), "shared_properties")
    if isinstance(shared, Rejection):
        return shared
    types: list[ObjectType] = []
    for index, raw in enumerate(meta["object_types"]):
        object_type = _build_type(raw, f"object_types.{index}", types, shared)
        if isinstance(object_type, Rejection):
            return object_type
        types.append(object_type)
    # Link の先は、Ontology の中の ID を持つ型だけ（前にも後ろにも書ける）。
    with_id = {item.name for item in types if item.prefix}
    for type_index, object_type in enumerate(types):
        for link_index, link in enumerate(object_type.links):
            if link.target not in with_id:
                return Rejection("unknown_target", location=f"object_types.{type_index}.links.{link_index}.target")
    return Ontology(tuple(types), tuple(shared))


@cache
def bundled_ontology() -> Ontology:
    """同梱の Ontology（議事録・作業・データ・ルーチン）。同梱物が壊れていたら ``ValueError``。"""
    ontology = parse_ontology(ONTOLOGY_PATH.read_bytes())
    if isinstance(ontology, Rejection):
        raise ValueError(f"同梱の Ontology {ONTOLOGY_PATH} を読めません: {ontology}")
    return ontology


def _key_location(key: str) -> str | None:
    """理由に添える場所としてのキー。名前の形でないキー（値が混ざりうる）は添えない。"""
    return key if _LOCATION_KEY.fullmatch(key) else None


def _check_text(prop: Property, item: object, at: str) -> Rejection | None:
    if not isinstance(item, str):
        return Rejection("not_text", location=at)
    if _breaks_line(item):
        return Rejection("not_one_line", location=at)
    if not item.strip():
        return Rejection("blank", location=at)
    if prop.max_chars is not None and len(item) > prop.max_chars:
        return Rejection("too_long", location=at)
    return None


def _check_id(ontology: Ontology, value: object, expected: str, reason: str, where: str) -> Rejection | None:
    """ID の形と、接頭辞が ``expected`` の型か（主キーなら自分の型、Link なら指す先の型）。"""
    if not isinstance(value, str) or prefix_of(value) is None:
        return Rejection("bad_id", location=where)
    owner = ontology.type_for_id(value)
    if owner is None or owner.name != expected:
        return Rejection(reason, location=where)
    return None


def _check_property(prop: Property, value: object) -> Rejection | None:
    where = prop.name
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


def check_properties(ontology: Ontology, type_name: str, values: Mapping[str, object]) -> tuple[Rejection, ...]:
    """Object の値の組（キー → 値。ID・Property・Link）を Ontology に当てる。合えば空、合わなければ理由をすべて返す。

    値は YAML の ``BaseLoader`` で読んだ形（文字列・文字列の一覧・空）を受ける。空は ``None``・空文字・空の一覧で、
    「不明」を意味する（``BaseLoader`` は ``null`` を文字列のまま返すので、空にするなら値を書かない）。
    ID を持つ型では ID が必須で、Property と Link は欠けても空でもよい。
    """
    object_type = ontology.object_type(type_name)
    if object_type is None:
        return (Rejection("unknown_type"),)
    problems: list[Rejection | None] = []
    keys = object_type.keys
    for key in values:
        if str(key) not in keys:
            problems.append(Rejection("unknown_key", location=_key_location(str(key))))
    if object_type.prefix:
        if is_empty(values.get(ID_KEY)):
            problems.append(Rejection("missing_id", location=ID_KEY))
        else:
            problems.append(_check_id(ontology, values[ID_KEY], object_type.name, "id_type_mismatch", ID_KEY))
    for prop in object_type.properties:
        if not is_empty(value := values.get(prop.name)):
            problems.append(_check_property(prop, value))
    for link in object_type.links:
        if not is_empty(value := values.get(link.name)):
            problems.append(_check_id(ontology, value, link.target, "link_type_mismatch", link.name))
    return tuple(problem for problem in problems if problem is not None)


def llm_properties(object_type: ObjectType) -> tuple[Property, ...]:
    """整備の LLM に聞く Property（書き手が ``maker_or_maintenance`` のものだけ。型の順）。"""
    return tuple(item for item in object_type.properties if item.writer == "maker_or_maintenance")


def llm_output_schema(object_type: ObjectType) -> dict:
    """``llm_properties`` の値を返させる出力の形（JSON Schema）。全項目を必須にし、ほかのキーは許さない。

    分からないときは空の一覧を返させる（空は「不明」）。説明には Property の表示名を載せる。判断基準は stage の本文に
    書く。
    """
    schemas: dict[str, dict] = {}
    for prop in llm_properties(object_type):
        text: dict = {"type": "string", "minLength": 1}
        if prop.max_chars is not None:
            text["maxLength"] = prop.max_chars
        if prop.type == "names":
            schema: dict = {"type": "array", "items": text}
            if prop.max_items is not None:
                schema["maxItems"] = prop.max_items
        else:
            schema = text
        schemas[prop.name] = {**schema, "description": prop.label}
    return {"type": "object", "additionalProperties": False, "required": list(schemas), "properties": schemas}


def index_properties(object_type: ObjectType) -> tuple[Property, ...]:
    """目次の列に載せる Property（型の順）。

    Link は Property ではないので含めない。目次の行（``index_row``）は、場所・ID・この Property のあとに Link の列
    （値は指す先の ID）を置く。
    """
    return object_type.properties


# ---------------------------------------------------------------------------
# タグ（Object の ID・Property・Link を書き留める場所）の読み書きと、目次の 1 行
#
# タグの置き場（議事録はファイルの先頭、作業・データは ``TAG.md``）・最新の印の付け方・LLM に渡す抜粋・管理用の値は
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
    """タグの値が空（「不明」）か。``None``（キーだけ）・空文字・空の一覧。

    ``BaseLoader`` が返す文字列 ``"null"`` は空ではない。
    """
    return value is None or value == "" or value == []


@dataclass(frozen=True)
class TagFile:
    """タグのファイル 1 つを読んだ結果。位置はすべて ``data`` の中のバイト位置（BOM を含む）。

    ``state``:

    - ``missing`` — ファイルが無い（``data`` が ``None``）
    - ``no_head`` — 先頭の塊が無い（1 行目が ``---`` でない）。議事録なら本文の前に札を足せる
    - ``rejected`` — 先頭の塊はあるが、読めないか Ontology に合わない（``problems`` に理由。値は含めない）。書き換えない
    - ``ok`` — Ontology に合う。``empty`` のキー（無いか空）は埋められる。ID もキーが無いか空なら埋める対象
    """

    state: str
    values: dict = dataclass_field(default_factory=dict)  # 先頭の塊の値（BaseLoader）
    problems: tuple[Rejection, ...] = ()
    empty: tuple[str, ...] = ()  # 型のキー（ID・Property・Link）のうち、無いか空のもの（``ObjectType.keys`` の順）
    spans: dict[str, tuple[int, int]] = dataclass_field(default_factory=dict)  # キー → その行々の (始まり, 終わり)
    head_end: int = 0  # 先頭の塊の終わり（閉じの行の改行の直後）。塊が無ければ BOM の直後
    close_start: int = 0  # 閉じの行の始まり。塊が無ければ BOM の直後
    newline: str = "\n"  # ファイルの改行（最初の行の改行に合わせる）
    bom: bool = False

    @property
    def id(self) -> str | None:
        value = self.values.get(ID_KEY)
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


def read_tag(data: bytes | None, ontology: Ontology, type_name: str) -> TagFile:
    """タグのファイル（無ければ ``None``）を読む。

    先頭の塊の YAML の読み方は Ontology と同じ（``BaseLoader``、アンカー・重複キーを拒む）。値は ``check_properties``
    で Ontology に当て、ID が無いか空なことだけは合わない理由にしない（埋める対象として ``empty`` に入れる）。
    """
    object_type = ontology.object_type(type_name)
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
    lines = _frontmatter_lines(text)
    if lines is None:
        if _OPEN.fullmatch(first.removesuffix("\r")):
            # ``---`` で始まるが先頭の塊として読めない（閉じが無い・mapping の形でない）。
            return TagFile("rejected", problems=(Rejection("invalid_frontmatter"),), bom=bom)
        return TagFile("no_head", empty=object_type.keys, head_end=offset, close_start=offset, newline=newline, bom=bom)

    def at(char: int) -> int:
        return offset + len(text[:char].encode("utf-8"))

    values = _load_mapping("\n".join(line for _, _, line in lines[1:-1]))
    if isinstance(values, Rejection):
        return TagFile("rejected", problems=(values,), bom=bom)
    problems = tuple(item for item in check_properties(ontology, type_name, values) if item.reason != "missing_id")
    spans = {key: (at(start), at(end)) for key, (start, end) in _spans(lines).items()}
    empty = tuple(key for key in object_type.keys if is_empty(values.get(key)))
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
    """タグの 1 キーの行。値は JSON で書く（JSON は YAML の部分集合なので ``BaseLoader`` で同じ値に読み戻せる）。

    文字列は必ず ``"…"`` で囲み、一覧は ``["a", "b"]`` の 1 行にする。``:``・``#``・先頭の ``-`` などを含む名前でも
    YAML の解釈で値が変わらず、1 キーが必ず 1 行になる。
    """
    return f"{name}: {json.dumps(value, ensure_ascii=False)}{newline}"


def write_tag(
    data: bytes | None, ontology: Ontology, type_name: str, values: Mapping[str, object]
) -> bytes | Rejection:
    """タグを書いたバイト列。書けなければ理由（値は含めない）。

    - タグが無い（``missing``・``no_head``）: ``values`` のうち値のあるキーを ``ObjectType.keys`` の順（ID・Property・
      Link）に書いた先頭の塊を、本文の前に置く
    - タグがある（``ok``）: 無いか空のキー（``empty``）のうち、``values`` に値のあるものだけを書く。空のキーの
      行々は置き換え、無いキーは閉じの行の直前に足す。値のあるキー（ID を含む）は ``values`` に何があっても変えない
    - Ontology に合わないタグ（``rejected``）は書かない

    本文・ほかの行・改行・BOM のバイト列は変えない。書いた結果を ``read_tag`` で読み戻し、Ontology に合うこと・値の
    あったキーが同じこと・本文が同じことを確かめる。埋めるものが無ければ ``data`` をそのまま返す。
    """
    tag = read_tag(data, ontology, type_name)
    if tag.state == "rejected":
        return tag.problems[0]
    object_type = ontology.object_type(type_name)
    assert object_type is not None  # 知らない型は read_tag が rejected にする
    unknown = [key for key in values if key not in object_type.keys]
    if unknown:
        return Rejection("unknown_key", location=_key_location(unknown[0]))
    filled = {key: values[key] for key in tag.empty if not is_empty(values.get(key))}
    problems = check_properties(ontology, type_name, {**tag.values, **filled, ID_KEY: filled.get(ID_KEY, tag.id)})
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
    after = read_tag(new, ontology, type_name)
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
    object_type: ObjectType,
    location: str,
    values: Mapping[str, object],
    extra: Sequence[tuple[str, object]] = (),
    *,
    limit: int = MAX_INDEX_LINE_BYTES,
) -> tuple[str, tuple[str, ...]]:
    """目次の 1 行と、切った列の名前（切らなければ空）。

    形は ``- {場所} | id: {ID} | {Property 名}: {値} | … | {Link 名}: {指す先の ID} | … | {付加の列名}: {値}``。

    - 列は ``index_properties`` の順、続けて Link の順。列名は Property・Link の名前（タグのキーと同じ）。値の無い
      列は書かない
    - 一覧は ``LIST_JOIN`` でつなぐ
    - ``extra`` は型ごとのコードが付ける列（最新の印など）。Link の後ろに、渡した順で置く。値は文字列か一覧
    - 行が ``limit`` バイトを超えるときだけ、場所と ID 以外の列を値の長い順に切り、切った列の末尾に ``TRUNCATED``
      （印より短い列は切らない。短い列しか無ければ ``limit`` を超えたまま返る。Ontology の上限の中では起きない大きさ）
    """
    object_id = values.get(ID_KEY)
    if not isinstance(object_id, str) or prefix_of(object_id) is None:
        raise ValueError("目次の行には ID が要ります")
    clash = [name for name, _ in extra if name in object_type.keys or not _TOP_KEY.fullmatch(f"{name}:")]
    if clash:
        raise ValueError(f"付加の列の名前が使えません: {clash}")

    def text(value: object) -> str:
        shaped = index_value(value)
        return LIST_JOIN.join(shaped) if isinstance(shaped, list) else shaped

    fixed = [f"- {index_location(location)}", f"{ID_KEY}: {object_id}"]
    names = [item.name for item in index_properties(object_type)] + [item.name for item in object_type.links]
    columns = [(name, value) for name in names if (value := text(values.get(name)))]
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
    """目次の 1 行を読んだ結果。

    ``values`` は ID・Property（一覧は分けた形）・Link、``extra`` は付加の列（文字列のまま）。
    """

    location: str
    id: str
    values: dict[str, str | list[str]]
    extra: dict[str, str]
    truncated: tuple[str, ...] = ()  # 印を付けて切った列の名前（値からは印を除いてある）


def parse_index_row(object_type: ObjectType, line: str) -> IndexRow | None:
    """目次の 1 行（``index_row`` の形）を読む。形が違えば ``None``。

    切った列は印を除いた値を返し、名前を ``truncated`` に挙げる。型のキーでない列（最新の印など）は ``extra`` に入れ、
    Property と Link の値を壊さない。一覧の Property は ``LIST_JOIN`` で分ける。
    """
    match = _INDEX_ROW.fullmatch(line.rstrip("\r\n"))
    if match is None:
        return None
    values: dict[str, str | list[str]] = {ID_KEY: match[2]}
    extra: dict[str, str] = {}
    truncated: list[str] = []
    for part in (match[3] or "").split(" | "):
        name, sep, value = part.partition(": ")
        if not sep:
            continue
        if value.endswith(TRUNCATED):
            value = value.removesuffix(TRUNCATED)
            truncated.append(name)
        prop = object_type.property(name)
        if prop is not None and prop.type == "names":
            values[name] = [piece for piece in value.split(LIST_JOIN) if piece]
        elif prop is not None or object_type.link(name) is not None:
            values[name] = value
        else:
            extra[name] = value
    return IndexRow(match[1], match[2], values, extra, tuple(truncated))
