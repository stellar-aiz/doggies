"""プロジェクトの会話と、その会話用フォルダ（#3364）。犬に依らない置き場とロックの事実だけを持つ。

会話のたびに、檻は会話ごとの一時フォルダ（会話用フォルダ、``confinement.conversation_session_tmp``）を使い、
次のターンのために残す。会話の終わりを doggies は知らないので、片付ける側（容量の整理）は「そのプロジェクトに
記録が残っている会話」から会話用フォルダを引く。フォルダ名からプロジェクトを逆算しない。

犬の名前を持たない ``commands/`` 直下に置くのは、片付ける犬がほかの犬の置き場を名前で知らないため（#3336）。
種別ごとの事実（記録・履歴の置き場、開いた日時の項目、識別子の接頭辞）はデータで持ち、
犬のコードは import しない。識別子は会話を始める側（各犬の ``chat``）と同じ文字列でなければならず、
一致は ``tests/commands/test_conversation_folders.py`` の契約テストで固定する。

- 最後に使った日時: 記録の「開いた日時」と、その会話の履歴（1 会話 1 JSONL、Issue #384）の各行の ``at`` のうち
  最も新しいもの。フォルダの更新日時は使わない（同期後はあてにならない）。どれも読めなければ ``None``
- パスの形: 識別子に入るプロジェクトのパスは、会話を始めた経路で形が違う（Windows の desktop は拡張長の形）。
  同じ会話でも形ごとに会話用フォルダが別になるので、片付ける側は ``project_forms`` の全部の形で引く
- 消すと、Provider が覚えている会話の続き（再開データ）も消える。発言履歴は残り、続けるにはその会話から
  新しく始める（分岐。Issue #387）。自動では作り直さない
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
from doggies.commands.conversation_history import parse_lines
from doggies.paths import long_path
from doggies.services import confinement

# 識別子に入るプロジェクトのパスの形（``project_forms``）。
PLAIN = "plain"
EXTENDED = "extended"
_EXTENDED = "\\\\?\\"
_EXTENDED_UNC = "\\\\?\\UNC\\"


@dataclass(frozen=True)
class _Kind:
    records: Path
    history: Path  # 会話ごとの ``{key}.jsonl``（1 ターン 1 行）
    opened: str  # 記録の「開いた日時」の項目。``updated_at`` は ISO 形式、``run_id`` は RunLog の id
    prefix: str


# ``prefix`` は会話用フォルダを引く識別子の一部。変えると既存の会話の再開状態を見失うので、
# `husky-session`・`doberman-session` のまま残す（#3461）。
# 種別の名前は ``session_lock`` の会話の種別と同じ。会話を持つ犬を足したら 1 行足す。
_KINDS: dict[str, _Kind] = {
    "husky": _Kind(
        records=Path(".doggies/chat/husky/sessions"),
        history=Path(".doggies/chat/husky/history"),
        opened="updated_at",
        prefix="husky-session",
    ),
    "doberman": _Kind(
        records=Path(".doggies/chat/doberman/sessions"),
        history=Path(".doggies/chat/doberman/history"),
        opened="run_id",
        prefix="doberman-session",
    ),
}

# 案件の反復調査を判定する依頼の記録（会話ごとの履歴）。参照側は犬の名前や配置を持たない。
RESEARCH_HISTORY = _KINDS["husky"].history


@dataclass(frozen=True)
class Conversation:
    kind: str
    key: str
    record: str  # 記録のプロジェクトからの相対パス（POSIX）
    last_used: datetime | None  # 現地時刻（タイムゾーンなし）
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


def _turn_times(project: Path, kind: _Kind, key: str) -> list[datetime]:
    """その会話の履歴の各行の ``at``。読めない履歴は数えない（最後に使った日時が古く見えることはない）。"""
    try:
        raw = _read(project, kind.history, f"{key}.jsonl")
        rows = parse_lines(raw)[0] if raw is not None else []
    except (OSError, ValueError, UnicodeError):
        return []
    return [at for row in rows if (at := _iso(row.get("at"))) is not None]


def _conversation(project: Path, name: str, kind: _Kind, key: str) -> Conversation:
    record = (kind.records / f"{key}.json").as_posix()
    try:
        raw = _read(project, kind.records, f"{key}.json")
        value = json.loads(raw.decode("utf-8")) if raw is not None else None
    except (OSError, ValueError, UnicodeError):
        value = None
    if not isinstance(value, dict) or value.get("session_key") != key:
        return Conversation(name, key, record, None, "conversation_record_unreadable")
    opened = _iso(value.get(kind.opened)) if kind.opened == "updated_at" else _run_stamp(value.get(kind.opened))
    stamps = [stamp for stamp in (opened, *_turn_times(project, kind, key)) if stamp is not None]
    state = "conversation_deleting" if value.get("deleting") else None
    return Conversation(name, key, record, max(stamps, default=None), state)


def list_conversations(project: Path) -> list[Conversation]:
    """そのプロジェクトに記録が残っている会話（全種別）。記録の名前が会話の鍵の形でないものは数えない。"""
    found = []
    for name, kind in _KINDS.items():
        for filename in _names(project, kind.records, "sk1-*.json"):
            key = filename[: -len(".json")]
            if session_lock.SESSION_KEY_RE.fullmatch(key):
                found.append(_conversation(project, name, kind, key))
    return found


def read_conversation(project: Path, kind: str, key: str) -> Conversation | None:
    """1 つの会話を読み直す。記録が無ければ ``None``。"""
    spec = _KINDS[kind]
    if _read(project, spec.records, f"{key}.json") is None:
        return None
    return _conversation(project, kind, spec, key)
