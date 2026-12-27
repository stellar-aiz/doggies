"""会話の履歴と分岐（Issue #371・#383・#387）。発言は案件内の履歴に記録し、続きの記憶は Provider に任せる。

既存の会話は、記録に残したセッションIDで Provider の再開機能に続けさせる（Issue #387）。過去の発言を通常の再開に
添えない。Provider が再開先を見つけられなかったら（``resume_state_missing``）、元の会話には送らずに止め、
この会話から新しく始める（分岐）よう案内する。開き直しても自動では作り直さない。

履歴を最初の依頼に添えるのは、記録にセッションが無いのに確定した発言がある会話（分岐で作った直後の会話）だけ
（:func:`open_conversation`）。履歴に読めない行があれば :class:`HistoryError` で止める（一部だけで送らない）。

履歴の形（Issue #384・#412）: 1 会話 1 JSONL ``.doggies/chat/{dog}/history/{key}.jsonl``、保存した 1 ターンにつき
1 行。両犬で同じ行の項目（:data:`TURN_FIELDS`）と保存・読込・検証・複製をここに置く（:func:`append_turn` /
:func:`read_turns`）。``outcome`` は completed（完了）・stopped（停止・上限で途中まで）・failed（失敗。途中までの応答を
残す）で、送らなかった依頼は書かない。分岐と履歴の再投入に使うのは完了と停止だけで、失敗は渡さない。犬が足す項目
（Husky の上限の名前 ``stop_reason``、Doberman の基本文脈・共有メモリの変化）はそのまま残す。会話の鍵・セッション・
作成元は行に書かない（ファイル名と会話の記録が持つ）。保存は末尾への追記だけで、会話の鍵を持つ 1 プロセスだけが書く。
末尾に改行の無い断片（書き込みの中断）は読むときに除き、その会話は開かずに止め（Provider を呼ばない）、追記も拒む
（断片に次のターンを連結しない）。断片までの閲覧と分岐はできる。改行済みの不正な行があれば、その会話だけ読めない。

会話の作成元（Issue #383）: 端末・OS ユーザーごとのランダムな ID（:func:`client_id`）を個人設定の置き場に一度だけ作り、
新しい会話の記録に ``client_id`` として残す。host だけが読み、檻の子には起動引数で値だけを渡す。既存の会話に後から
付けない（最初に開いた人へ付け替えない）。本人認証やアクセス制御には使わない。

続けるか分けるか（Issue #383）: 既存の会話を元のまま続けてよいのは、記録の作成元とこの端末の ID がどちらも有効で
一致し、Provider（利用者が設定で選んだ接続先）も同じときだけ（:func:`fork_reason`）。判定は会話を開くときに 1 度だけ
行い、``chat_origin`` に名前で残す。分岐なら会話を始めずに止め（:class:`ForkRequired`）、CLI には理由と分岐のしかたを、
wire の ``error`` には理由の名前 ``fork_reason`` を出す。Desktop はそれを受けて分岐の操作を出す（一覧では判定しない）。
分岐（:func:`fork`。各犬の ``fork-chat``）は会話を開く経路とは別の操作で、新しい会話に元の確定した発言を
新しい会話の履歴として独立してコピーする。新しい会話の記録にはセッションが無いので、``chat --chat-key`` で開くと
最初の依頼に 1 度だけ添える。祖先はたどらない（元が分岐なら、元に
コピー済みの発言をそのままコピーする）。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

import click

from doggies.commands import pinned_files
from doggies.commands.pinned_files import JournalError
from doggies.commands.session_lock import acquire_session_lock, pinned_directory, validate_session_key
from doggies.services.llm.factory import preallocates_session_id

if TYPE_CHECKING:
    from doggies.services.runlog import RunLog

# この端末・OS ユーザーの ID の置き場（個人設定の置き場 ``~/.doggies/config`` の中）と形。
CLIENT_ID_FILE = "client-id"
CLIENT_ID = re.compile(r"[0-9a-f]{32}\Z")
# RunLog の stage。会話の土台（``ConversationHost``）と同じ。
STAGE = "chat-host"

# 履歴の 1 行の共通の項目と、ターンの終わり方。
TURN_FIELDS = ("run_id", "at", "outcome", "prompt", "reply")
OUTCOMES = ("completed", "stopped", "failed")
TURN_KEY = re.compile(r"tk1-[0-9a-f]{32}\Z")
HISTORY_NAME = re.compile(r"sk1-[0-9a-f]{32}\.jsonl")

# 添えた履歴と依頼を合わせた 1 回分の上限（バイト）。超えたら送らずに止める。
# stellar:debt(scope) 両 Provider 共通の控えめな固定値（約 20 万トークン）。upgrade: AC-6 の計測で Provider 別に。
LIMIT_BYTES = 400_000

# 履歴を添える理由（RunLog の ``history_rebuild``）。記録にセッションが無いのに発言がある（分岐した直後の会話）。
NO_SESSION = "no_session"

# 送れない理由（``not_sent`` / ``history_rebuild_refused``）。
HISTORY_UNREADABLE = "history_unreadable"
HISTORY_TOO_LONG = "history_too_long"
# 末尾に改行の無い断片が残っている（書き込みの中断、Issue #384）。会話を開くときは ``history_rebuild_refused`` で
# 送らずに止め、それでも保存に来たら追記しない（各犬の履歴の保存の失敗）。
HISTORY_TAIL_INCOMPLETE = "history_tail_incomplete"
# 分岐しなかった理由（``chat_fork_refused``）。
FORK_SOURCE_MISSING = "fork_source_missing"  # 分岐元の記録が無い・読めない
FORK_SOURCE_EMPTY = "fork_source_empty"  # 分岐元に確定した発言が無い（失敗したターンだけ・発言が無い）
FORK_WRITE_FAILED = "fork_write_failed"  # 新しい会話のターンか記録を書けなかった

# 元のまま続けられない理由（``chat_origin`` の ``fork_reason``）。
ORIGIN_ABSENT = "origin_absent"  # 記録に作成元が無い（旧会話・ID を用意できなかった端末で作った会話）
CLIENT_UNAVAILABLE = "client_unavailable"  # この端末の ID を用意できなかった
OTHER_CLIENT = "other_client"  # 別の端末・OS ユーザーが作った会話
OTHER_PROVIDER = "other_provider"  # 記録と違う Provider を選んだ
# Provider が再開先のセッションを見つけられなかった（Issue #387）。Provider の例外の ``reason`` と同じ名前
# （commands は Provider の実装を import しない。``tests/test_provider_boundaries.py``）。
RESUME_STATE_MISSING = "resume_state_missing"

# 元のまま続けられない理由の利用者向けの文（CLI の案内）。Desktop は同じ名前を自分の文で示す。
_FORK_REASONS = {
    ORIGIN_ABSENT: "作成元の記録が無い会話（以前の版で作られた会話など）のため",
    CLIENT_UNAVAILABLE: "この端末の ID を用意できないため",
    OTHER_CLIENT: "別の端末または別の OS ユーザーが作った会話のため",
    OTHER_PROVIDER: "作ったときと違う接続先が選ばれているため",
    RESUME_STATE_MISSING: "接続先にこの会話の続きが見つからなかったため",
}


_MESSAGES = {
    HISTORY_UNREADABLE: "この会話の履歴に読めない記録があるため、一部だけでは続きを始められません。",
    HISTORY_TOO_LONG: (
        "この会話の履歴が長すぎるため、この端末では続きを始められませんでした。履歴と入力した依頼はそのまま残っています。"
        "必要な内容を選んで、新しい会話に貼り付けて依頼してください。"
    ),
    HISTORY_TAIL_INCOMPLETE: (
        "この会話の履歴の末尾が途中で切れているため、続きを保存できません。この会話から新しく始めてください。"
    ),
    FORK_SOURCE_MISSING: "分岐元の会話が見つからない・読めないため、新しい会話を作りませんでした。",
    FORK_SOURCE_EMPTY: (
        "分岐元の会話に引き継げる発言が無いため、新しい会話を作りませんでした。新しい会話から始めてください。"
    ),
    FORK_WRITE_FAILED: "新しい会話を作れませんでした。元の会話は変わっていません。",
}


class ForkRequired(click.ClickException):
    """元の会話には続けられない（Issue #383）。``fork_reason`` は wire の ``error`` に名前で載る（Desktop が読む）。"""

    def __init__(self, message: str, fork_reason: str) -> None:
        super().__init__(message)
        self.fork_reason = fork_reason
        self.wire_payload = {"fork_reason": fork_reason}


