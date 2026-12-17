"""Project-arrival proposals and the exact file versions presented for consent.

案には、反映した後の基本文脈の字数を載せ、``history.md`` への 1 件の追記を別の欄として持てる（#3732）。
承認では、版を照合してから追記し、その後で元の文書を書き換える。やり直しは追記の「先頭の日付に同じ本文があれば
足さない」と、文書の「版が案と同じなら書かない」で同じ結果になる。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import asdict, dataclass
from difflib import unified_diff
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from doggies.commands.doberman import context_files, minutes_ledger, records
from doggies.commands.doberman.chat_lock import (
    SessionBusy,
    acquire_chat_lock,
    acquire_context_lock,
    pinned_directory,
    validate_chat_key,
)
from doggies.services.runlog import current_runlog

DIRECTORY = Path(".doggies/doberman")
NAME = "context-proposals.json"
PROPOSAL_DIAGNOSTICS = {
    "context_proposal_generation": (("chat_key",), ("count",), (), False),
    # 開いたときの判定の結果（status: baseline・no_proposal・checking・waiting）と、何から呼ばれたか
    # （trigger: due は案件に着いたときの ``patrol --due``、manual は利用者が押した「提案を確認する」（Issue #315。
    # 「今すぐ整備する」は提案を判定しない）、reply は返事待ちの案への回答の後、#249・#258）。
    # waiting は返事待ちの案（更新案・いまの版の整理案）があるので、議事録を読まず
    # 新しい案を作らなかった。
    # 回答の後の判定（#258）は Desktop の applog ``[doberman-auto-patrol]`` の
    # ``context_proposal trigger=reply reason=…`` で起こした経路を読む: 会話の返事の applied・dismissed、整備カードの
    # 見送りの dismiss_button、整理案への最初の返事の
    # tidy_answered。``started`` は判定を起動した、``skipped=running`` は生成中の会話があるので起動も予約もしなかった
    # （未処理の議事録は次の判定が拾う）。CLI 側はこの行の trigger が reply になる。
    # 「提案を確認する」は同じ applog の ``context_proposal trigger=manual …``（Issue #315）。判定が重なっても、まだ
    # 始まっていない割り当てには同じ会話（``chat_key``）を答える。Desktop は 2 つ目を起動せず、applog に
    # ``context_proposal_start skipped=running chat=…``（整理案は ``context_tidy_start``）を残す。
    "context_proposal_check": (("status", "trigger"), (), (), False),
    "context_proposal_no_change": (("chat_key",), ("count",), (), False),
    "context_proposal_baseline": ((), ("count",), (), False),
    "context_proposal_published": (("chat_key",), ("count",), (), False),
    "context_proposal_finished": (("outcome", "chat_key"), (), (), False),
    # 整備カードの「提案を見送る」（Issue #120、``doberman context-proposal --dismiss``）。会話も LLM も使わない。
    # outcome は dismissed・revision_mismatch（表示した案と台帳の案が違う）・
    # not_pending（返事待ちの案が無いか別の会話の案）・busy（生成・修正中で提案のロックを取れない）。
    # dismissed 以外は台帳を変えない。利用者の操作の行き違いなので失敗に数えない。
    "context_proposal_dismiss": (("outcome", "chat_key", "revision", "current_revision"), (), (), False),
    # 会話のターン（返信は trigger reply、整備からの生成は generation）が提案のロックを取れず始まらなかった（#259）。
    # 同じターンは chat-host の turn_stopped（outcome not_sent、proposal_outcome busy）で終わる。LLM・台帳・履歴は
    # 変えず、会話も閉じない。利用者の操作・整備の行き違いなので失敗に数えない。再送・再実行は予約しない。
    "context_proposal_busy": (("chat_key", "turn_key", "trigger"), (), (), False),
    # ``patrol --due`` の中の提案の判定の失敗（reason は例外の型）。確認を記録しないので次の到達で調べ直す（#249）。
    "context_proposal_check_failed": (("reason",), (), (), True),
    # ``patrol --due`` が提案の台帳を読めず、割り当てた会話が始まったか分からない（reason は例外の型）。
    # 調べ直しを省かない（#249）。
    "context_proposal_ledger_unreadable": (("reason",), (), (), False),
    "context_proposal_write_failed": (("reason", "path"), (), (), True),
    # reason context_proposal_waiting は、割り当ての後に別の案が返事待ちになったので公開しなかった（返事待ちの案も
    # 議事録の処理済みも変えない、#258）。同じ理由で生成を始めなかったターンは turn_failed の reason に出る。
    "context_proposal_publish_failed": (("reason",), (), (), True),
    "context_proposal_write_denied": (("tool",), (), (), False),
    "context_proposal_unexpected_write": (("reason",), (), (), True),
    # 反映した後の基本文脈の字数（#3732）。state は over・within。文字数上限を超えても案は出すので失敗に数えない。
    "context_proposal_size": (
        ("state", "chat_key"),
        ("chars", "total", "limit", "line"),
        ("files", "unreadable"),
        False,
    ),
    # history の append を預かった（outcome: staged・replaced）か、拒んだ（outcome: rejected と reason）。
    "context_proposal_history_staged": (("outcome", "reason", "chat_key"), ("chars",), (), False),
    # 承認で、版がすでに案の全文だったので書かなかったファイル（中断後のやり直し）。追記の飛ばしは history_operation の
    # changed: false で残る。
    "context_proposal_write_skipped": (("reason",), (), ("path",), False),
    # 以前の形（直下にファイル名と印が並ぶ）の作業中の案を捨てた（#3732）。案は作り直しになる。値は残さない。
    "context_proposal_draft_discarded": (("reason", "chat_key", "fields"), (), (), False),
    # 開いたときの整理の提案（#3735）。outcome は assigned（会話を割り当てた）・within（文字数上限以下）・
    # waiting（返事待ちの案があるので作らない、#258）・
    # proposal_started（更新案を起動したので作らない）・already_proposed（同じ版に出し終えた）。同じ版の試行回数の上限は
    # 持たない（#249。失敗したら次の整備の機会に割り当て直す）。
    # role は opening（無人の最初のターン）・answer（利用者の返事）。返事の前の書く命令は context_tidy_write_denied。
    "context_tidy_check": (("outcome", "chat_key"), ("total", "limit"), (), False),
    "context_tidy_turn": (("role", "chat_key"), (), (), False),
    # 整理の会話の最初のターンを終えた。outcome は proposed（返事待ちにした）・proposal_waiting（その間に更新案が
    # 返事待ちになったので返事待ちにしない。次の判定で割り当て直す、#258）。outcome の無い行は #258 より前の proposed。
    "context_tidy_proposed": (("outcome", "chat_key"), (), (), False),
    "context_tidy_write_denied": (("tool",), (), (), False),
}


def _new_draft() -> dict:
    """会話ごとの作業中の案。``changes`` は pending と同じ {path: {expected, text}}（#3732）。"""
    return {"changes": {}, "history": None, "no_change": False, "stage_failed": False}


