"""The key-context ledger: what the automatic patrol reflected from the minutes, and the tidy conversation on open.

自動巡回（``patrol --auto``）は、議事録で確定した事実・決定だけを ``charter.md``・``stakeholders.md`` へ反映する
（Issue #312）。更新案の会話・返事待ち・承認は持たない。判断が要ること（曖昧・矛盾・根拠不足）は AI が見送り、
利用者が通常の会話で相談する。

- 何を入力にするか（:func:`_select`）: 文書ごとに決める。本文のある文書には、まだ判断していない議事録（新着と本文の
  訂正）だけを使う。空（未作成・0 バイト・空白と改行だけ）の文書には、いまある議事録すべてを使う。読めない文書が
  あれば何もしない（空として扱わない）
- AI は変更後の全文を ``propose`` で預けるだけで、書かない。機械が、預かった案の経路（この実行が割り当てた鍵）・
  対象（2 つの文書だけ）・入力の版（議事録が変わっていない）・保存先の版（読んだときのまま）を確かめてから書く
  （:func:`settle`）
- 今回変えてよい文書は選んだ入力から決まり（空の文書と、新着・訂正があるときの本文のある文書）、ほかの文書への案は
  書く前に捨てる。残りの案は書く。残りが無く、AI が「変更なし」とも言っていなければ失敗として次の確認で調べ直す
  （範囲の中の文書を調べて根拠が足りなかった、とは言えない）
- 確かめた案は、書く前に台帳の ``applying`` に置く。途中で止まっても、次の実行が同じ案を続きから書く（追記は
  「先頭の日付に同じ本文があれば足さない」、文書は「版が案と同じなら書かない」ので二重にならない）。案の全文を
  残すのは、経緯の追記を文書より先に書くから。文書の保存に失敗した後に AI に判断し直させると、言い回しの違う
  追記がもう 1 件足され、機械の照合では防げない。続きを書く前に根拠の議事録の版を確かめ、止まっている間に訂正・
  削除されていたら残りを書かずに案を捨てる（書き終えた分は残り、次の確認が今の議事録で調べ直す）
- 根拠が足りず空のままの文書は、そのときの議事録の集まりの印を ``empty`` に残し、同じ入力では調べ直さない。議事録の
  追加・訂正で印が変わると調べ直す

台帳 ``.doggies/doberman/context-proposals.json`` の形（名前は Issue #312 より前の更新案の台帳のまま）::

    {"considered": {<本文の sha256>: {"path", "outcome"}}, "empty": {<文書>: <印>}, "chats": {<鍵>: <作業中の案>},
     "arrivals": {"reflect": {"launched", "run_id"?}, "tidy": {"key", "chat_key", "proposed"}},
     "tidy_chats": {<鍵>: <始まったターンの数>}, "applying": {...}?}

文字数上限を超えたときの整理の提案（#3735）は、会話のまま残す（:func:`_tidy_start`）。割り当てるのは、開いたとき
（:func:`plan`）と、自動反映が済んだ直後（:func:`tidy_after_reflect`、Issue #506）。``arrivals.tidy`` は最新の版の
提案がどの会話かだけを持ち、書いてよいか（利用者が返事をしたか）は会話ごとに ``tidy_chats`` が持つ。提案を差し替えても
外しても、案を作っている会話の書き込みの制限（:func:`restriction`）は残る。案を作り終えた会話は、最新の提案でなくなれば
通常の会話に戻す（``tidy_chats`` から外す）。
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from doggies.commands import pinned_files
from doggies.commands.doberman import context_files, minutes_ledger, records
from doggies.commands.session_lock import acquire_context_lock, acquire_session_lock, pinned_directory, SessionBusy
from doggies.services.runlog import current_runlog

DIRECTORY = Path(".doggies/doberman")
NAME = "context-proposals.json"
#: 診断の語彙（``doberman doctor`` が読む。形は ``(名前の欄, 数の欄, パスの欄, 失敗か)``）。
PROPOSAL_DIAGNOSTICS = {
    # 自動反映の要否の判定（Issue #312）。status は due・none、trigger は due（案件に着いたときの ``patrol --due``）・
    # auto（``patrol --auto`` が始める前の確かめ直し）。none の reason: no_minutes（議事録が無い）・no_input（新着・
    # 訂正が無く、空の文書も同じ入力で調べ済み）・unreadable（読めない文書がある。空として扱わない）。
    # new・revised は本文のある文書に使う議事録の件数、files は議事録すべてから作る空の文書。
    "context_reflect_check": (("status", "trigger", "reason"), ("new", "revised", "minutes"), ("files",), False),
    # 台帳が無い案件で、いまある議事録を判断済みの基準として登録した（本文のある文書を過去の全件で書き直さない）。
    "context_reflect_baseline": ((), ("count",), (), False),
    # 自動反映を始めた。minutes は要点を作る議事録の件数。
    "context_reflect_started": (("chat_key",), ("minutes", "new", "revised"), ("files",), False),
    # 文書ごとの結果。outcome は created（空の文書を作った）・updated（本文を改めた）・insufficient_evidence（根拠が
    # 足りず空のまま。同じ入力では調べ直さない）。added・removed は変わった行の数（本文は残さない）。
    "context_reflect_file": (("outcome",), ("added", "removed"), ("path",), False),
    # AI が、今回変えてよい範囲の外の文書への案を預けたので捨てた（残りの案は書く。残りも「変更なし」も無ければ
    # no_valid_result で終え、根拠不足とは記録しない）。範囲は、空の文書と、新着・訂正が
    # あるときの本文のある文書。path が history.md なら、その変更に付いていた経緯の追記も捨てた。
    "context_reflect_out_of_scope": ((), (), ("path",), False),
    # 自動反映の終わり。outcome は reflected（書いた）・no_change（反映することが無い）・conflict（調べている間に文書が
    # 変わったので書かなかった）・minutes_changed（調べている間に議事録が変わった・消えた）。conflict と minutes_changed
    # は判断済みにせず、次の確認で調べ直す。resumed は前の実行が途中まで書いた案の続きだったか（yes の
    # minutes_changed は、止まっている間に根拠の議事録が変わったので、残りを書かずに案を捨てた）。
    "context_reflect_finished": (("outcome", "resumed"), ("minutes",), (), False),
    # 自動反映の失敗。判断済みにせず、次の確認で調べ直す。reason: digest_incomplete（要点を書けない議事録があった）・
    # timeout・turn_failed（AI の呼び出しの失敗）・protected_content_changed（AI の実行中に基本文脈か共有メモリが
    # 変わった）・stage_failed（預ける命令が失敗した）・no_valid_result（案も「変更なし」も無い、または両方ある）・
    # history_without_change（経緯の追記だけの案）・blank_document（空の本文の案）・not_reserved（割り当てが台帳に
    # 無い）・history_failed・write_failed（書き込みの失敗。確かめた案は残り、次の実行が続きから書く）。
    "context_reflect_failed": (("reason", "detail"), (), (), True),
    "context_proposal_write_failed": (("reason", "path"), (), (), True),
    # 自動反映の AI が、預ける命令（propose・no_change・history の append）と読む命令のほかを呼んだので拒んだ。
    "context_proposal_write_denied": (("tool",), (), (), False),
    # history の append を預かった（outcome: staged・replaced）か、拒んだ（outcome: rejected と reason）。
    "context_proposal_history_staged": (("outcome", "reason", "chat_key"), ("chars",), (), False),
    # 版がすでに案の全文だったので書かなかったファイル（中断後の続き）。追記の飛ばしは history_operation の
    # changed: false で残る。
    "context_proposal_write_skipped": (("reason",), (), ("path",), False),
    "context_ledger_invalid": (("reason",), (), ("path",), True),
    # 整理の提案（#3735）。trigger は due（案件に着いたとき）・reflected（自動反映の直後、Issue #506）。outcome は
    # assigned（会話を割り当てた）・within（文字数上限以下）・reflect_due（自動反映が先。反映した後の版で判定し直す、
    # Issue #312）・already_proposed（同じ版に出し終えた）。reflected だけの見送りは、reflect_failed（反映に失敗した。
    # 次の確認でやり直す）・unreadable（読めない文書がある）・opening（前の整理の会話が、案を出さずに開いている）。
    # 同じ版の試行回数の上限は持たない（#249。失敗したら次の確認で割り当て直す）。
    # role は opening（無人の最初のターン）・answer（利用者の返事）。返事の前の書く命令は context_tidy_write_denied。
    "context_tidy_check": (("outcome", "trigger", "chat_key"), ("total", "limit"), (), False),
    "context_tidy_turn": (("role", "chat_key"), (), (), False),
    # 整理の会話の最初のターンを終えた。outcome は proposed（返事待ちにした）・superseded（作っている間に提案が
    # 差し替わったので出さず、通常の会話に戻した。Issue #506）。
    "context_tidy_proposed": (("outcome", "chat_key"), (), (), False),
    "context_tidy_write_denied": (("tool",), (), (), False),
}

TIDY_TITLE = "キーコンテクストの整理"
TIDY_PROMPT = "キーコンテクストが文字数上限を超えています。整理の案を示してください"
#: 開いたときに Doberman が無人で始める会話の種類と、利用者の合意の仕方（#3735）。
#: reply は利用者の返事のあと Doberman が合意した分を書く。
CONSENT = {"tidy": "reply"}


def _new_draft() -> dict:
    """自動反映の作業中の案。``changes`` は {path: {expected, text}}（#3732）。"""
    return {"changes": {}, "history": None, "no_change": False, "stage_failed": False}