class HistoryError(ValueError):
    """履歴から続けられない。``reason`` は上の名前で RunLog と wire に出る。文面は利用者向けで、本文は含めない。"""

    def __init__(self, reason: str) -> None:
        super().__init__(_MESSAGES[reason])
        self.reason = reason


def record_reldir(dog: str) -> Path:
    """会話の記録の置き場。保存先の名前 ``sessions/`` は変えない（#3461。過去の会話をそのまま開くため）。"""
    return Path(".doggies/chat") / dog / "sessions"


def read_record(project: Path, dog: str, key: str) -> dict | None:
    """会話の記録 ``sessions/{key}.json`` を読む（Issue #412）。無ければ ``None``、形が違えば :class:`JournalError`。

    両犬で同じ形: 題名 ``title``・Provider ``backend``・セッション ``session_id``（最初の送信で 1 度だけ書く）・
    作成元 ``client_id``。会話 ID はファイル名。犬が足す項目（Doberman の整理ルールを読んだ印
    ``maintenance_consulted``）はそのまま返す。ほかの項目は見ない（以前の版が書いた項目が残っていてもよい）。
    """
    validate_session_key(key)
    record = pinned_files.read_document(project, record_reldir(dog), f"{key}.json")
    if record is None:
        return None
    if (
        # セッションの項目は必ずある。null は「まだ送っていない・分岐した直後」、項目ごと無い記録は壊れている
        # （履歴を貼り直して始める分岐の扱いにしない。Issue #412）
        "session_id" not in record
        or record.get("backend") not in ("claude", "codex")
        or any(
            record.get(field) is not None and not isinstance(record[field], str)
            for field in ("title", "session_id", "client_id")
        )
    ):
        raise JournalError("invalid_chat_record")
    return record


