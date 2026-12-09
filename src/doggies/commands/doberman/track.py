"""自動整備の段 ``track``: 会話の記録から探し方の候補を見つけ、``.doggies/doberman/track.json`` に残す（#3551）。

``patrol --all`` の host が呼ぶ（``run_on_host``）。自動整備では INDEX の台帳と独立に ``is_due`` で実行を判定する。
自動整備の結果（台帳・終了コード・出力）は変えない。手動の ``patrol --target`` では動かない。定義は書かない。

- 自動整備の判定: 前回成功から 7 日未満、または保存済みの会話ファイルのメタデータが同じなら、発言を読まない
- host: 会話を集め（共有の ``conversation_folders.read_requests``。Doberman 自身の会話は読まない）、期間の中の会話が
  ``MIN_CONVERSATIONS`` 未満か、最も新しい発言が前回の印より新しくなければ、LLM も子も起こさない
- 子（``patrol --all-target track``）: 集め直して LLM を 1 回呼ぶ（stage ``doberman-track``、道具なし、
  ``TIMEOUT_SECONDS`` で打ち切る）。根拠を機械が確かめ、ロックの下で候補のファイルを読み直して候補を置き換える。
  印は呼び出しが成功したときだけ進める。失敗は子の実行の失敗として残す
- 会話の道具 ``usecase``（``usecase_files``）が、候補を断る（``decline``）・定義にした候補を外す（``adopt``）
- 見直し（#3559）: 整備時に今の定義とデータから当たりを機械で
  出し、当たり 0 件と載っている物が同じ組を ``reviews`` に置く（``review``。LLM も子も使わない。定義と目次は
  書かない）。道具の ``decline`` が断り、定義の保存・削除がその名前の見直しを外す（``drop_reviews``）

RunLog（stage ``track``）: ``track_collected``・``track_topics``（目次の行と話題の数）・``track_skipped``・
``track_child_exited``・``track_candidate_dropped``・``track_failed``・``track_written``・``track_reviewed``、
子の LLM の 1 回分の ``turn_metrics``、道具の
``usecase_candidate_declined``・``usecase_candidate_adopted``・``usecase_review_dropped``、``sniff`` の
``track_sniff_failed``。数・理由・候補と見直しの id だけを残し、発言・題・候補の文面は残さない。
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta
from pathlib import Path

from doggies.commands import conversation_folders
from doggies.commands.doberman import records, stages, tagging, usecase_index
from doggies.commands.doberman.chat_lock import SessionLockError, acquire_context_lock
from doggies.commands.doberman.digest import CallTimeout, bounded
from doggies.domain.common.ports import TurnResult
from doggies.domain.doberman import track
from doggies.domain.doberman import usecase_index as usecase
from doggies.services import confinement
from doggies.services.llm.factory import resolve
from doggies.services.runlog import RunLog

#: ``patrol --all-target`` に渡す段の名前。
TARGET = "track"
RELDIR = Path(".doggies") / "doberman"
NAME = "track.json"
#: 段の LLM の呼び出しの上限（backend の起動から応答まで。推定）。超えたら打ち切って失敗に残す。
TIMEOUT_SECONDS = 300
#: 自分の種別（会話の記録の共有モジュールの名前）。自分の会話は読まない。
_OWN_KIND = "doberman"
_STAGE = "track"
_INTERVAL = timedelta(days=7)
_LOCK_TRIES = 10
_LOCK_WAIT_SECONDS = 0.5


def _now() -> datetime:
    return datetime.now()


def gather(project: Path, log: RunLog, *, now: datetime | None = None) -> tuple[track.Collected, bool]:
    """会話を集めて切り詰め、数を ``track_collected`` に残す。記録を飛ばさず読めたかも返す。"""
    found = conversation_folders.read_requests(project, exclude=(_OWN_KIND,))
    conversations = [
        track.Conversation(t.kind, t.key, t.title, tuple((r.at, r.text) for r in t.requests)) for t in found.transcripts
    ]
    collected = track.collect(conversations, _now() if now is None else now)
    log.event_sync(
        "track_collected",
        stage=_STAGE,
        conversations=collected.read,
        in_window=collected.in_window,
        kept=collected.kept,
        trimmed=collected.trimmed,
        truncated=collected.truncated,
        shared=len(collected.shared),
        request_bytes=collected.request_bytes(),
        skipped_records=found.skipped_records,
        skipped_turns=found.skipped_turns,
        window_days=track.WINDOW_DAYS,
    )
    return collected, not (found.skipped_records or found.skipped_turns)


def read(project: Path) -> dict:
    """候補のファイル（無ければ空の形）。読めない・形が違えば ``ValueError``・``OSError`` などをそのまま。"""
    return track.validate(records.read_document(project, RELDIR, NAME))


def _unreadable(exc: Exception) -> str:
    known = ("invalid_shape", "definitions_unreadable", "index_unreadable")
    return str(exc) if isinstance(exc, ValueError) and str(exc) in known else type(exc).__name__


def _candidate_proposal(item: dict) -> dict:
    title = item.get("title")
    titles = [title] if isinstance(title, str) and title.strip() else []
    evidence, request = item.get("evidence"), item.get("request")
    evidence = evidence if isinstance(evidence, dict) else {}
    count = evidence.get("count")
    if not titles or not isinstance(request, str) or not request.strip() or type(count) is not int or count < 1:
        return {"id": item["id"], "kind": "unavailable", "titles": titles}
    return {
        "id": item["id"],
        "kind": "candidate",
        "title": title,
        "request": request,
        "count": count,
        **{key: evidence[key] for key in ("first", "last") if isinstance(evidence.get(key), str)},
        "type": item["type"] if isinstance(item.get("type"), str) else "",
        "things": [
            {"name": thing["name"], "match": [term for term in thing.get("match") or [] if isinstance(term, str)]}
            for thing in item.get("things") or []
            if isinstance(thing, dict) and isinstance(thing.get("name"), str)
        ],
    }


def _review_proposal(item: dict) -> dict:
    titles = [
        usecase["title"] if isinstance(usecase.get("title"), str) and usecase["title"].strip() else usecase["name"]
        for usecase in item["usecases"]
    ]
    kind = item.get("kind")
    if kind not in ("no_hits", "same_hits") or len(titles) < (2 if kind == "same_hits" else 1):
        kind = "unavailable"
    names = [usecase["name"] for usecase in item["usecases"]]
    return {"id": item["id"], "kind": kind, "titles": titles, "names": names, "hits": item.get("hits")}


def proposals(document: dict) -> tuple[list[dict], list[dict]]:
    """候補のファイルの中身を、``sniff``（Desktop）と ``start``（会話）が見せる候補と見直しの一覧に写す（#3714）。

    中身が欠けた物は ``kind`` が ``unavailable``。候補は題・頼み・根拠・型（``type``）と物（``things``。名前と当てる
    言葉、Issue #93）、見直しは題・定義の名前
    （``names``）・載る物の数（``hits``）を持つ。
    """
    return [_candidate_proposal(item) for item in document["candidates"]], [
        _review_proposal(item) for item in document["reviews"]
    ]


def unavailable_ids(proposals: list[dict]) -> list[str]:
    """中身が欠けて表示できない候補・見直しの id（``sniff`` と ``start`` で同じ基準）。"""
    return [item["id"] for item in proposals if item["kind"] == "unavailable"]


def start_status(project: Path) -> dict:
    """会話の道具 ``usecase`` の ``start`` に返す候補と見直し（#3714）。読めなければ ``track_error`` に理由を返す。"""
    try:
        candidates, reviews = proposals(read(project))
    except (OSError, ValueError, SessionLockError, records.JournalError) as exc:
        return {"candidates": [], "reviews": [], "track_error": _unreadable(exc)}
    return {"candidates": candidates, "reviews": reviews}


