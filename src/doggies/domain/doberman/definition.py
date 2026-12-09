"""信用しない入力の Markdown（frontmatter と本文）1 枚を読む規則と、拒否の理由の名前と説明（#3207・Issue #90）。

もとは案件ごとの整備定義 ``.doggies/doberman/definitions/{target}.md`` の解析だった。整備定義は Issue #90 で読まなく
なり、ここに残るのは、同じ規則で読むほかの入力のための部品だけ:

- ``read_document``: 大きさ・UTF-8・frontmatter の形・YAML（``BaseLoader``、エイリアスの拒否）・schema・本文の長さを
  この順に確かめる。``MAINTENANCE.md``（``maintenance.py``、#3393）とユースケースの定義（``usecase_index.py``、#3351）
  が使う
- 拒否の理由（``Rejection``）は名前（``reason``・jsonschema の ``keyword``・場所）だけで返し、値や本文は含めない。
  名前ごとの日本語の説明は ``describe`` が持つ
- ``Field``・``Definition`` は、作業の古い形の ``TAG.md``（``work_tag.py``。``work start`` が使う）と
  ``project_fields.py`` が使う形として残す

ファイルを読み書きしない純関数だけを持つ。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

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