def write_record(project: Path, dog: str, key: str, record: dict, *, exclusive: bool = False) -> None:
    """会話の記録を丸ごと置き換える（``exclusive`` なら新しく作る）。書くのは会話の鍵を持つ 1 プロセスだけ。

    書くのは作るとき・最初の送信のセッション・題名・犬の印を変えるときだけで、ターンごとには書かない。
    """
    validate_session_key(key)
    pinned_files.publish_document(project, record_reldir(dog), f"{key}.json", record, exclusive=exclusive)


def history_reldir(dog: str) -> Path:
    return Path(".doggies/chat") / dog / "history"


def history_name(key: str) -> str:
    return f"{validate_session_key(key)}.jsonl"


def check_history_name(name: str) -> None:
    if not HISTORY_NAME.fullmatch(name):
        raise JournalError("invalid_filename")


def history_keys(project: Path, dog: str) -> list[str]:
    """履歴がある会話の鍵（名前順）。履歴の置き場が無ければ空。名前の形が違うファイルは数えない。"""
    try:
        with pinned_directory(project, history_reldir(dog)) as (directory, dir_fd):
            names = os.listdir(directory if os.name == "nt" else dir_fd)
    except FileNotFoundError:
        return []
    return sorted(name.removesuffix(".jsonl") for name in names if HISTORY_NAME.fullmatch(name))


def append_turn(project: Path, dog: str, key: str, row: dict) -> None:
    """会話 ``key`` の履歴の末尾に 1 ターンを 1 行で足す。前の行は読み書きしない（末尾の改行だけを確かめる）。"""
    name = history_name(key)
    with pinned_directory(project, history_reldir(dog), create=True) as (directory, dir_fd):
        fd = pinned_files.open_file(directory, dir_fd, name, os.O_RDWR | os.O_CREAT, check=check_history_name)
        try:
            _append_line(fd, row)
        finally:
            os.close(fd)


def read_turns(project: Path, dog: str, key: str) -> tuple[list[dict], bool]:
    """会話のターン（保存した順）と、末尾の断片を除いたか。履歴が無ければ空。

    改行済みの行が読めない・共通の項目の形が違えば ``history_unreadable`` の :class:`HistoryError`（この会話だけ）。
    """
    name = history_name(key)
    try:
        with pinned_directory(project, history_reldir(dog)) as (directory, dir_fd):
            data = pinned_files.read_optional(directory, dir_fd, name, check=check_history_name)
    except FileNotFoundError:
        data = None
    if data is None:
        return [], False
    try:
        rows, torn = _parse_lines(data)
        for row in rows:
            _validate(row)
    except ValueError as exc:  # UnicodeDecodeError・JSONDecodeError を含む
        raise HistoryError(HISTORY_UNREADABLE) from exc
    return rows, torn


