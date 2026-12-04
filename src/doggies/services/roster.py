"""名簿 — 自社とパートナーの人物の Markdown を、案件の ``0_KeyContext/team.md`` へ取り込む（#3621）。

**名簿のフォルダ**は利用者が同期フォルダ（OneDrive など）に置く。中は ``members.md``（自社）と
``partners/<名前>.md``（パートナー。1 社とは限らず、区分でまとめたファイルでもよい）。doggies はこの
フォルダを読むだけで、書かず、場所を覚えず、所属（org）とも結び付けない。場所は取り込みのたびに渡される。

**束と人**: 1 ファイルが 1 つの束（``members`` / ``partners/<名前>``）。束の中の 1 人は ``##`` 見出し 1 つ
（コードフェンスの外で行頭から始まるもの）とその下の本文。最初の ``##`` より前は束の概要で、その束から
1 人でも選べば一緒に入る。``##`` が 1 つも無い束は、束そのものが 1 つの選択肢になる。人物の項目は決めない。

**取り込み**: 選んだ人から ``team.md`` の全文を機械が作る（同じ名簿と同じ選択からは、いつも同じバイト列）。
案件に ``team.md`` が無ければ作り、同じなら何もせず、違えば利用者が承認したときだけ丸ごと置き換える。
名簿を直しただけでは案件は変わらない。``team.md`` は取り込みの持ち物で、案件側で直した内容は次の
置き換えで消える。

**前回の選択**は ``team.md`` の先頭の frontmatter（``roster:`` の下に、束 → 選んだ人の一覧）に記録し、
そこから読み戻す。本文と同じ 1 回の書き込みなので、選択と本文は食い違わない。本文（束は ``# <呼び名>``、
人は ``### <名前>``。名簿の本文の見出しは 1 段下げて写す）は犬と人が読むためのもので、読み戻しには使わない。
取り込みが作っていない ``team.md`` には記録が無いので、前回の選択は無いものとして扱う。

名簿のフォルダは案件の外にあり、犬（confined 子）からは読めない（``assets.own_asset_roots()`` には
足さない）。犬が読むのは案件の ``team.md`` だけ。
"""

from __future__ import annotations

import re
import unicodedata

import yaml

from dataclasses import dataclass
from pathlib import Path

from doggies.paths import KEY_CONTEXT_DIR
from doggies.services.project_memory import (
    MemoryOperationError,
    ProjectMemory,
    _description,
    _is_link,
    _safe_path,
    _summary,
)
from doggies.services.project_registry import registered_org_id

#: 自社の束（= ``members.md``）と、パートナーの束を置くフォルダ。
MEMBERS = "members"
PARTNERS = "partners"

#: 案件の中の着地先。
TEAM_FILE = KEY_CONTEXT_DIR / "team.md"

#: ``team.md`` の上限（UTF-8）。犬は ``0_KeyContext/`` の本文を会話の最初に丸ごと受け取るので、名簿の
#: 1 ファイルの上限（128 KiB）より小さくする。超えたら書かない（``team_too_large``）。
MAX_TEAM_BYTES = 64 * 1024

#: 取り込みを拒んだ理由（``reason`` は記録と ``--json`` に出す安定した名前）。ファイルの読み取りは案件の
#: memory と同じ実装・同じ語彙（``invalid_file_type`` / ``file_too_large`` / ``symlink_rejected``）を使う。
RosterError = MemoryOperationError

_read = ProjectMemory._read

_NOTE = (
    "> このファイルは、名簿から取り込んだ「こちら側」（自社とパートナー）の人物の一覧です。"
    "クライアント側の関係者は stakeholders.md にあります。\n"
    "> ここを直しても、次の取り込みで名簿の内容に置き換わります。直すときは名簿を直して、取り込み直してください。\n"
)
_MEMBERS_LABEL = "自社"

