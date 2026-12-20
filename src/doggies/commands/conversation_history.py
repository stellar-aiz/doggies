"""発言履歴から会話を続ける（Issue #371）。会話の正本は案件内の発言履歴で、Provider のセッションはキャッシュ。

同じ端末の会話用フォルダに、続きに使えるセッションがあればそれを再利用する。無い・古いときは新しいセッションを
始め、その会話の確定した発言を最初の依頼にだけ添えて送る（再構築）。Provider の会話ファイルは読まない。

続きに使えるかは、会話用フォルダに置く目印（:data:`MARKER`）で判断する。目印は「この端末のこのフォルダの
セッションが、その会話のどのターンを知っているか」（保存済みのターンの集合の要約）で、ターンを保存するたびに子が
書く。フォルダが消えれば目印も消える（片付け・別の端末）。別の端末で会話が進む、同期でターンが欠ける・入れ替わる
と、集合が目印と合わなくなる。Provider がセッションを見つけられなかったら目印を消し、次に開くと再構築になる。

犬に依らない部分（開くときの判定・目印・履歴の文面・上限）を持つ。各犬は開くときに :func:`open_conversation` へ
自分の記録の読み方（保存済みのターンと確定したターン）だけを渡す。履歴に読めない行があれば :class:`HistoryError` で
止める（一部だけで送らない）。目印の更新は会話の土台（``ConversationHost``）がターンを保存するたびに行う。

履歴の形（Issue #384）: 1 会話 1 JSONL、確定した 1 ターンにつき 1 行。両犬で同じ保存処理（:func:`append_line` /
:func:`encode_line` / :func:`parse_lines`）だけをここに置き、ファイルの置き場・開き方・行の項目は各犬が持つ。
保存は末尾への追記だけで、会話の鍵を持つ 1 プロセスだけが書く。末尾に改行の無い断片（書き込みの中断）は読むときに
除き、その会話は開かずに止め（Provider を呼ばない）、追記も拒む（断片に次のターンを連結しない）。断片までの閲覧と
分岐はできる。改行済みの不正な行があれば、その会話だけ読めない。

会話の作成元（Issue #383）: 端末・OS ユーザーごとのランダムな ID（:func:`client_id`）を個人設定の置き場に一度だけ作り、
新しい会話の記録に ``client_id`` として残す。host だけが読み、檻の子には起動引数で値だけを渡す。既存の会話に後から
付けない（最初に開いた人へ付け替えない）。本人認証やアクセス制御には使わない。

続けるか分けるか（Issue #383）: 既存の会話を元のまま続けてよいのは、記録の作成元とこの端末の ID がどちらも有効で
一致し、Provider（利用者が設定で選んだ接続先）も同じときだけ（:func:`fork_reason`）。判定は会話を開くときに 1 度だけ
行い、``chat_origin`` に名前で残す。分岐なら会話を始めずに止め（:class:`ForkRequired`）、CLI には理由と分岐のしかたを、
wire の ``error`` には理由の名前 ``fork_reason`` を出す。Desktop はそれを受けて分岐の操作を出す（一覧では判定しない）。
分岐（:func:`fork`。各犬の ``fork-chat``）は会話を開く経路とは別の操作で、新しい会話に元の確定した発言を
新しい会話の履歴として独立してコピーする。新しい会話の記録にはセッションが無いので、``chat --chat-key`` で開くと
上の再構築で最初の依頼に 1 度だけ添える。祖先はたどらない（元が分岐なら、元に
コピー済みの発言をそのままコピーする）。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Callable, Set as AbstractSet
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

import click

if TYPE_CHECKING:
    from doggies.services.runlog import RunLog

MARKER = "doggies-session.json"
# この端末・OS ユーザーの ID の置き場（個人設定の置き場 ``~/.doggies/config`` の中）と形。
CLIENT_ID_FILE = "client-id"
CLIENT_ID = re.compile(r"[0-9a-f]{32}\Z")
# RunLog の stage。会話の土台（``ConversationHost``）と同じ。
STAGE = "chat-host"

# 添えた履歴と依頼を合わせた 1 回分の上限（バイト）。超えたら送らずに止める。
# stellar:debt(scope) 両 Provider 共通の控えめな固定値（約 20 万トークン）。upgrade: AC-6 の計測で Provider 別に。
LIMIT_BYTES = 400_000

# 再構築する理由（RunLog の ``history_rebuild``）。doctor の手引きと同じ語。
NO_SESSION = "no_session"  # 記録にセッションが無いのに発言がある
LOCAL_SESSION_MISSING = "local_session_missing"  # この端末に目印が無い（片付け済み・別の端末・旧形式）
LOCAL_SESSION_STALE = "local_session_stale"  # 目印が記録・ターンと合わない（別の端末で進んだ）

# 送れない理由（``not_sent`` / ``history_rebuild_refused``）。
HISTORY_UNREADABLE = "history_unreadable"
HISTORY_TOO_LONG = "history_too_long"
# 末尾に改行の無い断片が残っている（書き込みの中断、Issue #384）。会話を開くときは ``history_rebuild_refused`` で
# 送らずに止め、それでも保存に来たら追記しない（各犬の履歴の保存の失敗）。
HISTORY_TAIL_INCOMPLETE = "history_tail_incomplete"
# 分岐しなかった理由（``chat_fork_refused``）。
FORK_SOURCE_MISSING = "fork_source_missing"  # 分岐元の記録が無い・読めない・削除中
FORK_WRITE_FAILED = "fork_write_failed"  # 新しい会話のターンか記録を書けなかった

# 元のまま続けられない理由（``chat_origin`` の ``fork_reason``）。
ORIGIN_ABSENT = "origin_absent"  # 記録に作成元が無い（旧会話・ID を用意できなかった端末で作った会話）
CLIENT_UNAVAILABLE = "client_unavailable"  # この端末の ID を用意できなかった
OTHER_CLIENT = "other_client"  # 別の端末・OS ユーザーが作った会話
OTHER_PROVIDER = "other_provider"  # 記録と違う Provider を選んだ

# 元のまま続けられない理由の利用者向けの文（CLI の案内）。Desktop は同じ名前を自分の文で示す。
_FORK_REASONS = {
    ORIGIN_ABSENT: "作成元の記録が無い会話（以前の版で作られた会話など）のため",
    CLIENT_UNAVAILABLE: "この端末の ID を用意できないため",
    OTHER_CLIENT: "別の端末または別の OS ユーザーが作った会話のため",
    OTHER_PROVIDER: "作ったときと違う接続先が選ばれているため",
}

# Provider がこの端末のセッションを見つけられず、目印を消したときの案内（``resume_state_missing``）。
LOST_SESSION_MESSAGE = (
    "この端末に残っていた会話の続きが見つからなかったため、止めました。"
    "もう一度開くと、これまでの発言から続きを始めます。"
)

_MESSAGES = {
    HISTORY_UNREADABLE: "この会話の履歴に読めない記録があるため、一部だけでは続きを始められません。",
    HISTORY_TOO_LONG: (
        "この会話の履歴が長すぎるため、この端末では続きを始められませんでした。履歴と入力した依頼はそのまま残っています。"
        "必要な内容を選んで、新しい会話に貼り付けて依頼してください。"
    ),
    HISTORY_TAIL_INCOMPLETE: (
        "この会話の履歴の末尾が途中で切れているため、続きを保存できません。この会話から新しく始めてください。"
    ),
    FORK_SOURCE_MISSING: "分岐元の会話が見つからない・読めない・削除中のため、新しい会話を作りませんでした。",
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


@dataclass(frozen=True)
class SourceTurn:
    """確定した 1 ターン。失敗したターンは各犬が除いてから渡す。``at`` は記録した時刻（分岐のコピーで並びを保つ）。"""

    key: str
    prompt: str
    reply: str
    stopped: bool = False
    at: str = ""


def rebuild_reason(
    folder: Path | None, *, backend: str, session_id: str | None, turn_keys: AbstractSet[str]
) -> str | None:
    """この端末のセッションで続けられなければ再構築の理由、続けられる（または発言が無い）なら ``None``。

    ``turn_keys`` はその会話の保存済みのターン（成否を問わない）。目印のセッションが知っているターンの集合と
    ちょうど同じときだけ続ける（件数と最後だけでは、A→B→C が A→D→C に入れ替わっても一致してしまう）。
    同じ秒のターンの前後は決まらないので、並びではなく集合で比べる。
    ``folder`` は会話用フォルダ。持たない実行方式（檻の外）では判断できないので、記録のセッションで続ける。
    """
    if not turn_keys:
        return None
    if session_id is None:
        return NO_SESSION
    if folder is None:
        return None
    try:
        marker = json.loads((folder / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return LOCAL_SESSION_MISSING
    fresh = (
        isinstance(marker, dict)
        and marker.get("backend") == backend
        and marker.get("session_id") == session_id
        and marker.get("turns") == _digest(turn_keys)
    )
    return None if fresh else LOCAL_SESSION_STALE


def _digest(turn_keys: AbstractSet[str]) -> str:
    return hashlib.sha256("\n".join(sorted(turn_keys)).encode("utf-8")).hexdigest()


def remember(folder: Path | None, *, backend: str, session_id: str | None, turn_keys: AbstractSet[str]) -> None:
    """保存したターン ``turn_keys``（その会話の全部）をこの端末のセッションが知っている、と目印に書く。

    書けなければ次に開いたとき再構築になるだけ。``turn_count`` は doctor で読むための添え書き。
    """
    if folder is None or session_id is None:
        return
    value = {"backend": backend, "session_id": session_id, "turns": _digest(turn_keys), "turn_count": len(turn_keys)}
    temporary = folder / f".{MARKER}.{uuid4().hex[:8]}"
    temporary.write_text(json.dumps(value), encoding="utf-8")
    os.replace(temporary, folder / MARKER)


def forget(folder: Path | None) -> bool:
    """この端末のセッションは続きに使えない、と目印を消す。消したら ``True``。"""
    if folder is None:
        return False
    try:
        (folder / MARKER).unlink()
    except FileNotFoundError:
        return False
    return True


@dataclass(frozen=True)
class Opening:
    """会話を開いたときの決定。``history`` があれば新しいセッションの最初の依頼にだけ添える。

    ``folder`` と ``backend`` は目印の置き場所と中身、``turn_keys`` は開いた時点の保存済みのターン。
    """

    folder: Path | None = None
    backend: str = ""
    session_id: str | None = None
    history: tuple[SourceTurn, ...] | None = None
    turn_keys: frozenset[str] = frozenset()


def open_conversation(
    folder: Path | None,
    *,
    key: str,
    backend: str,
    session_id: str | None,
    load: Callable[[], tuple[frozenset[str], tuple[SourceTurn, ...], bool]],
    log: RunLog,
) -> Opening:
    """この端末のセッションで続けるか、発言履歴から再構築するかを決める（Issue #371）。

    ``load`` は会話の履歴ファイルを 1 度読み、保存済みのターン（成否を問わない）と確定したターンを返す（各犬の記録
    から）と、末尾に断片（書き込みの中断）があるか。再構築するなら記録のセッションは使わない。履歴を読めない、
    または末尾に断片があれば（続きを保存できない、Issue #384）、Provider を呼ぶ前に記録して止める。断片までの閲覧と
    分岐は各犬の別の経路で続けられる。
    """
    try:
        turn_keys, turns, torn = load()
        if torn:
            raise HistoryError(HISTORY_TAIL_INCOMPLETE)
    except HistoryError as exc:
        log.event_sync("history_rebuild_refused", stage=STAGE, chat_key=key, reason=exc.reason)
        raise click.ClickException(str(exc)) from exc
    reason = rebuild_reason(folder, backend=backend, session_id=session_id, turn_keys=turn_keys)
    if reason is None:
        return Opening(folder, backend, session_id, None, turn_keys)
    log.event_sync("history_rebuild", stage=STAGE, chat_key=key, reason=reason, turn_count=len(turns))
    return Opening(folder, backend, None, turns, turn_keys)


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


def append_line(fd: int, value: dict) -> None:
    """会話の履歴（1 会話 1 JSONL、Issue #384）の末尾に、確定した 1 ターンを 1 行で足す。

    ``fd`` は読み書きで開いた履歴ファイル。会話の鍵を持つ 1 プロセスだけが書くので、末尾を確かめてから足す。
    末尾が改行で終わっていなければ（書き込み途中で止まった断片）足さない（断片に次のターンを連結しない）。
    """
    end = os.lseek(fd, 0, os.SEEK_END)
    if end:
        os.lseek(fd, end - 1, os.SEEK_SET)
        if os.read(fd, 1) != b"\n":
            raise HistoryError(HISTORY_TAIL_INCOMPLETE)
        os.lseek(fd, end, os.SEEK_SET)
    data = encode_line(value)
    while data:
        data = data[os.write(fd, data) :]


def encode_line(value: dict) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")


def parse_lines(data: bytes) -> tuple[list[dict], bool]:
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
        raise ForkRequired(
            f"{_FORK_REASONS[reason]}、元の会話には続けられません。元の会話は変わっていません。"
            f"続けるには、この会話から新しく始めてください: doggies {dog} fork-chat --from {key} --backend {backend}",
            reason,
        )
    return origin


def fork(
    log: RunLog,
    *,
    key: str,
    source: str,
    read_source: Callable[[], dict | None],
    load: Callable[[], tuple[SourceTurn, ...]],
    copy: Callable[[tuple[SourceTurn, ...], list[Path]], None],
    create: Callable[[dict], object],
) -> None:
    """会話 ``source`` の確定した発言を、新しい会話 ``key`` へ独立してコピーし、記録を作る（Issue #383）。

    各犬が渡すのは、元の記録の読み方 ``read_source``、確定したターンの集め方 ``load``（再構築と同じ）、
    ターンを ``key`` のものとして書く ``copy``（書いたファイルを ``list`` に足す）、元の記録を受けて新しい記録を
    作る ``create``。呼び手は ``key`` と ``source`` の鍵を持ち、``key`` の記録が無いことを確かめておく。
    元の会話は読むだけで変えない。読めない・削除中・書けないときは、書いたターンを消して記録を作らずに止める
    （欠けた履歴の会話を残さない）。Provider のセッション・成果物はコピーしない。
    """
    written: list[Path] = []
    try:
        try:
            record = read_source()
        except (OSError, ValueError, RuntimeError) as exc:
            raise HistoryError(FORK_SOURCE_MISSING) from exc  # 元の記録が壊れている・読めない
        if not record or record.get("deleting"):
            raise HistoryError(FORK_SOURCE_MISSING)
        turns = load()
        copy(turns, written)
        create(record)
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