_DRAFT_FIELDS = frozenset(_new_draft())


class InvalidLedger(ValueError):
    """台帳が現行形式を満たさない。"""


def _validate_state(state: object) -> None:
    required = {"considered", "empty", "chats", "arrivals"}
    if (
        not isinstance(state, dict)
        or not required <= state.keys() <= required | {"applying", "tidy_chats"}
        or any(not isinstance(value, dict) for value in state.values())
    ):
        raise InvalidLedger("invalid_state")
    if any(not isinstance(draft, dict) or draft.keys() != _DRAFT_FIELDS for draft in state["chats"].values()):
        raise InvalidLedger("invalid_draft")
    arrivals = state["arrivals"]
    turns = state.get("tidy_chats", {})
    if any(type(count) is not int or count < 0 for count in turns.values()):
        raise InvalidLedger("invalid_turn_count")
    if not arrivals.keys() <= {"reflect", "tidy"}:
        raise InvalidLedger("invalid_arrivals")
    if "reflect" in arrivals:
        reflect = arrivals["reflect"]
        if (
            not isinstance(reflect, dict)
            or reflect.keys() not in ({"launched"}, {"launched", "run_id"})
            or not isinstance(reflect["launched"], bool)
            or ("run_id" in reflect and not isinstance(reflect["run_id"], str))
        ):
            raise InvalidLedger("invalid_reflect")
    if "tidy" in arrivals:
        _validate_tidy(arrivals["tidy"], turns)
    if "applying" in state:
        _validate_applying(state["applying"])