_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_HEADING = re.compile(r"^(#{1,6})(?=[ \t]|$)")
_PERSON = re.compile(r"^##[ \t]+(.*?)[ \t]*$")
_CLOSING = re.compile(r"[ \t]+#+$")
#: 前回の選択を記録する frontmatter のキー。
_SELECTION_KEY = "roster"


def _nfc(value: str) -> str:
    """macOS の同期フォルダはファイル名を NFD で返す。引数（NFC）と突き合わせるために揃える。"""
    return unicodedata.normalize("NFC", value)


def _check_name(name: str) -> str:
    """束の名前を検査して返す。パス区切り・先頭の ``_`` / ``.``・``:``・前後の空白・制御文字を拒む。

    ``:`` は ``--only`` の ``束:人`` の区切りに使う。
    """
    if (
        not name
        or name != name.strip()
        or name.startswith(("_", "."))
        or any(ch in name for ch in "/\\:")
        or any(unicodedata.category(ch).startswith("C") for ch in name)
    ):
        raise RosterError("invalid_name")
    return name


def _check_unit(raw: str) -> str:
    """``members`` か ``partners/<名前>`` を検査して返す。"""
    if raw == MEMBERS:
        return raw
    kind, sep, name = raw.partition("/")
    if not sep or kind != PARTNERS:
        raise RosterError("invalid_unit")
    return f"{PARTNERS}/{_check_name(name)}"


@dataclass(frozen=True)
class Person:
    """束の中の 1 人。``name`` は ``##`` 見出しの文字、``body`` はその下の本文（見出しの行は含まない）。"""

    name: str
    body: str


@dataclass(frozen=True)
class Bundle:
    """名簿の 1 ファイル。``error`` があれば読めない束で、取り込めない。"""

    unit: str
    description: str = ""
    overview: str = ""
    people: tuple[Person, ...] = ()
    error: str | None = None

    @property
    def kind(self) -> str:
        return MEMBERS if self.unit == MEMBERS else PARTNERS

    @property
    def name(self) -> str:
        return "" if self.unit == MEMBERS else self.unit.partition("/")[2]

    @property
    def label(self) -> str:
        return _MEMBERS_LABEL if self.unit == MEMBERS else self.name


def _scan(text: str):
    """行・その行がコードフェンスの外にあるか・その行の後で開いているフェンスの記号（無ければ空）を順に返す。

    フェンスの開始・終了の行は外として扱わない。
    """
    fence = ""
    for line in text.split("\n"):
        mark = _FENCE.match(line)
        outside = not fence and not mark
        if not fence:
            fence = mark.group(1) if mark else ""
        elif (
            mark
            and mark.group(1)[0] == fence[0]
            and len(mark.group(1)) >= len(fence)
            and not line[mark.end() :].strip()
        ):
            fence = ""
        yield line, outside, fence


def _demote(text: str) -> str:
    """フェンスの外の見出しを 1 段下げる（``######`` はそのまま）。束の見出し（``#``）の下に収めるため。

    閉じていないフェンスは末尾で閉じる（写した先で、後ろの束の本文を巻き込まないため）。
    """
    rows = list(_scan(text))
    out = [
        "#" + line if outside and (mark := _HEADING.match(line)) and len(mark.group(1)) < 6 else line
        for line, outside, _ in rows
    ]
    open_fence = rows[-1][2]
    return "\n".join([*out, open_fence] if open_fence else out)


def _split_frontmatter(text: str) -> tuple[str | None, str]:
    """先頭の frontmatter（``---`` の行で囲んだ区画。中身が空でもよい）と、その後ろの本文に分ける。"""
    if not text.startswith("---\n"):
        return None, text
    end = text.find("\n---\n", 3)
    return (None, text) if end < 0 else (text[4:end], text[end + 5 :])