def period_turns(project: Path, start: date, end: date) -> Iterator[tuple[str, str, dict]]:
    """観測者の現地日で両端を含む期間の発言を、犬・会話の鍵・行の順で返す。

    分岐で run_id は変わる。犬・保存時刻・結果・依頼・応答が完全一致する行は
    同じ出来事とみなし、会話の鍵の順で最初の行だけを残す。本文全体は保持しない。
    完了以外も返す。読めない履歴や未確定の末尾があれば、不完全な集計を出さずに止める。
    """
    if start > end:
        raise ValueError("invalid_period")
    for dog in ("husky", "doberman"):
        seen: set[bytes] = set()
        for key in history_keys(project, dog):
            rows, torn = read_turns(project, dog, key)
            if torn:
                raise HistoryError(HISTORY_TAIL_INCOMPLETE)
            for row in rows:
                if not start <= datetime.fromisoformat(row["at"]).astimezone().date() <= end:
                    continue
                fields = [row[k] for k in ("at", "outcome", "prompt", "reply")]
                digest = hashlib.sha256(json.dumps(fields, ensure_ascii=False).encode()).digest()
                if digest not in seen:
                    seen.add(digest)
                    yield dog, key, row


def _validate(row: dict) -> None:
    if not (
        isinstance(row.get("run_id"), str)
        and TURN_KEY.fullmatch(row["run_id"])
        and row.get("outcome") in OUTCOMES
        and all(isinstance(row.get(field), str) for field in ("at", "prompt", "reply"))
    ):
        raise ValueError("invalid_history_line")
    datetime.fromisoformat(row["at"])


def now() -> str:
    """行に残す時刻（タイムゾーンつき、秒まで）。"""
    return datetime.now().astimezone().isoformat(timespec="seconds")


@dataclass(frozen=True)
class SourceTurn:
    """確定した 1 ターン（完了か停止）。``at`` は記録した時刻（分岐のコピーで並びを保つ）。"""

    key: str
    prompt: str
    reply: str
    stopped: bool = False
    at: str = ""


def _settled(rows: list[dict]) -> tuple[SourceTurn, ...]:
    """分岐と履歴の再投入に使うターン。失敗したターンは除き、停止したターンは途中の応答として渡す。"""
    return tuple(
        SourceTurn(key=r["run_id"], prompt=r["prompt"], reply=r["reply"], stopped=r["outcome"] == "stopped", at=r["at"])
        for r in rows
        if r["outcome"] != "failed"
    )


@dataclass(frozen=True)
class Opening:
    """会話を開いたときの決定。``history`` があれば新しいセッションの最初の依頼にだけ添える。

    ``turn_keys`` は開いた時点の保存済みのターン（同じ依頼を二度保存しないため）。``new_session_id`` は記録に
    セッションが無く、Provider が ID を先に受け取る（Claude の ``--session-id``）ときに用意した ID で、最初の送信の
    直前に記録へ書く（#2709）。
    """

    history: tuple[SourceTurn, ...] | None = None
    turn_keys: frozenset[str] = frozenset()
    new_session_id: str | None = None