def sniff_status(project: Path, log: RunLog) -> dict:
    """``sniff`` に載せる件数と一覧の表示項目。読めなければ ``{"error": 理由}``。"""
    try:
        candidates, reviews = proposals(read(project))
        unavailable = unavailable_ids(candidates + reviews)
        if unavailable:
            log.event_sync("track_sniff_partial", stage="sniff", level="warning", proposal_ids=unavailable)
        return {"candidates": len(candidates), "reviews": len(reviews), "proposals": candidates + reviews}
    except (OSError, ValueError, SessionLockError, records.JournalError) as exc:
        reason = _unreadable(exc)
        log.event_sync("track_sniff_failed", stage="sniff", level="error", reason=reason)
        return {"error": reason}


def _read_for_analysis(project: Path, log: RunLog) -> dict | None:
    try:
        return read(project)
    except (OSError, ValueError, SessionLockError, records.JournalError) as exc:
        log.event_sync(
            "track_failed", stage=_STAGE, level="error", reason="candidates_unreadable", detail=_unreadable(exc)
        )
        return None


def _has_pending(log: RunLog, document: dict | None, collected: track.Collected) -> bool:
    reason = None
    if collected.kept < track.MIN_CONVERSATIONS:
        reason = "too_few_conversations"
    elif document is None:
        return False  # 読めなかった理由は _read_for_analysis が記録済み
    elif not track.has_unread(document, collected):
        reason = "unchanged"
    if reason is not None:
        log.event_sync("track_skipped", stage=_STAGE, reason=reason)
    return reason is None