def _parse_bundle(unit: str, data: bytes) -> Bundle:
    try:
        text = data.decode("utf-8-sig").replace("\r\n", "\n")
    except UnicodeDecodeError:
        return Bundle(unit, error="invalid_encoding")
    description = _description(text.encode("utf-8"))[0]
    text = _split_frontmatter(text)[1]
    description = description or _summary(text.encode("utf-8"))
    overview: list[str] = []
    people: list[tuple[str, list[str]]] = []
    for line, outside, _ in _scan(text):
        match = _PERSON.match(line) if outside else None
        name = _nfc(_CLOSING.sub("", match.group(1)).strip()) if match else ""
        if name:
            people.append((name, []))
        elif people:
            people[-1][1].append(line)
        else:
            overview.append(line)
    names = [name for name, _ in people]
    if len(set(names)) != len(names):
        return Bundle(unit, description=description, error="duplicate_heading")
    return Bundle(
        unit,
        description=description,
        overview="\n".join(overview).strip("\n"),
        people=tuple(Person(name, "\n".join(body).strip("\n")) for name, body in people),
    )


def _unit_paths(root: Path) -> list[tuple[str, Path]]:
    """名簿のフォルダにある束と、フォルダからの相対パス（自社・パートナーの名前順）。"""
    found: list[tuple[str, Path]] = []
    members = root / f"{MEMBERS}.md"
    if members.exists() or _is_link(members):
        found.append((MEMBERS, Path(members.name)))
    partners = root / PARTNERS
    if _is_link(partners):
        raise RosterError("symlink_rejected")
    if partners.is_dir():
        # 同期や OS が置く隠しファイル（``._x.md`` など）は名簿ではない
        files = sorted((p for p in partners.glob("*.md") if not p.name.startswith(".")), key=lambda p: _nfc(p.stem))
        found.extend((f"{PARTNERS}/{_nfc(path.stem)}", Path(PARTNERS) / path.name) for path in files)
    return found


def read_roster(folder: Path) -> list[Bundle]:
    """名簿のフォルダの束を、自社・パートナー（名前順）の順で返す。

    渡されたフォルダ自体・``members.md``・``partners/``・各ファイルがリンクなら拒む（祖先のリンクは解決して
    通す。同期フォルダへ別名のリンクを張る使い方があるため）。束が 1 つも無ければ ``roster_not_found``。
    読めない束（大きすぎる・UTF-8 でない・同じ見出しが 2 つ・名前が検査に通らない）は、``error`` 付きで返す。
    """
    if _is_link(folder):
        raise RosterError("symlink_rejected")
    if not folder.is_dir():
        raise RosterError("roster_not_found")
    root = folder.resolve()
    bundles: list[Bundle] = []
    for unit, relative in _unit_paths(root):
        try:
            _check_unit(unit)
            data = _read(_safe_path(root, relative))
            if data is not None:
                bundles.append(_parse_bundle(unit, data))
        except RosterError as exc:
            bundles.append(Bundle(unit, error=exc.reason))
        except OSError as exc:  # ほかのアプリが掴んでいる・同期の実体を取れない、など。その束だけ読めない扱いにする
            bundles.append(Bundle(unit, error=type(exc).__name__))
    if not bundles:
        raise RosterError("roster_not_found")
    return bundles


#: 選択。束 → 選んだ人の名前。``None`` は「その時点の全員」（``--only`` に束だけを書いたとき）。空集合は、
#: 人を持たない束を束ごと選んだ記録（後から名簿に人ができても、その人たちを選んだことにはしない）。
Selection = dict[str, frozenset[str] | None]


def parse_only(tokens: list[str]) -> Selection:
    """``--only`` の値（``<束>`` か ``<束>:<人>``）を選択にする。束だけを書けば、その時点の全員。"""
    whole: set[str] = set()
    people: dict[str, set[str]] = {}
    for raw in tokens:
        unit, sep, person = _nfc(raw).partition(":")
        unit = _check_unit(unit)
        if not sep:
            whole.add(unit)
        elif person.strip():
            people.setdefault(unit, set()).add(person.strip())
        else:
            raise RosterError("invalid_unit")
    return {unit: None if unit in whole else frozenset(people[unit]) for unit in [*people, *whole]}


