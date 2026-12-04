"""Doberman の会話から、ユースケースの定義を読み・保存し・消す（#3537）。

書ける先は ``.doggies/doberman/definitions/usecases/{name}.md`` だけ。LLM は値（説明・条件・案内）を渡し、文面は
``usecase_index.render_definition`` が作る。#3351 と同じ ``parse`` と名前の規則（``screen``）を通ったものだけを書く。
既にある定義は版（バイト列の sha256、無ければ ``missing``）を比べてから置き換え、消す（``context_files`` と同じ）。
save は定義を丸ごと置き換えるので ``guide`` も必須（空文字は可）。read は、組み立て直せるように値も返す。
保存したら、整備と同じ関数でその定義の目次を作り、当たった件数と先頭の行を返す。走査するのは、その定義の条件に出てくる
対象だけ（#3572）。議事録・作業の整備定義が拒まれていれば、定義は保存し、目次は書かない（``skipped``）。消したら、
生成の印のある目次を消す。
探し方の候補（#3551、``track.json``）: ``decline`` は候補を断った物に移す。``save`` に ``candidate`` を渡すと、
保存できた後でその候補を一覧から外す（候補が無い・書けなくても保存は成功のまま、結果の ``candidate`` に outcome を
返す）。
見直し（#3559、``track.json`` の ``reviews``）: ``decline`` に見直しの id（``r``）を渡すと断った物に移す。``save`` の
``candidate`` には候補（``t``）の id だけを渡せる。定義を保存して中身が変わった・消したら、その名前を含む見直しを外す。
21 個目を拒む ``too_many`` の案内には、見直しの名前と理由を添える。

``start``（#3714）は探し方を決め始めるときの最初の操作で、候補と見直しを返す（``usecase_started``）。

RunLog: ``usecase_definition_saved``・``usecase_definition_deleted``・``usecase_definition_rejected``（stage は
``reframe``）と、目次の ``usecase_index_written``・``usecase_index_removed``、候補の ``usecase_candidate_declined``・
``usecase_candidate_adopted``・``usecase_review_dropped``。名前・版・件数・理由・候補と見直しの id だけを残す。
"""

from __future__ import annotations

import errno
import hashlib
import os
from contextlib import nullcontext
from pathlib import Path

from doggies.commands.doberman import records, track, usecase_index
from doggies.commands.doberman.chat_lock import SessionLockError, acquire_context_lock, pinned_directory
from doggies.domain.doberman import usecase_index as usecase
from doggies.domain.doberman.track import CANDIDATE_ID, REVIEW_PREFIX
from doggies.domain.doberman.definition import MAX_FILE_BYTES, Rejection
from doggies.services.runlog import RunLog, current_runlog