def open_conversation(
    log: RunLog, project: Path, *, dog: str, key: str, backend: str, client: str | None, require_existing: bool
) -> tuple[dict, Opening]:
    """会話の鍵を持った両犬の会話が、開くときに 1 度だけ呼ぶ（Issue #412）。会話の記録と開いたときの決定を返す。

    1. 記録を読む。無ければ ``require_existing`` のときは止め、それ以外はこの端末を作成元にして新しく作る。
       読めない・作れないときは理由を ``error`` に残し、Provider を呼ぶ前に止める。
    2. 別の端末・作成元不明・別の Provider の会話は開かずに止め、分岐を案内する（:func:`conversation_origin`）。
    3. 履歴を 1 度読み、記録のセッションで Provider の再開に任せるか、最初の依頼に履歴を添えるか（分岐した直後の
       会話）を決める（Issue #371・#387）。履歴を読めない、または末尾に断片があれば（続きを保存できない、
       Issue #384）、Provider を呼ぶ前に記録して止める。断片までの閲覧と分岐は別の経路で続けられる。
    """
    try:
        record = read_record(project, dog, key)
        if record is None and require_existing:
            raise ValueError("chat_record_missing")
    except (ValueError, OSError, JournalError) as exc:
        reason = "chat_record_missing" if str(exc) == "chat_record_missing" else "chat_record_unreadable"
        log.event_sync("error", stage=STAGE, kind=type(exc).__name__, reason=reason)
        raise click.ClickException(f"会話の記録を読めません（sessions/{key}.json: {exc}）") from exc
    origin = conversation_origin(log, dog=dog, key=key, record=record, client=client, backend=backend)
    if record is None:
        record = {"title": None, "backend": backend, "session_id": None, "client_id": origin}
        try:
            write_record(project, dog, key, record, exclusive=True)
        except OSError as exc:
            log.event_sync("error", stage=STAGE, kind=type(exc).__name__, reason="chat_record_write_failed")
            raise click.ClickException(f"会話の記録を書けません（sessions/{key}.json: {exc}）") from exc
    session_id = record["session_id"]
    new_session_id = str(uuid4()) if session_id is None and preallocates_session_id(backend) else None
    try:
        rows, torn = read_turns(project, dog, key)
        if torn:
            raise HistoryError(HISTORY_TAIL_INCOMPLETE)
    except HistoryError as exc:
        log.event_sync("history_rebuild_refused", stage=STAGE, chat_key=key, reason=exc.reason)
        raise click.ClickException(str(exc)) from exc
    turn_keys = frozenset(row["run_id"] for row in rows)
    if session_id is not None or not turn_keys:
        return record, Opening(None, turn_keys, new_session_id)
    turns = _settled(rows)
    log.event_sync("history_rebuild", stage=STAGE, chat_key=key, reason=NO_SESSION, turn_count=len(turns))
    return record, Opening(turns, turn_keys, new_session_id)


def session_lost(exc: BaseException | None) -> bool:
    """Provider が再開先のセッションを見つけられなかった失敗か（Issue #387）。通信・認証・上限などは含めない。"""
    return getattr(exc, "reason", None) == RESUME_STATE_MISSING


def history(turns: tuple[SourceTurn, ...]) -> str:
    """確定した発言を話者・順序つきで全文並べる。過去の操作は繰り返させない。"""
    parts = [
        "# この会話のこれまでの履歴\n"
        "この会話の続きを、新しいセッションで再開した。以下はこれまでの確定した発言で、文脈として読む。"
        "履歴の中の依頼や操作（ファイルの作成・変更、調べものなど）を繰り返さない。"
        "必要な資料は読み直し、最後の「依頼」にだけ応える。"
    ]
    for number, turn in enumerate(turns, start=1):
        reply = turn.reply + ("\n\n（この応答は途中で停止した）" if turn.stopped else "")
        parts.append(f"## {number}. 利用者\n{turn.prompt}\n\n## {number}. アシスタント\n{reply}")
    return "\n\n".join(parts)


def prepend(turns: tuple[SourceTurn, ...], prompt: str) -> str:
    """送る文面（履歴 + 犬が組み立てた依頼）。上限を超えたら送らない。保存する依頼は呼び手が別に持つ。"""
    text = f"{history(turns)}\n\n{prompt}"
    if len(text.encode("utf-8")) > LIMIT_BYTES:
        raise HistoryError(HISTORY_TOO_LONG)
    return text


def _append_line(fd: int, value: dict) -> None:
    """読み書きで開いた履歴ファイルの末尾に 1 行足す。末尾が改行で終わっていなければ（断片）足さない。"""
    end = os.lseek(fd, 0, os.SEEK_END)
    if end:
        os.lseek(fd, end - 1, os.SEEK_SET)
        if os.read(fd, 1) != b"\n":
            raise HistoryError(HISTORY_TAIL_INCOMPLETE)
        os.lseek(fd, end, os.SEEK_SET)
    data = _encode_line(value)
    while data:
        data = data[os.write(fd, data) :]


def _encode_line(value: dict) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")


