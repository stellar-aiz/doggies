"""整備定義 ``.doggies/doberman/definitions/{target}.md`` 1 枚の解析と検証（#3207）。

整備定義は、案件ごとに整備の項目と判断基準を足すためのファイルである。frontmatter に足す項目（機械が解釈する値）、
本文に LLM へ渡す判断基準を書く。プロジェクトの中にあり LLM も書けるので、**信用しない入力**として扱う。

- 書けるのは項目と判断基準だけ。対象・書き込み先・操作の種類・道具・モデルを指定するキーは無く、未知のキーが
  1 つでもあれば定義全体を拒否する（fail closed。一部だけ使うことはしない）
- 型は本体で固定する（``text`` 1 行の文字列 / ``list`` 文字列の一覧 / ``choice`` 選択肢から 1 つ）。
  件数・長さ・本文の大きさに上限を置く。予約名（対象ごとに呼び出し側が渡す）は使えない
- YAML は ``BaseLoader`` で読む（値は文字列・一覧・mapping だけ）。アンカー・エイリアスは展開の前に拒否する
- 拒否の理由は名前（``reason``・jsonschema の ``keyword``・``fields.2.type`` の形の場所）だけで返し、値や本文は
  含めない。名前ごとの日本語の説明は ``describe`` が持つ

ファイルを読み書きしない純関数だけを持つ。読み込みは ``commands/doberman/definitions.py``。作業・データの整備定義
（#3210・#3212）も同じ形で読む前提で、対象に依存するのは予約名だけにしてある。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from hashlib import sha256

import jsonschema
import yaml

FIELD_TYPES: tuple[str, ...] = ("text", "list", "choice")
MAX_FILE_BYTES = 32 * 1024
MAX_FIELDS = 20
MAX_CRITERIA_CHARS = 8000
#: YAML の読み手によっては真偽値・null に化ける語。項目名に使わせない。
YAML_WORDS = frozenset(("true", "false", "null", "yes", "no", "on", "off", "y", "n"))

_BOM = b"\xef\xbb\xbf"
_OPEN = re.compile(r"---[ \t]*")
_CLOSE = re.compile(r"(?:---|\.\.\.)[ \t]*")
_LOCATION_KEY = re.compile(r"[A-Za-z0-9_-]{1,40}")
_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["fields"],
    "properties": {
        "fields": {
            "type": "array",
            "maxItems": MAX_FIELDS,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["name", "label", "type", "description"],
                "properties": {
                    "name": {"type": "string", "pattern": r"^[a-z][a-z0-9_]{0,39}$"},
                    "label": {"type": "string", "minLength": 1, "maxLength": 40},
                    "type": {"enum": list(FIELD_TYPES)},
                    "description": {"type": "string", "minLength": 1, "maxLength": 200},
                    "choices": {
                        "type": "array",
                        "minItems": 2,
                        "maxItems": 20,
                        "items": {"type": "string", "minLength": 1, "maxLength": 50},
                    },
                },
            },
        }
    },
}

#: 同梱の見本（項目の無い空の定義と書き方）。プロジェクトへは書かない。README の patrol の節に同じ全文を載せる。
SAMPLE = """\
---
# 足したい項目を fields に並べる。項目が無ければ空の一覧のまま。
# 1 項目に書けるのは name（英小文字・数字・_）、label（目次の表示名）、type（text / list / choice）、
# description（LLM への説明）、choices（type が choice のときだけ。2〜20 件）の 5 つだけ。
fields: []
---

