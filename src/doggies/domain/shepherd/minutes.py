"""Shepherd's minutes: discovery including archived months (#3201) and the tag at the head (#3202, Issue #92).

新しく作る議事録は先頭に札（frontmatter、YAML）を持つ。項目の名前・並び・検査は共有の宣言
（``core/tags/generic.md`` の ``minutes`` 型、``domain/common/tags.py``）から得て、ここに写しを持たない。
値を決めるのは機械で、LLM は参加者・話題の値だけを返す（``parsers.parse_minutes_fields``）。分からない値は
推測で埋めず、空（空の一覧・空の文字列）にする。本文（``# 題名`` や ``**参加者**:`` の行）は変えない。

| 項目 | 値 |
|---|---|
| ``id`` | 議事録の ID（``minutes_…``）。session の manifest の ``minutes_id`` にあればそれ、無ければ発行して残す |
| ``title`` | 本文の最初の H1 の文字列 |
| ``date`` | ``session_ts`` を時差なしの ISO 8601 にしたもの（どの PC で作り直しても同じ値） |
| ``participants`` / ``topics`` | LLM が文字起こしから返した一覧。返せない・宣言の検査に通らなければ ``[]`` |

所要時間・取り込み方・言語・セッション番号は議事録に書かない。元の値は session の manifest にあり、議事録との対応は
manifest の ``minutes_id`` で引く（``shepherd_session_manifest``）。
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from datetime import datetime
from pathlib import Path

import yaml

from doggies.domain.common.tags import TagType, check_values, generic_declaration
from doggies.paths import is_link

#: 共有の宣言の型の名前。
MINUTES_TYPE = "minutes"


def minutes_type() -> TagType:
    """共有の宣言の議事録の型（項目の名前・並び・上限の正本）。"""
    tag_type = generic_declaration().type(MINUTES_TYPE)
    if tag_type is None:
        raise ValueError(f"共有の札の宣言に {MINUTES_TYPE} の型がありません")
    return tag_type


# 先頭の frontmatter の認識規則。desktop（lib/markdown-frontmatter.ts）と PDF 化（services/markdown_pdf.py）に
# 同じ規則の複製があるので、変えるときは 3 か所と各テストの例を揃える。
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


def _minutes_id(session_dir: Path, existing: str | None) -> tuple[str, dict[str, object]]:
    """この議事録の ID と、RunLog に残す得方（値は残さない）。

    ``existing`` は保存先にすでにある議事録の札の全文（無ければ ``None``）。そこに議事録の ID があれば引き継ぐ
    （同じ議事録を作り直しても ID を変えない）。無ければ発行する。session の記録には毎回 ID を残し、議事録から
    会議を引けるようにする。残せなくても議事録は出す（``id_recorded`` に残す）。

    保存先が違えば（題名が変わった・月別のフォルダへ移した後）新しい ID になる。同じ ID の議事録を 2 つ作らない。
    """
    from doggies.services import shepherd_session_manifest
    from doggies.utils.tag_id import new_id

    tag_type = minutes_type()
    found = read_id(existing) if existing is not None else None
    report: dict[str, object]
    if found is not None and generic_declaration().type_for_id(found) == tag_type:
        minutes_id = found
        report = {"id_source": "existing_file"}
    else:
        minutes_id = new_id(tag_type.prefix or MINUTES_TYPE)
        reason = "no_file" if existing is None else "no_id" if found is None else "bad_id"
        report = {"id_source": "issued", "id_issued_reason": reason}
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
    existing: str | None = None,
) -> tuple[str, dict[str, object]]:
    """議事録の先頭に付ける札と、RunLog に残す内訳（値は残さない）を返す。

    ``existing`` は保存先にすでにある議事録の全文（ID を引き継ぐため）。項目は宣言の順にすべて書く。宣言の検査に
    通らない項目（話題が上限を超えた等）は空にし、項目名と理由を ``rejected`` に残す。空は値を省かず、空の一覧・
    空の文字列で書く（``BaseLoader`` で読むと「不明」になる形）。
    """
    tag_type = minutes_type()
    minutes_id, id_report = _minutes_id(session_dir, existing)
    produced: dict[str, object] = {"id": minutes_id, "title": title, "date": _date(session_ts), **fields}
    empty_of = {field.name: [] if field.type == "names" else "" for field in tag_type.fields}
    values = {name: produced.get(name, empty) for name, empty in empty_of.items()}
    rejected: dict[str, str] = {}
    for problem in check_values(generic_declaration(), MINUTES_TYPE, values):
        name = (problem.location or "").split(".", 1)[0]
        if name in values and name != "id":
            values[name] = empty_of[name]
            rejected.setdefault(name, problem.reason)
    # width を大きく取り、値を折り返さない（どの値も 1 行。`# ` で始まる行を作らない）。
    text = yaml.safe_dump(values, allow_unicode=True, sort_keys=False, width=1 << 30)
    report = {
        "keys": list(values),
        "empty": [key for key, value in values.items() if value in ("", [])],
        "rejected": rejected,
        **id_report,
    }
    return f"---\n{text}---\n", report


def read_id(text: str) -> str | None:
    """議事録の先頭の札の ``id``。札が無い・読めない・文字列でなければ ``None``。"""
    end = frontmatter_end(text)
    if not end:
        return None
    try:
        meta = yaml.load("".join(text[:end].splitlines(keepends=True)[1:-1]), Loader=yaml.BaseLoader)
    except yaml.YAMLError:
        return None
    value = meta.get("id") if isinstance(meta, dict) else None
    return value if isinstance(value, str) else None


_ID_KEY = re.compile(r"id:(?:[ \t]|$)")
_CONTINUATION = re.compile(r"[ \t]+\S|[ \t]*-(?:[ \t]|$)")


def restore_id(text: str, minutes_id: str) -> tuple[str, str] | None:
    """札の ``id`` を ``minutes_id`` に戻した全文と理由（``removed`` / ``changed``）。戻す必要が無ければ ``None``。

    ID の書き手は機械だけ（宣言の ``writer: machine``）。訂正の LLM が消した・変えた ID を、ほかの項目と本文に
    触れずに戻す。``id`` の行（と続きの行）を除いて札の先頭に書き直す。札ごと消えていたら ``id`` だけの札を付ける。
    """
    found = read_id(text)
    if found == minutes_id:
        return None
    reason = "removed" if found is None else "changed"
    line = f"id: {minutes_id}"
    end = frontmatter_end(text)
    if not end:
        return f"---\n{line}\n---\n{text}", reason
    lines = text[:end].splitlines(keepends=True)
    newline = "\r\n" if lines[0].endswith("\r\n") else "\n"
    kept: list[str] = []
    dropping = False
    for item in lines[1:-1]:
        bare = item.rstrip("\r\n")
        dropping = bool(_ID_KEY.match(bare)) or (dropping and bool(_CONTINUATION.match(bare)))
        if not dropping:
            kept.append(item)
    return "".join([lines[0], line + newline, *kept, lines[-1]]) + text[end:], reason
