"""Shepherd's minutes: discovery including archived months (#3201) and the tag at the head (#3202, Issue #92).

新しく作る議事録は先頭にタグ（frontmatter）を持つ。Property の名前・並び・上限と検査は共有の型の定義
（``core/object_types.yaml`` の ``minutes``、``domain/common/object_types.py``）が持ち、タグの書式は共有の
``domain/common/tags.py`` の ``write_tag``（1 キー 1 行の ``key: <JSON>``。値の無い Property は書かない）。
ここに写しを持たない。値を決めるのは機械で、LLM に聞くのは参加者・話題だけ（どの Property を聞くかは
``LLM_PROPERTIES`` が持つ。``parsers.parse_minutes_fields``）。分からない値は推測で埋めず、書かない。
本文（``# 題名`` や ``**参加者**:`` の行）は変えない。

| Property | 値 |
|---|---|
| ``id`` | 議事録の ID（``minutes_…``）。保存先の議事録にあればそれ、無ければ発行。manifest の ``minutes_id`` に残す |
| ``title`` | 本文の最初の H1 の文字列 |
| ``date`` | ``session_ts`` を時差なしの ISO 8601 にしたもの（どの PC で作り直しても同じ値） |
| ``participants`` / ``topics`` | LLM が文字起こしから返した一覧。返せない・型の定義に合わなければ書かない |

所要時間・取り込み方・言語・セッション番号は議事録に書かない。元の値は session の manifest にあり、議事録との対応は
manifest の ``minutes_id`` で引く（``shepherd_session_manifest``）。
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from datetime import datetime
from pathlib import Path

from doggies.domain.common.object_types import (
    ID_KEY,
    ObjectType,
    ObjectTypes,
    Rejection,
    bundled_object_types,
    check_object,
    is_empty,
)
from doggies.domain.common.tags import read_tag, write_tag
from doggies.paths import is_link

#: 型の定義の議事録の型の名前。
MINUTES_TYPE = "minutes"
#: LLM に文字起こしから聞く Property の名前（Issue #92）。誰が値を書くかは型の定義に無いので、犬が持つ。
#: 上限などの定義は型の定義から引く。
LLM_PROPERTIES = ("participants", "topics")


def object_types() -> ObjectTypes:
    """同梱の型の定義。"""
    return bundled_object_types()


def minutes_type() -> ObjectType:
    """型の定義の議事録の型（Property の名前・並び・上限の正本）。"""
    object_type = object_types().get(MINUTES_TYPE)
    if object_type is None:
        raise ValueError(f"型の定義に {MINUTES_TYPE} の型がありません")
    return object_type


def read_minutes_id(data: bytes | None) -> str | None:
    """議事録のバイト列の先頭のタグの ``id``。タグが無い・読めない・ID が空なら ``None``。形は確かめない。"""
    return read_tag(data, object_types(), MINUTES_TYPE).id


# 先頭の frontmatter の認識規則。desktop（lib/markdown-frontmatter.ts）と PDF 化（services/markdown_pdf.py）に
# 同じ規則の複製があるので、変えるときは 3 か所と各テストの例を揃える（共有のタグの読み方 ``domain/common/tags.py``
# と Doberman の ``minutes_tag`` も同じ規則）。ここでの読み手は、LLM が本文の先頭に書いた frontmatter を剥がす
# ``session._write_minutes_md``。タグの値は読まない（値の読み書きは共有の ``read_tag``・``write_tag``）。
# 1 行目が ``---``、閉じが ``---`` か ``...`` の行。中身の 1 行目が ``key:`` の行で、全行が YAML の mapping らしい
# 形（``key:`` / ``- 要素`` / 字下げした続き / ``#`` の注釈 / 空行）のときだけ frontmatter とみなす。
# 本文が水平線 ``---`` で始まり、もう 1 本の ``---`` までに普通の文がある文書を誤って剥がさないため。
_FM_OPEN = re.compile(r"---[ \t]*")
_FM_CLOSE = re.compile(r"(?:---|\.\.\.)[ \t]*")
_FM_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*:(?:[ \t][^\n]*)?")
_FM_LINE = re.compile(
    r"[A-Za-z_][A-Za-z0-9_-]*:(?:[ \t][^\n]*)?|[ \t]*-(?:[ \t][^\n]*)?|[ \t]+[^ \t\n][^\n]*|[ \t]*#[^\n]*|[ \t]*"
)


def iter_minutes(project: Path) -> Iterator[Path]:
    """Walk visible directories without following links outside Minutes."""
    root = project / "1_Communication" / "Minutes"
    if not root.resolve().is_relative_to(project.resolve()):
        return
    for directory, folders, files in root.walk():
        folders[:] = [name for name in folders if not name.startswith(".") and not is_link(directory / name)]
        for name in files:
            path = directory / name
            if name.endswith(".md") and not name.startswith(".") and path.resolve().is_relative_to(root.resolve()):
                yield path


def frontmatter_end(text: str) -> int:
    """先頭の frontmatter の終わり（閉じの行の改行の直後）の位置。frontmatter が無ければ 0。"""
    lines: list[str] = []
    pos = 0
    while pos < len(text):
        newline = text.find("\n", pos)
        end = len(text) if newline == -1 else newline + 1
        line = text[pos:end].removesuffix("\n").removesuffix("\r")
        if not lines:
            if not _FM_OPEN.fullmatch(line):
                return 0
        elif _FM_CLOSE.fullmatch(line):
            block = lines[1:]
            if block and _FM_KEY.fullmatch(block[0]) and all(_FM_LINE.fullmatch(item) for item in block):
                return end
            return 0
        lines.append(line)
        pos = end
    return 0


def _date(session_ts: str) -> str:
    try:
        return datetime.strptime(session_ts, "%Y%m%d-%H%M%S").isoformat()
    except ValueError:
        return ""


def inherited_or_new_id(existing: bytes | None) -> tuple[str, dict[str, object]]:
    """議事録の ID と、RunLog に残す得方（値は残さない）。

    ``existing`` は保存先にすでにある議事録のバイト列（無ければ ``None``）。その先頭のタグに議事録の ID があれば
    引き継ぐ（同じ議事録を作り直しても ID を変えない）。無ければ発行する。
    """
    from doggies.utils.object_id import new_id

    found = read_minutes_id(existing) if existing is not None else None
    owner = object_types().type_for_id(found) if found is not None else None
    if owner is not None and owner.name == MINUTES_TYPE:
        assert found is not None
        return found, {"id_source": "existing_file"}
    reason = "no_file" if existing is None else "no_id" if found is None else "bad_id"
    return new_id(MINUTES_TYPE), {"id_source": "issued", "id_issued_reason": reason}


def _minutes_id(session_dir: Path, existing: bytes | None) -> tuple[str, dict[str, object]]:
    """この議事録の ID（:func:`inherited_or_new_id`）を決め、session の記録に残す。

    session の記録には毎回 ID を残し、議事録から会議を引けるようにする。残せなくても議事録は出す
    （``id_recorded`` に残す）。

    保存先が違えば（題名が変わった・月別のフォルダへ移した後）新しい ID になる。同じ ID の議事録を 2 つ作らない。
    """
    from doggies.services import shepherd_session_manifest

    minutes_id, report = inherited_or_new_id(existing)
    try:
        unrecorded = shepherd_session_manifest.record_minutes_id(session_dir, minutes_id)
    except OSError as exc:
        unrecorded = type(exc).__name__
    report["id_recorded"] = unrecorded is None
    if unrecorded is not None:
        report["id_unrecorded_reason"] = unrecorded
    return minutes_id, report


def build_frontmatter(
    title: str,
    session_dir: Path,
    session_ts: str,
    fields: Mapping[str, list],
    existing: bytes | None = None,
) -> tuple[str, dict[str, object]]:
    """会議の議事録の先頭に付けるタグと、RunLog に残す内訳（値は残さない）を返す（:func:`minutes_tag`）。

    ``existing`` は保存先にすでにある議事録のバイト列（ID を引き継ぐため）。
    """
    minutes_id, id_report = _minutes_id(session_dir, existing)
    head, report = minutes_tag({ID_KEY: minutes_id, "title": title, "date": _date(session_ts), **fields})
    return head, {**report, **id_report}


def minutes_tag(produced: Mapping[str, object]) -> tuple[str, dict[str, object]]:
    """議事録のタグと、RunLog に残す内訳（値は残さない）。``produced`` は発行済みの ``id`` と Property の値。

    型の定義に合わない Property（話題が上限を超えた等）は外し、Property の名前と理由の名前を ``rejected`` に残す。
    タグは共有の ``write_tag`` で書く（型の定義の順に、値のある Property だけを 1 行ずつ）。書かなかった Property
    （値が空か外した）の名前は ``empty`` に残す。
    """
    types = object_types()
    object_type = minutes_type()
    values = {key: produced[key] for key in object_type.keys if not is_empty(produced.get(key))}
    rejected: dict[str, str] = {}
    for problem in check_object(types, MINUTES_TYPE, values):
        name = (problem.location or "").split(".", 1)[0]
        if name in values and name != ID_KEY:
            del values[name]
            rejected.setdefault(name, problem.reason)
    head = write_tag(None, types, MINUTES_TYPE, values)
    if isinstance(head, Rejection):
        # ID は発行したもので、ほかの Property は上で外したので、ここには来ない。来たら黙って出さない。
        raise ValueError(f"議事録のタグを書けません: {head.reason} ({head.location})")
    report = {
        "keys": list(values),
        "empty": [key for key in object_type.keys if key not in values],
        "rejected": rejected,
    }
    return head.decode("utf-8"), report
