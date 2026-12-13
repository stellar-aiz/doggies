"""``doggies husky mentions`` / ``reply-mention``: 下書きを並べ、利用者が確かめた文をスレッドに送る（#177 第 3 段）。

LLM は使わない。どちらも host で動く（connector の設定は檻の中から読めない）。

**送るのは渡された文だけ**: 下書きのファイルは同期先や檻の中からも書けるので、送るときに読み直さない。画面で見た文を
標準入力で受け取り、そのまま送る（``--json`` のときは ``{"text": …}`` の 1 行。Desktop は標準入力を閉じないので、
終わりまで読むと止まる）。返信先はメンションのファイルから取るので、一覧に出したときの sha256 と照合する。

**二重に返さない**: 下書き作りと同じ鍵を取り、送る前に ``sending`` と書く。届いていないと分かる失敗
（:data:`_NOT_DELIVERED`）だけを ``draft`` に戻し、ほかは ``unconfirmed`` にして、チャットで確かめてもらう。
``sending`` のまま鍵が空いていれば、送っている途中で落ちたとみなし、同じく ``unconfirmed`` として扱う。
自動では送り直さない。

記録は ``mention_reply``（RunLog）。本文・名前・ID は残さない。一覧は何も変えないので RunLog を作らない。
"""

from __future__ import annotations

import json
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.markup import escape

from doggies.commands.console_encoding import MARK_NG, MARK_OK, pin_utf8_streams
from doggies.commands.husky.chat_lock import SessionBusy, acquire_chat_lock
from doggies.commands.husky.journal import publish_document
from doggies.commands.husky.mention_answer import ANSWER_LIMIT, rejection, visible
from doggies.commands.jsonl_wire import write_utf8_line
from doggies.services.connector_mentions import (
    MAX_ATTEMPTS,
    Stored,
    answer_path,
    list_mentions,
    read_answer,
    send_reply,
)
from doggies.services.connector_runtime import ConnectorCallError
from doggies.services.connector_store import MENTIONS, ConnectorEntry, ConnectorError, providers
from doggies.services.jsonl_envelope import envelope
from doggies.services.runlog import RunLog

console = Console(highlight=False)
_STAGE = "mention-reply"
#: 相手に届いていないと分かる失敗。``send_failed`` は通信の途中で切れた場合を含むので、入れない。
_NOT_DELIVERED = frozenset(
    {
        *("launch_failed", "auth_failed", "permission_denied", "destination_not_found"),
        *("invalid_request", "unsupported"),
    }
)
#: 操作ごとの、行ってよい状態。
_ALLOWED = {
    "send": ("draft",),
    "resend": ("unconfirmed",),
    "delivered": ("unconfirmed",),
    "discard": ("draft", "failed", "unconfirmed"),
}
_TOLD = {
    "not_found": "メンションが見つかりません。一覧を読み直してください",
    "mention_changed": "一覧に出した後でメンションのファイルが変わったので、送りませんでした。一覧を読み直してください",
    "expired": "24 時間より前のメンションなので、送りませんでした",
    "busy": "同じメンションをほかの実行が扱っています。少し待ってからやり直してください",
    "already_handled": "もう扱いが済んでいます。一覧を読み直してください",
    "store_failed": "状態を案件に書けないので、送りませんでした。空き容量と権限を確かめてください",
    "unconfirmed": "送れたか分かりません。チャットで確かめてください",
    "empty": "文が空です",
    "too_long": f"{ANSWER_LIMIT} 字を超えています。短くしてから送ってください",
    "url": "URL かドメイン名のように見える書き方が入っています。投稿すると自動で開かれ、情報が外へ出ることがあるので、"
    "消してから送ってください",
    "local_path": "端末のパスが入っています。消してから送ってください",
    "secret": "鍵や token のように見える文字列が入っています。消してから送ってください",
    "broadcast": "全員への呼びかけか、宛先の指定が入っています。消してから送ってください",
}


class _Refused(Exception):
    """行わなかった理由の名前（:data:`_TOLD` のキーか connector の分類）。``told`` は画面の文。"""

    def __init__(self, reason: str, told: str = "") -> None:
        super().__init__(reason)
        self.reason = reason
        self.told = told or _TOLD.get(reason, "送れませんでした")