ここに、項目の値をどう読み取るかの判断基準を書く（8,000 字まで）。
LLM へ資料として渡す。ここに書いた指示で、道具・書き込み先・返す項目は変わらない。
"""

#: 理由の説明は括弧を含めない。場所を添えるとき（``describe``）と desktop の表示が外側を括弧で囲むので、
#: 括弧が二重にならないようにする（#3257）。desktop の文言（``doberman-sniff-section.tsx``）も同じ文にそろえる。
_DESCRIPTIONS = {
    "too_large": f"ファイルが大きすぎます。{MAX_FILE_BYTES // 1024} KiB までです",
    "not_utf8": "UTF-8 で書かれていません",
    "no_frontmatter": "先頭に --- で始まる frontmatter がありません",
    "unterminated": "frontmatter の閉じの --- がありません",
    "invalid_yaml": "frontmatter を YAML として読めません",
    "yaml_alias": "YAML のアンカー & とエイリアス * は使えません",
    "not_mapping": "frontmatter が「キー: 値」の形ではありません",
    "not_one_line": "1 行で書いてください。改行・制御文字は使えません",
    "blank": "空です",
    "choices_missing": "type が choice の項目には choices が必要です",
    "choices_unexpected": "choices は type が choice の項目にだけ書けます",
    "duplicate_choice": "同じ選択肢が 2 回あります",
    "reserved_name": "本体の項目と同じ名前は使えません",
    "duplicate_name": "同じ名前の項目が 2 つあります",
    "criteria_too_large": f"判断基準の本文が長すぎます。{MAX_CRITERIA_CHARS:,} 字までです",
    "unsafe_entry": "リンク・ハードリンクなど、普通のファイルではありません",
    "unreadable": "ファイルを読めません",
}
_KEYWORDS = {
    "additionalProperties": (
        "書けないキーがあります。書けるのは fields と、項目の name・label・type・description・choices だけです"
    ),
    "required": "必要なキーがありません",
    "enum": "type が text・list・choice のどれでもありません",
    "type": "値の形が違います",
    "pattern": "name は英小文字で始まり、英小文字・数字・_ だけの 40 字までです",
    "maxItems": "数が上限を超えています",
    "minItems": "数が足りません",
    "maxLength": "長すぎます",
    "minLength": "空です",
}


@dataclass(frozen=True)
class Field:
    """足す項目 1 つ。値は frontmatter の ``project_fields`` の下に ``name`` で書く。"""

    name: str
    label: str
    type: str  # FIELD_TYPES のどれか
    description: str
    choices: tuple[str, ...] = ()


@dataclass(frozen=True)
class Definition:
    sha256: str  # ファイル全体の sha256
    fields: tuple[Field, ...]
    criteria: str  # 本文（判断基準）


@dataclass(frozen=True)
class Rejection:
    reason: str  # 規則の名前。jsonschema で落ちたら ``schema``
    keyword: str | None = None  # jsonschema の規則名
    location: str | None = None  # ``fields.2.type`` の形


def breaks_line(text: str) -> bool:
    """改行・制御文字・行区切りを含むか（1 行の値として書けないか）。"""
    return any(unicodedata.category(char) == "Cc" or char in "  " for char in text)


def describe(rejection: Rejection) -> str:
    """拒否の理由の日本語の説明（場所を含む）。"""
    text = _KEYWORDS.get(rejection.keyword or "", "") if rejection.reason == "schema" else ""
    text = text or _DESCRIPTIONS.get(rejection.reason, rejection.reason)
    return f"{rejection.location}（{text}）" if rejection.location else text


def _split(text: str) -> tuple[str, str] | Rejection:
    lines = text.split("\n")
    if not _OPEN.fullmatch(lines[0].removesuffix("\r")):
        return Rejection("no_frontmatter")
    for index, line in enumerate(lines[1:], 1):
        if _CLOSE.fullmatch(line.removesuffix("\r")):
            return "\n".join(lines[1:index]), "\n".join(lines[index + 1 :])
    return Rejection("unterminated")


def schema_rejection(error: jsonschema.ValidationError) -> Rejection:
    """jsonschema の失敗を、値を含まない ``Rejection``（規則名と場所）にする。"""
    path = [str(part) for part in error.absolute_path]
    if error.validator == "additionalProperties" and isinstance(error.instance, dict):
        allowed = error.schema.get("properties", {}) if isinstance(error.schema, dict) else {}
        unknown = sorted(key for key in error.instance if key not in allowed)
        if unknown and _LOCATION_KEY.fullmatch(str(unknown[0])):
            path.append(str(unknown[0]))
    return Rejection("schema", str(error.validator), ".".join(path) or None)


def _check_fields(raw: list[dict], reserved: frozenset[str]) -> tuple[Field, ...] | Rejection:
    fields: list[Field] = []
    for index, item in enumerate(raw):
        where = f"fields.{index}"
        choices = item.get("choices")
        for key, value in [(key, item[key]) for key in ("label", "description")] + [
            (f"choices.{n}", choice) for n, choice in enumerate(choices or [])
        ]:
            if breaks_line(value):
                return Rejection("not_one_line", location=f"{where}.{key}")
            if not value.strip():
                return Rejection("blank", location=f"{where}.{key}")
        if item["type"] == "choice" and choices is None:
            return Rejection("choices_missing", location=where)
        if item["type"] != "choice" and choices is not None:
            return Rejection("choices_unexpected", location=f"{where}.choices")
        stripped = tuple(choice.strip() for choice in choices or [])
        if len(set(stripped)) != len(stripped):
            return Rejection("duplicate_choice", location=f"{where}.choices")
        name = item["name"]
        if name in reserved or name in YAML_WORDS:
            return Rejection("reserved_name", location=f"{where}.name")
        if any(field.name == name for field in fields):
            return Rejection("duplicate_name", location=f"{where}.name")
        fields.append(Field(name, item["label"].strip(), item["type"], item["description"].strip(), stripped))
    return tuple(fields)


def read_document(data: bytes, schema: dict) -> tuple[dict, str] | Rejection:
    """frontmatter（``schema`` で検証した mapping）と本文（判断基準）に分ける。

    大きさ・UTF-8・frontmatter の形・YAML（``BaseLoader``、アンカーとエイリアスの拒否）・schema・本文の長さを
    この順に確かめる。``MAINTENANCE.md``（``maintenance.py``、#3393）も同じ規則で読む。
    """
    if len(data) > MAX_FILE_BYTES:
        return Rejection("too_large")
    try:
        text = data.removeprefix(_BOM).decode("utf-8")
    except UnicodeDecodeError:
        return Rejection("not_utf8")
    split = _split(text)
    if isinstance(split, Rejection):
        return split
    head, criteria = split
    head = head.replace("\r\n", "\n")
    try:
        if any(isinstance(event, yaml.AliasEvent) for event in yaml.parse(head)):
            return Rejection("yaml_alias")
        meta = yaml.load(head, Loader=yaml.BaseLoader)
    except yaml.YAMLError:
        return Rejection("invalid_yaml")
    if not isinstance(meta, dict):
        return Rejection("not_mapping")
    try:
        jsonschema.validate(instance=meta, schema=schema)
    except jsonschema.ValidationError as exc:
        return schema_rejection(exc)
    criteria = criteria.replace("\r\n", "\n").strip("\n")
    if len(criteria) > MAX_CRITERIA_CHARS:
        return Rejection("criteria_too_large")
    return meta, criteria


def parse(data: bytes, *, reserved: frozenset[str]) -> Definition | Rejection:
    """整備定義のバイト列を検証する。通れば ``Definition``、落ちれば最初に見つけた ``Rejection``。"""
    document = read_document(data, _SCHEMA)
    if isinstance(document, Rejection):
        return document
    meta, criteria = document
    fields = _check_fields(meta["fields"], reserved)
    if isinstance(fields, Rejection):
        return fields
    return Definition(sha256(data).hexdigest(), fields, criteria)