_DRAFT_FIELDS = frozenset(_new_draft())


def _draft(state: dict, chat_key: str) -> dict:
    """``state`` の中の作業中の案。以前の形（直下にファイル名と印）は捨てて空にする（後方互換なし）。"""
    draft = state["chats"][chat_key]
    if draft.keys() != _DRAFT_FIELDS:
        state["chats"][chat_key] = _new_draft()
        if draft:  # 空の {} は以前の形でも捨てる中身が無い
            event("context_proposal_draft_discarded", reason="legacy_shape", chat_key=chat_key, fields=sorted(draft))
    return state["chats"][chat_key]


#: 更新案の生成・修正と、整備カードからの見送りを直列化する、案件で 1 つのロックの鍵（Issue #120）。
PROPOSAL_LOCK_KEY = "sk1-00000000000000000000000000000000"
TITLE = "キーコンテクストの更新案"
TIDY_TITLE = "キーコンテクストの整理"
TIDY_PROMPT = "キーコンテクストが文字数上限を超えています。整理の案を示してください"
PROMPT = "未考慮の議事録からキーコンテクストの更新案を作って"
APPLIED = "合意した変更を反映しました。"
DISMISSED = "更新案を見送りました。"
#: 返事で終わった更新案の結果（ターンの proposal_outcome）。desktop はこれを受けて、すぐ提案の要否を判定し直す（#258）。
RESOLVED = {APPLIED: "applied", DISMISSED: "dismissed"}
#: 開いたときに Doberman が無人で始める会話の種類と、利用者の合意の仕方（#3735）。
#: apply は「反映して」で機械が案の全文を書く。reply は利用者の返事のあと Doberman が合意した分を書く。
CONSENT = {"proposal": "apply", "tidy": "reply"}
APPROVALS = frozenset(("反映して", "それで反映して", "この内容で反映して", "反映する", "apply"))
DISMISSALS = frozenset(("見送る", "見送って", "今回は見送る", "skip", "dismiss"))
INSTRUCTIONS = """この会話ではファイルを直接書かない。更新案を出すときは、対象ファイルを
context_file の read で読み、提案するファイルの全文と読んだ版を propose に渡す。
propose が成功した変更だけを、議事録の根拠・変更先・変更前後の文面と一緒に示す。
議事録の原文を確認するには minutes_read を使う。
議事録で置き換わった・終わった記述は、charter.md・stakeholders.md から外し、経緯として history の append に
1 件で渡す（案に含まれ、承認で追記される。1 案に 1 件で、後の append が前を置き換える）。
propose の結果の size_after が文字数上限を超えるなら、案の中でそう伝え、反映すると続けて整理を提案することを案内する。
修正版では、含めたい変更すべてについて propose（と history の append）を実行する。質問には既存の案の説明だけを返す。
差分のある案を提示したら「反映して」または「見送る」とチャットで返信できることを案内する。
自動確認で、新たに判断する議事録に基づく変更が不要だと確認できた場合は、
context_file の no_change を呼び、その理由を説明する。
確認が不完全な場合や提案ツールが失敗した場合は no_change を呼ばない。"""