def run_list(dir: str, *, json_output: bool) -> int:
    """24 時間以内の本人のメンションと、その状態を並べる。読めない connector があれば 1 を返す。"""
    project = Path(dir).resolve()
    rows: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    for entry in providers(MENTIONS):
        try:
            stored = list_mentions(project, entry)
        except ConnectorError as exc:
            errors.append({"connector": entry.name, "detail_code": exc.detail_code, "message": exc.message})
            continue
        rows += [row for item in stored if (row := _row(project, entry, item)) is not None]
    rows.sort(key=lambda row: datetime.fromisoformat(row["at"]), reverse=True)
    if json_output:
        _write("husky_mentions_listed", {"mentions": rows, "errors": errors})
    else:
        for row in rows:
            shown = f"{row['at']}  {row['status']:<11}  {row['id']}  {_first(row['text'])}"
            console.print(escape(shown), soft_wrap=True)
        for error in errors:
            console.print(f"[red]{MARK_NG} {escape(error['connector'])}: {escape(error['message'])}[/]")
        if not rows and not errors:
            console.print("24 時間以内のメンションはありません")
    return 1 if errors else 0


def _first(text: str) -> str:
    return next(iter(text.strip().splitlines()), "")[:60]


def _row(project: Path, entry: ConnectorEntry, item: Stored) -> dict[str, Any] | None:
    """一覧の 1 行。24 時間より前の物は、送れたか分からない物だけを残す。"""
    path, mention = item.found.path, item.mention
    try:
        answer = read_answer(answer_path(path)) or {}
    except ValueError:
        answer = {"status": "failed", "reason": "answer_unreadable", "attempts": MAX_ATTEMPTS}
    status = _status(project, path, answer)
    if item.expired and status != "unconfirmed":
        return None
    message = next(m for m in mention["thread"]["messages"] if m["id"] == mention["id"])
    sources = answer.get("sources")
    return {
        "id": path.stem,
        "connector": entry.name,
        "sha256": item.found.sha256,
        "at": mention["at"],
        "text": message["text"],
        "thread_messages": len(mention["thread"]["messages"]),
        "status": status,
        "question": _str(answer.get("question")),
        "answer": _str(answer.get("answer")),
        "sent_text": _str(answer.get("sent_text")),
        "sources": [s for s in sources if isinstance(s, str)] if isinstance(sources, list) else [],
        "reason": _str(answer.get("reason")),
    }