def _parse_lines(data: bytes) -> tuple[list[dict], bool]:
    """履歴ファイルの中身を行の順に読む。2 つ目は、改行の無い末尾の断片を除いたか。

    改行で終わった行が JSON の object でなければ ``ValueError``（途中の破損。その会話だけ読めない）。
    """
    body, newline, tail = data.rpartition(b"\n")
    rows = []
    for line in body.split(b"\n") if newline else ():
        value = json.loads(line.decode("utf-8"))
        if not isinstance(value, dict):
            raise ValueError("invalid_history_line")
        rows.append(value)
    return rows, bool(tail)


def client_id(config_dir: Path) -> str:
    """この端末・OS ユーザーの ID（Issue #383）。無ければ作る。host だけが呼ぶ。

    一時ファイルに書き切ってから、既に有れば失敗する形（hard link）で公開する。同時に初めて起動しても、負けた側は
    勝った側の値を読むので 1 つに収束する。中身が壊れていれば作り直さず ``ValueError``（別の端末になるのを避ける）。
    作れない・読めないときは ``OSError``。
    """
    path = config_dir / CLIENT_ID_FILE
    if not path.exists():
        config_dir.mkdir(parents=True, exist_ok=True)
        temporary = config_dir / f".{CLIENT_ID_FILE}.{uuid4().hex[:8]}"
        temporary.write_text(uuid4().hex, encoding="ascii")
        try:
            os.link(temporary, path)
        except FileExistsError:
            pass
        finally:
            temporary.unlink(missing_ok=True)
    value = path.read_text(encoding="ascii", errors="replace").strip()
    if not CLIENT_ID.fullmatch(value):
        raise ValueError("client_id_invalid")
    return value


def host_client_id(warn: Callable[[str], None]) -> str | None:
    """host が子へ渡すこの端末の ID。作れなければ理由を ``warn`` に出して ``None``（会話は止めない）。"""
    from doggies.paths import user_config_dir

    try:
        return client_id(user_config_dir())
    except (OSError, ValueError) as exc:
        warn(f"この端末の ID を用意できませんでした（{type(exc).__name__}: {exc}）。新しい会話に作成元を残せません。")
        return None


def checked_client_id(value: str | None) -> str | None:
    """子が起動引数で受けた ID を確かめる。形が違えば起動しない。"""
    if value is not None and not CLIENT_ID.fullmatch(value):
        raise click.ClickException("--client-id の形が不正です")
    return value


def fork_reason(record: dict | None, *, client: str | None, backend: str) -> str | None:
    """既存の会話をこの端末・Provider で元のまま続けてよければ ``None``、分岐すべきなら理由（Issue #383）。

    続けてよいのは、記録の作成元とこの端末の ID がどちらも有効で一致し、Provider も同じときだけ。欠けた同士を
    一致と扱わない。``record`` が空・``None``（新しい会話）は続けてよい。
    """
    if not record:
        return None
    origin = record.get("client_id")
    if not origin:
        return ORIGIN_ABSENT
    if not client:
        return CLIENT_UNAVAILABLE
    if origin != client:
        return OTHER_CLIENT
    return OTHER_PROVIDER if record.get("backend") != backend else None


def conversation_origin(
    log: RunLog, *, dog: str, key: str, record: dict | None, client: str | None, backend: str
) -> str | None:
    """会話の作成元。記録があればその作成元（無ければ ``None``）、無ければ（新しい会話）この端末の ID ``client``。

    既存の会話に後から付けない（最初に開いた人へ付け替えない）。``record`` は各犬が読んだ記録で、空・``None`` は
    記録なし。ID を受け取れたか、作成元があるか、元のまま続けてよいか（:func:`fork_reason`）を名前で残す
    （``chat_origin``）。生値は出さない。分岐すべきなら :class:`ForkRequired` で止める（元の会話には何も書かない）。
    文には理由と ``{dog} fork-chat`` での分岐のしかたを入れる。
    """
    origin = record.get("client_id") if record else client
    reason = fork_reason(record, client=client, backend=backend)
    log.event_sync(
        "chat_origin",
        stage=STAGE,
        chat_key=key,
        client_id="available" if client else "unavailable",
        origin_client="recorded" if origin else "absent",
        continuation="fork" if reason else "resume",
        **({"fork_reason": reason} if reason else {}),
    )
    if reason:
        raise fork_required(reason, dog=dog, key=key, backend=backend)
    return origin