def _load(project: Path) -> dict | None:
    try:
        with pinned_directory(project, DIRECTORY) as (directory, fd):
            with os.fdopen(records._open_file(directory, fd, NAME, os.O_RDONLY), encoding="utf-8") as stream:
                return json.load(stream)
    except FileNotFoundError:
        return None


def _save(project: Path, state: dict) -> None:
    with pinned_directory(project, DIRECTORY, create=True) as (directory, fd):
        records.replace_file(directory, fd, NAME, (json.dumps(state, ensure_ascii=False) + "\n").encode("utf-8"))


def event(name: str, **fields: Any) -> None:
    if (log := current_runlog()) is not None:
        log.event_sync(name, stage="ledger", **fields)


def _unconsidered(project: Path, state: dict) -> list[minutes_ledger.Minutes]:
    considered = state["considered"]
    paths = {record["path"] for record in considered.values()}
    return [
        minutes_ledger.Minutes(item.path, item.sha256, "revised" if item.path in paths else "new")
        for item in minutes_ledger.current_bodies(project)
        if item.sha256 not in considered
    ]


def unconsidered(project: Path) -> list[minutes_ledger.Minutes]:
    state = _load(project)
    return _unconsidered(project, state) if state is not None else minutes_ledger.unreviewed(project)


def _proposed_version(change: dict[str, str]) -> str:
    return hashlib.sha256(change["text"].encode("utf-8")).hexdigest()


def _pending(state: dict) -> dict | None:
    pending = state["pending"]
    # Older releases could publish empty proposals without a successful check.
    if pending and any(_proposed_version(change) != change["expected"] for change in pending["changes"].values()):
        return pending
    return None


def sniff_status(project: Path) -> dict:
    state = _load(project)
    if state is None:
        return {}
    return {"waiting": _waiting(state, _key_context(project)[1])}


def _context_status(project: Path) -> tuple[dict, list[dict] | None]:
    """基本文脈の字数と、その版で照らした返事待ちの会話（``doberman context-proposal --status``、#237）。

    台帳と基本文脈だけを読み、議事録は読まない（未反映の議事録は返さない）。
    台帳は書き戻さない。台帳が無ければ返事待ちは ``None``（``sniff`` が ``waiting`` を載せないのと同じ）。
    """
    size, version = _key_context(project)
    state = _load(project)
    return size, (_waiting(state, version) if state is not None else None)


def _arrival(state: dict, kind: str) -> dict | None:
    """開いたときの会話の記録 ``state["arrivals"][kind]``（#3735）。

    更新案は割り当てた会話の鍵 ``chat_key`` と、その最初のターンが始まったか ``launched``。整理は版 ``key`` ほか
    （:func:`_tidy_start`）。試行回数（以前の直下の ``attempts`` と記録の ``attempts``）は読まずに捨てる（#249）。
    """
    arrivals = state.setdefault("arrivals", {})
    state.pop("attempts", None)
    record = arrivals.get(kind)
    if kind == "proposal" and record is not None and "chat_key" not in record:
        arrivals.pop(kind)  # 試行回数だけの以前の記録
        return None
    return record


def unlaunched(project: Path) -> list[str]:
    """割り当てたのに最初のターンが始まっていない、開いたときの会話の種類（``proposal``・``tidy``、#249）。

    台帳だけを読み、議事録は読まない。``patrol --due`` は、これがあれば 60 分以内でも調べ直しを省かない（判定の後の
    会話の起動に失敗・中断したら、次の到達で通常の判定に戻す）。台帳が無ければ空。
    """
    state = _load(project)
    if state is None:
        return []
    kinds = []
    proposal = _arrival(state, "proposal")
    if proposal and not proposal["launched"] and proposal["chat_key"] in state["chats"]:
        kinds.append("proposal")
    tidy = _arrival(state, "tidy")
    if tidy and tidy["chat_key"] is not None and tidy["turns"] == 0:
        kinds.append("tidy")
    return kinds


def _waiting(state: dict, version: str | Callable[[], str]) -> list[dict]:
    """返事を待っている、開いたときの会話（種類・会話の鍵・合意の仕方）。ホームの「キーコンテクスト」の行に出す。

    更新案の行には案の版 ``revision``（案を出したターンの鍵。旧形式の案は None）を載せる。整備カードの見送りは、
    表示したときの版を渡して台帳の案と照合する（Issue #120）。
    """
    rows = []
    if pending := _pending(state):
        rows.append(
            {
                "kind": "proposal",
                "chat_key": pending["chat_key"],
                "consent": CONSENT["proposal"],
                "revision": pending.get("turn_key"),
            }
        )
    if chat_key := _tidy_waiting(state, version):
        rows.append({"kind": "tidy", "chat_key": chat_key, "consent": CONSENT["tidy"]})
    return rows


def _blocked(project: Path, state: dict, version: str | None = None) -> bool:
    """返事待ちの案（:func:`_waiting` の行）があるか。あれば新しい案を割り当て・生成・公開しない（#258）。

    ホームに出す返事待ちと同じ定義を使う。``version`` が無ければ、版を照らす必要があるときだけ基本文脈を読む。
    """
    return bool(_waiting(state, version or (lambda: _key_context(project)[1])))