def _str(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _status(project: Path, path: Path, answer: dict[str, Any]) -> str:
    """画面に出す状態。``waiting`` = 答えがまだ無い、``answering`` / ``sending`` = いま動いている。"""
    status = answer.get("status")
    if status in ("draft", "sent", "unconfirmed", "discarded"):
        return str(status)
    if status is None and not answer:
        return "waiting"
    if status == "failed" and answer.get("reason") != "interrupted":
        return "failed" if _attempts(answer) >= MAX_ATTEMPTS else "waiting"
    if status not in ("failed", "sending"):
        return "failed"
    try:
        with acquire_chat_lock(project, _lock_key(path)):
            pass
    except SessionBusy:
        return "sending" if status == "sending" else "answering"
    if status == "sending":
        return "unconfirmed"
    return "failed" if _attempts(answer) >= MAX_ATTEMPTS else "waiting"


def _attempts(answer: dict[str, Any]) -> int:
    attempts = answer.get("attempts")
    return attempts if type(attempts) is int else MAX_ATTEMPTS


def _lock_key(path: Path) -> str:
    return f"sk1-{path.stem}"


def run_reply(dir: str, mention_id: str, *, connector: str, sha256: str, action: str, json_output: bool) -> int:
    """``action`` は :data:`_ALLOWED` のキー。``send`` と ``resend`` は、送る文を標準入力から読む。"""
    project = Path(dir).resolve()
    text = _read_text(json_output) if action in ("send", "resend") else ""
    record: dict[str, Any] = {"connector": connector, "mention": mention_id, "action": action}
    started = time.monotonic()
    refused: _Refused | None = None
    status = None
    with RunLog(cwd=project, dog="husky", run_kind=_STAGE) as runlog:
        try:
            status = _act(project, connector, mention_id, sha256, action, text, record)
            if status == "unconfirmed":
                refused = _Refused("unconfirmed")
        except _Refused as exc:
            refused = exc
        record |= {
            "status": status,
            "reason": refused.reason if refused else None,
            "chars": len(text),
            "elapsed_ms": int((time.monotonic() - started) * 1000),
        }
        runlog.event_sync("mention_reply", stage=_STAGE, level="error" if refused else "info", **record)
        if refused:
            runlog.mark_failed(refused.reason)
    told = refused.told if refused else None
    if json_output:
        _write(
            "husky_mention_replied",
            {"id": mention_id, "status": status, "reason": refused.reason if refused else None, "message": told},
        )
    elif refused:
        console.print(f"[red]{MARK_NG} {escape(refused.told)}（{refused.reason}）[/]")
    else:
        console.print(f"{MARK_OK} {'スレッドに送りました' if status == 'sent' else '片付けました'}")
    return 1 if refused else 0


def _read_text(json_input: bool) -> str:
    """送る文。JSON の形が違えば空を返し、``empty`` として断る。"""
    pin_utf8_streams(sys.stdin)
    if not json_input:
        return sys.stdin.read().strip()
    try:
        row = json.loads(sys.stdin.readline())
    except ValueError:
        return ""
    text = row.get("text") if isinstance(row, dict) else None
    return text.strip() if isinstance(text, str) else ""


def _act(
    project: Path, connector: str, mention_id: str, sha256: str, action: str, text: str, record: dict[str, Any]
) -> str:
    """操作を 1 つ行い、行った後の状態を返す。行わなかったときは :class:`_Refused`。"""
    entry, item = _find(project, connector, mention_id, sha256)
    sending = action in ("send", "resend")
    text = visible(text)
    if sending:
        if action == "send" and item.expired:
            raise _Refused("expired")
        if (reason := rejection(text, limit=ANSWER_LIMIT)) is not None:
            raise _Refused(reason)
    target = answer_path(item.found.path)

    def store(answer: dict[str, Any], **fields: Any) -> None:
        publish_document(project, target.parent.relative_to(project), target.name, {**answer, **fields})

    try:
        with acquire_chat_lock(project, _lock_key(item.found.path)):
            answer = _answer_for(target, action)
            record["edited"] = sending and text != answer.get("answer")
            if not sending:
                status = "sent" if action == "delivered" else "discarded"
                _before(store, answer, status=status, handled_at=_now())
                return status
            _before(store, answer, status="sending", sent_text=text, handled_at=_now())
            # 確かめ直して送り、また届かなかったときは、一覧から消えないように元の状態に戻す
            undone = "draft" if action == "send" else "unconfirmed"
            return _send(project, entry, item, text, {**answer, "status": undone}, store, record)
    except SessionBusy as exc:
        raise _Refused("busy") from exc


def _find(project: Path, connector: str, mention_id: str, sha256: str) -> tuple[ConnectorEntry, Stored]:
    """一覧に出したときと同じ中身のメンション。"""
    entry = next((e for e in providers(MENTIONS) if e.name == connector), None)
    if entry is None:
        raise _Refused("no_connector", f"{connector} が入っていません")
    try:
        stored = list_mentions(project, entry)
    except ConnectorError as exc:
        raise _Refused(exc.detail_code, exc.message) from exc
    item = next((s for s in stored if s.found.path.stem == mention_id), None)
    if item is None:
        raise _Refused("not_found")
    if item.found.sha256 != sha256:
        raise _Refused("mention_changed")
    return entry, item


def _answer_for(target: Path, action: str) -> dict[str, Any]:
    """``action`` を行ってよい答え。鍵を取ってから呼ぶ（``sending`` は、落ちて残った物とみなせる）。"""
    try:
        answer = read_answer(target)
    except ValueError as exc:
        raise _Refused("already_handled") from exc
    status = (answer or {}).get("status")
    if answer is None or ("unconfirmed" if status == "sending" else status) not in _ALLOWED[action]:
        raise _Refused("already_handled")
    if action == "discard" and status == "failed" and _attempts(answer) < MAX_ATTEMPTS:
        raise _Refused("already_handled")  # まだ答えを作り直す
    return answer


def _before(store: Any, answer: dict[str, Any], **fields: Any) -> None:
    try:
        store(answer, **fields)
    except Exception as exc:  # noqa: BLE001 — 書けないまま送ると、二重の返事を防げない
        raise _Refused("store_failed") from exc


def _send(
    project: Path, entry: ConnectorEntry, item: Stored, text: str, undone: dict[str, Any], store: Any, record: dict
) -> str:
    """1 回だけ送る。``undone`` は、届いていないと分かったときに書き戻す答え。"""

    def settle(answer: dict[str, Any], **fields: Any) -> bool:
        """結果を書く。書けなければ ``sending`` のまま残り、次の一覧で「送れたか分からない」になる。"""
        try:
            store(answer, **fields)
        except Exception as exc:  # noqa: BLE001 — 送った後なので、止めても取り消せない
            record["store_error"] = type(exc).__name__
            return False
        return True

    try:
        ref = send_reply(project, entry, item.mention["ref"], text)
    except ConnectorError as exc:  # connector を起動する前の失敗
        settle(undone)
        raise _Refused(exc.detail_code, exc.message) from exc
    except ConnectorCallError as exc:
        if exc.code in _NOT_DELIVERED:
            settle(undone)
            raise _Refused(exc.code, f"送れませんでした。{exc.message}") from exc
        record["error"] = exc.code
        settle(undone, status="unconfirmed", sent_text=text, handled_at=_now())
        return "unconfirmed"
    return "sent" if settle(undone, status="sent", sent_text=text, reply_ref=ref, handled_at=_now()) else "unconfirmed"


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _write(event: str, payload: dict[str, Any]) -> None:
    write_utf8_line(sys.stdout, json.dumps(envelope(event, payload), ensure_ascii=False))