COMMANDS = ("start", "read", "save", "delete", "decline")
_STAGE = "reframe"
_HEAD_LINES = 5
_MESSAGES = {
    "invalid_command": "command は start・read・save・delete・decline のどれかです",
    "invalid_candidate": (
        "candidate は track.json の候補の id（t と 16 進 12 桁）か見直しの id（r と 16 進 12 桁）です。"
        "save に渡せるのは候補の id だけです"
    ),
    "candidate_not_found": "その id の候補・見直しはありません。start で読み直してください",
    "invalid_params": (
        "save には name・expected・description・find・guide（案内が無ければ空文字）、delete には name・expected が"
        "要ります。save は定義を丸ごと置き換えるので、残す値は read の values から全部渡してください"
    ),
    "unsafe_entry": "定義のフォルダかファイルがリンクなど普通の物ではないので、読み書きしませんでした",
    "conflict": "定義は前に読んだ後に変わっています。read で読み直し、今の内容に合わせて提案し直してください",
    "not_found": "その名前の定義はありません",
    "too_many": f"定義は {usecase.MAX_USECASES} 個までです。使わない定義を消してから保存してください",
    "lock_busy": "ほかの書き込みの最中です。少し待ってからやり直してください",
}
#: 理由の名前が例外の名前のとき（OSError など）の説明。
_FAILED_MESSAGE = "定義のフォルダかファイルを読み書きできませんでした（{reason}）。少し待ってからやり直してください"
#: フォルダ・ファイルがリンクのとき（O_NOFOLLOW・O_DIRECTORY で開けない）。
_LINK_ERRNOS = frozenset({errno.ELOOP, errno.ENOTDIR})
#: 候補のファイルを読めない・書けないとき（#3551）。自動整備は読めないファイルを上書きしないので、待っても直らない。
_TRACK_UNREADABLE = (
    "候補のファイル .doggies/doberman/track.json を読めないか書けないので、候補を断れませんでした（{reason}）。"
    "週次の自動整備はこのファイルを上書きしないので、待っても直りません。ファイルを直すか消すと、"
    "次の週次の自動整備で候補が作り直されます"
)
_INDEX_MESSAGES = {
    "refused_unmarked": (
        "定義は保存しましたが、{path} は doggies が作ったものではないので、目次を書きませんでした。"
        "そのファイルを残すなら、別の名前で保存し直してください"
    ),
    "write_failed": "定義は保存しましたが、目次 {path} を書き込めませんでした。次の整備で作り直します",
    "skipped": "定義は保存しましたが、{reason}目次 {path} を書きませんでした。整備定義を直すと、次の整備で作ります",
}


class _Refused(Exception):
    def __init__(self, rejection: Rejection, data: bytes = b"", **extra: str) -> None:
        super().__init__(rejection.reason)
        self.rejection, self.data, self.extra = rejection, data, extra


def operate(
    project: Path,
    *,
    command: str,
    name: str = "",
    expected: str = "",
    description: object = None,
    find: object = None,
    guide: str | None = None,
    candidate: str | None = None,
) -> dict:
    """``start`` / ``read`` / ``save`` / ``delete`` / ``decline`` を 1 回行う。

    返す値は会話の道具の結果（``ok`` と、拒否なら ``reason``）。
    """
    log = current_runlog()
    # 呼び出し側の RunLog が無いとき（テストなど）は、この操作だけの RunLog に残す
    with nullcontext(log) if log else RunLog(cwd=project, dog="doberman", run_kind="context-operation") as log:
        return _operate(project, log, command, name, expected, description, find, guide, candidate)


def _operate(
    project: Path,
    log: RunLog,
    command: str,
    name: str,
    expected: str,
    description: object,
    find: object,
    guide: str | None,
    candidate: str | None = None,
) -> dict:
    try:
        return _run(project, log, command, name, expected, description, find, guide, candidate)
    except _Refused as exc:
        refused = exc
    except (SessionLockError, records.JournalError) as exc:
        refused = _Refused(Rejection(str(exc)))
    except OSError as exc:
        refused = _Refused(Rejection("unsafe_entry" if exc.errno in _LINK_ERRNOS else type(exc).__name__))
    rejection = refused.rejection
    usecase_index.log_rejected(log, name or "", refused.data, rejection, _STAGE)
    message = _MESSAGES.get(rejection.reason) or usecase.describe(rejection)
    if message == rejection.reason:  # 説明の無い理由（例外の名前・ロックの理由）
        message = _FAILED_MESSAGE.format(reason=rejection.reason)
    result = {"ok": False, "reason": rejection.reason, "keyword": rejection.keyword, "location": rejection.location}
    return {key: value for key, value in result.items() if value is not None} | {"message": message} | refused.extra