def read_selection(team: str) -> Selection:
    """取り込みが作った ``team.md`` の frontmatter から、前回の選択を読み戻す。

    記録が無い・読めない・形が違う（取り込みが作っていない ``team.md``）ときは空を返す。
    """
    header = _split_frontmatter(team.replace("\r\n", "\n"))[0]
    if header is None:
        return {}
    try:
        recorded = (yaml.safe_load(header) or {}).get(_SELECTION_KEY)
        if not isinstance(recorded, dict):
            return {}
        selection: Selection = {}
        for unit, names in recorded.items():
            if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
                return {}
            selection[_check_unit(_nfc(str(unit)))] = frozenset(_nfc(name) for name in names)
        return selection
    except (yaml.YAMLError, AttributeError, RosterError):
        return {}


def render(bundles: list[Bundle], chosen: dict[str, frozenset[str]]) -> str:
    """選んだ人から ``team.md`` の全文を作る。``chosen`` は束 → 選んだ人（人を持たない束は空集合）。

    先頭の frontmatter に選択を記録する（束と人は名簿の順。人を持たない束は空の一覧）。
    """
    picked = [bundle for bundle in bundles if bundle.unit in chosen]
    record = {b.unit: [p.name for p in b.people if p.name in chosen[b.unit]] for b in picked}
    header = yaml.safe_dump(
        {_SELECTION_KEY: record}, allow_unicode=True, sort_keys=False, default_flow_style=False, width=4096
    )
    parts = [f"---\n{header}---\n", _NOTE]
    for bundle in picked:
        section = [f"# {bundle.label}"]
        chunks = [bundle.overview] + [
            f"## {person.name}\n\n{person.body}".rstrip("\n")
            for person in bundle.people
            if person.name in chosen[bundle.unit]
        ]
        body = "\n\n".join(chunk for chunk in chunks if chunk)
        if body:
            section.append(_demote(body))
        parts.append("\n\n".join(section) + "\n")
    return "\n".join(parts)


def _resolve(
    bundles: list[Bundle], selection: Selection, *, explicit: bool
) -> tuple[dict[str, frozenset[str]], list[dict], list[str]]:
    """選択を今の名簿に当てる。``explicit``（``--only``）で名簿に無い・読めないものを指したら拒む。

    前回の選択から読み戻したときは、名簿に見つからない束・人を ``missing`` に集めて外し、名簿にはあるが
    いま読めない束を ``unreadable`` に集める（読めないだけの束を、見つからないものとして外さないため）。
    """
    by_unit = {bundle.unit: bundle for bundle in bundles}
    chosen: dict[str, frozenset[str]] = {}
    missing: list[dict] = []
    unreadable: list[str] = []
    for unit, names in selection.items():
        bundle = by_unit.get(unit)
        if bundle is None or bundle.error:
            if explicit:
                raise RosterError((bundle.error if bundle else None) or "unit_not_found")
            if bundle is None:
                missing.append({"unit": unit, "name": None})
            else:
                unreadable.append(unit)
            continue
        available = frozenset(person.name for person in bundle.people)
        # None は今の全員。人を持たなくなった束は束ごと入れ、前回の人は見つからない扱いにする。束ごと選んだ記録
        # （空集合）の束に後から人ができたときは、誰も選ばれていないので外れる（利用者が選び直す）。
        wanted = available if names is None else names
        gone = wanted - available
        if gone and explicit:
            raise RosterError("person_not_found")
        missing.extend({"unit": unit, "name": name} for name in sorted(gone))
        if wanted & available or not available:
            chosen[unit] = wanted & available
    return chosen, missing, unreadable