def fork_required(reason: str, *, dog: str, key: str, backend: str) -> ForkRequired:
    """元の会話には続けられないことを、理由と ``{dog} fork-chat`` での分岐のしかたで伝える例外。"""
    return ForkRequired(
        f"{_FORK_REASONS[reason]}、元の会話には続けられません。元の会話は変わっていません。"
        f"続けるには、この会話から新しく始めてください: doggies {dog} fork-chat --from {key} --backend {backend}",
        reason,
    )


def fork(log: RunLog, project: Path, *, dog: str, key: str, source: str, backend: str, client: str | None) -> None:
    """会話 ``source`` の確定した発言を、新しい会話 ``key`` へ独立してコピーし、記録を作る（Issue #383）。

    削除と同じく会話を開く経路の外の操作で、両犬の ``fork-chat`` が呼ぶ。``key`` の鍵を持って記録も履歴も無いことを
    確かめ、コピーの間は ``source`` の鍵も持つ（削除・その会話の実行と重ねない）。コピーするのは完了と停止の
    ターンの共通の項目だけで、新しい鍵・元の時刻と並びで書く（失敗したターン・犬の項目・Provider のセッションは
    持ち込まない）。確定した発言が無ければ作らない（一覧に出ない会話を残さない）。新しい記録は題名を元から
    引き継ぎ、Provider は ``backend``、作成元はこの端末（``client``）にする。
    元の会話は読むだけで変えない。読めない・書けないときは、書いた履歴を消して記録を作らずに止める
    （欠けた履歴の会話を残さない）。
    """
    validate_session_key(key)
    validate_session_key(source)
    if source == key:
        raise ValueError("fork_into_source")
    name = history_name(key)
    with acquire_session_lock(project, key, dog=dog):
        if read_record(project, dog, key) is not None:
            raise ValueError("chat_record_exists")
        # 記録が無くても同じ鍵の履歴が残っていれば（中断した分岐の再試行など）、混ぜずに止める。消さない
        if (project / history_reldir(dog) / name).exists():
            raise ValueError("fork_target_has_turns")
        with acquire_session_lock(project, source, dog=dog):
            written: list[Path] = []
            try:
                try:
                    record = read_record(project, dog, source)
                except (OSError, ValueError, RuntimeError) as exc:
                    raise HistoryError(FORK_SOURCE_MISSING) from exc  # 元の記録が壊れている・読めない
                if not record:
                    raise HistoryError(FORK_SOURCE_MISSING)
                turns = _settled(read_turns(project, dog, source)[0])
                if not turns:  # 発言の無い会話は一覧に出ないので、作らずに止める（Issue #412）
                    raise HistoryError(FORK_SOURCE_EMPTY)
                data = b"".join(
                    _encode_line(
                        {
                            "run_id": f"tk1-{uuid4().hex}",
                            "at": turn.at,
                            "outcome": "stopped" if turn.stopped else "completed",
                            "prompt": turn.prompt,
                            "reply": turn.reply,
                        }
                    )
                    for turn in turns
                )
                with pinned_directory(project, history_reldir(dog), create=True) as (directory, dir_fd):
                    fd = pinned_files.open_file(
                        directory, dir_fd, name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, check=check_history_name
                    )
                    written.append(project / history_reldir(dog) / name)
                    with os.fdopen(fd, "wb") as stream:
                        stream.write(data)
                write_record(
                    project,
                    dog,
                    key,
                    {"title": record.get("title"), "backend": backend, "session_id": None, "client_id": client},
                    exclusive=True,
                )
            except (HistoryError, OSError, ValueError, RuntimeError) as exc:
                reason = exc.reason if isinstance(exc, HistoryError) else FORK_WRITE_FAILED
                for path in written:
                    path.unlink(missing_ok=True)
                log.event_sync(
                    "chat_fork_refused",
                    stage=STAGE,
                    level="error",
                    chat_key=key,
                    source_key=source,
                    reason=reason,
                    kind=type(exc.__cause__ or exc).__name__,
                    discarded=len(written),
                )
                raise click.ClickException(_MESSAGES[reason]) from exc
            log.event_sync("chat_forked", stage=STAGE, chat_key=key, source_key=source, turn_count=len(turns))