def _check_pending(
    project: Path,
    log: RunLog,
    document: dict | None = None,
    *,
    now: datetime | None = None,
    fingerprint: str | None = None,
) -> bool:
    try:
        collected, complete = gather(project, log, now=now)
    except (OSError, ValueError, SessionLockError) as exc:
        log.event_sync(
            "track_failed", stage=_STAGE, level="error", reason="conversations_unreadable", detail=type(exc).__name__
        )
        return False
    if document is None and collected.kept >= track.MIN_CONVERSATIONS:
        document = _read_for_analysis(project, log)
    pending = _has_pending(log, document, collected)
    if not pending and complete and fingerprint is not None:
        try:
            with _acquire(project):
                current = read(project)
                records.publish_document(project, RELDIR, NAME, {**current, "checked_request_files": fingerprint})
        except (OSError, ValueError, SessionLockError, records.JournalError) as exc:
            log.event_sync(
                "track_failed", stage=_STAGE, level="error", reason="check_save_failed", detail=_unreadable(exc)
            )
    return pending


def is_due(project: Path, log: RunLog, *, now: datetime) -> bool:
    """自動整備で、前回の会話分析から 7 日以上経ち、未判定の発言があるか。"""
    document = _read_for_analysis(project, log)
    if document is None:
        return False
    mark = document.get("read") or {}
    local_now = now.replace(tzinfo=None)
    try:
        analyzed_at = datetime.fromisoformat(mark["at"])
    except (KeyError, TypeError, ValueError):
        analyzed_at = None
    if analyzed_at is not None:
        age = local_now - analyzed_at if analyzed_at.tzinfo is None else now.astimezone() - analyzed_at
        if age < _INTERVAL:
            log.event_sync("track_skipped", stage=_STAGE, reason="not_yet")
            return False
    try:
        fingerprint = conversation_folders.request_files_fingerprint(project, exclude=(_OWN_KIND,))
    except (OSError, ValueError, SessionLockError) as exc:
        log.event_sync(
            "track_failed", stage=_STAGE, level="error", reason="conversations_unreadable", detail=type(exc).__name__
        )
        return False
    if fingerprint is None or fingerprint in (mark.get("request_files"), document.get("checked_request_files")):
        log.event_sync("track_skipped", stage=_STAGE, reason="unchanged")
        return False
    return _check_pending(project, log, document, now=local_now, fingerprint=fingerprint)


def run_on_host(
    project: Path, log: RunLog, backend_name: str, *, due_checked: bool = False, review_needed: bool = True
) -> None:
    """見直しを数え、要るときだけ子を起こす。自動整備では ``is_due`` の判定を再利用できる。"""
    if review_needed:
        review(project, log)
    if not due_checked and not _check_pending(project, log):
        return
    argv = ["doberman", "patrol", confinement.PROJECT_PLACEHOLDER, "--all-target", TARGET, "--backend", backend_name]
    try:
        rc = confinement.reexec_confined(
            argv,
            project_dir=project,
            backend_name=backend_name,
            hydrate_globs=conversation_folders.record_globs(exclude=(_OWN_KIND,)),
        )
        error = None
    except Exception as exc:  # 檻を起こせない。段だけの失敗にする
        rc, error = None, type(exc).__name__
    log.event_sync("track_child_exited", stage=_STAGE, level="info" if rc == 0 else "error", rc=rc, error=error)


def _sources(project: Path) -> usecase_index.Sources:
    """3 つの ``ALL_INDEX.md`` の行。読めない型があれば ``ValueError("index_unreadable")``。"""
    found = usecase_index.sources(project)
    if found.unreadable:
        raise ValueError("index_unreadable")
    return found


def _defined(project: Path) -> list[track.Defined]:
    """数える定義（検査を通った物。21 個目からは数えない）と、目次に載った行（欄を問わない）の集合。"""
    state, found, _skipped = usecase_index._read_definitions(project)
    if state == "unreadable":
        raise ValueError("definitions_unreadable")
    parsed_all = [(name, usecase.parse(name, data) if isinstance(data, bytes) else data) for name, data in found]
    valid = [(name, parsed) for name, parsed in parsed_all if isinstance(parsed, usecase.Usecase)]
    rows = _sources(project).candidates if valid else []
    defined = []
    for name, parsed in valid:
        hits = frozenset((hit.target, hit.path) for hit in usecase.distinct(usecase.hits(parsed, rows)))
        defined.append(track.Defined(name, parsed.description, parsed.sha256, hits))
    return defined