def _run(
    project: Path,
    log: RunLog,
    command: str,
    name: str,
    expected: str,
    description: object,
    find: object,
    guide: str | None,
    candidate: str | None,
) -> dict:
    if command not in COMMANDS:
        raise _Refused(Rejection("invalid_command"))
    _check_candidate(command, candidate)
    if command == "start":
        return _start(project, log)
    if command == "decline":
        assert candidate is not None
        with acquire_context_lock(project):
            return _decline(project, log, candidate)
    if not usecase.NAME.fullmatch(name):
        raise _Refused(Rejection("invalid_name"))
    if command == "read":
        return _read(project, name)
    if not expected or (command == "save" and None in (description, find, guide)):
        raise _Refused(Rejection("invalid_params"))
    with acquire_context_lock(project):
        if command == "save":
            return _adopted(
                project, log, _save(project, log, name, expected, description, find, guide or ""), candidate
            )
        return _delete(project, log, name, expected)


def _check_candidate(command: str, candidate: str | None) -> None:
    if candidate is not None and not CANDIDATE_ID.fullmatch(candidate):
        raise _Refused(Rejection("invalid_candidate"))
    if command == "save" and candidate is not None and candidate.startswith(REVIEW_PREFIX):
        raise _Refused(Rejection("invalid_candidate"))  # 見直しは保存で採る物ではない（#3559）
    if command == "decline" and candidate is None:
        raise _Refused(Rejection("invalid_params"))


def _adopted(project: Path, log: RunLog, saved: dict, candidate: str | None) -> dict:
    """保存できた定義の元の候補を一覧から外し、その結果を ``candidate`` に添える（#3551）。

    中身が変わったら、その名前を含む見直しも外す（#3559）。
    """
    if saved["changed"]:
        track.drop_reviews(project, log, saved["name"])
    if candidate is None:
        return saved
    return saved | {"candidate": {"id": candidate, **track.adopt(project, log, candidate, saved["name"])}}


def _too_many_message(project: Path, rejection: Rejection) -> dict:
    """``too_many`` なら、見直しの名前と理由を添えた案内（#3559）。見直しが無い・読めなければ今の案内のまま。"""
    names = track.review_names(project) if rejection.reason == "too_many" else []
    return {"message": f"{_MESSAGES['too_many']}。見直しの候補：{'、'.join(names)}"} if names else {}


def _current(directory: Path, dir_fd: int, name: str) -> bytes | None:
    try:
        with os.fdopen(records._open_file(directory, dir_fd, f"{name}.md", os.O_RDONLY), "rb") as stream:
            return stream.read(MAX_FILE_BYTES + 1)
    except FileNotFoundError:
        return None
    except records.JournalError as exc:
        raise _Refused(Rejection("unsafe_entry")) from exc


def _version(data: bytes | None) -> str:
    return "missing" if data is None else hashlib.sha256(data).hexdigest()


def _read(project: Path, name: str) -> dict:
    try:
        with pinned_directory(project, usecase_index.USECASES_RELDIR) as (directory, dir_fd):
            current = _current(directory, dir_fd, name)
    except FileNotFoundError:
        current = None
    text = current.decode("utf-8", errors="replace") if current is not None else ""
    result = {"ok": True, "name": name, "version": _version(current), "text": text}
    if current is None:
        return result
    parsed = usecase.parse(name, current)
    if isinstance(parsed, Rejection):  # 手で直されて検査を通らない定義。直した値を save し直せる
        return result | {"problem": usecase.describe(parsed)}
    find = [
        {"target": c.target, **{key: list(terms) for key in usecase.FIELDS if (terms := getattr(c, key))}}
        for c in parsed.conditions
    ]
    return result | {"values": {"description": parsed.description, "find": find, "guide": parsed.guide}}