def _validate_tidy(tidy: object, turns: dict) -> None:
    if (
        not isinstance(tidy, dict)
        or tidy.keys() != {"key", "chat_key", "proposed"}
        or not isinstance(tidy["key"], str)
        or not isinstance(tidy["proposed"], bool)
    ):
        raise InvalidLedger("invalid_tidy")
    key = tidy["chat_key"]
    if key is not None and (not isinstance(key, str) or key not in turns):
        raise InvalidLedger("invalid_tidy")


def _validate_applying(applying: dict) -> None:
    if (
        applying.keys() != {"minutes", "changes", "history", "empty", "stamp"}
        or not isinstance(applying["minutes"], list)
        or not isinstance(applying["empty"], list)
        or not isinstance(applying["stamp"], str)
        or not isinstance(applying["changes"], dict)
        or not isinstance(applying["history"], (str, type(None)))
        or any(not isinstance(name, str) for name in applying["empty"])
    ):
        raise InvalidLedger("invalid_applying")
    for minute in applying["minutes"]:
        if (
            not isinstance(minute, dict)
            or minute.keys() != {"path", "sha256", "kind"}
            or any(not isinstance(value, str) for value in minute.values())
        ):
            raise InvalidLedger("invalid_applying")


def _load(project: Path) -> dict | None:
    try:
        with pinned_directory(project, DIRECTORY) as (directory, fd):
            with os.fdopen(pinned_files.open_file(directory, fd, NAME, os.O_RDONLY), encoding="utf-8") as stream:
                state = json.load(stream)
    except FileNotFoundError:
        return None
    except (UnicodeError, json.JSONDecodeError) as exc:
        event("context_ledger_invalid", reason="invalid_json", path=(DIRECTORY / NAME).as_posix())
        raise InvalidLedger("invalid_json") from exc
    try:
        _validate_state(state)
    except InvalidLedger as exc:
        event("context_ledger_invalid", reason=str(exc), path=(DIRECTORY / NAME).as_posix())
        raise
    return state


def _save(project: Path, state: dict) -> None:
    with pinned_directory(project, DIRECTORY, create=True) as (directory, fd):
        pinned_files.replace_file(directory, fd, NAME, (json.dumps(state, ensure_ascii=False) + "\n").encode("utf-8"))


def event(name: str, **fields: Any) -> None:
    if (log := current_runlog()) is not None:
        log.event_sync(
            name,
            stage="ledger",
            level="error" if PROPOSAL_DIAGNOSTICS.get(name, ((), (), (), False))[3] else "info",
            **fields,
        )


def _opened(project: Path, state: dict | None) -> dict:
    """台帳が無い案件では、いまある議事録を判断済みの基準にする。"""
    if state is None:
        baseline = {
            item.sha256: {"path": item.path, "outcome": "baseline"} for item in minutes_ledger.current_bodies(project)
        }
        event("context_reflect_baseline", count=len(baseline))
        return {"considered": baseline, "empty": {}, "chats": {}, "arrivals": {}}
    return state


def _unconsidered(current: list[minutes_ledger.Minutes], state: dict) -> list[minutes_ledger.Minutes]:
    considered = state["considered"]
    paths = {record["path"] for record in considered.values()}
    return [
        minutes_ledger.Minutes(item.path, item.sha256, "revised" if item.path in paths else "new")
        for item in current
        if item.sha256 not in considered
    ]


def unconsidered(project: Path) -> list[minutes_ledger.Minutes]:
    """まだ自動反映が判断していない議事録（``patrol --sniff`` が返す）。台帳が無ければ確認台帳の未反映。"""
    state = _load(project)
    if state is None:
        return minutes_ledger.unreviewed(project)
    return _unconsidered(minutes_ledger.current_bodies(project), state)


