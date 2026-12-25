"""Plan project-open maintenance from the last indexed sources and pending conversations.

A project lock covers the host and its confined children. Completed targets checkpoint
the sources observed while rendering the INDEX, allowing the next open to resume.
Manual --all still sweeps every target. It carries over the day's stop of the automatic runs and is told apart from
them by ``trigger`` (#226).

Arriving at a project (``--due``) records when the sources were last checked in its own document. Within an hour of a
clean check that found nothing changed, the next arrival answers without scanning the sources again (#223). A check
that found changes gets an id, which Desktop hands to the ``--auto`` run it starts; when that run settles every target
cleanly, it marks the same check as settled, and the hour applies to it too (#238).

The same arrival check also decides whether the key context needs the automatic reflection of the minutes and assigns
the tidy conversation (``context_proposals.plan``), so they follow the hour, the setting and the day's stop of the
automatic runs (#249). A check whose decision failed is not recorded, and a recent check is not trusted while what it
asked for has not started, so the next arrival checks again.

The automatic run (``--auto``) reflects the confirmed facts of the minutes into the key context after the folder
targets, in a confined child (``context_reflect``, Issue #312). It runs even when no folder target is due. The manual
``--all`` never does. Right after the reflection it assigns the tidy conversation for the reflected version
(``context_proposals.tidy_after_reflect``, Issue #506) and announces it as ``context_tidy_assigned``, without waiting
for the personal index.
"""

from __future__ import annotations

import sys
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import NamedTuple

from doggies.commands import pinned_files, project_settings
from doggies.commands.doberman import (
    context_proposals,
    context_reflect,
    event_handlers,
    groom,
    index_refresh,
    object_catalog,
    patrol,
    patrol_sources,
    records,
    tagging,
)
from doggies.commands.session_lock import SessionLockError
from doggies.commands.doberman.minutes_ledger import _project
from doggies.commands.index import freshness
from doggies.commands.session_lock import SessionBusy, acquire_patrol_lock
from doggies.services import confinement
from doggies.services.config import find_org_settings
from doggies.services.runlog import RunLog

BATCH = 200
TARGETS = ("minutes", "work", "data")
#: 檻の子に渡す、キーコンテクストの自動反映の名前（``--all-target context``。フォルダの対象ではない、Issue #312）。
CONTEXT = "context"
#: 自動反映の子が読むファイル（議事録と基本文脈）。
CONTEXT_HYDRATE = ((patrol.MINUTES_RELDIR / "**" / "*.md").as_posix(), "0_KeyContext/*.md")
#: プロジェクト設定の鍵。``false`` なら自動整備を止める（無ければ有効）。
SETTING = "doberman.auto_patrol"
LEDGER_RELDIR = Path(".doggies") / "doberman"
LEDGER_NAME = "patrol.json"
DUE_REASONS = frozenset(("first", "changed", "resume"))
#: 案件に戻ったときの確認の記録（#223）。整備の台帳 ``patrol.json`` は実行ごとに作り直し子も丸ごと書くので、別に置く。
CHECK_NAME = freshness.CHECK
#: 変更なしを確認してから、戻っても入力を調べ直さない間隔（#223）。
RECHECK = timedelta(minutes=60)
#: 入力を調べ終えた判定の理由。どれでも確認日時を記録し、``not_yet`` か、変更ありの確認を自動整備が片付けた
#: （``settled_by`` がある）ときだけ次の到達で調べ直しを省く（#238）。
CHECKED_REASONS = frozenset(("not_yet", *DUE_REASONS))
RECENTLY_CHECKED = "recently_checked"
#: 確認の診断の語彙（``doberman doctor`` が読む。形は ``(名前の欄, 数の欄, パスの欄, 失敗か)``）。
CHECK_DIAGNOSTICS = {
    # 案件に戻ったときの判定（#223）。check_id は変更ありの確認の識別子（#238）。previous_settled は真偽で写す。
    # context は同じ判定でのキーコンテクストの自動反映の要否（due・none。判定しなければ None。failed なら確認を
    # 記録せず、理由は context_check_failed。Issue #312 より前の run は proposal）。unlaunched は要ると判定したのに
    # 始まっていない処理の種類（reflect・tidy）で、あれば 60 分以内でも調べ直す（#249）。
    "patrol_due_checked": (
        ("reason", "last_outcome", "previous_reason", "unreadable", "check_id", "context", "proposal", "unlaunched"),
        ("checked_age_s",),
        (),
        False,
    ),
    # 確認の記録 patrol-check.json の読み書き（#223）。
    "patrol_check_unreadable": (("reason",), (), (), False),
    # patrol の groom_kept.permission_required は規則7の案件許可なし。freed_bytes はローカルの削除量。
    "patrol_groom_failed": (("reason",), (), (), True),
    "patrol_check_write_failed": (("reason",), (), (), True),
    # 自動整備が受け取った変更ありの確認に片付けを記録したか（#238）。しなかった理由は no_check_id（識別子なし）・
    # not_clean（未了、または対象に left・rejected・失敗・残り、失敗・残りの件数不明〈#246〉）・check_mismatch（最新の
    # 確認と識別子が違う）・check_unreadable・write_failed。
    "patrol_check_settled": (("reason", "check_id"), (), (), False),
    # ``patrol --due`` の中のキーコンテクストの判定の失敗（reason は例外の型）。確認を記録しないので次の到達で
    # 調べ直す。
    "context_check_failed": (("reason",), (), (), True),
    # ``patrol --due`` が台帳を読めず、要ると判定した処理が始まったか分からない（reason は例外の型）。
    # 調べ直しを省かない。
    "context_ledger_unreadable": (("reason",), (), (), False),
    # 自動整備がキーコンテクストの自動反映を行ったか（Issue #312）。outcome は ran（檻の子を起こした。結果は子の run の
    # context_reflect_*）・not_due（することが無い）・failed（要否を確かめられない・檻を起こせない）。
    # reason は型の名前。rc は子の終了コードで、1 は判断済みにできなかった（次の確認で調べ直す）。
    "patrol_context_reflect": (("outcome", "reason"), ("rc",), (), False),
    # 自動反映の直後の整理の判定の失敗（Issue #506。reason は例外の型）。次の確認で判定し直す。判定の結果は
    # context_tidy_check（trigger が reflected）。
    "patrol_context_tidy_failed": (("reason",), (), (), True),
}
_STAGE = "patrol"
#: 子が止まったときの終了コード（台帳に理由がある）。
_HALTED = 3
#: 呼び出しの失敗が残った対象の止まった理由。ほかの理由と違い、後の対象は続ける（#3531）。
FAILURES_LEFT = "failures_left"
#: 聞くものが無くなっても残りがある対象の状態と理由（#3609）。実行は完了として扱う。
LEFT = "left"
TRIED_THIS_RUN = "tried_this_run"
SETTLED = ("done", "rejected", LEFT)