def _save(project: Path, log: RunLog, name: str, expected: str, description: object, find: object, guide: str) -> dict:
    with pinned_directory(project, usecase_index.USECASES_RELDIR, create=True) as (directory, dir_fd):
        # 版より先に見る（大小文字だけ違う名前を conflict にしない）
        if rejection := usecase.admit(usecase_index.definition_names(os.listdir(directory)), name):
            raise _Refused(rejection, **_too_many_message(project, rejection))
        current = _current(directory, dir_fd, name)
        if expected != _version(current):
            raise _Refused(Rejection("conflict"), version=_version(current))
        data = usecase.render_definition(description, find, guide)
        if isinstance(data, Rejection):
            raise _Refused(data)
        parsed = usecase.parse(name, data)
        if isinstance(parsed, Rejection):
            raise _Refused(parsed, data)
        changed = data != current
        if changed:
            records.replace_file(directory, dir_fd, f"{name}.md", data)
    log.event_sync(
        "usecase_definition_saved",
        stage=_STAGE,
        usecase=name,
        outcome="written" if changed else "unchanged",
        sha256=parsed.sha256,
        bytes=len(data),
    )
    # stellar:debt(scope) 整備と同時だと古い目次が次の整備まで残りうる。upgrade: 整備も同じロックを取る
    found = usecase_index.targets(project, usecase.targets_of(parsed))
    hits = usecase.hits(parsed, found.candidates)
    entry = usecase_index.skip_entry(log, parsed, found, _STAGE) or usecase_index.write_index(
        project, log, parsed, hits, _STAGE
    )
    if entry["outcome"] == "skipped":
        hits = []
    path = (usecase_index.INDEX_RELDIR / usecase.page_name(name, 1)).as_posix()
    result = {
        "ok": True,
        "name": name,
        "version": parsed.sha256,
        "changed": changed,
        "definition": (usecase_index.USECASES_RELDIR / f"{name}.md").as_posix(),
        "index": {"path": path, "outcome": entry["outcome"], "hits": entry["hits"], "pages": entry["pages"]},
        "head": [found_line.line for found_line in hits[:_HEAD_LINES]],
    }
    if message := _INDEX_MESSAGES.get(entry["outcome"]):
        reason = usecase_index.unavailable_message(entry["target"]) if entry["outcome"] == "skipped" else ""
        result["message"] = message.format(path=path, reason=reason)
    return result


def _delete(project: Path, log: RunLog, name: str, expected: str) -> dict:
    try:
        with pinned_directory(project, usecase_index.USECASES_RELDIR) as (directory, dir_fd):
            current = _current(directory, dir_fd, name)
            if current is None:
                raise _Refused(Rejection("not_found"), version="missing")
            if expected != _version(current):
                raise _Refused(Rejection("conflict"), version=_version(current))
            records.unlink(directory, dir_fd, f"{name}.md")
            keep = {stem.casefold() for stem in usecase_index.definition_names(os.listdir(directory))}
    except FileNotFoundError as exc:
        raise _Refused(Rejection("not_found"), version="missing") from exc
    log.event_sync("usecase_definition_deleted", stage=_STAGE, usecase=name, sha256=_version(current))
    track.drop_reviews(project, log, name)
    return {"ok": True, "name": name, "removed": usecase_index.remove_orphans(project, log, keep, _STAGE)}


def _start(project: Path, log: RunLog) -> dict:
    """探し方を決め始める。候補と見直しを返す（手順は道具が添える、#3714）。"""
    status = track.start_status(project)
    unavailable = track.unavailable_ids(status["candidates"] + status["reviews"])
    log.event_sync(
        "usecase_started",
        stage=_STAGE,
        level="warning" if unavailable or "track_error" in status else "info",
        candidates=len(status["candidates"]),
        reviews=len(status["reviews"]),
        unavailable=unavailable,
        **({"track_error": status["track_error"]} if "track_error" in status else {}),
    )
    return {"ok": True, **status}


def _decline(project: Path, log: RunLog, candidate: str) -> dict:
    result = track.decline(project, log, candidate)
    if result["outcome"] == "not_found":
        raise _Refused(Rejection("candidate_not_found"))
    if result["outcome"] not in ("declined", "already_declined"):  # 候補のファイルを読めない・書けない
        raise _Refused(Rejection(result["outcome"]), message=_TRACK_UNREADABLE.format(reason=result["outcome"]))
    return {"ok": True, "candidate": candidate, **result}
