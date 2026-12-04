"""ユースケースの目次 ``.doggies/index/{usecase}_INDEX*.md`` の定義・当て方・組み立て（LLM 不使用、#3351）。

ユースケースは、繰り返し出てくる探し物の探し方である。定義 ``.doggies/doberman/definitions/usecases/{usecase}.md`` に、
何のための目次か（``description``）、探し方（``find``）、犬への案内（本文）を書く。定義は整備定義と同じく **信用しない
入力** で、``definition.read_document`` で読み、知らないキー・形の違う値・上限を超えたものは全体を拒む。拒む理由は
名前だけで返す。

- ``find`` は条件の並びで、どれか 1 つに当たれば載る。条件 1 つは ``target``（``TARGETS``。データ・議事録・作業、
  #3572。1 つの定義に混ぜてよい）と ``any``（どれかを含む）・
  ``all``（全部を含む）・``none``（どれも含まない）。``any`` か ``all`` のどちらかは要る。1 条件の中の欄はすべて満たす
- 言葉は NFKC・casefold・空白の並びを 1 つにまとめた形で、タグの各値に部分一致で当てる（``normalize``）。値は改行で
  つなぐので、言葉が 2 つの値にまたがって当たることはない。``all`` の言葉は、同じタグの別の値にあってよい
- データのタグで当てるのは、フォルダのパスと、``TAG.md`` の概要・話題・受領元・案件の項目の値、ファイルの行の名前・
  種類・概要、まとめと束に書かれた名前、束の鍵と説明（パスと ``data_tag.Tag.texts``）。議事録は場所と先頭の項目
  （``minutes_index.texts``）、作業は場所と作業名・概要・ルーチン・案件の項目・成果物の名前（``work_index.texts``）。
  機械の項目・根拠・印・案内文には当てない
- 一覧の行は、その対象の ``ALL_INDEX`` と同じ行。対象ごとにまとめ、``TARGETS`` の順（データ・議事録・作業）に並べ、
  対象の中はその ``ALL_INDEX`` と同じ順（呼ぶ側が候補をこの順で渡す）。頭に対象ごとの当たった件数と読み方を出す。
  ページは ``data_index.paginate`` で同じ大きさに分ける
- 案内は各行の頭に ``> `` を付けて引用にする（一覧の行や見出しに化けない）。文言は変えない

会話の道具（#3537）は、値から ``render_definition`` で定義のバイト列を作り、同じ ``parse`` に通してから書く。

対象を足すときは ``_TARGETS`` に 1 行足し、当てる値を作る関数と範囲の文はその対象の目次のモジュールに置いて、
``Candidate`` を作る。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from hashlib import sha256
from typing import NamedTuple

import jsonschema
import yaml

from doggies.domain.doberman import data_index, data_tag, definition, minutes_index, work_index
from doggies.domain.doberman.definition import Rejection, breaks_line
from doggies.domain.doberman.minutes_index import MARK, is_generated
from doggies.domain.doberman.work_tag import ROUTINE_NAME


class Target(NamedTuple):
    label: str  # 探し方の文に書く名前
    index: str  # その対象の ALL_INDEX の場所
    scope: str  # 言葉を当てる範囲の文
    found: str  # 当たった件数と読み方の文（``{n}`` が件数）


_TARGETS = {
    "data": Target(
        "データ",
        f"{data_index.RELDIR}/{data_index.NAME}",
        data_tag.TEXTS_SCOPE,
        "当たったデータ：{n} 件（1 行が 1 フォルダ）。当たったフォルダの TAG.md を読んでから、目的のファイルを開く。",
    ),
    "minutes": Target(
        "議事録",
        f"{minutes_index.RELDIR}/{data_index.NAME}",
        minutes_index.TEXTS_SCOPE,
        "当たった議事録：{n} 件（1 行が 1 件）。当たった行の場所の議事録を開く。",
    ),
    "work": Target(
        "作業",
        f"{work_index.RELDIR}/{data_index.NAME}",
        work_index.TEXTS_SCOPE,
        "当たった作業：{n} 件（1 行が 1 作業）。当たった行の作業フォルダの TAG.md と成果物を開く。",
    ),
}
TARGETS: tuple[str, ...] = tuple(_TARGETS)
FIELDS = ("any", "all", "none")
MAX_USECASES = 20
MAX_CONDITIONS = 10
MAX_TERMS = 20
MAX_TERM_CHARS = 40
MAX_DESCRIPTION_CHARS = 100
MAX_GUIDE_CHARS = 2000
#: 1 枚目の先頭（frontmatter・題・探し方・案内）の上限。一覧の行が載る余地を残す。
MAX_HEAD_BYTES = 16_000
#: 名前の決まり（ルーチンの名前と同じ）。
NAME = ROUTINE_NAME
#: 目次のページの名前（group 1 が名前、group 2 が 2 枚目からの番号）。
PAGE = re.compile(rf"({NAME.pattern})_INDEX(?:_(\d+))?\.md")
#: ``ALL_INDEX`` と紛れる名前（大小文字を問わない）。
_RESERVED = frozenset({"all"})
_SPACES = re.compile(r"\s+")
_GUIDE_BREAKS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f  ]")
_TERMS = {
    "type": "array",
    "minItems": 1,
    "maxItems": MAX_TERMS,
    "items": {"type": "string", "minLength": 1, "maxLength": MAX_TERM_CHARS},
}
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["description", "find"],
    "properties": {
        "description": {"type": "string", "minLength": 1, "maxLength": MAX_DESCRIPTION_CHARS},
        "find": {
            "type": "array",
            "minItems": 1,
            "maxItems": MAX_CONDITIONS,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["target"],
                "properties": {"target": {"enum": list(TARGETS)}, **dict.fromkeys(FIELDS, _TERMS)},
            },
        },
    },
}


#: 拒否の理由の説明（整備定義と同じ理由は ``definition.describe`` の説明を使う）。括弧を含めない。
_DESCRIPTIONS = {
    "invalid_name": "名前に使えるのは半角の英数字と _・- の 64 字までで、先頭は英数字です",
    "reserved_name": "ALL は名前に使えません",
    "duplicate_name": "大文字と小文字だけが違う名前の定義がほかにあります",
    "too_many": f"定義は {MAX_USECASES} 個までです",
    "terms_missing": "条件に any か all が要ります",
    "duplicate_term": "同じ言葉が 2 回あります。全角と半角、大文字と小文字は区別しません",
    "guide_too_large": f"案内の本文が長すぎます。{MAX_GUIDE_CHARS:,} 字までです",
    "guide_control": "案内の本文に使えない制御文字があります",
    "head_too_large": "探し方と案内が長すぎて、目次の先頭に収まりません",
}
_KEYWORDS = {
    "additionalProperties": (
        "書けないキーがあります。書けるのは description・find と、条件の target・any・all・none だけです"
    ),
    "enum": f"target に書けるのは {'・'.join(TARGETS)} だけです",
}


@dataclass(frozen=True)
class Condition:
    target: str
    any: tuple[str, ...] = ()
    all: tuple[str, ...] = ()
    none: tuple[str, ...] = ()


@dataclass(frozen=True)
class Usecase:
    name: str
    sha256: str
    description: str
    conditions: tuple[Condition, ...]
    guide: str


@dataclass(frozen=True)
class Candidate:
    """当てる相手 1 つ。``text`` は ``normalize`` した値を改行でつないだもの。"""

    target: str
    path: str
    line: str  # 目次に載せる行（ALL_INDEX と同じ）
    text: str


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


def candidate(target: str, path: str, line: str, texts: list[str]) -> Candidate:
    return Candidate(target, path, line, "\n".join(normalize(text) for text in texts))


def hits(usecase: Usecase, candidates: list[Candidate]) -> list[Candidate]:
    """どれかの条件に当たる相手（``candidates`` の順のまま）。言葉は定義 1 つにつき 1 回だけ正規化する。"""
    conditions = [
        (condition.target, *([normalize(term) for term in getattr(condition, key)] for key in FIELDS))
        for condition in usecase.conditions
    ]

    def hit(found: Candidate) -> bool:
        return any(
            target == found.target
            and (not some or any(term in found.text for term in some))
            and all(term in found.text for term in every)
            and not any(term in found.text for term in never)
            for target, some, every, never in conditions
        )

    return [found for found in candidates if hit(found)]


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


def _check_terms(meta: dict) -> Rejection | None:
    if breaks_line(meta["description"]):
        return Rejection("not_one_line", location="description")
    if not meta["description"].strip():
        return Rejection("blank", location="description")
    for index, item in enumerate(meta["find"]):
        where = f"find.{index}"
        if "any" not in item and "all" not in item:
            return Rejection("terms_missing", location=where)
        for key in FIELDS:
            terms = item.get(key, [])
            for number, term in enumerate(terms):
                if breaks_line(term):
                    return Rejection("not_one_line", location=f"{where}.{key}.{number}")
                if not term.strip():
                    return Rejection("blank", location=f"{where}.{key}.{number}")
            if len({normalize(term) for term in terms}) != len(terms):
                return Rejection("duplicate_term", location=f"{where}.{key}")
    return None


def parse(name: str, data: bytes) -> Usecase | Rejection:
    """定義のバイト列を検証する。通れば ``Usecase``、落ちれば最初に見つけた ``Rejection``（理由の名前だけ）。"""
    document = definition.read_document(data, SCHEMA)
    if isinstance(document, Rejection):
        return document
    meta, guide = document
    if rejection := _check_terms(meta):
        return rejection
    if len(guide) > MAX_GUIDE_CHARS:
        return Rejection("guide_too_large")
    if _GUIDE_BREAKS.search(guide):
        return Rejection("guide_control")
    conditions = tuple(
        Condition(item["target"], *(tuple(term.strip() for term in item.get(key, [])) for key in FIELDS))
        for item in meta["find"]
    )
    usecase = Usecase(name, sha256(data).hexdigest(), meta["description"].strip(), conditions, guide)
    if len(_head(usecase, {}).encode()) > MAX_HEAD_BYTES:
        return Rejection("head_too_large")
    return usecase


def render_definition(description: object, find: object, guide: str) -> bytes | Rejection:
    """会話の道具が渡した値から、定義のバイト列を作る（#3537）。

    形は先に ``SCHEMA`` で確かめ、通った値だけを決まった順のキーで YAML にする。検査の正は ``parse`` で、呼び出し側は
    作ったバイト列を必ず ``parse`` に通す（往復で値が変わらないことも、そこで確かめられる）。
    """
    try:
        jsonschema.validate(instance={"description": description, "find": find}, schema=SCHEMA)
    except jsonschema.ValidationError as exc:
        return definition.schema_rejection(exc)
    assert isinstance(find, list)
    ordered = [{key: item[key] for key in ("target", *FIELDS) if key in item} for item in find]
    meta = {"description": description, "find": ordered}
    head = yaml.safe_dump(meta, allow_unicode=True, sort_keys=False, default_flow_style=False, width=1 << 16)
    body = guide.replace("\r\n", "\n").strip("\n")
    return (f"---\n{head}---\n" + (f"{body}\n" if body else "")).encode()


def page_name(name: str, number: int) -> str:
    """``number`` 枚目のファイル名（1 枚目は ``{name}_INDEX.md``）。"""
    return f"{name}_INDEX.md" if number == 1 else f"{name}_INDEX_{number}.md"


def page_pattern(name: str) -> re.Pattern[str]:
    """``name`` の目次のページの名前（group 1 が 2 枚目からの番号）。大小文字は問わない。"""
    return re.compile(re.escape(name) + r"_INDEX(?:_(\d+))?\.md", re.IGNORECASE)


def is_index_of(text: str, name: str) -> bool:
    """生成の印があり、frontmatter に ``usecase: {name}`` の行がある目次か（消してよいもの）。"""
    lines = text.removeprefix("﻿").replace("\r\n", "\n").split("\n")
    head = lines[1 : lines.index("---", 1)] if "---" in lines[1:] else []
    return is_generated(text) and f"usecase: {name}" in head


def _sentence(condition: Condition) -> str:
    """条件 1 つを文にする（例: 「A」「B」のどれかを含み、「C」を含まないタグ。）。"""
    clauses: list[tuple[str, bool]] = []
    for key, one, many, negative in (
        ("any", "を含", "のどれかを含", False),
        ("all", "を含", "を全部含", False),
        ("none", "を含ま", "のどれも含ま", True),
    ):
        terms = getattr(condition, key)
        if terms:
            quoted = "".join(f"「{term}」" for term in terms)
            clauses.append((quoted + (one if len(terms) == 1 else many), negative))
    parts = []
    for index, (stem, negative) in enumerate(clauses):
        last = index == len(clauses) - 1
        parts.append(stem + (("ない" if last else "ず") if negative else ("む" if last else "み")))
    return "、".join(parts) + "タグ。"


def _how(usecase: Usecase) -> list[str]:
    conditions = usecase.conditions
    if len(conditions) == 1:
        return [f"探し方（{_TARGETS[conditions[0].target].label}）：{_sentence(conditions[0])}"]
    return [
        "探し方：次のどれかに当たるタグ。",
        *(f"{n}. {_TARGETS[c.target].label}：{_sentence(c)}" for n, c in enumerate(conditions, 1)),
    ]


def _frontmatter(usecase: Usecase, hits: int, page: int) -> list[str]:
    return ["---", f"generated_by: {MARK}", f"usecase: {usecase.name}", f"hits: {hits}", f"page: {page}", "---", ""]


def label(target: str) -> str:
    """対象の名前（データ・議事録・作業）。"""
    return _TARGETS[target].label


def targets_of(usecase: Usecase) -> list[str]:
    """条件に出てくる対象（``TARGETS`` の順）。"""
    return [target for target in TARGETS if any(c.target == target for c in usecase.conditions)]


def _head(usecase: Usecase, counts: dict[str, int]) -> str:
    guide = (
        [f"> {line.rstrip()}" if line.strip() else ">" for line in usecase.guide.split("\n")] if usecase.guide else []
    )
    targets = targets_of(usecase)
    lines = [
        *_frontmatter(usecase, sum(counts.values()), 1),
        f"# {usecase.description}",
        "",
        *_how(usecase),
        *(_TARGETS[target].scope for target in targets),
        "",
        *([*guide, ""] if guide else []),
        *(_TARGETS[target].found.format(n=counts.get(target, 0)) for target in targets),
        *(f"この一覧に無い物は、{_TARGETS[target].index} を検索する。" for target in targets),
        "",
    ]
    return "\n".join(lines) + "\n"


def _continued(usecase: Usecase, hits: int, page: int) -> str:
    lines = [
        *_frontmatter(usecase, hits, page),
        f"# {usecase.description}（{page}）",
        "",
        f"{page_name(usecase.name, 1)} の続き。探し方と案内は 1 枚目にある。",
        "",
    ]
    return "\n".join(lines) + "\n"


def render_pages(usecase: Usecase, found: list[Candidate]) -> list[bytes]:
    """目次の各ページのバイト列（1 枚目から）。当たりが 0 件でも 1 枚目は作る。同じ入力から同じバイト列。

    行は ``found`` の順のまま（呼ぶ側が対象ごとに ``TARGETS`` の順で渡す）。
    """
    count = len(found)
    counts = {target: sum(item.target == target for item in found) for target in TARGETS}

    def head(page: int) -> bytes:
        return (_head(usecase, counts) if page == 1 else _continued(usecase, count, page)).encode()

    return data_index.paginate(head, [item.line for item in found])