def _now() -> datetime:
    return datetime.now().astimezone()


def _stamp(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def _read(project: Path, log: RunLog) -> dict | None:
    """台帳の ``last``。無い・読めないときは ``None``（読めない理由は RunLog に残す）。"""
    return _read_state(project, log)[0]


def _read_state(project: Path, log: RunLog) -> tuple[dict | None, bool]:
    """台帳の ``last`` と、台帳が無いか読めたか（読めないときは ``False``）。"""
    try:
        document = pinned_files.read_document(project, LEDGER_RELDIR, LEDGER_NAME)
    except (OSError, ValueError, SessionLockError, records.JournalError) as exc:
        log.event_sync("patrol_ledger_unreadable", stage=_STAGE, level="warning", reason=type(exc).__name__)
        return None, False
    last = document.get("last") if document else None
    if document is not None and not (isinstance(last, dict) and isinstance(last.get("targets"), dict)):
        log.event_sync("patrol_ledger_unreadable", stage=_STAGE, level="warning", reason="invalid_shape")
        return None, False
    return last, True


class _Check(NamedTuple):
    """直近の正常な確認（#223）。読み書きの両方に使い、保存の形は :func:`_publish_check` だけが決める。"""

    checked_at: str
    reason: str
    #: 読んだときの経過時間（保存しない）。
    age: timedelta
    #: 変更ありの確認の識別子（``--auto`` の ``--check-id`` で受け取り、片付けた確認を照合する、#238）。
    check_id: str | None = None
    #: この確認を片付けた自動整備の実行識別子（#238）。
    settled_by: str | None = None

    @property
    def settled(self) -> bool:
        """対応する自動整備が全対象を正常に終えたか（識別子と片付けた実行がそろっている、#238）。"""
        return self.check_id is not None and self.settled_by is not None


def _read_check(project: Path, log: RunLog, now: datetime) -> _Check | None:
    """直近の正常な確認。無い・読めない・形が違う・時刻帯が無い・未来なら ``None``（未確認）。"""
    try:
        document = pinned_files.read_document(project, LEDGER_RELDIR, CHECK_NAME)
    except (OSError, ValueError, SessionLockError, records.JournalError) as exc:
        log.event_sync("patrol_check_unreadable", stage=_STAGE, level="warning", reason=type(exc).__name__)
        return None
    if document is None:
        return None
    checked_at, reason = document.get("checked_at"), document.get("reason")
    try:
        moment = datetime.fromisoformat(checked_at) if isinstance(checked_at, str) else None
    except ValueError:
        moment = None
    if document.get("format") != 1 or moment is None or moment.tzinfo is None or reason not in CHECKED_REASONS:
        invalid = "invalid_shape"
    elif now < moment:
        invalid = "future"
    else:
        check_id, settled_by = (
            value if isinstance(value := document.get(key), str) else None for key in ("check_id", "settled_by")
        )
        return _Check(document["checked_at"], reason, now - moment, check_id, settled_by)
    log.event_sync("patrol_check_unreadable", stage=_STAGE, level="warning", reason=invalid)
    return None


class _Observation:
    """1 回の判定で入力をどう確かめたか（#223）。

    直近の正常な確認（``patrol-check.json``）を読み、調べ直しを省いてよいかを答え、対象ごとの入力を調べて
    読めないものがあった対象を覚え、正常に調べ終えたときだけ確認を記録する。60 分の規則と「正常な確認」の条件は
    ここだけが持つ。``--auto`` は記録を読まない観測（省かず、記録もしない）を渡す。
    """

    def __init__(
        self, project: Path, log: RunLog, previous: _Check | None = None, *, recent: bool = False,
        unlaunched: tuple[str, ...] = (),
    ) -> None:  # fmt: skip
        self.project = project
        self.log = log
        #: 直近の正常な確認（無い・読めないなら ``None``）。
        self.previous = previous
        #: 入力を調べ直さずに ``recently_checked`` と答えてよいか。
        self.recent = recent
        #: 調べた入力に読めないものがあった対象。
        self.unreadable: set[str] = set()
        self.snapshots: dict[str, dict] = {}
        #: 要ると判定したのに始まっていない処理の種類（#249）。
        self.unlaunched = unlaunched

    @classmethod
    def load(cls, project: Path, log: RunLog, now: datetime, *, ledger_readable: bool) -> _Observation:
        """直近の確認を読む。省けるのは、台帳が読めて、片付いた確認（変更なし、または対応する自動整備が全対象を
        正常に終えた変更あり、#238）から :data:`RECHECK` 未満で、その確認が要ると判定した処理がすべて始まっている
        （#249）ときだけ。期限は確認の時刻から測る。"""
        previous = _read_check(project, log, now)
        recent = (
            ledger_readable
            and previous is not None
            and (previous.reason == "not_yet" or previous.settled)
            and previous.age < RECHECK
        )
        unlaunched = _unlaunched(project, log) if recent else ()
        return cls(project, log, previous, recent=recent and not unlaunched, unlaunched=unlaunched)

    def changed(self, target: str) -> bool:
        """対象の入力が前回の整備から変わったか。読めない入力があれば覚えておく。"""
        current = patrol_sources.snapshot(self.project, target)
        self.snapshots[target] = current
        if patrol_sources.UNREADABLE in current.values():
            self.unreadable.add(target)
        return _changed(self.project, self.log, target, current)

    def save_files(self, when: str, *, ready: bool) -> bool:
        """変更検知用の前回成功分とは別に、読取不能も含む今回の観測を共有する。"""
        try:
            check = pinned_files.read_document(self.project, LEDGER_RELDIR, CHECK_NAME) or {}
            pinned_files.publish_document(
                self.project,
                LEDGER_RELDIR,
                freshness.OBSERVATION,
                {
                    "observation_id": check.get("observation_id"),
                    "ready": ready,
                    "object_digest": object_catalog.fingerprint(self.project, self.log) if ready else None,
                    "checked_at": when,
                    "files": {
                        p: v
                        for snap in self.snapshots.values()
                        for p, v in snap.items()
                        if v or p.lower().endswith((".md", ".txt", ".csv", ".xlsx"))
                    },
                },
            )
            return True
        except (OSError, ValueError, SessionLockError, records.JournalError) as exc:
            self.log.event_sync("index_finished", stage="index", outcome="refused", reason=type(exc).__name__)
            return False

    def finish(self, now: datetime, reason: str, recorded: _Check | None, last: dict | None) -> bool:
        """他の利用者の正常な巡回を再利用できても、目録だけは各自で用意する。"""
        if reason == RECENTLY_CHECKED:
            if last and _clean(last):
                object_catalog.catch_up(self.project, self.log)
            return True
        if reason not in CHECKED_REASONS:
            return False
        ready = bool(recorded and reason == "not_yet")
        if ready and last and _clean(last):
            ready = object_catalog.refresh(self.project, self.log)
        return self.save_files(_stamp(now), ready=ready)

    def record(self, now: datetime, reason: str) -> _Check | None:
        """入力を調べ終え、読めないものが無かった判定だけを記録し、記録した確認を返す（しなければ ``None``）。

        書けなくても判定は返す（次の到達で調べ直すだけ）。変更ありの確認には識別子を付け、それを受け取った自動整備
        だけが片付けを記録できる（#238）。
        """
        if reason not in CHECKED_REASONS or self.unreadable:
            return None
        check_id = uuid.uuid4().hex if reason in DUE_REASONS else None
        check = _Check(_stamp(now), reason, timedelta(0), check_id)
        return check if _publish_check(self.project, self.log, check) else None


def _unlaunched(project: Path, log: RunLog) -> tuple[str, ...]:
    """要ると判定したのに始まっていない処理の種類（:func:`context_proposals.unlaunched`）。読めなければ
    ``unreadable``。"""
    try:
        return tuple(context_proposals.unlaunched(project))
    except Exception as exc:  # 台帳を読めない: 省かずに調べ直す（理由は型の名前で残す）
        log.event_sync("context_ledger_unreadable", stage=_STAGE, level="warning", reason=type(exc).__name__)
        return ("unreadable",)


def _check_context(project: Path, log: RunLog) -> dict:
    """案件に着いたときのキーコンテクストの判定（#249、Issue #312）。失敗は
    ``{"status": "failed", "reason": 型の名前}``。

    LLM は呼ばない。自動反映（``status`` が ``due``）と整理の会話の起動は Desktop が行い、始まったかは次の到達で
    :func:`_unlaunched` が見る。
    """
    try:
        return context_proposals.plan(project)
    except Exception as exc:  # 判定の失敗で整備の要否の答えを止めない。確認を記録せず、次の到達で調べ直す
        log.event_sync("context_check_failed", stage="ledger", level="error", reason=type(exc).__name__)
        return {"status": "failed", "reason": type(exc).__name__}


def _reflect_context(project: Path, log: RunLog, backend_name: str, *, auto: bool) -> bool | None:
    """自動整備の中で、議事録で確定した事実をキーコンテクストへ反映する（Issue #312）。整備のロックの中で呼ぶ。

    手動の ``--all`` では何もしない。することがあるときだけ檻の子を起こす（LLM を呼ぶのは子）。失敗しても整備の結果は
    変えない。返すのは反映に失敗したかで、反映を試みていなければ ``None``。
    """
    if not auto:
        return None
    rc = reason = None
    try:
        if not context_proposals.reflect_due(project):
            outcome = "not_due"
        else:
            argv = ["doberman", "patrol", confinement.PROJECT_PLACEHOLDER, "--all-target", CONTEXT]
            rc = confinement.reexec_confined(
                [*argv, "--backend", backend_name],
                project_dir=project,
                backend_name=backend_name,
                hydrate_globs=CONTEXT_HYDRATE,
            )
            if rc is None:  # すでに檻の中（host の RunLog を閉じずに、子として同じ処理をする）
                rc = context_reflect.run_child(str(project), backend_name=backend_name)
            outcome = "ran"
    except Exception as exc:
        outcome, reason = "failed", type(exc).__name__
    level = "error" if outcome == "failed" else "info"
    log.event_sync("patrol_context_reflect", stage=_STAGE, level=level, outcome=outcome, reason=reason, rc=rc)
    return None if outcome == "not_due" else rc != 0


def _assign_tidy(project: Path, log: RunLog, *, reflect_failed: bool | None, json_output: bool) -> None:
    """自動反映の直後に、反映した後の版で整理の会話を割り当て、Desktop に知らせる（Issue #506）。

    ``reflect_failed`` は :func:`_reflect_context` の答えで、反映を試みていなければ（``None``）何もしない。
    起動は Desktop が行う。知らせを受け取る相手がいなければ始まっていない割り当てとして残り、次の到達で判定し直す
    （:func:`_unlaunched`）。
    """
    if reflect_failed is None:
        return
    try:
        tidy = context_proposals.tidy_after_reflect(project, failed=reflect_failed)
    except Exception as exc:
        log.event_sync("patrol_context_tidy_failed", stage=_STAGE, level="error", reason=type(exc).__name__)
        return
    if tidy is not None and json_output:
        event_handlers.write_jsonl_line(sys.stdout, event_handlers.envelope("context_tidy_assigned", tidy))


def _publish_check(project: Path, log: RunLog, check: _Check) -> bool:
    """確認を記録の形にして書く（``age`` は保存しない）。書けなければ理由を残して ``False``。"""
    # 同じ秒に再確認しても、前回の観測を今回の結果として使わない。
    document = {"format": 1, "checked_at": check.checked_at, "reason": check.reason, "observation_id": uuid.uuid4().hex}
    document |= {key: value for key in ("check_id", "settled_by") if (value := getattr(check, key)) is not None}
    try:
        pinned_files.publish_document(project, LEDGER_RELDIR, CHECK_NAME, document)
    except (OSError, SessionLockError, records.JournalError) as exc:
        log.event_sync("patrol_check_write_failed", stage=_STAGE, level="error", reason=type(exc).__name__)
        return False
    return True


def _clean(last: dict) -> bool:
    """実行全体が ``done`` で、対象があり、どの対象も ``done``・失敗 0・残り 0 で終えたか（#238）。

    実行の完了（:data:`SETTLED`）より厳しく、``left``・``rejected`` や失敗の残る対象があれば片付けにしない。件数は
    整数の 0 と記録されたときだけ認め、欠落・``None``・``False`` などを 0 に補わない（件数不明は片付けにしない、#246）。
    """
    targets = last.get("targets") or {}
    return (
        last.get("outcome") == "done"
        and bool(targets)
        and all(
            entry.get("state") == "done" and _zero(entry.get("failed")) and _zero(entry.get("remaining"))
            for entry in targets.values()
        )
    )


def _zero(count: object) -> bool:
    """整数の 0 と記録されているか（``False`` は ``0`` と等しいが件数ではない）。"""
    return type(count) is int and count == 0


def _settle_check(project: Path, log: RunLog, last: dict, check_id: str | None) -> None:
    """自動整備が全対象を正常に終えたら、受け取った識別子の確認に片付けを記録する（#238）。

    案件のロックの中で呼ぶ。識別子が無い・最新の確認と違う・正常に終えていない・書けないときは記録せず、次の
    到達は従来どおり調べ直す。``checked_at`` は変えない（60 分は確認の時刻から測る）。入力は調べない。
    """
    reason = _settle_reason(project, log, last, check_id)
    log.event_sync("patrol_check_settled", stage=_STAGE, settled=reason is None, reason=reason, check_id=check_id)


def _settle_reason(project: Path, log: RunLog, last: dict, check_id: str | None) -> str | None:
    """片付けを記録して ``None``、しなければその理由。最新の確認は :func:`_read_check` と同じ条件で読む。"""
    if check_id is None:
        return "no_check_id"
    if not _clean(last):
        return "not_clean"
    check = _read_check(project, log, _now())
    if check is None:
        return "check_unreadable"
    if check.check_id != check_id:
        return "check_mismatch"
    if not _publish_check(project, log, check._replace(settled_by=last["run_id"])):
        return "write_failed"
    return None


def _write(project: Path, log: RunLog, last: dict) -> None:
    try:
        pinned_files.publish_document(project, LEDGER_RELDIR, LEDGER_NAME, {"format": 1, "last": last})
    except (OSError, SessionLockError, records.JournalError) as exc:
        log.event_sync("patrol_ledger_write_failed", stage=_STAGE, level="error", reason=type(exc).__name__)
        log.mark_failed("patrol_ledger_write_failed")
        raise
    log.event_sync("patrol_ledger_written", stage=_STAGE, outcome=last.get("outcome"), reason=last.get("reason"))


def _enabled(project: Path) -> bool:
    settings = find_org_settings(project)
    return settings is None or settings.extra_value(tuple(SETTING.split("."))) is not False


def _changed(project: Path, log: RunLog, target: str, current: dict) -> bool:
    """``current`` は :func:`patrol_sources.snapshot` の結果。"""
    try:
        previous = pinned_files.read_document(project, LEDGER_RELDIR / "patrol-sources", target + ".json")
    except (ValueError, records.JournalError) as exc:
        log.event_sync(
            "patrol_ledger_unreadable", stage=_STAGE, level="warning", target=target, reason=type(exc).__name__
        )
        return True
    if previous is None:
        return bool(current)
    return current != previous


def _auto_stopped_at(last: dict | None) -> str | None:
    """自動整備を利用者が止めた日時（当日はもう自動で始めない）。

    ``--stopped`` が ``auto_stopped_at`` に書き、手動の ``--all`` は作り直す台帳に引き継ぐ（#226）。無い古い台帳は
    利用者の停止の ``stopped_at`` を読む。
    """
    last = last or {}
    if "auto_stopped_at" in last:
        return last["auto_stopped_at"]
    return last.get("stopped_at") if last.get("outcome") == "stopped_by_user" else None


def _plan(project: Path, log: RunLog, last: dict | None, observation: _Observation) -> tuple[str, list[str]]:
    """整備の要否と対象。

    無効・当日停止・再開する対象を先に評価し、それが無いときだけ ``observation`` が省いてよいと答えれば、入力を
    調べずに ``recently_checked`` を返す（#223）。
    """
    now = _now()
    if not _enabled(project):
        return "disabled", []
    last = last or {}
    outcome = last.get("outcome")
    if (stopped_at := _auto_stopped_at(last)) is not None:
        try:
            stopped = datetime.fromisoformat(stopped_at).astimezone(now.tzinfo)
        except (ValueError, TypeError):
            pass
        else:
            if stopped.date() == now.date():
                return "stopped_today", []
    pending = last.get("targets", {}) if outcome in ("running", "unfinished", "stopped_by_user") else {}
    resumed = [target for target in TARGETS if pending.get(target, {}).get("state") in ("pending", "running", "halted")]
    if last.get("reason") == "object_catalog_failed":
        return "resume", list(pending)
    if observation.recent and not resumed:
        return RECENTLY_CHECKED, []
    changed = [target for target in TARGETS if target in resumed or observation.changed(target)]
    if not changed:
        return "not_yet", []
    if outcome in ("running", "unfinished", "stopped_by_user"):
        return "resume", changed
    return "first" if not last else "changed", changed


def _groom(project: Path, log: RunLog, *, readable: bool, execute: bool) -> bool:
    """案件ロック下で毎回選び直す。旧目次の移行確認は手動に限る。"""
    if not readable:  # 当日停止を確認できない
        return False
    try:
        candidates, _, _ = groom.scan(project, log=log, now=_now().replace(tzinfo=None))
        allowed = project_settings.get_value(project, "doberman.auto_delete_recordings") == "true"
        selected = []
        for item in candidates:
            rule = item["rule"]
            if rule in (1, 2, 3, 4, 5) or (rule == 7 and allowed):
                selected.append(item["id"])
            else:
                log.event_sync(
                    "groom_kept",
                    stage="groom",
                    id=item["id"],
                    rule=rule,
                    reason="permission_required" if rule == 7 else "manual_only",
                )
        if execute and selected and _enabled(project):
            report = groom.apply(project, tuple(selected), log=log, now=_now().replace(tzinfo=None))
            groom.log_applied(log, report)
        return bool(selected)
    except (OSError, ValueError, SessionLockError, groom.GroomError) as exc:
        log.event_sync("patrol_groom_failed", stage=_STAGE, level="error", reason=type(exc).__name__)
        return False


def run_due(dir: str, *, json_output: bool, backend_name: str) -> int:
    """Check for maintenance, and decide on new key-context proposals when the sources are checked (#249).

    The sources are not scanned again within :data:`RECHECK` of a clean check that found nothing changed (#223), or
    of a check that found changes which the automatic run it started then settled cleanly (#238).
    A clean check is recorded whatever it found, unless its key-context decision failed. Disabled, stopped today,
    resumable targets and an unreadable ledger are decided before the recent check is used. Only a check that
    scans the sources reads the minutes for the key context; the answer carries that decision as ``context``. When
    its status is ``due`` the caller starts ``--auto`` even if ``due`` is false (Issue #312).
    """
    project = _project(dir, json_output)
    with RunLog(cwd=project, dog="doberman", run_kind="patrol-due") as log:
        now = _now()
        recorded: _Check | None = None
        context: dict | None = None
        groom_due = False
        try:
            with acquire_patrol_lock(project):
                last, readable = _read_state(project, log)
                observation = _Observation.load(project, log, now, ledger_readable=readable)
                reason, _ = _plan(project, log, last, observation)
                if reason == "not_yet":
                    groom_due = _groom(project, log, readable=readable, execute=False)
                if reason in CHECKED_REASONS:
                    context = _check_context(project, log)
                if context is None or context["status"] != "failed":
                    recorded = observation.record(now, reason)
                saved = observation.finish(now, reason, recorded, last)
        except SessionBusy:
            last = _read(project, log)
            observation = _Observation.load(project, log, now, ledger_readable=False)
            reason = "running"
        if (
            reason in ("not_yet", RECENTLY_CHECKED)
            and not groom_due
            and saved
            and readable
            and (not last or _clean(last))
            and (recorded or reason == RECENTLY_CHECKED)
        ):
            index_refresh.automatic(project, backend_name, log)
        if groom_due:
            reason = "groom"
        due = groom_due or reason in DUE_REASONS
        previous = observation.previous
        current = recorded or previous
        log.event_sync(
            "patrol_due_checked",
            stage=_STAGE,
            due=due,
            reason=reason,
            last_outcome=(last or {}).get("outcome"),
            recorded=recorded is not None,
            previous_reason=previous.reason if previous else None,
            previous_settled=previous.settled if previous else None,
            check_id=recorded.check_id if recorded else None,
            checked_age_s=int(previous.age.total_seconds()) if previous else None,
            unreadable=sorted(observation.unreadable),
            context=context["status"] if context else None,
            unlaunched=list(observation.unlaunched),
            # 直近の正常な確認の日時（無ければ None）。確認日時は CLI の RunLog だけに残し、知らせには載せない（#248）
            checked_at=current.checked_at if current else None,
        )
    payload = {"due": due, "reason": reason, "last": last}
    if recorded and recorded.check_id:  # 自動整備に渡す確認の識別子（#238）
        payload["check_id"] = recorded.check_id
    if context is not None:  # キーコンテクストの判定（自動反映の要否と、割り当てた整理の会話、#249・Issue #312）
        payload["context"] = context
    if json_output:
        event_handlers.write_jsonl_line(sys.stdout, event_handlers.envelope("patrol_due", payload))
    else:
        print(f"{'時期です' if due else '時期ではありません'}（{reason}）")
    return 0


def run_stopped(dir: str, *, json_output: bool) -> int:
    """``patrol --stopped``: 実行中の台帳を利用者の停止にする（Desktop が停止の後に呼ぶ）。

    自動整備の当日停止（``auto_stopped_at``）にするのは自動の実行だけで、手動の ``--all`` の停止はその実行だけを
    止める（#226）。フォルダの対象を終えた後（または対象が無い）の自動反映の途中で止めたときも、当日停止にする
    （Issue #312。台帳の実行の結果は変えない）。
    """
    project = _project(dir, json_output)
    with RunLog(cwd=project, dog="doberman", run_kind="patrol-stop") as log:
        last = _read(project, log)
        recorded = last is not None and last.get("outcome") == "running"
        if recorded:
            assert last is not None
            now = _stamp(_now())
            last |= {"outcome": "stopped_by_user", "reason": "user_stop", "stopped_at": now, "finished_at": now}
            if last.get("trigger") != "manual":
                last["auto_stopped_at"] = now
            _write(project, log, last)
        elif last is not None and context_proposals.reflect_stopped(project):
            last["auto_stopped_at"] = _stamp(_now())
            _write(project, log, last)
            recorded = True
        previous = None if last is None else last.get("outcome")
        trigger = None if last is None else last.get("trigger")
        log.event_sync("patrol_stop_recorded", stage=_STAGE, recorded=recorded, outcome=previous, trigger=trigger)
    if json_output:
        event_handlers.write_jsonl_line(sys.stdout, event_handlers.envelope("patrol_stopped", {"recorded": recorded}))
    else:
        print("停止を記録しました。" if recorded else "実行中の自動整備はありません。")
    return 0


def _fresh() -> dict:
    return {"state": "pending", "batches": 0, "processed": 0, "written": 0, "failed": 0, "remaining": None}


def _batch(result: dict) -> dict:
    """1 まとまりの結果の件数。``worked`` は LLM に聞いた・データを調べた件数（0 ならもう聞くものが無い）。"""
    tag = result.get("tag") or {}
    judge = (result.get("bury") or {}).get("judge") or {}
    items = [*tag.get("results", []), *judge.get("results", [])]
    failed = [item for item in items if item.get("outcome") == "failed" and item.get("reason") != "halted"]
    rejected = next((key for key in ("maintenance",) if (result.get(key) or {}).get("outcome") == "rejected"), None)
    return {
        "processed": tag.get("processed", 0) + len(judge.get("results", [])),
        "written": tag.get("written", 0) + judge.get("judged", 0),
        "failed": len(failed),
        "remaining": tag.get("remaining"),
        "worked": tag.get("processed", 0) + tag.get("files_asked", 0) + len(judge.get("results", [])),
        "rejected": rejected,
        "problems": _problems(result),
    }


def _problems(result: dict) -> dict | None:
    """整備では直らないタグの問題（#237）。目次を作り直したまとまりの結果から写すだけで、走査はしない。

    台帳のこの欄は「フォルダを整える」が出す物だけを持つ: 読めないタグの件数と、決められない重複・切れた参照
    （``sniff --json`` と同じ形。一覧は先頭 :data:`tags.SHOWN_PROBLEMS` 件・総数）。形の合わないタグは画面から
    直せないので載せず、RunLog の ``{頭}_tag_mismatched``・``{対象}_index_written`` と ``sniff --json`` に残す
    （Issue #355）。目次を作り直していない（整理ルールの拒否・対象フォルダが無い）なら ``None``。
    """
    index = result.get("index") or {}
    duplicates, broken = index.get("duplicates"), index.get("broken_links")
    if not isinstance(duplicates, list) or not isinstance(broken, list):
        return None
    return {"unreadable": index.get("unreadable", 0)} | patrol.tags.problem_lists(duplicates, broken)


def _fold(entry: dict, batch: dict) -> None:
    entry["batches"] += 1
    for key in ("processed", "written", "failed"):
        entry[key] += batch[key]
    entry["remaining"] = batch["remaining"]
    if batch["problems"] is not None:  # 加算せず、最後に目次を作り直したまとまりの観測にする
        entry["problems"] = batch["problems"]


def _finish(entry: dict, state: str) -> None:
    """止まらずに終えた対象の状態（``done``・``rejected``）。``done`` でも残りがあれば ``left`` と理由（#3609）。"""
    if state == "done" and entry["remaining"]:
        entry.update(state=LEFT, reason=TRIED_THIS_RUN)
    else:
        entry["state"] = state


def _settled(log: RunLog, target: str, entry: dict) -> None:
    log.event_sync(
        "patrol_all_target_settled",
        stage=_STAGE,
        target=target,
        state=entry["state"],
        reason=entry.get("reason"),
        **{key: entry[key] for key in ("batches", "processed", "written", "failed", "remaining")},
    )


def _sweep(
    project: Path, log: RunLog, target: str, entry: dict, save: Callable[[], object], *, backend_name: str,
    bury_run: str | None,
) -> str:  # fmt: skip
    """まとまりを聞くものが無くなるまで繰り返し、対象の状態（``done``・``rejected``・止めた理由）を返す。

    まとまりごとに ``save`` で台帳を書く。日付の移動は host が最初に 1 回だけ済ませるので、日付で移す対象の
    2 まとまり目からは補完の段だけを行う。
    """
    steps = patrol.STEPS["patrol"]
    later = patrol.STEPS["tag"] if patrol.dates_on_host(project, target) else steps
    sweep = tagging.Sweep()
    sweep_token = tagging.SWEEP.set(sweep)
    gate_token = tagging.CALL_GATE.set(sweep.gate)
    try:
        while True:
            result = patrol.patrol_target(
                project, log, target, limit=BATCH, judge_limit=BATCH, backend_name=backend_name,
                bury_run=bury_run, steps=steps,
            )  # fmt: skip
            batch = _batch(result)
            _fold(entry, batch)
            log.event_sync(
                "patrol_all_batch_settled",
                stage=_STAGE,
                target=target,
                batch=entry["batches"],
                **{key: batch[key] for key in ("processed", "written", "failed", "remaining", "worked")},
            )
            if patrol.tags.index_failed(result["index"]):
                return "index_failed"
            if batch["rejected"]:
                return "rejected"
            # 失敗した 1 件は同じ実行で聞き直さないので、聞くものが無くなっても残っていれば止まったとする（#3531）
            left = not batch["worked"] and sweep.failures and entry["remaining"]
            if halted := sweep.gate.halted or (FAILURES_LEFT if left else None):
                log.event_sync("patrol_all_halted", stage=_STAGE, level="error", target=target, reason=halted)
                return halted
            if not batch["worked"]:
                return "done"
            save()
            steps, bury_run = later, None
    finally:
        tagging.CALL_GATE.reset(gate_token)
        tagging.SWEEP.reset(sweep_token)


def run_child(dir: str, *, target: str, backend_name: str, bury_run: str | None) -> int:
    """confined の子: 1 対象のまとまりを繰り返し、台帳のその対象の欄を書く。``context`` は自動反映（Issue #312）。"""
    if target == CONTEXT:
        return context_reflect.run_child(dir, backend_name=backend_name)
    project = Path(dir).resolve()
    with RunLog(cwd=project, dog="doberman", run_kind="patrol-all") as log:
        log.event_sync(
            "patrol_all_started", stage=_STAGE, role="child", target=target, backend=backend_name, bury_run=bury_run,
            batch=BATCH,
        )  # fmt: skip
        last = _read(project, log)
        if last is None:
            log.mark_failed("patrol_ledger_missing")
            return 1
        entry = last["targets"].setdefault(target, _fresh()) | {"state": "running"}
        last["targets"][target] = entry
        with patrol_sources.observing() as observed:
            state = _sweep(
                project, log, target, entry, lambda: _write(project, log, last), backend_name=backend_name,
                bury_run=bury_run,
            )  # fmt: skip
        _settle_target(project, log, last, target, state, observed)
    return _HALTED if entry["state"] == "halted" else 0


def _settle_target(
    project: Path, log: RunLog, last: dict, target: str, state: str, observed: dict[str, patrol_sources.Snapshot]
) -> None:
    """入力の印と台帳を保存できてから、対象の終了を記録する。"""
    entry = last["targets"][target]
    if state in ("done", "rejected"):
        _finish(entry, state)
        if target in observed:
            pinned_files.publish_document(project, LEDGER_RELDIR / "patrol-sources", target + ".json", observed[target])
    else:
        entry["state"], last["reason"] = "halted", state
    _write(project, log, last)
    _settled(log, target, entry)


def run_all(dir: str, *, backend_name: str, json_output: bool, auto: bool = False, check_id: str | None = None) -> int:
    """一括整備。``auto`` なら必要な対象だけ。``check_id`` は ``--due`` が返した変更ありの確認の識別子（#238）。

    ``auto`` は、フォルダの対象の後にキーコンテクストの自動反映も行う（対象が無くても行う、Issue #312）。
    無効・当日停止・実行中なら何もしない。手動の ``--all`` は自動反映をしない。
    """
    project = _project(dir, json_output)
    with RunLog(cwd=project, dog="doberman", run_kind="patrol-all") as log:
        try:
            lock = acquire_patrol_lock(project)
        except SessionBusy:
            return _skip("running", json_output)
        with lock:
            previous, readable = _read_state(project, log)
            targets: list[str] = list(TARGETS)
            observation = _Observation(project, log)
            when = _stamp(_now())
            if auto:
                reason, targets = _plan(project, log, previous, observation)
                if reason not in DUE_REASONS and reason != "not_yet":
                    return _skip(reason, json_output)
                _groom(project, log, readable=readable, execute=True)
            if targets:
                result = _run(
                    project, log, targets, backend_name, json_output, auto=auto, previous=previous, check_id=check_id
                )
                last = _read(project, log) if auto else None
                clean = bool(last and _clean(last))
            else:
                result = _skip("not_yet", json_output)
                clean = (not previous or _clean(previous)) and object_catalog.refresh(project, log)
            reflect_failed = _reflect_context(project, log, backend_name, auto=auto)
            _assign_tidy(project, log, reflect_failed=reflect_failed, json_output=json_output)
            if auto and clean:
                for target in targets:
                    try:
                        snapshot = pinned_files.read_document(
                            project, LEDGER_RELDIR / "patrol-sources", target + ".json"
                        )
                    except (OSError, ValueError, SessionLockError, records.JournalError) as exc:
                        log.event_sync("index_finished", stage="index", outcome="refused", reason=type(exc).__name__)
                        return result
                    if snapshot is not None:
                        observation.snapshots[target] = snapshot
                clean = (
                    readable
                    and not observation.unreadable
                    and all(patrol_sources.UNREADABLE not in snap.values() for snap in observation.snapshots.values())
                )
                clean = observation.save_files(when, ready=clean) and clean
        if auto and clean:
            index_refresh.automatic(project, backend_name, log)
        return result


def _skip(reason: str, json_output: bool) -> int:
    if json_output:
        event_handlers.write_jsonl_line(
            sys.stdout, event_handlers.envelope("patrol_all_completed", {"outcome": "done", "reason": reason})
        )
    return 0


def _run(
    project: Path, log: RunLog, targets: list[str], backend_name: str, json_output: bool, *, auto: bool = False,
    previous: dict | None = None, check_id: str | None = None,
) -> int:  # fmt: skip
    """整備を実行する。完了の知らせは台帳の記録だけを運び、確認日時は添えない（#248）。

    ``--due`` が記録した変更ありの確認は、この整備が終わって片付く。自動整備は
    受け取った確認に片付けを記録する（:func:`_settle_check`、#238）。台帳は作り直すが、
    自動整備の当日停止（:func:`_auto_stopped_at`）は引き継ぎ、手動か自動かを ``trigger`` に残す（#226）。
    """
    trigger = "auto" if auto else "manual"
    auto_stopped_at = _auto_stopped_at(previous)
    log.event_sync(
        "patrol_all_started", stage=_STAGE, role="host", trigger=trigger, backend=backend_name, batch=BATCH,
        auto_stopped_at=auto_stopped_at,
    )  # fmt: skip
    last: dict = {
        "run_id": log.run_id,
        "trigger": trigger,
        "started_at": _stamp(_now()),
        "finished_at": None,
        "outcome": "running",
        "reason": None,
        "stopped_at": None,
        "auto_stopped_at": auto_stopped_at,
        "targets": {target: _fresh() for target in targets},
    }
    _write(project, log, last)
    for target in targets:
        if not patrol.needs_llm(project, target, BATCH, BATCH):
            _run_host_target(project, log, last, target, backend_name)
        else:
            last = _run_child(project, log, last, target, backend_name)
        if last["targets"][target]["state"] == "halted" and last["reason"] != FAILURES_LEFT:
            break
    finished = all(entry["state"] in SETTLED for entry in last["targets"].values())
    if finished and not object_catalog.refresh(project, log):
        finished = False
        last["reason"] = "object_catalog_failed"
    last |= {"outcome": "done" if finished else "unfinished", "finished_at": _stamp(_now())}
    if finished:
        last["reason"] = None
    log.event_sync("patrol_all_settled", stage=_STAGE, trigger=trigger, outcome=last["outcome"], reason=last["reason"])
    if not finished:
        log.mark_failed("patrol_all_unfinished", cause=last["reason"])
    _write(project, log, last)
    if auto:
        _settle_check(project, log, last, check_id)
    if json_output:
        level = "info" if finished else "error"
        envelope = event_handlers.envelope("patrol_all_completed", last, level=level)
        event_handlers.write_jsonl_line(sys.stdout, envelope)
    else:
        print(f"自動整備: {last['outcome']}" + (f"（{last['reason']}）" if last["reason"] else ""), flush=True)
    return int(not finished)


def _run_host_target(project: Path, log: RunLog, last: dict, target: str, backend_name: str) -> None:
    entry = last["targets"][target]
    with patrol_sources.observing() as observed:
        result = patrol.patrol_target(project, log, target, limit=BATCH, judge_limit=BATCH, backend_name=backend_name)
    batch = _batch(result)
    _fold(entry, batch)
    if patrol.tags.index_failed(result["index"]):
        state = "index_failed"
    else:
        state = "rejected" if batch["rejected"] else "done"
    _settle_target(project, log, last, target, state, observed)


def _run_child(project: Path, log: RunLog, last: dict, target: str, backend_name: str) -> dict:
    """host で日付の移動を済ませてから子を起こし、子が書いた台帳を読み直す。"""
    bury_run = patrol.bury_on_host(project, target) if patrol.dates_on_host(project, target) else None
    argv = ["doberman", "patrol", confinement.PROJECT_PLACEHOLDER, "--all-target", target, "--backend", backend_name]
    try:
        rc = confinement.reexec_confined(
            [*argv, *(["--bury-run", bury_run] if bury_run else [])],
            project_dir=project,
            backend_name=backend_name,
            hydrate_globs=patrol.HYDRATE[target],
        )
    except Exception as exc:  # 檻を起こせない。台帳を未了にして残りの対象を止める
        rc, error = None, type(exc).__name__
    else:
        error = None
    log.event_sync("patrol_all_child_exited", stage=_STAGE, target=target, rc=rc, error=error)
    written = _read(project, log)
    entry = (written or {}).get("targets", {}).get(target)
    if (
        written is not None
        and written.get("run_id") == last["run_id"]
        and entry
        and entry["state"] in (*SETTLED, "halted")
    ):
        return written
    # 子が台帳を書かずに終わった（起動の失敗・強制終了）。
    _settle_target(project, log, last, target, "child_exit", {})
    return last
