"""プロジェクトの会話と、その会話用フォルダ（#3364）。犬に依らない置き場とロックの事実だけを持つ。

会話のたびに、檻は会話ごとの一時フォルダ（会話用フォルダ、``confinement.conversation_session_tmp``）を使い、
次のターンのために残す。会話の終わりを doggies は知らないので、片付ける側（容量の整理）は「そのプロジェクトに
記録が残っている会話」から会話用フォルダを引く。フォルダ名からプロジェクトを逆算しない。

犬の名前を持たない ``commands/`` 直下に置くのは、片付ける犬がほかの犬の置き場を名前で知らないため（#3336）。
種別ごとの事実（記録・ターンの置き場と形、開いた日時の項目、再開用の記録、識別子の接頭辞）はデータで持ち、
犬のコードは import しない。識別子は会話を始める側（各犬の ``chat``）と同じ文字列でなければならず、
一致は ``tests/commands/test_conversation_folders.py`` の契約テストで固定する。

- 最後に使った日時: 記録の「開いた日時」と、その会話のターンの ``at`` のうち最も新しいもの。フォルダの更新日時は
  使わない（同期後はあてにならない）。どれも読めなければ ``None``
- パスの形: 識別子に入るプロジェクトのパスは、会話を始めた経路で形が違う（Windows の desktop は拡張長の形）。
  同じ会話でも形ごとに会話用フォルダが別になるので、片付ける側は ``project_forms`` の全部の形で引く
- 消すと失うもの（``continuation``）: 再開用の記録を持つ種別で、最新のターンの再開用の記録があれば ``restored``
  （次に開くと書き戻す）。それ以外は ``lost``（その会話の続きができなくなる）
"""

from __future__ import annotations

import json
import os
import stat
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from doggies.commands import session_lock
from doggies.paths import long_path
from doggies.services import confinement

RESTORED = "restored"
LOST = "lost"
# 識別子に入るプロジェクトのパスの形（``project_forms``）。
PLAIN = "plain"
EXTENDED = "extended"
_EXTENDED = "\\\\?\\"
_EXTENDED_UNC = "\\\\?\\UNC\\"


@dataclass(frozen=True)
class _Kind:
    records: Path
    turns: Path
    turn_suffix: str  # ``.json``（JSON 1 個）か ``.md``（``---`` で囲んだ ``key: <JSON>`` の行）
    opened: str  # 記録の「開いた日時」の項目。``updated_at`` は ISO 形式、``run_id`` は RunLog の id
    resume: Path | None  # ターンごとの再開用の記録（``{key}-{turn}.json``）。無い種別は ``None``
    prefix: str


# ``prefix`` は会話用フォルダを引く識別子の一部。変えると既存の会話の再開状態を見失うので、
# `husky-session`・`doberman-session` のまま残す（#3461）。
# 種別の名前は ``session_lock`` の会話の種別と同じ。会話を持つ犬を足したら 1 行足す。
_KINDS: dict[str, _Kind] = {
    "husky": _Kind(
        records=Path(".doggies/chat/husky/sessions"),
        turns=Path(".doggies/chat/husky/turns"),
        turn_suffix=".json",
        opened="updated_at",
        resume=Path(".doggies/chat/husky/resume"),
        prefix="husky-session",
    ),
    "doberman": _Kind(
        records=Path(".doggies/chat/doberman/sessions"),
        turns=Path(".doggies/chat/doberman/turns"),
        turn_suffix=".md",
        opened="run_id",
        resume=None,
        prefix="doberman-session",
    ),
}


@dataclass(frozen=True)
class Conversation:
    kind: str
    key: str
    record: str  # 記録のプロジェクトからの相対パス（POSIX）
    last_used: datetime | None  # 現地時刻（タイムゾーンなし）
    continuation: str
    state: str | None  # 片付けてはいけない状態の理由名（``conversation_deleting`` など）。無ければ ``None``