def start(project: Path) -> dict:
    """Establish the baseline or assign a restricted chat to new input, then decide on a tidy chat (#3735).

    到達（``patrol --due``）・「提案を確認する」・返事待ちの案への回答の後が、同じこの判定を使う（#258）。返事待ちの案
    （更新案・いまの版の整理案）があれば、議事録を読まず、どちらの案も新しく作らない（status ``waiting``）。無ければ
    新しい議事録の更新案を、文字数上限を超えた版の整理案より先に割り当てる。同じ入力の試行回数の上限は持たない。
    生成に失敗した入力は、次の判定で割り当て直す（#249）。割り当てた会話の最初のターンが始まる前の判定には、同じ会話を
    答え直す（Issue #315。起動の途中に判定が重なっても割り当てを失わない。呼び出し側に順番を求めない）。
    """
    with acquire_context_lock(project):
        state = _load(project)
        saved = json.dumps(state)
        measured, version = _key_context(project)
        if state is None:
            baseline = {
                item.sha256: {"path": item.path, "outcome": "baseline"}
                for item in minutes_ledger.current_bodies(project)
            }
            state = {"considered": baseline, "pending": None, "chats": {}}
            event("context_proposal_baseline", count=len(baseline))
            result: dict = {"status": "baseline"}
        else:
            if state["pending"] and not _pending(state):
                state["pending"] = None
            result = {}
            reserved = None
            if (previous := _arrival(state, "proposal")) and not previous["launched"]:
                # まだ始まっていない割り当て。起動の途中か、起動の失敗かをここでは区別できない
                state["arrivals"].pop("proposal")
                reserved = previous["chat_key"] if previous["chat_key"] in state["chats"] else None
            if _blocked(project, state, version):
                result["status"] = "waiting"
            elif not _unconsidered(project, state):
                result["status"] = "no_proposal"
            else:
                # 同じ会話を答え直す（Issue #315）。判定が重なっても起動の途中の会話を失わず、失敗していれば同じ会話で
                # 起動し直す
                chat_key, reserved = reserved or f"sk1-{uuid4().hex}", None
                state["chats"].setdefault(chat_key, _new_draft())
                state["arrivals"]["proposal"] = {"chat_key": chat_key, "launched": False}
                result |= {"status": "checking", "chat_key": chat_key, "title": TITLE}
            if reserved:
                # 要らなくなった割り当ては残さない（残すと次の到達が 60 分を待たずに調べ直し続ける、#249）
                state["chats"].pop(reserved)
        tidy = _tidy_start(state, measured, version, blocked=result["status"])
        result |= tidy | {"waiting": _waiting(state, version)}
        if json.dumps(state) != saved:
            _save(project, state)
        return result


def _key_context(project: Path) -> tuple[dict, str]:
    """字数（警告と同じ範囲）と、その範囲のファイル名と本文から作る版。"""
    own, unreadable = context_files.read_own(project)
    version = hashlib.sha256()
    for name, text in sorted(own.items()):
        version.update(name.encode("utf-8") + b"\0" + text.encode("utf-8") + b"\0")
    return context_files.size(own, unreadable), version.hexdigest()


def _tidy_waiting(state: dict, version: str | Callable[[], str]) -> str | None:
    """いまの版に出し終えて、まだ返事のない整理の会話（ホームの「整理の提案があります」）。

    ``version`` は版か、版を返す関数。関数なら、出し終えて返事の無い記録があるときだけ呼ぶ（#258）。
    """
    tidy = _arrival(state, "tidy")
    if not (tidy and tidy["proposed"] and tidy["chat_key"] is not None and tidy["turns"] < 2):
        return None
    return tidy["chat_key"] if tidy["key"] == (version() if callable(version) else version) else None


def _tidy_start(state: dict, measured: dict, version: str, *, blocked: str) -> dict:
    """文字数上限を超えた版に、整理の会話を割り当てる（#3735）。更新案を起動する開き方（``blocked`` が
    ``checking``）と、返事待ちの案がある開き方（``waiting``、#258）では作らない。

    記録は ``state["arrivals"]["tidy"]`` で、最新の版だけを覚える: 版（``key``）・会話の鍵（会話を
    消したら None）・始まったターンの数（``turns``。1 つ目は無人、2 つ目からは利用者の返事）・最初のターンを
    終えたか（``proposed``）。同じ版でも、出し終えず会話も残っていれば次の判定で割り当て直す（回数の上限なし、
    #249）。返すのは起動の結果に足す値で、数えた字数 ``key_context`` を、``sniff --json`` と同じ形で必ず載せる。
    案件に戻っただけで全件を数え直さずに字数を出すため（#224）。
    """
    tidy = _arrival(state, "tidy")
    current = tidy if tidy and tidy["key"] == version else None
    sizes = {"total": measured["total"], "limit": measured["limit"]}
    measured_result = {"key_context": measured}
    reserved = None
    if tidy and tidy["chat_key"] is not None and tidy["turns"] == 0 and not tidy["proposed"]:
        # まだ始まっていない割り当ては外す（残すと調べ直しが続く、#249）。割り当て直すなら下で同じ会話を答え直す
        # （Issue #315。判定が重なっても起動の途中の会話を失わない）
        reserved = tidy["chat_key"]
        state["arrivals"].pop("tidy")
        tidy = current = None
    if not measured["over"]:
        outcome = "within"
    elif blocked == "waiting":
        outcome = "waiting"
    elif blocked == "checking":
        outcome = "proposal_started"
    elif current and (current["proposed"] or current["chat_key"] is None):
        outcome = "already_proposed"
    else:
        chat_key = reserved or f"sk1-{uuid4().hex}"
        state["arrivals"]["tidy"] = {"key": version, "chat_key": chat_key, "turns": 0, "proposed": False}
        event("context_tidy_check", outcome="assigned", chat_key=chat_key, **sizes)
        return measured_result | {"tidy_start": {"chat_key": chat_key, "text": TIDY_PROMPT}}
    event("context_tidy_check", outcome=outcome, **sizes)
    return measured_result


