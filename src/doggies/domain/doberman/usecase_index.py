"""ユースケースの目次 ``.doggies/index/{usecase}_INDEX.md`` の定義・集め方・組み立て（LLM 不使用、#3351、Issue #93）。

ユースケースは、追いたい論点や施策のような、複数の議事録・作業・データにまたがる物の 1 ページである。定義
``.doggies/doberman/definitions/usecases/{usecase}.md`` に、何のための目次か（``description``）、抽象の型の表示名
（``type``。例: 論点）、物の一覧（``things``。名前 ``name`` と当てる言葉 ``match``）、犬への案内（本文）を書く。
定義は整備定義と同じく **信用しない入力** で、``definition.read_document`` で読み、知らないキー・形の違う値・上限を
超えたものは全体を拒む。拒む理由は名前だけで返す。古い形（``find`` の条件で行を集める）は ``legacy_find`` で拒む。

- 入力は 3 つの目次（議事録・作業・データの ``ALL_INDEX.md``）の行（``Candidate``）。読むのは呼ぶ側で、ここは行の
  値の話題（``topics``）だけを見る。タグは読まない
- 物の名前と当てる言葉を ``normalize``（NFKC・casefold・空白の整理）にかけ、行の話題の 1 つずつと **完全一致** で
  比べる。1 つの行が 2 つの物に当たれば両方の欄に載せる。機械がたどるのは 1 段（物 → 関連する物）だけ
- ページは、頭（読み方・物の一覧と件数）、物ごとの欄（型ごとに議事録・作業・データの順、各型の中は ``ALL_INDEX`` と
  同じ順＝日時の新しい順。最新の印は付けない）、最後に犬への案内（各行の頭に ``> `` を付けた引用）。欄の行は
  ``ALL_INDEX`` と同じ行で、行数に上限は無く 1 ファイルに全部載せる（#11）。抽象の物には ID を振らない

会話の道具（#3537）は、値から ``render_definition`` で定義のバイト列を作り、同じ ``parse`` に通してから書く。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from hashlib import sha256
from typing import NamedTuple

import jsonschema
import yaml

from doggies.domain.doberman import definition, index_page
from doggies.domain.doberman.definition import Rejection, breaks_line
from doggies.domain.doberman.index_page import MARK, is_generated
from doggies.domain.doberman.work_tag import ROUTINE_NAME


class Target(NamedTuple):
    label: str  # ページに書く型の名前
    index: str  # その型の ALL_INDEX の場所


#: 欄の中の型の並び（議事録・作業・データ。Issue #93）。
_TARGETS = {
    "minutes": Target("議事録", index_page.page_path("minutes")),
    "work": Target("作業", index_page.page_path("work")),
    "data": Target("データ", index_page.page_path("data")),
}
TARGETS: tuple[str, ...] = tuple(_TARGETS)
MAX_USECASES = 20
MAX_THINGS = 20
MAX_TERMS = 20
#: 物の名前・当てる言葉・型の表示名の字数（話題と同じ。``core/object_types.yaml``）。
MAX_TERM_CHARS = 50
MAX_DESCRIPTION_CHARS = 100
MAX_GUIDE_CHARS = 2000
#: 行を除いたページ（frontmatter・題・読み方・物の一覧と見出し・案内）の上限。定義の大きさの歯止め。
MAX_HEAD_BYTES = 16_000
#: 名前の決まり（ルーチンの名前と同じ）。
NAME = ROUTINE_NAME
#: 目次の名前（group 1 が名前）。``sniff`` が目次を並べ、``remove_orphans`` が定義の消えた目次を見分ける。
INDEX = re.compile(rf"({NAME.pattern})_INDEX\.md")
#: ``ALL_INDEX`` と紛れる名前（大小文字を問わない）。
_RESERVED = frozenset({"all"})
_SPACES = re.compile(r"\s+")
_GUIDE_BREAKS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f  ]")
_TERM = {"type": "string", "minLength": 1, "maxLength": MAX_TERM_CHARS}
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["description", "type", "things"],
    "properties": {
        "description": {"type": "string", "minLength": 1, "maxLength": MAX_DESCRIPTION_CHARS},
        "type": _TERM,
        "things": {
            "type": "array",
            "minItems": 1,
            "maxItems": MAX_THINGS,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["name"],
                "properties": {"name": _TERM, "match": {"type": "array", "maxItems": MAX_TERMS, "items": _TERM}},
            },
        },
    },
}
#: 古い形の定義のキー（Issue #93 の前。条件で行を集めていた）。
LEGACY_KEY = "find"
_ANY_MAPPING = {"type": "object"}


#: 拒否の理由の説明（整備定義と同じ理由は ``definition.describe`` の説明を使う）。括弧を含めない。
_DESCRIPTIONS = {
    "invalid_name": "名前に使えるのは半角の英数字と _・- の 64 字までで、先頭は英数字です",
    "reserved_name": "ALL は名前に使えません",
    "duplicate_name": "大文字と小文字だけが違う名前の定義がほかにあります",
    "too_many": f"定義は {MAX_USECASES} 個までです",
    "legacy_find": (
        "古い形の定義です。今は find の条件ではなく、type と things（物の名前と当てる言葉）で書きます。"
        "消すか、Doberman の会話で作り直してください"
    ),
    "duplicate_term": "1 つの物の名前と当てる言葉に同じ言葉が 2 回あります。全角と半角、大文字と小文字は区別しません",
    "duplicate_thing": "同じ名前の物が 2 つあります。全角と半角、大文字と小文字は区別しません",
    "guide_too_large": f"案内の本文が長すぎます。{MAX_GUIDE_CHARS:,} 字までです",
    "guide_control": "案内の本文に使えない制御文字があります",
    "head_too_large": "物と案内が多すぎて、目次の先頭に収まりません",
}
_KEYWORDS = {
    "additionalProperties": (
        "書けないキーがあります。書けるのは description・type・things と、物の name・match だけです"
    ),
}


@dataclass(frozen=True)
class Thing:
    name: str
    match: tuple[str, ...] = ()

    def words(self) -> frozenset[str]:
        """当てる言葉（名前を含む、``normalize`` した形）。"""
        return frozenset(normalize(word) for word in (self.name, *self.match))


@dataclass(frozen=True)
class Usecase:
    name: str
    sha256: str
    description: str
    type: str
    things: tuple[Thing, ...]
    guide: str


@dataclass(frozen=True)
class Candidate:
    """目次の 1 行。``line`` は ``ALL_INDEX`` と同じ行、``topics`` はその行の話題（書かれたまま）。"""

    target: str
    path: str
    line: str
    topics: tuple[str, ...]


def describe(rejection: Rejection) -> str:
    """拒否の理由の日本語の説明（場所を含む）。"""
    text = (
        _KEYWORDS.get(rejection.keyword or "") if rejection.reason == "schema" else _DESCRIPTIONS.get(rejection.reason)
    )
    if text is None:
        return definition.describe(rejection)
    return f"{rejection.location}（{text}）" if rejection.location else text


def normalize(text: str) -> str:
    """全角と半角・大文字と小文字を区別しない形（NFKC・casefold、空白の並びは 1 つの半角空白）。"""
    return _SPACES.sub(" ", unicodedata.normalize("NFKC", text).casefold()).strip()


def topics_of(values: dict) -> tuple[str, ...]:
    """目次の行の値の話題（文字列だけ）。"""
    value = values.get("topics")
    return tuple(item for item in value if isinstance(item, str) and item) if isinstance(value, list) else ()


def hits(usecase: Usecase, candidates: list[Candidate]) -> list[list[Candidate]]:
    """物ごとに、話題が物の名前か当てる言葉に完全一致する行（``candidates`` の順のまま）。並びは物の順。"""
    topics = [frozenset(normalize(topic) for topic in found.topics) for found in candidates]
    return [
        [found for found, own in zip(candidates, topics, strict=True) if own & thing.words()]
        for thing in usecase.things
    ]


def distinct(found_by_thing: list[list[Candidate]]) -> list[Candidate]:
    """2 つの欄に載った行を 1 つに数えた行（最初に出た順）。"""
    seen: dict[tuple[str, str], Candidate] = {}
    for found in found_by_thing:
        for item in found:
            seen.setdefault((item.target, item.path), item)
    return list(seen.values())


def screen(names: list[str]) -> list[tuple[str, Rejection | None]]:
    """定義の名前（ファイル名から ``.md`` を除いたもの）を決まった順に並べ、使えない名前に理由を付ける。

    使えない文字は ``invalid_name``、``ALL`` は ``reserved_name``、大小文字だけ違う名前は両方 ``duplicate_name``、
    残りを大小文字を問わない順に並べた ``MAX_USECASES`` 個目より後は ``too_many``。
    """
    ordered = sorted(names, key=lambda name: (name.casefold(), name))
    folded = [name.casefold() for name in ordered if NAME.fullmatch(name)]
    result: list[tuple[str, Rejection | None]] = []
    accepted = 0
    for name in ordered:
        if not NAME.fullmatch(name):
            result.append((name, Rejection("invalid_name")))
        elif name.casefold() in _RESERVED:
            result.append((name, Rejection("reserved_name")))
        elif folded.count(name.casefold()) > 1:
            result.append((name, Rejection("duplicate_name")))
        elif accepted >= MAX_USECASES:
            result.append((name, Rejection("too_many")))
        else:
            accepted += 1
            result.append((name, None))
    return result


def admit(names: list[str], name: str) -> Rejection | None:
    """定義 ``names`` のフォルダに ``name`` を足しても、``screen`` で ``name`` もほかの定義も拒まれないか（#3537）。

    足すと名前の並びで後ろの正しい定義が ``too_many`` になるときは、``name`` を ``too_many`` で拒む。
    """
    before = dict(screen(names))
    after = dict(screen(sorted(set(names) | {name})))
    if after[name] is not None:
        return after[name]
    if any(before[other] is None and after[other] is not None for other in before):
        return Rejection("too_many")
    return None


def _check_line(text: str, location: str) -> Rejection | None:
    if breaks_line(text):
        return Rejection("not_one_line", location=location)
    if not text.strip():
        return Rejection("blank", location=location)
    return None


def _check_terms(meta: dict) -> Rejection | None:
    for key in ("description", "type"):
        if rejection := _check_line(meta[key], key):
            return rejection
    names: set[str] = set()
    for index, item in enumerate(meta["things"]):
        where = f"things.{index}"
        words = [item["name"], *item.get("match", [])]
        for number, word in enumerate(words):
            if rejection := _check_line(word, f"{where}.name" if number == 0 else f"{where}.match.{number - 1}"):
                return rejection
        if len({normalize(word) for word in words}) != len(words):
            return Rejection("duplicate_term", location=where)
        if normalize(item["name"]) in names:
            return Rejection("duplicate_thing", location=f"{where}.name")
        names.add(normalize(item["name"]))
    return None


def parse(name: str, data: bytes) -> Usecase | Rejection:
    """定義のバイト列を検証する。通れば ``Usecase``、落ちれば最初に見つけた ``Rejection``（理由の名前だけ）。

    形の検査の前に、古い形（``find`` がある）を ``legacy_find`` で拒む。``find`` の無い知らないキーは ``schema``。
    """
    document = definition.read_document(data, _ANY_MAPPING)
    if isinstance(document, Rejection):
        return document
    meta, guide = document
    if LEGACY_KEY in meta:
        return Rejection("legacy_find", location=LEGACY_KEY)
    try:
        jsonschema.validate(instance=meta, schema=SCHEMA)
    except jsonschema.ValidationError as exc:
        return definition.schema_rejection(exc)
    if rejection := _check_terms(meta):
        return rejection
    if len(guide) > MAX_GUIDE_CHARS:
        return Rejection("guide_too_large")
    if _GUIDE_BREAKS.search(guide):
        return Rejection("guide_control")
    things = tuple(
        Thing(item["name"].strip(), tuple(term.strip() for term in item.get("match", []))) for item in meta["things"]
    )
    usecase = Usecase(name, sha256(data).hexdigest(), meta["description"].strip(), meta["type"].strip(), things, guide)
    if len(render(usecase, [[] for _ in things])) > MAX_HEAD_BYTES:
        return Rejection("head_too_large")
    return usecase


def values_of(usecase: Usecase) -> dict:
    """定義の値（会話の道具の ``read`` が返し、``save`` にそのまま渡せる形）。"""
    things = [{"name": t.name, **({"match": list(t.match)} if t.match else {})} for t in usecase.things]
    return {"description": usecase.description, "type": usecase.type, "things": things, "guide": usecase.guide}


def render_definition(description: object, type_name: object, things: object, guide: str) -> bytes | Rejection:
    """会話の道具が渡した値から、定義のバイト列を作る（#3537）。

    形は先に ``SCHEMA`` で確かめ、通った値だけを決まった順のキーで YAML にする。検査の正は ``parse`` で、呼び出し側は
    作ったバイト列を必ず ``parse`` に通す（往復で値が変わらないことも、そこで確かめられる）。
    """
    meta = {"description": description, "type": type_name, "things": things}
    try:
        jsonschema.validate(instance=meta, schema=SCHEMA)
    except jsonschema.ValidationError as exc:
        return definition.schema_rejection(exc)
    assert isinstance(things, list)
    meta["things"] = [{key: item[key] for key in ("name", "match") if key in item} for item in things]
    head = yaml.safe_dump(meta, allow_unicode=True, sort_keys=False, default_flow_style=False, width=1 << 16)
    body = guide.replace("\r\n", "\n").strip("\n")
    return (f"---\n{head}---\n" + (f"{body}\n" if body else "")).encode()


def index_name(name: str) -> str:
    """``name`` の目次のファイル名。"""
    return f"{name}_INDEX.md"


def is_index_of(text: str, name: str) -> bool:
    """生成の印があり、frontmatter に ``usecase: {name}`` の行がある目次か（消してよいもの）。"""
    lines = text.removeprefix("﻿").replace("\r\n", "\n").split("\n")
    head = lines[1 : lines.index("---", 1)] if "---" in lines[1:] else []
    return is_generated(text) and f"usecase: {name}" in head


def label(target: str) -> str:
    """型の名前（議事録・作業・データ）。"""
    return _TARGETS[target].label


def _counts(found: list[Candidate]) -> str:
    return "・".join(f"{label(t)} {sum(item.target == t for item in found)} 件" for t in TARGETS)


def _thing_line(thing: Thing, found: list[Candidate]) -> str:
    words = f"（当てる言葉：{'・'.join(thing.match)}）" if thing.match else ""
    return f"- {thing.name}{words}：{_counts(found)}"


def _section(thing: Thing, found: list[Candidate]) -> list[str]:
    lines = [f"## {thing.name}", ""]
    if not found:
        return [*lines, "当たりは 0 件。", ""]
    for target in TARGETS:
        rows = [item.line for item in found if item.target == target]
        if rows:
            lines += [f"### {label(target)}（{len(rows)} 件）", "", *rows, ""]
    return lines


def render(usecase: Usecase, found_by_thing: list[list[Candidate]]) -> bytes:
    """目次のバイト列。当たりが 0 件でも作る。同じ入力から同じバイト列。

    ``found_by_thing`` は ``hits`` の結果（物の順、各物の中は ``ALL_INDEX`` の順）。
    """
    kind = usecase.type
    indexes = "・".join(_TARGETS[t].index for t in TARGETS)
    lines = [
        "---",
        f"generated_by: {MARK}",
        f"usecase: {usecase.name}",
        f"hits: {len(distinct(found_by_thing))}",
        "---",
        "",
        f"# {usecase.description}",
        "",
        f"{kind}ごとに、話題（topics）がその{kind}の名前か当てる言葉に一致する議事録・作業・データを載せる。"
        "1 行が 1 件で、各型の ALL_INDEX.md と同じ行（ID で検索すれば両方に当たる）。"
        "欄の中は議事録・作業・データの順に、日時の新しい順。1 つの行が 2 つの欄に載ることがある。",
        "この目次は話題の完全一致で 1 段だけ集めたもの。欄に無い経緯は、"
        "載っている作業の前の作業（previous_work）の ID でさかのぼるか、"
        f"言い換えや小さな問いに分けて {indexes} を検索する。",
        "",
        f"{kind}の一覧：",
        *(_thing_line(thing, found) for thing, found in zip(usecase.things, found_by_thing, strict=True)),
        "",
    ]
    for thing, found in zip(usecase.things, found_by_thing, strict=True):
        lines += _section(thing, found)
    if usecase.guide:
        quoted = [f"> {line.rstrip()}" if line.strip() else ">" for line in usecase.guide.split("\n")]
        lines += ["## 案内", "", *quoted, ""]
    return ("\n".join(lines).rstrip("\n") + "\n").encode()