def kinds() -> tuple[str, ...]:
    return tuple(_KINDS)


def conversation_id(kind: str, project: Path, key: str) -> str:
    """会話用フォルダを引く識別子。``project`` は ``Path.resolve()`` 済みのもの（会話を始める側と同じ）。"""
    return f"{_KINDS[kind].prefix}::{project}::{key}"


def acquire_lock(kind: str, project: Path, key: str) -> session_lock.SessionLock:
    """その会話のロック（会話のプロセスが動いている間は持たれている）。``SessionBusy`` / ``SessionLockError``。"""
    return session_lock.acquire_session_lock(project, key, dog=kind)


def project_forms(project: Path) -> dict[str, Path]:
    """会話を始めた側が識別子に入れうる、プロジェクトのパスの形（``PLAIN`` / ``EXTENDED``）。

    会話を始める側は ``Path(dir).resolve()`` をそのまま識別子に入れ、``resolve`` は拡張長の接頭辞（``\\\\?\\``）を
    保つ。Windows の desktop は ``std::fs::canonicalize`` した接頭辞つきのパスを渡し、CLI は普通のパスを渡すので、
    同じ会話でも起動した経路で会話用フォルダが別になる。片付ける側は両方の形で引く（Windows 以外は 1 つ）。
    """
    if os.name != "nt":
        return {PLAIN: project}
    text = str(project)
    if text.startswith(_EXTENDED_UNC):
        text = "\\\\" + text[len(_EXTENDED_UNC) :]
    elif text.startswith(_EXTENDED):
        text = text[len(_EXTENDED) :]
    # 拡張長の形は desktop が渡す綴りを組み立てたもの（識別子の値）。開くための ``paths.long_path`` は使わない。
    extended = _EXTENDED_UNC + text[2:] if text.startswith("\\\\") else _EXTENDED + text
    return {PLAIN: Path(text), EXTENDED: Path(extended)}


def conversation_folder(kind: str, project: Path, key: str, form: str = PLAIN) -> Path | None:
    """その会話の、``form`` の形のパスで始めたときの会話用フォルダ。会話用フォルダを持たない enforcement は ``None``。

    ``confinement.conversation_session_tmp`` は無ければ作る。作られたかどうかは ``folders_parent`` の中身と
    比べて呼び出し側が判断する。
    """
    return confinement.conversation_session_tmp(conversation_id(kind, project_forms(project)[form], key))


def folders_parent() -> Path | None:
    """会話用フォルダが並ぶフォルダ。会話用フォルダを持たない enforcement は ``None``。

    置き場は enforcement ごとに違うので、使い捨ての識別子で 1 つ引いて親を得る。引いたフォルダは
    この呼び出しが作ったもの（識別子が毎回新しい）なので、空のまま消す。
    """
    probe = confinement.conversation_session_tmp(f"conversation-folders-probe::{uuid4().hex}")
    if probe is None:
        return None
    probe.rmdir()
    return probe.parent


# ---------------------------------------------------------------------------
# 記録を読む
# ---------------------------------------------------------------------------


def _read(project: Path, relative: Path, name: str) -> bytes | None:
    """プロジェクトの中のファイルを読む。無ければ ``None``。リンクはたどらず ``ValueError``。"""
    with session_lock.pinned_directory(project, relative) as (folder, _fd):
        path = folder / name
        try:
            info = path.lstat()
        except FileNotFoundError:
            return None
        if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("linked_entry")
        with open(long_path(path), "rb") as stream:
            return stream.read()


def _names(project: Path, relative: Path, pattern: str) -> list[str]:
    try:
        with session_lock.pinned_directory(project, relative) as (folder, _fd):
            return sorted(path.name for path in folder.glob(pattern))
    except FileNotFoundError:
        return []


def _local(value: datetime) -> datetime:
    return value.astimezone().replace(tzinfo=None) if value.tzinfo is not None else value