def _tidy_chat(state: dict | None, chat_key: str | None) -> dict | None:
    tidy = _arrival(state, "tidy") if state is not None else None
    return tidy if tidy and chat_key is not None and tidy["chat_key"] == chat_key else None


def _update_tidy(project: Path, chat_key: str, change: Callable[[dict, dict], bool]) -> dict | None:
    """整理の会話の記録を、台帳の鍵を取って書き換える。整理の会話でなければ何もしない。

    ``change(state, tidy)`` が False を返したら書き戻さない。
    """
    with acquire_context_lock(project):
        state = _load(project)
        tidy = _tidy_chat(state, chat_key)
        if state is None or tidy is None:
            return None
        if change(state, tidy):
            _save(project, state)
        return tidy


def restriction(project: Path, chat_key: str | None) -> str | None:
    """会話の制限。``proposal`` は更新案の会話、``tidy`` は利用者がまだ返事をしていない整理の会話（#3735）。

    どちらも書く命令を拒み、実行環境を渡さない。台帳は 1 回だけ読む。
    """
    if chat_key is None or (state := _load(project)) is None:
        return None
    if chat_key in state["chats"]:
        return "proposal"
    tidy = _tidy_chat(state, chat_key)
    return "tidy" if tidy is not None and tidy["turns"] < 2 else None


def tidy_turn(project: Path, chat_key: str) -> str | None:
    """整理の会話のターンを数え、その役割を返す。最初に始まったターンは無人の ``opening``、次は返事待ちの案への
    最初の返事 ``first_answer``（#258）、以降は ``answer``。整理の会話でなければ None。記録の ``role`` は
    ``opening``・``answer`` の 2 つ。"""

    def count(_state: dict, tidy: dict) -> bool:
        tidy["turns"] += 1
        return True

    tidy = _update_tidy(project, chat_key, count)
    if tidy is None:
        return None
    event("context_tidy_turn", role="opening" if tidy["turns"] == 1 else "answer", chat_key=chat_key)
    return {1: "opening", 2: "first_answer"}.get(tidy["turns"], "answer")


def tidy_proposed(project: Path, chat_key: str) -> None:
    """整理の会話の最初のターンを終えた。ホームに「整理の提案があります」を出す。

    その間に更新案が返事待ちになっていたら、返事待ちにしない（返事待ちの案は 1 つ、#258）。記録は始まったまま残り、
    次の判定が同じ版に割り当て直す。
    """
    outcome = None

    def mark(state: dict, tidy: dict) -> bool:
        nonlocal outcome
        outcome = "proposal_waiting" if _blocked(project, state) else "proposed"
        tidy["proposed"] = outcome == "proposed"
        return tidy["proposed"]

    if _update_tidy(project, chat_key, mark) is not None:
        event("context_tidy_proposed", outcome=outcome, chat_key=chat_key)


def managed(project: Path, chat_key: str | None) -> bool:
    return restriction(project, chat_key) == "proposal"


def begin_revision(project: Path, chat_key: str) -> None:
    with acquire_context_lock(project):
        state = _load(project)
        if state is None or chat_key not in state["chats"]:
            raise ValueError("context_proposal_chat_not_reserved")
        state["chats"][chat_key] = _new_draft()
        _save(project, state)


def begin_generation(project: Path, chat_key: str) -> list[minutes_ledger.Minutes]:
    """更新案の生成を始め、判断する議事録を返す。返事待ちの案があれば始めない（生成は返事待ちの案が無いときだけ、#258）。"""
    with acquire_context_lock(project):
        state = _load(project)
        if state is None or chat_key not in state["chats"]:
            raise ValueError("context_proposal_chat_not_reserved")
        if _blocked(project, state):
            # 割り当ての後に別の案が返事待ちになった。その案を守り、入力は回答の後の判定に委ねる（#258）
            raise ValueError("context_proposal_waiting")
        selected = _unconsidered(project, state)
        if not selected:
            raise ValueError("context_proposal_not_due")
        if (record := _arrival(state, "proposal")) and record["chat_key"] == chat_key:
            record["launched"] = True  # 会話は起動できた。生成の成否は次の判定を早めない（#249）
        state["chats"][chat_key] = _new_draft()
        _save(project, state)
        event("context_proposal_generation", count=len(selected), chat_key=chat_key)
        return selected


