"""発言履歴から会話を続ける（Issue #371）。会話の正本は案件内の発言履歴で、Provider のセッションはキャッシュ。

同じ端末の会話用フォルダに、続きに使えるセッションがあればそれを再利用する。無い・古いときは新しいセッションを
始め、その会話の確定した発言を最初の依頼にだけ添えて送る（再構築）。Provider の会話ファイルは読まない。

続きに使えるかは、会話用フォルダに置く目印（:data:`MARKER`）で判断する。目印は「この端末のこのフォルダの
セッションが、どのターンまでを知っているか」で、ターンを保存するたびに子が書く。フォルダが消えれば目印も消える
（片付け・別の端末）。別の端末で会話が進めば、ターンの数が目印と合わなくなる。

犬に依らない部分（判定・目印・履歴の文面・上限）だけを持つ。確定したターンを集めるのは各犬で、読めないターンを
飛ばさずに集め、1 件でも読めなければ :class:`HistoryError` で止める（一部だけで送らない）。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

MARKER = "doggies-session.json"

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

_MESSAGES = {
    HISTORY_UNREADABLE: "この会話の履歴に読めない記録があるため、一部だけでは続きを始められません。",
    HISTORY_TOO_LONG: (
        "この会話の履歴が長すぎるため、この端末では続きを始められませんでした。履歴と入力した依頼はそのまま残っています。"
        "必要な内容を選んで、新しい会話に貼り付けて依頼してください。"
    ),
}


class HistoryError(ValueError):
    """履歴から続けられない。``reason`` は上の名前で RunLog と wire に出る。文面は利用者向けで、本文は含めない。"""

    def __init__(self, reason: str) -> None:
        super().__init__(_MESSAGES[reason])
        self.reason = reason


@dataclass(frozen=True)
class SourceTurn:
    """確定した 1 ターン。失敗したターンは各犬が除いてから渡す。"""

    key: str
    prompt: str
    reply: str
    stopped: bool = False


def rebuild_reason(folder: Path | None, *, backend: str, session_id: str | None, turn_keys: set[str]) -> str | None:
    """この端末のセッションで続けられなければ再構築の理由、続けられる（または発言が無い）なら ``None``。

    ``turn_keys`` はその会話の保存済みのターン（成否を問わない）。目印のセッションが最後に保存したターンを含み、
    数が同じときだけ続ける。同じ秒のターンの前後は決まらないので、並びではなく集合で比べる。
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
        and marker.get("last_turn_key") in turn_keys
        and marker.get("turn_count") == len(turn_keys)
    )
    return None if fresh else LOCAL_SESSION_STALE


def remember(folder: Path | None, *, backend: str, session_id: str | None, last_turn_key: str, turn_count: int) -> None:
    """保存したターンまで（会話のターン数 ``turn_count``）をこの端末のセッションが知っている、と目印に書く。

    書けなければ次に開いたとき再構築になるだけ。
    """
    if folder is None or session_id is None:
        return
    value = {"backend": backend, "session_id": session_id, "last_turn_key": last_turn_key, "turn_count": turn_count}
    temporary = folder / f".{MARKER}.{uuid4().hex[:8]}"
    temporary.write_text(json.dumps(value), encoding="utf-8")
    os.replace(temporary, folder / MARKER)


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