def review(project: Path, log: RunLog) -> None:
    """見直しを数えて ``reviews`` を置き換える（#3559）。変わらなければ書かない。失敗は ``track_failed`` に残す。"""
    started = time.monotonic()
    try:
        defined = _defined(project)
        found = track.find_reviews(defined)
        with _acquire(project):
            document = read(project)
            updated, skipped, pruned = track.replace_reviews(document, found, defined)
            keys = ("reviews", "reviews_declined")
            written = any(updated[key] != document[key] for key in keys)
            if written:
                records.publish_document(project, RELDIR, NAME, updated)
    except Exception as exc:  # 段だけの失敗にする（候補のファイルが読めないときも上書きしない）
        log.event_sync("track_failed", stage=_STAGE, level="error", reason="review_failed", detail=_unreadable(exc))
        return
    log.event_sync(
        "track_reviewed",
        stage=_STAGE,
        definitions=len(defined),
        no_hits=sum(item["kind"] == "no_hits" for item in found),
        same_hits=sum(item["kind"] == "same_hits" for item in found),
        skipped_declined=skipped,
        pruned_declined=pruned,
        written=written,
        review_ids=[item["id"] for item in updated["reviews"]],
        elapsed_ms=round((time.monotonic() - started) * 1000),
    )


def _definition_titles(project: Path) -> list[str]:
    """既にある定義の題。検査を通らない定義は名前で代える。"""
    _state, found, _skipped = usecase_index._read_definitions(project)
    titles = []
    for name, data in found:
        parsed = usecase.parse(name, data) if isinstance(data, bytes) else data
        titles.append(parsed.description if isinstance(parsed, usecase.Usecase) else name)
    return titles


class _Failed(Exception):
    def __init__(self, reason: str, **fields: object) -> None:
        super().__init__(reason)
        self.reason, self.fields = reason, fields


def _call(project: Path, backend_name: str, prompt: str, log: RunLog) -> TurnResult:
    ask = tagging.ask(
        resolve, stages.DOBERMAN_TRACK, track.SCHEMA, prompt,
        project=project, backend_name=backend_name, log=log, stage=_STAGE,
    )  # fmt: skip
    try:
        result = asyncio.run(bounded(ask, TIMEOUT_SECONDS))
    except CallTimeout as exc:
        raise _Failed("timeout", waited_seconds=exc.waited_seconds, limit_seconds=exc.limit_seconds) from exc
    except Exception as exc:
        raise _Failed(tagging.failure_reason(exc), detail=type(exc).__name__) from exc
    return result


def _acquire(project: Path):
    for attempt in range(_LOCK_TRIES):
        try:
            return acquire_context_lock(project)
        except SessionLockError:
            if attempt == _LOCK_TRIES - 1:
                raise
            time.sleep(_LOCK_WAIT_SECONDS)
    raise AssertionError("unreachable")


def _settle(
    project: Path,
    log: RunLog,
    collected: track.Collected,
    output: object,
    fingerprint: str | None,
    topics: frozenset[str],
) -> None:
    """根拠を確かめ、ロックの下で読み直した候補のファイルに書く。``topics`` は目次の話題（``normalize`` した形）。"""
    with _acquire(project):
        document = read(project)
        kept, dropped = track.check(output, collected, document["declined"], topics)
        for item in dropped:
            log.event_sync(
                "track_candidate_dropped",
                stage=_STAGE,
                reason=item.reason,
                conversations=item.conversations,
                unknown=item.unknown,
            )
        mark = {
            "run_id": log.run_id,
            "at": _now().isoformat(timespec="seconds"),
            "newest_at": collected.newest_at.isoformat() if collected.newest_at else None,
            "request_files": fingerprint,
            "request_marks": track.request_marks(collected),
            "conversations": collected.kept,
        }
        records.publish_document(project, RELDIR, NAME, track.replace_candidates(document, kept, mark))
    log.event_sync(
        "track_written",
        stage=_STAGE,
        candidates=len(kept),
        dropped=len(dropped),
        declined=len(document["declined"]),
        candidate_ids=[item["id"] for item in kept],
    )