def _choose(
    bundles: list[Bundle], before: bytes | None, only: list[str]
) -> tuple[dict[str, frozenset[str]], list[dict], str | None]:
    """今回の選択・名簿に見つからないもの・取り込めない理由。``only`` → 前回の選択 → 読める束の全員、の順で決める。

    理由は、一覧を返してから失敗にするために値で返す（``selected_bundle_unreadable`` = 前回選んだ束がいま読めない /
    ``empty_selection`` = 選んだ人が名簿に 1 人も残っていない / ``no_readable_bundle`` = 読める束が 1 つも無い）。
    """
    try:
        previous = read_selection(before.decode("utf-8")) if before is not None and not only else {}
    except UnicodeDecodeError:
        previous = {}
    if not only and not previous:
        chosen = {b.unit: frozenset(p.name for p in b.people) for b in bundles if not b.error}
        return chosen, [], None if chosen else "no_readable_bundle"
    chosen, missing, unreadable = _resolve(bundles, parse_only(only) if only else previous, explicit=bool(only))
    return chosen, missing, "selected_bundle_unreadable" if unreadable else None if chosen else "empty_selection"


def _listing(bundles: list[Bundle], chosen: dict[str, frozenset[str]]) -> list[dict]:
    """束と人の一覧と、今回の選択（本文は含めない）。

    ``key`` は ``--only`` にそのまま渡せる値（画面が ``束:人`` を組み立てなくて済むように）。人を持たない束は
    束そのものが 1 つの選択肢なので、数は 1 つ中の 0 か 1。
    """
    listing = []
    for bundle in bundles:
        picked = chosen.get(bundle.unit)
        people = [
            {
                "name": person.name,
                "key": f"{bundle.unit}:{person.name}",
                "selected": picked is not None and person.name in picked,
            }
            for person in bundle.people
        ]
        listing.append(
            {
                "unit": bundle.unit,
                "kind": bundle.kind,
                "name": bundle.name,
                "description": bundle.description,
                "selected": picked is not None,
                "selected_count": sum(person["selected"] for person in people) if people else int(picked is not None),
                "total": len(people) or 1,
                "people": people,
                **({"error": bundle.error} if bundle.error else {}),
            }
        )
    return listing


def import_roster(project: Path, folder: Path, only: list[str], *, dry_run: bool, yes: bool) -> dict:
    """名簿のフォルダから選んだ人を、登録済みの案件の ``0_KeyContext/team.md`` へ取り込む。

    ``only`` が空なら、``team.md`` があれば前回と同じ人、無ければ読める束の全員。結果は ``result``:
    ``created``（無かったので作った）/ ``unchanged``（同じ）/ ``replaced``（違い、``yes`` で置き換えた）/
    ``not_replaced``（違うが ``yes`` が無いので置き換えなかった）/ ``dry_run``（書かなかった）/
    ``failed``（``reason`` 付き。何も書いていない）。``state`` は書く前に比べた結果（``absent`` / ``same`` /
    ``differs``）。``bundles`` は束と人の一覧と、今回の選択。本文は返さない。
    """
    payload: dict = {"project": str(project), "roster_dir": str(folder), "team_file": TEAM_FILE.as_posix()}
    try:
        if registered_org_id(project) is None:
            raise RosterError("project_not_registered")
        bundles = read_roster(folder)
        target = _safe_path(project, TEAM_FILE)
        before = _read(target)
        chosen, payload["missing"], problem = _choose(bundles, before, only)
        payload["bundles"] = _listing(bundles, chosen)
        if problem:
            raise RosterError(problem)
        data = render(bundles, chosen).encode("utf-8")
        payload["bytes"] = len(data)
        if len(data) > MAX_TEAM_BYTES:
            raise RosterError("team_too_large")
        state = payload["state"] = "absent" if before is None else "same" if before == data else "differs"
        if dry_run:
            return {**payload, "result": "dry_run"}
        if state == "same":
            return {**payload, "result": "unchanged"}
        if state == "differs" and not yes:
            return {**payload, "result": "not_replaced"}
        ProjectMemory._atomic_write(target, data)
        return {**payload, "result": "created" if state == "absent" else "replaced"}
    except RosterError as exc:
        return {**payload, "result": "failed", "reason": exc.reason}
    except OSError as exc:
        return {**payload, "result": "failed", "reason": type(exc).__name__}