def _proposed_version(change: dict[str, str]) -> str:
    return hashlib.sha256(change["text"].encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Selection:
    """1 回の自動反映の入力（Issue #312）。``reason`` があれば、することが無い。"""

    #: 要点を作る議事録（古い順）。空の文書があれば、いまある議事録すべて。
    minutes: list[minutes_ledger.Minutes]
    #: うち、まだ判断していない議事録（新着と本文の訂正）。本文のある文書に使ってよいのはこれだけ。
    new: list[minutes_ledger.Minutes]
    #: いまある議事録すべてから作る、空の文書。
    empty: list[str]
    #: 本文のある文書。
    filled: list[str]
    #: いまある議事録の集まりの印。根拠が足りず空のままの文書に残し、同じ入力で調べ直さない。
    stamp: str
    reason: str | None = None


def _documents(project: Path) -> dict[str, str]:
    """文書ごとの状態: ``filled``（本文がある）・``empty``（未作成・0 バイト・空白と改行だけ）・``unreadable``。

    別名や大文字小文字の違うファイル（会話に前置する範囲）に本文があれば ``filled`` とし、作り直さない。
    """
    states = {}
    for name, pattern in sorted(context_files.OWN_GLOBS.items()):
        current = context_files.operate(project, command="read", path=name)
        files, unreadable = context_files.read_files(project, (pattern,))
        if not current["ok"] or unreadable:
            states[name] = "unreadable"
        elif current["text"].strip() or any(text.strip() for text in files.values()):
            states[name] = "filled"
        else:
            states[name] = "empty"
    return states


def _select(project: Path, state: dict) -> Selection:
    """文書ごとに入力を決める。本文のある文書には新着と訂正だけ、空の文書にはいまある議事録すべて。"""
    documents = _documents(project)
    if "unreadable" in documents.values():
        # 読めない文書を空として扱わない。議事録も判断済みにしない（読めるようになってから調べる）
        return Selection([], [], [], [], "", "unreadable")
    current = minutes_ledger.current_bodies(project)
    stamp = hashlib.sha256("\n".join(sorted(item.sha256 for item in current)).encode()).hexdigest()
    filled = [name for name, status in documents.items() if status == "filled"]
    empty = [
        name for name, status in documents.items() if status == "empty" and state["empty"].get(name) != stamp
    ]  # fmt: skip
    new = _unconsidered(current, state)
    if not current:
        return Selection([], [], [], filled, stamp, "no_minutes")
    minutes = current if empty else new if filled else []
    return Selection(minutes, new, empty, filled, stamp, None if minutes else "no_input")


def _log_check(selection: Selection, trigger: str, *, due: bool) -> None:
    kinds = [item.kind for item in selection.new]
    event(
        "context_reflect_check",
        status="due" if due else "none",
        trigger=trigger,
        reason=None if due else selection.reason,
        new=kinds.count("new"),
        revised=kinds.count("revised"),
        minutes=len(selection.minutes),
        files=selection.empty,
    )


def reflect_due(project: Path) -> bool:
    """自動反映することがあるか（``patrol --auto`` が檻を起こす前に確かめる。台帳は書かない）。"""
    state = _load(project)
    resumable = bool(state and state.get("applying"))
    selection = _select(project, _opened(project, state))
    due = resumable or selection.reason is None
    _log_check(selection, "auto", due=due)
    return due


def reflect_stopped(project: Path) -> bool:
    """自動反映の実行中に利用者が止めたか（``patrol --stopped`` が当日停止にするかを決める）。印は 1 回で外す。"""
    with acquire_context_lock(project):
        state = _load(project)
        record = (state or {}).get("arrivals", {}).get("reflect")
        if not record or "run_id" not in record:
            return False
        del record["run_id"]
        assert state is not None
        _save(project, state)
        return True


def sniff_status(project: Path) -> dict:
    state = _load(project)
    if state is None:
        return {}
    return {"waiting": _waiting(state, _key_context(project)[1])}


def _context_status(project: Path) -> tuple[dict, list[dict] | None]:
    """基本文脈の字数と、その版で照らした返事待ちの会話（``doberman context-proposal --status``、#237）。

    台帳と基本文脈だけを読み、議事録は読まない。台帳は書き戻さない。台帳が無ければ返事待ちは ``None``。
    """
    size, version = _key_context(project)
    state = _load(project)
    return size, (_waiting(state, version) if state is not None else None)


def unlaunched(project: Path) -> list[str]:
    """要ると判定したのに始まっていない処理の種類（``reflect``・``tidy``、#249）。

    台帳だけを読み、議事録は読まない。``patrol --due`` は、これがあれば 60 分以内でも調べ直しを省かない（判定の後の
    起動に失敗・中断したら、次の到達で通常の判定に戻す）。台帳が無ければ空。
    """
    state = _load(project)
    if state is None:
        return []
    arrivals = state.get("arrivals", {})
    kinds = []
    reflect = arrivals.get("reflect")
    if reflect and not reflect["launched"]:
        kinds.append("reflect")
    tidy = arrivals.get("tidy")
    if tidy and tidy["chat_key"] is not None and _turns(state, tidy["chat_key"]) == 0:
        kinds.append("tidy")
    return kinds


def _waiting(state: dict, version: str | Callable[[], str]) -> list[dict]:
    """返事を待っている、開いたときの会話（種類・会話の鍵・合意の仕方）。ホームの「キーコンテクスト」の行に出す。

    いまあるのは整理の提案だけ（自動反映は返事を待たない、Issue #312）。
    """
    if chat_key := _tidy_waiting(state, version):
        return [{"kind": "tidy", "chat_key": chat_key, "consent": CONSENT["tidy"]}]
    return []


def plan(project: Path) -> dict:
    """案件に着いたときの判定（``patrol --due``）: 自動反映が要るかと、整理の会話の割り当て（#3735）。

    LLM は呼ばない。``status`` が ``due`` なら、呼び出し側（Desktop）が ``patrol --auto`` を起動し、その実行が反映する
    （フォルダの整備が要らなくても起動する）。返事待ちの整理案は自動反映を止めない。自動反映が要るときは整理の会話を
    割り当てず、反映した後の版で決める（古い版の整理案を作らない。:func:`tidy_after_reflect`）。
    """
    with acquire_context_lock(project):
        state = _load(project)
        saved = json.dumps(state)
        state = _opened(project, state)
        measured, version = _key_context(project)
        selection = _select(project, state)
        due = selection.reason is None or bool(state.get("applying"))
        _log_check(selection, "due", due=due)
        arrivals = state.setdefault("arrivals", {})
        if due:
            arrivals["reflect"] = {"launched": False}
        else:
            arrivals.pop("reflect", None)
        result: dict = {"status": "due" if due else "none"}
        result |= _tidy_start(state, measured, version, hold="reflect_due" if due else None, trigger="due")
        result["waiting"] = _waiting(state, version)
        if json.dumps(state) != saved:
            _save(project, state)
        return result


def tidy_after_reflect(project: Path, *, failed: bool) -> dict | None:
    """自動反映の直後の判定（``patrol --auto``、Issue #506）: 反映した後の版に整理の会話を割り当て、鍵と依頼を返す。

    LLM は呼ばない。着いたときの判定は自動反映を待って見送るので、済んだらここで決める（反映することが無かったときも
    同じ）。割り当てなければ ``None`` を返し、台帳を書かない。Desktop が着いたときの判定で割り当てた会話を起動している
    途中かもしれず、提案から外すと、同じ版に次の会話を割り当ててしまう。
    """
    with acquire_context_lock(project):
        measured, version = _key_context(project)
        state = _load(project) or {}
        hold = _hold_after_reflect(project, state, failed=failed)
        tidy = _tidy_start(state, measured, version, hold=hold, trigger="reflected").get("tidy_start")
        if tidy is not None:
            _save(project, state)
        return tidy


def _hold_after_reflect(project: Path, state: dict, *, failed: bool) -> str | None:
    """自動反映の直後に、文字数上限を超えていても整理の会話を割り当てない理由。無ければ ``None``。"""
    if failed:
        return "reflect_failed"
    selection = _select(project, state)
    if state.get("applying") or selection.reason is None:
        return "reflect_due"
    if selection.reason == "unreadable":
        return "unreadable"
    tidy = state["arrivals"].get("tidy")
    if tidy and tidy["chat_key"] is not None and _turns(state, tidy["chat_key"]) == 1 and not tidy["proposed"]:
        # 作っている途中か、出し終えずに終わった残りかは、台帳では分からない。会話のプロセスが開いている間だけ取れない
        # ロックで見る（止めた後も開いたままの会話は、閉じるまで途中とみなす）
        try:
            acquire_session_lock(project, tidy["chat_key"], dog="doberman").release()
        except SessionBusy:
            return "opening"
    return None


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
    文書の版が変われば（自動反映・手編集）返事待ちではなくなり、次の判定が最新の版で要否を決め直す。
    """
    tidy = state.get("arrivals", {}).get("tidy")
    if not (tidy and tidy["proposed"] and tidy["chat_key"] is not None):
        return None
    if (turns := _turns(state, tidy["chat_key"])) is None or turns >= 2:
        return None
    return tidy["chat_key"] if tidy["key"] == (version() if callable(version) else version) else None


def _tidy_start(state: dict, measured: dict, version: str, *, hold: str | None, trigger: str) -> dict:
    """文字数上限を超えた版に、整理の会話を割り当てる（#3735）。``hold`` は見送る理由で、あれば作らない。

    記録は ``state["arrivals"]["tidy"]`` で、最新の版だけを覚える: 版（``key``）・会話の鍵（会話を
    消したら None）・最初のターンを終えたか（``proposed``）。割り当てた会話は ``state["tidy_chats"]`` にも載せる。
    同じ版でも、出し終えず会話も残っていれば次の判定で割り当て直す（回数の上限なし、#249）。返すのは判定の結果に足す
    値で、数えた字数 ``key_context`` を、``sniff --json`` と同じ形で必ず載せる。案件に戻っただけで全件を数え直さずに
    字数を出すため（#224）。
    """
    arrivals = state.setdefault("arrivals", {})
    tidy = arrivals.get("tidy")
    current = tidy if tidy and tidy["key"] == version else None
    sizes = {"trigger": trigger, "total": measured["total"], "limit": measured["limit"]}
    measured_result = {"key_context": measured}
    reserved = None
    if tidy and tidy["chat_key"] is not None and _turns(state, tidy["chat_key"]) == 0 and not tidy["proposed"]:
        # まだ始まっていない割り当ては外す（残すと調べ直しが続く、#249）。割り当て直すなら下で同じ会話を答え直す
        # （Issue #315。判定が重なっても起動の途中の会話を失わない）
        reserved = tidy["chat_key"]
        arrivals.pop("tidy")
        tidy = current = None
    if not measured["over"]:
        outcome = "within"
    elif hold is not None:
        outcome = hold
    elif current and (current["proposed"] or current["chat_key"] is None):
        outcome = "already_proposed"
    else:
        chat_key = reserved or f"sk1-{uuid4().hex}"
        if tidy and tidy["proposed"]:
            state.get("tidy_chats", {}).pop(tidy["chat_key"], None)
        arrivals["tidy"] = {"key": version, "chat_key": chat_key, "proposed": False}
        state.setdefault("tidy_chats", {}).setdefault(chat_key, 0)
        event("context_tidy_check", outcome="assigned", chat_key=chat_key, **sizes)
        return measured_result | {"tidy_start": {"chat_key": chat_key, "text": TIDY_PROMPT}}
    event("context_tidy_check", outcome=outcome, **sizes)
    return measured_result


def _turns(state: dict, chat_key: str) -> int | None:
    """整理の会話で始まったターンの数（1 つ目は無人、2 つ目からは利用者の返事）。整理の会話でなければ ``None``。"""
    return state.get("tidy_chats", {}).get(chat_key)


def restriction(project: Path, chat_key: str | None) -> str | None:
    """道具の制限。``proposal`` は自動反映の実行（案を預けるだけ）、``tidy`` は利用者がまだ返事をしていない整理の会話
    （#3735）。どちらも書く命令を拒む。台帳は 1 回だけ読む。

    ``proposal`` になる鍵は、自動反映の実行（:func:`begin`）が割り当てたものだけ。通常の会話の鍵は台帳に載らないので、
    会話から案を預けることも、機械に書かせることもできない。
    """
    if chat_key is None or (state := _load(project)) is None:
        return None
    if chat_key in state["chats"]:
        return "proposal"
    turns = _turns(state, chat_key)
    return "tidy" if turns is not None and turns < 2 else None


def tidy_turn(project: Path, chat_key: str) -> str | None:
    """整理の会話のターンを数え、その役割を返す。最初に始まったターンは無人の ``opening``、以降は ``answer``。
    整理の会話でなければ None。提案が差し替わった後の会話も、同じように数える。"""
    with acquire_context_lock(project):
        state = _load(project)
        if state is None or (turns := _turns(state, chat_key)) is None:
            return None
        state["tidy_chats"][chat_key] = turns + 1
        _save(project, state)
    role = "opening" if turns == 0 else "answer"
    event("context_tidy_turn", role=role, chat_key=chat_key)
    return role


def tidy_proposed(project: Path, chat_key: str) -> None:
    """整理の会話の最初のターンを終えた。ホームに「整理の提案があります」を出す。作っている間に
    提案が差し替わっていたら（``superseded``）、出さずに通常の会話へ戻す。"""
    with acquire_context_lock(project):
        state = _load(project)
        if state is None or _turns(state, chat_key) is None:
            return
        tidy = state.get("arrivals", {}).get("tidy")
        if tidy and tidy["chat_key"] == chat_key:
            tidy["proposed"] = True
            outcome = "proposed"
        else:
            del state["tidy_chats"][chat_key]
            outcome = "superseded"
        _save(project, state)
    event("context_tidy_proposed", outcome=outcome, chat_key=chat_key)


def stage(project: Path, chat_key: str, path: str, expected: str, text: str) -> dict:
    with acquire_context_lock(project):
        state = _load(project)
        if state is None or chat_key not in state.get("chats", {}):
            return {"ok": False, "reason": "not_a_proposal_chat"}
        current = context_files.operate(project, command="read", path=path)
        if not current["ok"]:
            result = current
        elif len(text.encode("utf-8")) > 128 * 1024 or current["version"] != expected:
            result = {"ok": False, "reason": "invalid_size_or_version"}
        else:
            result = {"ok": True, "path": path, "staged": True}
        draft = state["chats"][chat_key]
        if result["ok"]:
            draft["changes"][path] = {"expected": expected, "text": text}
            measured = _size_after(project, draft["changes"])
            result["size_after"] = {key: measured[key] for key in ("total", "limit", "over")}
        else:
            draft["stage_failed"] = True
        _save(project, state)
        return result


def stage_history(project: Path, chat_key: str, text: str) -> dict:
    """自動反映の ``history`` の append を書かずに預かる（#3732）。1 案に 1 件で、後の append が前を置き換える。"""
    try:
        context_files.check_entry(text)
    except ValueError as exc:
        event("context_proposal_history_staged", outcome="rejected", reason=str(exc), chat_key=chat_key)
        return {"ok": False, "reason": str(exc)}
    with acquire_context_lock(project):
        state = _load(project)
        if state is None or chat_key not in state.get("chats", {}):
            return {"ok": False, "reason": "not_a_proposal_chat"}
        draft = state["chats"][chat_key]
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
        if state is None or chat_key not in state.get("chats", {}):
            return {"ok": False, "reason": "not_a_proposal_chat"}
        state["chats"][chat_key]["no_change"] = True
        _save(project, state)
        return {"ok": True}


def begin(project: Path, run_id: str) -> tuple[str, Selection] | dict | None:
    """自動反映を始める（``patrol --auto`` の檻の中）。前の実行が途中まで書いた案があれば、先にその続きを書く。

    返すのは、割り当てた鍵（AI の道具がこの鍵にだけ案を預けられる）と入力。続きを書いただけで新しい入力が無ければ
    その結果、何もすることが無ければ ``None``。
    """
    with acquire_context_lock(project):
        state = _opened(project, _load(project))
        resumed = _apply(project, state, resumed=True) if state.get("applying") else None
        if resumed is not None and resumed["outcome"] == "failed":
            return resumed  # 確かめた案がまだ書けていない。新しい案を重ねない
        selection = _select(project, state)
        if selection.reason is not None:
            state["arrivals"].pop("reflect", None)
            _save(project, state)
            return resumed
        chat_key = f"sk1-{uuid4().hex}"
        # 作業中の案は 1 つ（整備のロックの中で 1 つずつ動く）。止まった実行の残りはここで捨てる
        state["chats"] = {chat_key: _new_draft()}
        state["arrivals"]["reflect"] = {"launched": True, "run_id": run_id}
        _save(project, state)
        kinds = [item.kind for item in selection.new]
        event(
            "context_reflect_started",
            chat_key=chat_key,
            minutes=len(selection.minutes),
            new=kinds.count("new"),
            revised=kinds.count("revised"),
            files=selection.empty,
        )
        return chat_key, selection


def abandon(project: Path, chat_key: str, reason: str, **fields: Any) -> dict:
    """自動反映を失敗で終える。議事録を判断済みにせず、預かった案を捨てる（次の確認で調べ直す）。"""
    with acquire_context_lock(project):
        state = _load(project)
        if state is not None:
            state.get("chats", {}).pop(chat_key, None)
            (state.get("arrivals", {}).get("reflect") or {}).pop("run_id", None)
            _save(project, state)
    event("context_reflect_failed", reason=reason, **fields)
    return {"outcome": "failed", "reason": reason}


def _in_scope(draft: dict, selection: Selection) -> dict:
    """預かった案のうち、今回変えてよい文書への変更（版が変わるものだけ）。範囲の外の案は ``draft`` から捨てる。

    変えてよい文書は選んだ入力から決まる: 空の文書と、新着・訂正があるときの本文のある文書。新着が無いのに本文の
    ある文書を書き換えさせない。
    """
    allowed = {*selection.empty, *(selection.filled if selection.new else ())}
    dropped = sorted(set(draft["changes"]) - allowed)
    changes = {
        name: change
        for name, change in draft["changes"].items()
        if name in allowed and _proposed_version(change) != change["expected"]
    }
    if dropped:
        # 範囲の外になるのは、新着が無いときの本文のある文書だけ。経緯の追記はその置き換えの記録なので一緒に捨てる
        # （残るのは空の文書の作成で、置き換えた記述が無い）
        # 範囲の中の案が残らなくても、機械は「変更なし」にしない。AI が範囲の中の文書を調べたとは言えないので、
        # AI 自身が no_change を預けていなければ no_valid_result で終え、次の確認で調べ直す
        if draft["history"] is not None:
            dropped.append(context_files.HISTORY)
            draft["history"] = None
    for name in dropped:
        event("context_reflect_out_of_scope", path=name)
    return changes


def settle(project: Path, chat_key: str, selection: Selection) -> dict:
    """AI が預けた案を確かめて書く。確かめるのは、経路（この実行が割り当てた鍵）・対象（:func:`_in_scope`）・
    案の形（変更か「変更なし」のどちらか 1 つ。空の本文にしない）・入力の版（議事録が選んだときのまま）・保存先の版
    （読んだときのまま。後の 2 つは :func:`_apply`）。
    """
    with acquire_context_lock(project):
        state = _load(project)
        if state is None or chat_key not in state.get("chats", {}):
            failure = "not_reserved"
        else:
            draft = state["chats"][chat_key]
            changes = _in_scope(draft, selection)
            if draft["stage_failed"]:
                failure = "stage_failed"
            elif draft["no_change"] == bool(changes):
                failure = "no_valid_result"
            elif draft["history"] is not None and not changes:
                failure = "history_without_change"
            elif any(not change["text"].strip() for change in changes.values()):
                failure = "blank_document"
            else:
                state["chats"].pop(chat_key)
                state["applying"] = {
                    "minutes": [asdict(item) for item in selection.minutes],
                    "changes": changes,
                    "history": draft["history"],
                    "empty": selection.empty,
                    "stamp": selection.stamp,
                }
                _save(project, state)
                return _apply(project, state, resumed=False)
    return abandon(project, chat_key, failure)


def _apply(project: Path, state: dict, *, resumed: bool) -> dict:
    """確かめた案（``applying``）を書き、議事録を判断済みにする。台帳のロックの中で呼ぶ。

    根拠の議事録か保存先の版が、案を作ったときから変わっていたら書かず、案を捨てる（議事録は判断済みにしない。
    次の確認が今の本文で調べ直す）。
    書き込みに失敗したら案を残し、次の実行が続きから書く。
    """
    applying = state["applying"]
    changes, history = applying["changes"], applying["history"]
    label = "yes" if resumed else "no"
    current = {item.sha256 for item in minutes_ledger.current_bodies(project)}
    if any(item["sha256"] not in current for item in applying["minutes"]):
        # 根拠の議事録が、調べている間か、前の実行が止まった後に、訂正された・消えた。古い本文からの案は書かず、
        # 判断済みにもしない（書き終えていた分はそのまま残り、次の確認が今の議事録と今の本文で調べ直す）
        del state["applying"]
        state["arrivals"].pop("reflect", None)
        _save(project, state)
        event("context_reflect_finished", outcome="minutes_changed", resumed=label, minutes=len(applying["minutes"]))
        return {"outcome": "minutes_changed"}
    lines = _line_changes(project, changes)
    error = _apply_changes(project, changes, history)
    if error is not None and error != "conflict":
        (state["arrivals"].get("reflect") or {}).pop("run_id", None)
        _save(project, state)
        event("context_reflect_failed", reason=error)
        return {"outcome": "failed", "reason": error}
    del state["applying"]
    state["arrivals"].pop("reflect", None)
    if error == "conflict":
        _save(project, state)
        event("context_reflect_finished", outcome="conflict", resumed=label, minutes=len(applying["minutes"]))
        return {"outcome": "conflict"}
    outcome = "reflected" if changes else "no_change"
    for item in applying["minutes"]:
        state["considered"][item["sha256"]] = {"path": item["path"], "outcome": outcome}
    files = {}
    for name in sorted({*changes, *applying["empty"]}):
        if name in changes:
            state["empty"].pop(name, None)
            files[name] = "created" if name in applying["empty"] else "updated"
        else:
            # 根拠が足りず空のまま。同じ議事録の集まりでは調べ直さない
            state["empty"][name] = applying["stamp"]
            files[name] = "insufficient_evidence"
        added, removed = lines.get(name, (0, 0))
        event("context_reflect_file", path=name, outcome=files[name], added=added, removed=removed)
    _save(project, state)
    event("context_reflect_finished", outcome=outcome, resumed=label, minutes=len(applying["minutes"]))
    if (log := current_runlog()) is not None:
        context_files.log_size(log, "ledger", _key_context(project)[0])
    return {"outcome": outcome, "files": files}


def _line_changes(project: Path, changes: dict) -> dict[str, tuple[int, int]]:
    """文書ごとの、足した行と消した行の数（診断用。無関係な記述の脱落に気付けるよう数だけを残す）。"""
    counts = {}
    for name, change in changes.items():
        before = context_files.operate(project, command="read", path=name)
        old = before["text"].splitlines() if before["ok"] else []
        new = change["text"].splitlines()
        counts[name] = (len([line for line in new if line not in old]), len([line for line in old if line not in new]))
    return counts


def _apply_changes(project: Path, changes: dict, history: str | None) -> str | None:
    """案を書く。``None`` は成功、``conflict`` は保存先の版が案を作ったときから変わっていた（何も書かない）。"""
    pending_writes = []
    for path, change in changes.items():
        current = context_files.operate(project, command="read", path=path)
        if current.get("version") == _proposed_version(change):
            # 途中で止まった書き込みの続き
            event("context_proposal_write_skipped", path=path, reason="already_applied")
            continue
        if current.get("version") != change["expected"]:
            return "conflict"
        pending_writes.append((path, change))
    # 経緯を先に残す。追記に失敗したら元の文書に触らない。続きの追記は先頭の日付の照合で足さない（#3732）
    if history is not None and not context_files.append_history(project, history, lock_held=True)["ok"]:
        return "history_failed"
    for path, change in pending_writes:
        try:
            result = context_files.write_with_lock_held(project, path, **change)
        except (OSError, ValueError, records.JournalError) as exc:
            event("context_proposal_write_failed", path=path, reason=type(exc).__name__)
            return "write_failed"
        if not result["ok"]:
            event("context_proposal_write_failed", path=path, reason=result.get("reason"))
            return "conflict" if result.get("reason") == "conflict" else "write_failed"
    return None


def forget_chat(project: Path, chat_key: str) -> None:
    """消した会話を台帳から外す。整理の会話は鍵だけ外し、版は残す（同じ版では作り直さない、#3735）。"""
    with acquire_context_lock(project):
        state = _load(project)
        if state is None or state.get("tidy_chats", {}).pop(chat_key, None) is None:
            return
        tidy = state.get("arrivals", {}).get("tidy")
        if tidy and tidy["chat_key"] == chat_key:
            tidy["chat_key"] = None
        _save(project, state)


def run_status(directory: str) -> None:
    """何も始めず、同じ版の基本文脈で字数と返事待ちを確認する。"""
    from doggies.commands.doberman.minutes_ledger import _emit, _project
    from doggies.services.runlog import RunLog

    project = _project(directory, True)
    with RunLog(cwd=project, dog="doberman", run_kind="context-proposal-status") as log:
        size, waiting = _context_status(project)
        context_files.log_size(log, "context-proposal", size)
    _emit("context_proposal_status", {"key_context": size, "waiting": waiting}, json_output=True)