def stage(project: Path, chat_key: str, path: str, expected: str, text: str) -> dict:
    with acquire_context_lock(project):
        state = _load(project)
        if state is None or chat_key not in state["chats"]:
            return {"ok": False, "reason": "not_a_proposal_chat"}
        current = context_files.operate(project, command="read", path=path)
        if not current["ok"]:
            result = current
        elif len(text.encode("utf-8")) > 128 * 1024 or current["version"] != expected:
            result = {"ok": False, "reason": "invalid_size_or_version"}
        else:
            result = {"ok": True, "path": path, "previous": current["text"], "proposed": text}
        draft = _draft(state, chat_key)
        if result["ok"]:
            draft["changes"][path] = {"expected": expected, "text": text}
            measured = _size_after(project, draft["changes"])
            result["size_after"] = {key: measured[key] for key in ("total", "limit", "over")}
        else:
            draft["stage_failed"] = True
        _save(project, state)
        return result


def stage_history(project: Path, chat_key: str, text: str) -> dict:
    """更新案の会話の ``history`` の append を書かずに預かる（#3732）。1 案に 1 件で、後の append が前を置き換える。"""
    try:
        context_files.check_entry(text)
    except ValueError as exc:
        event("context_proposal_history_staged", outcome="rejected", reason=str(exc), chat_key=chat_key)
        return {"ok": False, "reason": str(exc)}
    with acquire_context_lock(project):
        state = _load(project)
        if state is None or chat_key not in state["chats"]:
            return {"ok": False, "reason": "not_a_proposal_chat"}
        draft = _draft(state, chat_key)
        replaced = draft["history"] is not None
        draft["history"] = text
        _save(project, state)
    event(
        "context_proposal_history_staged",
        outcome="replaced" if replaced else "staged",
        chat_key=chat_key,
        chars=context_files.count_chars(text),
    )
    result = {"ok": True, "path": context_files.HISTORY, "staged": True, "replaced": replaced}
    if replaced:
        result["note"] = "前に預かった 1 件を、この 1 件で置き換えました。案に入る追記は 1 件だけです"
    return result


def _size_after(project: Path, changes: dict) -> dict:
    """案を反映した後の基本文脈の字数。会話の前置と同じ数え方で、案の全文に置き換えて数える（作った時点の見込み）。"""
    texts = {name: change["text"] for name, change in changes.items()}
    files, unreadable = context_files.read_own(project)
    files.update(texts)
    return context_files.size(files, [name for name in unreadable if name not in texts])


def stage_no_change(project: Path, chat_key: str) -> dict:
    with acquire_context_lock(project):
        state = _load(project)
        if state is None or chat_key not in state["chats"]:
            return {"ok": False, "reason": "not_a_proposal_chat"}
        _draft(state, chat_key)["no_change"] = True
        _save(project, state)
        return {"ok": True}


@dataclass(frozen=True)
class ProposalRevision:
    turn_key: str
    changes: dict[str, dict[str, str]]
    preview: str
    no_change: bool
    history: str | None = None


def revision(project: Path, chat_key: str, turn_key: str) -> ProposalRevision:
    state = _load(project)
    draft = _draft(state, chat_key) if state and chat_key in state["chats"] else _new_draft()
    if draft["stage_failed"]:
        raise ValueError("context_proposal_stage_failed")
    no_change, history = draft["no_change"], draft["history"]
    changes = {}
    sections = []
    for name, change in draft["changes"].items():
        before = context_files.operate(project, command="read", path=name)
        if not before["ok"] or before["version"] != change["expected"]:
            raise ValueError("context_proposal_base_changed")
        if before["version"] == _proposed_version(change):
            continue
        patch = "\n".join(
            unified_diff(
                before["text"].splitlines(),
                change["text"].splitlines(),
                fromfile=f"0_KeyContext/{name}",
                tofile=f"0_KeyContext/{name}",
                lineterm="",
            )
        )
        changes[name] = change
        if patch:
            fence = "~~~"  # unified_diff prefixes all document lines with a space, +, or -
            # Use a fenced diff so document text renders as data.
            sections.append(f"{fence}diff\n{patch}\n{fence}")
        elif before["version"] == "missing":
            sections.append(f"`0_KeyContext/{name}` を新規作成します。")
        else:
            sections.append(f"`0_KeyContext/{name}` の改行形式を変更します。")
    if history is not None and not changes:
        # 追記は charter・stakeholders の変更に付随する欄。それだけ・no_change との併存は案にしない（#3732）
        raise ValueError("context_proposal_history_without_change")
    if not sections:
        return ProposalRevision(turn_key, changes, "", no_change)
    preview = (
        "\n\n### 反映される差分\n\n"
        + "\n\n".join(sections + _history_section(history))
        + f"\n\n{_size_note(project, chat_key, changes)}。"
        + ("\n\nこの内容を反映する場合は「反映して」、見送る場合は「見送る」と返信してください。")
    )

    return ProposalRevision(turn_key, changes, preview, no_change, history)