def _iso(value: object) -> datetime | None:
    try:
        return _local(datetime.fromisoformat(value)) if isinstance(value, str) else None
    except ValueError:
        return None


def _run_stamp(value: object) -> datetime | None:
    try:
        return datetime.strptime(value[:15], "%Y%m%d-%H%M%S") if isinstance(value, str) else None
    except ValueError:
        return None


def _turn_fields(kind: _Kind, raw: bytes) -> dict:
    text = raw.decode("utf-8")
    if kind.turn_suffix == ".json":
        value = json.loads(text)
        return value if isinstance(value, dict) else {}
    if not text.startswith("---\n"):
        return {}
    head, separator, _reply = text[4:].partition("\n---\n")
    fields = {}
    for line in head.splitlines() if separator else ():
        name, colon, value = line.partition(": ")
        if colon:
            fields[name] = json.loads(value)
    return fields


def _turns(project: Path, kind: _Kind) -> dict[str, list[tuple[datetime, str]]]:
    """会話ごとの ``(at, ターンの名前)``。読めないターンは数えない（最後に使った日時が古く見えることはない）。"""
    found: dict[str, list[tuple[datetime, str]]] = {}
    for name in _names(project, kind.turns, f"tk1-*{kind.turn_suffix}"):
        run_id = name[: -len(kind.turn_suffix)]
        try:
            raw = _read(project, kind.turns, name)
            fields = _turn_fields(kind, raw) if raw is not None else {}
        except (OSError, ValueError, UnicodeError):
            continue
        at, key = _iso(fields.get("at")), fields.get("session_key")
        if at is not None and isinstance(key, str) and fields.get("run_id") == run_id:
            found.setdefault(key, []).append((at, run_id))
    return found


def _conversation(project: Path, name: str, kind: _Kind, key: str, turns: list[tuple[datetime, str]]) -> Conversation:
    record = (kind.records / f"{key}.json").as_posix()
    try:
        raw = _read(project, kind.records, f"{key}.json")
        value = json.loads(raw.decode("utf-8")) if raw is not None else None
    except (OSError, ValueError, UnicodeError):
        value = None
    if not isinstance(value, dict) or value.get("session_key") != key:
        return Conversation(name, key, record, None, LOST, "conversation_record_unreadable")
    opened = _iso(value.get(kind.opened)) if kind.opened == "updated_at" else _run_stamp(value.get(kind.opened))
    stamps = [stamp for stamp in (opened, *(at for at, _ in turns)) if stamp is not None]
    continuation = LOST
    if kind.resume is not None and turns:
        _, latest = max(turns)
        if os.path.lexists(long_path(project / kind.resume / f"{key}-{latest}.json")):
            continuation = RESTORED
    state = "conversation_deleting" if value.get("deleting") else None
    return Conversation(name, key, record, max(stamps, default=None), continuation, state)


def list_conversations(project: Path) -> list[Conversation]:
    """そのプロジェクトに記録が残っている会話（全種別）。記録の名前が会話の鍵の形でないものは数えない。"""
    found = []
    for name, kind in _KINDS.items():
        turns = _turns(project, kind)
        for filename in _names(project, kind.records, "sk1-*.json"):
            key = filename[: -len(".json")]
            if session_lock.SESSION_KEY_RE.fullmatch(key):
                found.append(_conversation(project, name, kind, key, turns.get(key, [])))
    return found


def read_conversation(project: Path, kind: str, key: str) -> Conversation | None:
    """1 つの会話を読み直す。記録が無ければ ``None``。"""
    spec = _KINDS[kind]
    if _read(project, spec.records, f"{key}.json") is None:
        return None
    # stellar:debt(perf) 会話の鍵はターンの中にしか無いので、種別のターンを全部読む。upgrade: 会話ごとの索引。
    return _conversation(project, kind, spec, key, _turns(project, spec).get(key, []))