def run_child(dir: str, *, backend_name: str) -> int:
    """confined の子: LLM を 1 回呼び、候補のファイルを書く。失敗なら 1。"""
    project = Path(dir).resolve()
    with RunLog(cwd=project, dog="doberman", run_kind="patrol-all") as log:
        log.event_sync("patrol_all_started", stage="patrol", role="child", target=TARGET, backend=backend_name)
        try:
            try:
                # 収集前に取る。収集後に到着したターンまで分析済みの印に入れない。
                fingerprint = conversation_folders.request_files_fingerprint(project, exclude=(_OWN_KIND,))
                collected, complete = gather(project, log)
            except (OSError, ValueError, SessionLockError) as exc:
                raise _Failed("conversations_unreadable", detail=type(exc).__name__) from exc
            try:
                document = read(project)
            except (OSError, ValueError, SessionLockError, records.JournalError) as exc:
                raise _Failed("candidates_unreadable", detail=_unreadable(exc)) from exc
            if not _has_pending(log, document, collected):
                return 0
            try:
                rows = _sources(project).candidates
            except ValueError as exc:
                raise _Failed("index_unreadable") from exc
            topics = track.topic_counts([row.topics for row in rows])
            log.event_sync(
                "track_topics", stage=_STAGE, rows=len(rows), topics=len(topics), max_topics=track.MAX_TOPICS
            )
            prompt = track.build_prompt(collected, _definition_titles(project), document["declined"], topics)
            output = tagging.structured(_call(project, backend_name, prompt, log))
            known = frozenset(usecase.normalize(topic) for row in rows for topic in row.topics)
            try:
                _settle(project, log, collected, output, fingerprint if complete else None, known)
            except ValueError as exc:
                if str(exc) == "invalid_output":  # LLM の出力の形が違う（``track.check``）
                    raise _Failed("invalid_output") from exc
                raise _Failed("candidates_unreadable", detail=_unreadable(exc)) from exc
            except (OSError, SessionLockError, records.JournalError) as exc:
                raise _Failed("write_failed", detail=type(exc).__name__) from exc
        except _Failed as exc:
            log.event_sync("track_failed", stage=_STAGE, level="error", reason=exc.reason, **exc.fields)
            log.mark_failed("track_failed", cause=exc.reason)
            return 1
    return 0


def _operate(project: Path, log: RunLog, ident: str, apply, event: str, **fields: str) -> dict:
    """呼び出し側が ``acquire_context_lock`` を持った上で、候補のファイルを 1 回だけ書き換える。"""
    try:
        document = read(project)
        updated, outcome = apply(document)
        if updated is not document:
            records.publish_document(project, RELDIR, NAME, updated)
    except (OSError, ValueError, SessionLockError, records.JournalError) as exc:
        outcome = _unreadable(exc)
        updated = None
    remaining = len(updated["candidates"]) if updated is not None else None
    log.event_sync(event, stage="reframe", candidate=ident, outcome=outcome, remaining=remaining, **fields)
    return {"outcome": outcome, "remaining": remaining}


def decline(project: Path, log: RunLog, ident: str) -> dict:
    """候補を断った物に移す（会話の道具の ``decline``。ロックは呼び出し側）。"""
    at = _now().isoformat(timespec="seconds")
    return _operate(project, log, ident, lambda d: track.decline(d, ident, at), "usecase_candidate_declined")


def adopt(project: Path, log: RunLog, ident: str, name: str) -> dict:
    """定義にした候補を一覧から外す（会話の道具の ``save`` の ``candidate``。ロックは呼び出し側）。"""
    return _operate(project, log, ident, lambda d: track.adopt(d, ident), "usecase_candidate_adopted", usecase=name)


def drop_reviews(project: Path, log: RunLog, name: str) -> None:
    """保存・削除した定義の名前を含む見直しを外す（#3559。ロックは呼び出し側）。失敗しても保存・削除は成功のまま。"""
    try:
        document = read(project)
        updated, dropped = track.drop_reviews(document, name)
        if dropped:
            records.publish_document(project, RELDIR, NAME, updated)
    except (OSError, ValueError, SessionLockError, records.JournalError) as exc:
        reason = _unreadable(exc)
        log.event_sync("usecase_review_dropped", stage="reframe", level="error", usecase=name, outcome=reason)
        return
    if dropped:
        log.event_sync("usecase_review_dropped", stage="reframe", usecase=name, outcome="dropped", review_ids=dropped)


def review_names(project: Path) -> list[str]:
    """``too_many`` の案内に添える見直しの名前と理由（#3559）。読めなければ空。"""
    try:
        reviews = read(project)["reviews"]
    except (OSError, ValueError, SessionLockError, records.JournalError):
        return []
    reasons = {"no_hits": "当たりが 0 件", "same_hits": "載っている物が同じ"}
    return [
        "・".join(u["name"] for u in item["usecases"]) + f"（{reasons.get(item.get('kind'), item.get('kind'))}）"
        for item in reviews
    ]