def _history_section(history: str | None) -> list[str]:
    """預かった追記を本文ごと見せる。承認で書くのはこの本文（``pending`` に同じものを保存する）。"""
    if history is None:
        return []
    fence = "~" * max([3, *(len(run) + 1 for run in re.findall("~+", history))])
    return [
        f"`0_KeyContext/{context_files.HISTORY}` の先頭に、反映した日の見出しを付けて次の経緯を追記します。"
        f"\n\n{fence}markdown\n{history.strip()}\n{fence}"
    ]


def _size_note(project: Path, chat_key: str, changes: dict) -> str:
    measured = _size_after(project, changes)
    if (log := current_runlog()) is not None:
        context_files.log_size(log, "ledger", measured, "context_proposal_size", chat_key=chat_key)
    note = "反映した後の基本文脈の字数: " + context_files.describe_size(measured)
    if measured["over"]:
        note += "。文字数上限を超えます。反映すると、続けてドーベルマンが整理を提案します"
    return note


def publish(
    project: Path, chat_key: str, minutes: list[minutes_ledger.Minutes], revision: ProposalRevision
) -> str | None:
    with acquire_context_lock(project):
        state = _load(project)
        if state is None:
            raise ValueError("context_proposal_baseline_missing")
        previous = _pending(state)
        changes = revision.changes
        if minutes:
            current = {item.sha256 for item in minutes_ledger.current_bodies(project)}
            if any(item.sha256 not in current for item in minutes):
                raise ValueError("context_proposal_minutes_changed")
            if _blocked(project, state):
                # 遅れて終わった生成。返事待ちの案を差し替えず、入力も処理済みにしない（#258）
                raise ValueError("context_proposal_waiting")
            if revision.no_change and not changes:
                for item in minutes:
                    state["considered"][item.sha256] = {"path": item.path, "outcome": "no_change"}
                state["chats"][chat_key] = _new_draft()
                _save(project, state)
                event("context_proposal_no_change", count=len(minutes), chat_key=chat_key)
                return "no_change"
            if revision.no_change or not changes:
                raise ValueError("context_proposal_no_valid_result")
            state["pending"] = {
                "chat_key": chat_key,
                "minutes": [asdict(item) for item in minutes],
                "changes": changes,
                "history": revision.history,
                "turn_key": revision.turn_key,
            }
        elif previous and previous["chat_key"] == chat_key and changes:
            previous.update(changes=changes, history=revision.history, turn_key=revision.turn_key)
        else:
            return
        state["chats"][chat_key] = _new_draft()
        _save(project, state)
        event("context_proposal_published", count=len(state["pending"]["minutes"]), chat_key=chat_key)
        return "published"


def _apply_changes(project: Path, changes: dict, history: str | None) -> str | None:
    pending_writes = []
    for path, change in changes.items():
        current = context_files.operate(project, command="read", path=path)
        proposed = _proposed_version(change)
        if current.get("version") == proposed:
            # A retry after an interrupted write.
            event("context_proposal_write_skipped", path=path, reason="already_applied")
            continue
        if current.get("version") != change["expected"]:
            return "提案時からファイルが変わりました。会話で最新の内容に合わせた修正版を依頼してください。"
        pending_writes.append((path, change))
    # 経緯を先に残す。追記に失敗したら元の文書に触らない。やり直しの追記は先頭の日付の照合で足さない（#3732）
    if history is not None and not context_files.append_history(project, history, lock_held=True)["ok"]:
        return "経緯（history.md）への追記に失敗しました。提案は回答待ちです。"
    for path, change in pending_writes:
        try:
            result = context_files.write_with_lock_held(project, path, **change)
            if not result["ok"]:
                return "ファイルへの反映に失敗しました。提案は回答待ちです。"
        except (OSError, ValueError, records.JournalError) as exc:
            event("context_proposal_write_failed", path=path, reason=type(exc).__name__)
            return "ファイルへの反映に失敗しました。提案は回答待ちです。"
    return None


def _sources_are_current(project: Path, minutes: list[dict]) -> bool:
    current = {item.sha256 for item in minutes_ledger.current_bodies(project)}
    return all(item["sha256"] in current for item in minutes)


_NOT_PENDING = "この提案は回答待ちではありません。整備欄から最新の提案を開いてください。"
_REVISION_CHANGED = "表示していた提案から内容が変わりました。会話を開き直し、最新の差分を確認してください。"


def _settle(project: Path, chat_key: str, apply: bool, expected_revision: str | None) -> tuple[str, str, str | None]:
    """返事待ちの案を反映するか見送る。会話の返事と整備カードの見送りで共有する（Issue #120）。

    台帳のロックの中で、案の会話と版を照合してから書く。``expected_revision`` は表示していた案の版で、旧形式の
    （版の無い）案を表示していたときは ``""``、案を表示していない会話は None（照合しない）。台帳の案に版があれば
    一致を求める。返すのは (結果の名前, 利用者向けの文言, 台帳の案の版)。結果の名前が ``applied``・``dismissed``
    のときだけ台帳を変える。
    """
    with acquire_context_lock(project):
        state = _load(project)
        pending = state and state["pending"]
        if state is None or pending is None or pending["chat_key"] != chat_key:
            return "not_pending", _NOT_PENDING, pending.get("turn_key") if pending else None
        current = pending.get("turn_key")
        if expected_revision is not None and current and expected_revision != current:
            return "revision_mismatch", _REVISION_CHANGED, current
        if apply and not _sources_are_current(project, pending["minutes"]):
            return (
                "sources_changed",
                "提案後に議事録の本文が変わりました。プロジェクトを開き直して最新の提案を確認してください。",
                current,
            )
        if apply and not pending["changes"]:
            return "nothing_to_apply", "反映する変更がありません。「見送る」と返信すると考慮が完了します。", current
        if apply and (error := _apply_changes(project, pending["changes"], pending.get("history"))):
            return "write_failed", error, current
        outcome = "applied" if apply else "dismissed"
        for minutes in pending["minutes"]:
            state["considered"][minutes["sha256"]] = {"path": minutes["path"], "outcome": outcome}
        state["pending"] = None
        _save(project, state)
        event("context_proposal_finished", outcome=outcome, chat_key=chat_key, turn_key=current)
        return outcome, APPLIED if apply else DISMISSED, current


def answer(project: Path, chat_key: str, reply: str, *, expected_revision: str | None = None) -> str | None:
    reply = reply.partition("\n\n対象パス:\n")[0].strip().rstrip("。.!！").casefold()
    if reply not in APPROVALS | DISMISSALS:
        return None
    return _settle(project, chat_key, reply in APPROVALS, expected_revision)[1]


def dismiss(project: Path, chat_key: str, revision: str) -> dict:
    """整備カードの「提案を見送る」（Issue #120）。会話の再開も LLM も使わず、台帳の見送りだけを行う。

    ``revision`` はカードが表示していた案の版（旧形式の案は ``""``）。照合は会話の返事と同じ ``_settle`` が行う。
    更新案の生成・修正と同じ提案のロックを取れなければ ``busy`` で、台帳に触らない。
    """
    current = None
    try:
        with acquire_chat_lock(project, PROPOSAL_LOCK_KEY):
            outcome, message, current = _settle(project, chat_key, False, revision)
    except SessionBusy:
        outcome, message = "busy", "ドーベルマンが提案を作成・修正中です。終わってからもう一度お試しください。"
    event(
        "context_proposal_dismiss",
        outcome=outcome,
        chat_key=chat_key,
        revision=revision,
        current_revision=current,
    )
    return {"outcome": outcome, "chat_key": chat_key, "message": message}


def forget_chat(project: Path, chat_key: str) -> None:
    """消した会話を台帳から外す。整理の会話は鍵だけ外し、版は残す（同じ版では作り直さない、#3735）。"""
    with acquire_context_lock(project):
        state = _load(project)
        tidy = _tidy_chat(state, chat_key)
        if state is None or (chat_key not in state["chats"] and tidy is None):
            return
        pending = state["pending"]
        if pending and pending["chat_key"] == chat_key:
            state["pending"] = None
        state["chats"].pop(chat_key, None)
        if tidy is not None:
            tidy["chat_key"] = None
        _save(project, state)


def run_status(directory: str) -> None:
    """提案を開始せず、同じ版の基本文脈で字数と返事待ちを確認する。"""
    from doggies.commands.doberman.minutes_ledger import _emit, _project
    from doggies.services.runlog import RunLog

    project = _project(directory, True)
    with RunLog(cwd=project, dog="doberman", run_kind="context-proposal-status") as log:
        size, waiting = _context_status(project)
        context_files.log_size(log, "context-proposal", size)
    _emit("context_proposal_status", {"key_context": size, "waiting": waiting}, json_output=True)


def run_dismiss(directory: str, chat_key: str, revision: str) -> None:
    """``doberman context-proposal --dismiss`` の 1 実行 = 1 RunLog（Issue #120）。結果は 1 行の JSON で返す。"""
    from doggies.commands.doberman.minutes_ledger import _emit, _project
    from doggies.services.runlog import RunLog

    project = _project(directory, True)
    with RunLog(cwd=project, dog="doberman", run_kind="context-proposal-dismiss"):
        result = dismiss(project, validate_chat_key(chat_key), revision)
    _emit("context_proposal_dismissed", result, json_output=True)


def run_start(directory: str, *, trigger: str = "manual") -> None:
    """``doberman context-proposal``: 「提案を確認する」と、返事待ちの案への回答の後（``--trigger reply``）の判定。

    案件に着いたときの判定は ``patrol --due`` が同じ :func:`start` を呼ぶ（#249）。ここは 60 分・自動整備の設定・
    当日停止を見ず、確認の時刻も記録しない。``trigger`` はログで起動の理由を分けるだけで、判定は変えない（#258）。
    """
    from doggies.commands.doberman.minutes_ledger import _emit, _project
    from doggies.services.runlog import RunLog

    project = _project(directory, True)
    with RunLog(cwd=project, dog="doberman", run_kind="context-proposal-check"):
        result = start(project)
        event("context_proposal_check", status=result["status"], trigger=trigger)
        _emit("context_proposal_started", result, json_output=True)
