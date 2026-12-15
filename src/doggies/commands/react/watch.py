"""``doggies react watch``: メンションを受け取り、渡す先を決め、犬に答えを作らせ、下書きとして置き続ける（#177）。

利用者が Desktop で案件を開いている間、Desktop が 1 つ起動する。**標準入力が閉じたら終わる**（Desktop が落ちても
残らない）。Desktop が止めるときは ``{"command": "stop"}`` の 1 行を送る（どの OS でも同じに届く）。終わるときは、
答えを作っている犬のプロセスも止め、その回は数えない。送るのは、即時返答（下）にしているときだけ。ほかは
``react reply``。

**流れ**（1 回の「見に行く」ごと。いつ見に行くかは ``arrivals``）:

1. メンションの能力を持つ connector ごとに、新しいメンションを受け取る（``services/connector_mentions``）
2. 置き場から、まだ応えていない本人のメンションを古い順に拾う
3. 依頼から渡す先を決める（``routing.route``）。案内になれば、犬を起動せずにその文を下書きにする
4. 犬のコマンドを別のプロセスで起動し、答えを受け取る（下の「犬との約束」）。答えを検査し（``outgoing``）、下書きに
   する。答え作りは 1 件ずつ

**犬との約束**: react は犬のコードを import しない。応えられる犬の表（``routing.Responder``）の ``argv`` に
``<案件> --mention <案件からの相対パス>:<sha256> --json`` を足して起動し、標準入力に ``{"request": 依頼}`` の 1 行を
渡して閉じる（依頼は ``/名前`` を除いた残り）。犬は、react が確かめたメンションのファイルを読み、答えを標準出力の
JSON の行（envelope）で返す。最後の ``mention_answered``（``answer``、任意で ``sources``・``question``・
``thread_notes``）か ``mention_not_answered``（``reason``、任意で ``not_started``）を使う。犬は答えのファイルを
書かない。
**状態を書くのは react だけ**。

**標準入力**（JSON の 1 行ずつ）: ``{"command": "mode", "instant": true|false}`` で即時返答を切り替える（Desktop は
起動直後にも 1 行送る。届くまでは確認モード）。``{"command": "stop"}`` で止める（標準入力が閉じたのと同じ）。
``{"command": "check"}`` で待たずに見に行く。ほかは記録して無視する。

**即時返答**（#177 第 5 段）: モードは端末の側（Desktop）が持ち、案件のフォルダからは変えられない。mode の行を
受けるたびに、標準出力に ``react_mode``（``instant``）を返す（Desktop はこれで効いたかを確かめる）。下書きができたら、
メンションの鍵を持ったまま、次の全部を満たす物だけを ``react reply`` と同じ関数（同じ鍵・``sending``・
``unconfirmed``。自動では送り直さない）で送る。外れたら下書きのまま残し、答えのファイルと ``react_answer`` の
``auto`` に理由を書く。

- 確認モードの間に受け取った物は送らない（``not_instant``。画面には出さない）
- 切り替える前・閉じていた間の物は送らない（``before_switch``）。即時返答のまま起動した watch の最初の回は全部、
  切り替えた後の最初の回は、メンションの時刻が切り替えた時刻より前の物（端末の時計のずれが効くのはこの 1 回だけ）。
  それより後の回は、前の回が切り替えた後に始まっているので時刻を比べない。切り替えた後の最初の回の宛先の照合値を、
  送る先として控える
- 控えた宛先と違う宛先で受け取った回、続きから受け取れなかった回（しおりが無い・読めない・宛先が変わった）の物は
  送らない（``connection_changed``）。送るときも、そのときの設定が控えた宛先と同じか確かめる
- 受け取ってから送るまでに、モードを切り替えた（``mode_changed``）・止めた（``stopped``）物は送らない
- メンションの時刻から :data:`INSTANT_LIMIT` 以内（``too_late``）
- 送る前の検査（``outgoing``）を通る（``checks_failed``）

切り替える前に案件の設定で宛先を書き換えられていた場合は、その宛先を控えるので、見分けられない。

**標準出力**（``--json``。envelope の 1 行ずつ）: ``react_status``（``state``: ``watching`` / ``busy``（同じ案件の
watch がほかで動いている）/ ``not_configured`` / ``blocked``（設定を直すまで同じ結果）/ ``retrying``。変わった
ときだけ）、
``react_received``（新しく受け取った）、``react_answering``、``react_drafted``（``status``: ``draft`` / ``failed``）、
``react_stopped``。メンションの本文と答えの文は出さない（一覧は ``react list`` で読む）。

**二重に作らない**: 同じ端末で同じ案件の watch は 1 つだけ（鍵 ``watch``）。メンションごとにも鍵を取り
（``react reply`` と同じ鍵）、犬を起動する前に ``failed``（``interrupted``）と書いておく。途中で落ちても数えられ、
:data:`~doggies.services.connector_mentions.MAX_ATTEMPTS` 回で打ち切る。LLM につながらなかった失敗
（``not_started``）と、watch を止めた回は数えない。

**記録**: 動いている間で 1 つの RunLog（``.doggies/logs/react/<時刻>-watch/``）。受け取りの記録
（``connector_mentions``・``connector_call``）は回ごとに残る。react の記録は ``react_watch``（始まり・終わり・状態の
変化）、``react_round``（受け取った・拾った数があった回だけ）、``react_answer``（1 件ごと。渡した先・決め方・結果）。
本文・名前・ID は残さない。語彙の手引きは ``core/doctor/shared/react.md``。
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.markup import escape

from doggies.commands.console_encoding import MARK_NG, MARK_OK
from doggies.commands.conversation_screen import kill_tree
from doggies.commands.jsonl_wire import write_utf8_line
from doggies.commands.react.arrivals import Arrivals, Polling
from doggies.commands.react.outgoing import ANSWER_LIMIT, rejection, visible
from doggies.commands.react.routing import Guide, Responder, Route, route
from doggies.commands.session_lock import SessionBusy, SessionLock, SessionLockError, acquire_session_lock
from doggies.services.connector_mentions import (
    Found,
    Stored,
    answer_path,
    answer_state,
    find_unanswered,
    read_answer,
    read_checked,
    receive_mentions,
    write_answer,
)
from doggies.services.connector_store import MENTIONS, ConnectorEntry, ConnectorError, providers
from doggies.services.jsonl_envelope import envelope
from doggies.services.runlog import RunLog

console = Console(highlight=False, stderr=True)
_STAGE = "react"
#: 鍵の種類（``session_lock._SESSION_KINDS``）。
LOCK_KIND = "react"
WATCH_KEY = "watch"
#: 即時返答で送る、メンションの時刻からの上限。過ぎたら下書きのまま確認に回す。
INSTANT_LIMIT = timedelta(minutes=10)
#: 答えのファイルの ``auto`` に書き、画面に理由を出す名前（``not_instant``・``already_handled`` は書かない）。
SHOWN_HELD = frozenset(
    {"before_switch", "too_late", "connection_changed", "checks_failed", "send_failed", "mode_changed", "stopped"}
)
#: 送る前の検査（``outgoing.rejection``）が断った理由。
_CHECKS = frozenset({"empty", "too_long", "url", "local_path", "secret", "broadcast"})
#: 犬 1 回の上限（秒）。過ぎたら止めて失敗にする。
CHILD_TIMEOUT = 15 * 60.0
#: 犬の標準出力のうち、読んで持つ末尾の大きさ（バイト）。結果の行は最後に出るので、前は捨てる。
_MAX_OUTPUT = 1024 * 1024
#: 標準エラーのうち持つ末尾の大きさ（バイト）。例外の名前を拾うだけ。
_MAX_STDERR = 8192
#: 設定を直すまで、何度見に行っても同じ結果になる失敗。ほか（通信・時間切れなど）は間隔を延ばして続ける。
NEEDS_SETUP = frozenset(
    {
        *("no_user_id", "user_id_undeclared", "missing_settings", "settings_unreadable", "invalid"),
        *("no_capability", "unsafe_path", "auth_failed", "permission_denied", "destination_not_found"),
        *("unsupported", "invalid_request"),
    }
)
#: この端末でチャットの設定をしていない。画面には出さない。
_NOT_CONFIGURED = frozenset({"missing_settings", "no_connector"})
#: 犬が返す理由の名前の形。
_REASON_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_")

Emit = Callable[[str, dict[str, Any]], None]


def mention_key(mention: Path) -> str:
    """メンション 1 件の鍵の名前（``react reply`` と同じ）。"""
    return f"sk1-{mention.stem}"


def run_watch(
    dir: str,
    *,
    responders: Mapping[str, Responder],
    default: str,
    known: tuple[str, ...],
    json_output: bool,
    arrivals: Arrivals | None = None,
    stdin: Iterable[str] | None = None,
) -> int:
    """標準入力が閉じるまで動く。``responders`` は応えられる犬、``known`` は犬の名前の全部。"""
    project = Path(dir).resolve()
    if not project.is_dir():
        console.print(f"[red]フォルダがありません: {escape(dir)}[/]")
        return 1
    watch = _Watch(project, dict(responders), default, known, arrivals or Polling(), _emitter(json_output))
    with RunLog(cwd=project, dog="react", run_kind="watch") as runlog:
        watch.runlog = runlog
        try:
            reader = threading.Thread(target=watch.read_commands, args=(stdin or sys.stdin,), daemon=True)
            reader.start()
            with _stop_on_sigterm(watch):
                watch.run()
        finally:
            with watch._log_lock:  # noqa: SLF001 — 閉じた RunLog に、標準入力を読むスレッドが後から書かない
                watch.runlog = None
    return 0


@contextmanager
def _stop_on_sigterm(watch: _Watch) -> Iterator[None]:
    """外から SIGTERM で止められても、標準入力が閉じたときと同じに止める（犬を残さず、その回を数えない）。

    Desktop は stop の 1 行で止める。これは端末から止めたときのため。handler は本体のスレッドで動き、本体が ``_lock`` を
    持っている途中かもしれないので、止める処理は別のスレッドで行う。signal を受けられるのは本体のスレッドだけなので、
    ほかから呼ばれたとき（テスト）と Windows では何もしない。
    """
    if os.name == "nt" or threading.current_thread() is not threading.main_thread():
        yield
        return

    def handler(_signum: int, _frame: object) -> None:
        threading.Thread(target=watch.stop, args=("terminated",), daemon=True).start()

    previous = signal.signal(signal.SIGTERM, handler)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


def _emitter(json_output: bool) -> Emit:
    if not json_output:
        return lambda _event, _payload: None
    return lambda event, payload: write_utf8_line(sys.stdout, json.dumps(envelope(event, payload), ensure_ascii=False))


@dataclass(frozen=True)
class _Placed:
    """即時返答の間に受け取った 1 件。``held`` は受け取った時点で送らないと決まった理由（送ってよければ None）。"""

    sha256: str
    epoch: int
    held: str | None
    connection: str
    #: 切り替えた直後の回に受け取った物だけ、切り替えた時刻。メンションの時刻がこれより前なら送らない。
    after: datetime | None = None


@dataclass(frozen=True)
class _Pending:
    """送ってよさそうな下書き 1 件。``dog`` は投稿に出す答えた犬（案内なら空）。"""

    text: str
    dog: str
    mention: dict[str, Any]
    placed: _Placed


@dataclass
class _Watch:
    project: Path
    responders: dict[str, Responder]
    default: str
    known: tuple[str, ...]
    arrivals: Arrivals
    emit: Emit
    runlog: RunLog | None = None
    stopping: bool = False
    rounds: int = 0
    quiet_rounds: int = 0
    _status: tuple[str, str | None] | None = None
    _child: subprocess.Popen[bytes] | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _log_lock: threading.Lock = field(default_factory=threading.Lock)
    #: 即時返答か。
    instant: bool = False
    #: モードを切り替えた回数。受け取ったときと送るときで違えば、その間に切り替えた。
    _mode_epoch: int = 0
    #: 即時返答にした後、connector ごとに最初に受け取った回の宛先の照合値（送る先として控える）。切り替えたら捨てる。
    _pinned: dict[str, str] = field(default_factory=dict)
    #: 即時返答にした時刻（切り替えた直後の 1 回の判定に使う）。
    _switched_at: datetime | None = None
    #: この watch で一度でも受け取れた connector（起動して最初の回は、閉じていた間の分を含む）。
    _seen: set[str] = field(default_factory=set)
    #: 即時返答の間にこの watch が受け取った物（置き場のパス → :class:`_Placed`）。
    _placed: dict[Path, _Placed] = field(default_factory=dict)
    #: 送ってよさそうな下書き（置き場のパス → :class:`_Pending`）。犬から受け取った文を送り、ファイルを読み直さない。
    _to_send: dict[Path, _Pending] = field(default_factory=dict)

    # --- 標準入力 ---

    def read_commands(self, stdin: Iterable[str]) -> None:
        """標準入力の指示を読む。閉じたら止める。読めなくなったら（どんな例外でも）止める。"""
        reason = "stdin_closed"
        try:
            for line in stdin:
                try:
                    row = json.loads(line)
                    command = row.get("command")
                except (ValueError, AttributeError):
                    row, command = {}, None
                if command == "check":
                    self.arrivals.nudge()
                elif command == "mode" and type(row.get("instant")) is bool:
                    self.set_instant(row["instant"])
                elif command == "stop":
                    reason = "stop_command"
                    break
                else:
                    self._event("react_watch", status="command_ignored", level="warn")
        except (OSError, ValueError):
            pass  # 読めなくなったら、閉じたのと同じに扱う
        except Exception as exc:  # noqa: BLE001 — 深い入れ子の JSON（RecursionError）などでも、黙って読むのをやめない
            reason = "stdin_unreadable"
            self._event("react_watch", status="stdin_unreadable", error=type(exc).__name__, level="error")
        self.stop(reason)

    def set_instant(self, instant: bool) -> None:
        """即時返答を切り替え、効いたモードを ``react_mode`` で返す（同じモードでも返す）。切り替えたら、それまでに
        受け取った物は送らない（切り替え直しても）。"""
        with self._lock:
            changed = self.instant != instant
            if changed:
                self.instant = instant
                self._mode_epoch += 1
                self._pinned.clear()
                self._switched_at = datetime.now(UTC) if instant else None
        if changed:
            self._event("react_watch", status="mode", instant=instant)
        self.emit("react_mode", {"instant": instant})

    def stop(self, reason: str) -> None:
        """止める。答えを作っている犬がいれば、そのプロセスも止める。"""
        with self._lock:
            if self.stopping:
                return
            self.stopping = True
            child = self._child
        self._event("react_watch", status="stopping", reason=reason)
        self.arrivals.close()
        # 犬が先に終わっていても、同じグループに残った孫を止める
        if child is not None:
            self._event("react_watch", status="child_killed", **kill_tree(child.pid, posix=os.name != "nt"))

    # --- 本体 ---

    def run(self) -> None:
        self._event("react_watch", status="started", responders=sorted(self.responders), default=self.default)
        with self._watch_lock() as held:
            if held:
                # 状態は 1 回見に行った結果から出す（設定の無い案件で、一瞬「見ている」と出さない）
                while self.arrivals.wait():
                    ok = self._round()
                    self.arrivals.settled(ok)
        self._event("react_watch", status="stopped", rounds=self.rounds, quiet_rounds=self.quiet_rounds)
        self.emit("react_stopped", {"rounds": self.rounds})

    @contextmanager
    def _watch_lock(self) -> Iterator[bool]:
        """同じ案件の watch を 1 つにする。ほかで動いていれば知らせて、空くまで待つ。取れずに終われば偽。"""
        lock: SessionLock | None = None
        while lock is None:
            try:
                lock = acquire_session_lock(self.project, WATCH_KEY, dog=LOCK_KIND)
            except SessionBusy:
                self._set_status("busy")
            except SessionLockError as exc:
                self._set_status("blocked", str(exc), "同じ案件の見張りを 1 つにする鍵を取れません")
            if lock is None and not self.arrivals.wait():
                yield False
                return
        try:
            yield True
        finally:
            lock.release()

    def _round(self) -> bool:
        """1 回見に行く。受け取りに失敗した connector があれば偽。"""
        self.rounds += 1
        entries = providers(MENTIONS)
        if not entries:
            self._set_status("not_configured", "no_connector")
            self.quiet_rounds += 1
            return True
        ok, notable, failure = True, False, None
        counts: dict[str, dict[str, Any]] = {}
        found: list[tuple[ConnectorEntry, Found]] = []
        for entry in entries:
            received = self._receive(entry)
            counts[entry.name] = received
            ok = ok and received["ok"]
            if not received["ok"]:
                failure = failure or received
            notable = notable or any(received.get(key) for key in ("received", "others", "expired", "duplicates"))
            try:
                unanswered = find_unanswered(self.project, entry)
            except ConnectorError as exc:
                counts[entry.name] |= {"ok": False, "detail_code": exc.detail_code}
                failure = failure or {"detail_code": exc.detail_code, "message": exc.message}
                ok = False
                continue
            counts[entry.name] |= {"found": len(unanswered.mentions), "skipped": unanswered.skipped}
            found += [(entry, item) for item in unanswered.mentions]
            notable = notable or bool(unanswered.mentions)
        self._set_status(*self._judge(failure, counts))
        if notable or not ok:
            self._event("react_round", round=self.rounds, connectors=counts, level="info" if ok else "warn")
        else:
            self.quiet_rounds += 1
        for entry, item in found:
            # LLM につながらないなら、残りもつながらない。次の回に古い順から続ける
            if self.stopping or self._answer(entry, item) == "not_started":
                break
        return ok

    def _judge(self, failure: dict[str, Any] | None, counts: dict[str, dict[str, Any]]) -> tuple[str, ...]:
        """状態と、その理由・文。全部の connector が同じ設定の不足なら ``not_configured`` / ``blocked``。"""
        if failure is None:
            return ("watching",)
        codes = [c.get("detail_code") for c in counts.values() if not c.get("ok")]
        message = str(failure.get("message") or "")
        if len(codes) == len(counts) and all(code in _NOT_CONFIGURED for code in codes):
            return ("not_configured", str(codes[0]))
        if len(codes) == len(counts) and all(code in NEEDS_SETUP for code in codes):
            return ("blocked", str(codes[0]), message)
        return ("retrying", str(failure.get("detail_code")), message)

    def _receive(self, entry: ConnectorEntry) -> dict[str, Any]:
        try:
            received = receive_mentions(self.project, entry, dog=_STAGE)
        except ConnectorError as exc:
            return {"ok": False, "detail_code": exc.detail_code, "message": exc.message}
        result = {
            "ok": True,
            "received": len(received.placed),
            "others": received.others,
            "expired": received.expired,
            "duplicates": received.duplicates,
            "start": received.start,
        }
        with self._lock:
            if self.instant:
                held, after = self._hold_round(entry.name, received.start, received.connection)
                epoch, pinned = self._mode_epoch, self._pinned[entry.name]
                self._placed |= {f.path: _Placed(f.sha256, epoch, held, pinned, after) for f in received.placed}
            self._seen.add(entry.name)
        if received.placed:
            self.emit("react_received", {"connector": entry.name, "received": len(received.placed)})
        return result

    def _hold_round(self, connector: str, start: str, connection: str) -> tuple[str | None, datetime | None]:
        """即時返答の間の 1 回の受け取りで、置いた物を送らない理由と、時刻で分ける境目。``_lock`` を持って呼ぶ。

        - この watch で最初の回（即時返答のまま起動した）：閉じていた間の分なので全部送らない
        - 切り替えた後の最初の回：前の回は切り替える前に始まったので、切り替えの前後が混ざる。この回だけはメンションの
          時刻と切り替えた時刻を比べる（端末の時計のずれが効くのは、この 1 回に限られる）
        - それより後の回：前の回が切り替えた後に始まっているので、時刻を比べずに切り替えた後の物とみなす
        """
        first_after_switch = connector not in self._pinned
        if first_after_switch:
            self._pinned[connector] = connection
        if connector not in self._seen:
            return "before_switch", None
        if start != "continued" or connection != self._pinned[connector]:
            return "connection_changed", None
        return None, (self._switched_at if first_after_switch else None)

    # --- 1 件 ---

    def _answer(self, entry: ConnectorEntry, item: Found) -> str:
        """1 件に答え、結果の名前（:meth:`_answer_locked`。鍵が空かなければ ``busy``）を返す。"""
        started = time.monotonic()
        target = answer_path(item.path)
        record: dict[str, Any] = {"connector": entry.name, "mention": item.path.stem}
        try:
            with acquire_session_lock(self.project, mention_key(item.path), dog=LOCK_KIND):
                outcome = self._answer_locked(item, target, record)
                # 下書きを書いてから送るまで鍵を放さない（一覧の確かめや利用者の送信と重ならない）
                if (pending := self._to_send.pop(item.path, None)) is not None:
                    self._send_locked(entry, item, target, record, pending)
        except SessionBusy:
            outcome = "busy"
        except (SessionLockError, OSError) as exc:
            outcome = "failed"
            record |= {"reason": "store_failed", "error": type(exc).__name__}
        record |= {"outcome": outcome, "elapsed_ms": int((time.monotonic() - started) * 1000)}
        failed = outcome == "failed"
        self._event("react_answer", level="error" if failed else "info", **record)
        if outcome in ("draft", "failed"):
            payload = {"id": item.path.stem, "connector": entry.name, "dog": record.get("dog"), "status": outcome}
            self.emit("react_drafted", {**payload, "reason": record.get("reason")})
            told = (
                "答えの下書きを作りました"
                if outcome == "draft"
                else f"答えを作れませんでした（{record.get('reason')}）"
            )
            console.print(f"{MARK_NG if failed else MARK_OK} {escape(told)}")
        return outcome

    def _answer_locked(self, item: Found, target: Path, record: dict[str, Any]) -> str:
        """鍵を持って 1 件に答え、結果の名前を返す。``draft`` / ``failed`` / ``answered``（ほかが先に扱った）/
        ``not_started`` / ``stopped``。"""
        done, attempts = answer_state(target)
        if done is not None:
            record["reason"] = done
            return "answered"
        try:
            mention = read_checked(item.path, item.sha256)
        except (OSError, ValueError):
            record["reason"] = "mention_changed"
            write_answer(target, _failed(attempts + 1, "mention_changed"))
            return "failed"
        decision = route(mention["request"], self.responders, default=self.default, known=self.known)
        if isinstance(decision, Guide):
            record |= {"route": decision.reason, "dog": None}
            draft = {**_base("draft", attempts + 1, None, decision.reason), "answer": decision.text}
            write_answer(target, self._judge_instant(item, mention, draft, record))
            return "draft"
        kind = "named" if decision.named else "default"
        record |= {"route": kind, "dog": decision.responder.name, "request_chars": len(decision.body)}
        self.emit("react_answering", {"id": item.path.stem, "dog": decision.responder.name})
        write_answer(target, _failed(attempts + 1, "interrupted", decision.responder.name, kind))
        result = self._ask(decision, item, record)
        if result.get("status") == "draft":
            draft = {**_base("draft", attempts + 1, decision.responder.name, kind), **result["fields"]}
            write_answer(target, self._judge_instant(item, mention, draft, record))
            return "draft"
        reason = str(result["reason"])
        record["reason"] = reason
        counted = attempts + (0 if result["status"] in ("not_started", "stopped") else 1)
        write_answer(target, _failed(counted, reason, decision.responder.name, kind))
        return "failed" if result["status"] == "failed" else str(result["status"])

    # --- 即時返答 ---

    def _judge_instant(
        self, item: Found, mention: dict[str, Any], draft: dict[str, Any], record: dict[str, Any]
    ) -> dict[str, Any]:
        """即時返答の判断のうち、送らずに決まる物。送ってよさそうなら ``_to_send`` に置き、鍵を持ったまま
        :meth:`_send_locked` が送る。確認モードの間に受け取った物は何も足さない。"""
        with self._lock:
            placed = self._placed.pop(item.path, None)
        if placed is None or placed.sha256 != item.sha256:
            record["auto"] = "not_instant"
            return draft
        reason = placed.held or self._changed_since(placed)
        if reason is None and placed.after is not None and datetime.fromisoformat(mention["at"]) < placed.after:
            reason = "before_switch"
        if reason is None and datetime.now(UTC) - datetime.fromisoformat(mention["at"]) > INSTANT_LIMIT:
            reason = "too_late"
        if reason is not None:
            record["auto"] = reason
            return {**draft, "auto": reason}
        text = str(draft.get("answer") or "")
        # 投稿に出す犬は、この watch が頼んだ犬（案内なら空）。答えのファイルの名前は使わない
        self._to_send[item.path] = _Pending(text, record.get("dog") or "", mention, placed)
        return draft

    def _changed_since(self, placed: _Placed) -> str | None:
        """受け取った後に、止めた・モードを切り替えた。"""
        with self._lock:
            if self.stopping:
                return "stopped"
            if not self.instant or self._mode_epoch != placed.epoch:
                return "mode_changed"
        return None

    def _send_locked(
        self, entry: ConnectorEntry, item: Found, target: Path, record: dict[str, Any], pending: _Pending
    ) -> None:
        """下書きを確かめずに送る（``react reply`` の send と同じ関数）。メンションの鍵を持って呼ぶ。"""
        from doggies.commands.react import reply  # reply が watch を import するので、ここで読む

        if (reason := self._changed_since(pending.placed)) is not None:
            record["auto"] = reason
            self._mark_held(target, reason)
            return
        stored = Stored(item, pending.mention, expired=False)
        sent: dict[str, Any] = {"auto": "sent"}
        try:
            status = reply.act_locked(
                self.project, entry, stored, "send", pending.text, sent, pending.placed.connection, pending.dog
            )
        except reply.Refused as exc:
            record |= {"auto": _held_reason(exc.reason), "auto_reason": exc.reason}
            if record["auto"] in SHOWN_HELD:
                self._mark_held(target, record["auto"])
            return
        record |= {"auto": "sent", "auto_status": status}
        if "error" in sent:
            record["auto_error"] = sent["error"]

    @staticmethod
    def _mark_held(target: Path, reason: str) -> None:
        """送らずに下書きのまま残した理由を、答えのファイルに書く（まだ下書きなら）。メンションの鍵を持って呼ぶ。"""
        try:
            answer = read_answer(target)
            if answer is not None and answer.get("status") == "draft":
                write_answer(target, {**answer, "auto": reason})
        except (OSError, ValueError):
            pass  # 書けなくても下書きは残る。理由は react_answer にある

    def _ask(self, decision: Route, item: Found, record: dict[str, Any]) -> dict[str, Any]:
        """犬を起動して答えを受け取る。``{"status": "draft", "fields": …}`` か ``{"status": …, "reason": …}``。"""
        relative = item.path.relative_to(self.project).as_posix()
        argv = [*decision.responder.argv, str(self.project), "--mention", f"{relative}:{item.sha256}", "--json"]
        # ASCII に逃がす（チャットの JSON から孤立したサロゲートが来ても、ここで落ちない）
        data = (json.dumps({"request": decision.body}) + "\n").encode("ascii")
        try:
            with self._lock:
                if self.stopping:
                    return {"status": "stopped", "reason": "stopped"}
                self._child = _spawn(argv)
        except OSError as exc:
            record["error"] = type(exc).__name__
            return {"status": "failed", "reason": "spawn_failed"}
        child = self._child
        pipes = _Pipes(child, data)
        try:
            try:
                child.wait(timeout=CHILD_TIMEOUT)
            except subprocess.TimeoutExpired as exc:
                record |= {"error": type(exc).__name__, "killed": kill_tree(child.pid, posix=os.name != "nt")}
                if not pipes.join(30):
                    record["pipes_left_open"] = True  # 孫が出力を握ったまま。待たずに進む
                return {"status": "failed", "reason": "timeout"}
        finally:
            with self._lock:
                self._child = None
        if not pipes.join(30):
            record["pipes_left_open"] = True  # 犬は終わったが、孫が出力を握ったまま。読めた分で判断する
        record |= {"returncode": child.returncode, "stdout_dropped": pipes.out.dropped or None}
        if self.stopping:
            return {"status": "stopped", "reason": "stopped"}
        return _read_result(pipes.out.data(), pipes.err, record)

    # --- 記録と状態 ---

    def _set_status(self, state: str, detail_code: str | None = None, message: str = "") -> None:
        if self._status == (state, detail_code):
            return
        self._status = (state, detail_code)
        self._event("react_watch", status="state", state=state, detail_code=detail_code)
        self.emit("react_status", {"state": state, "detail_code": detail_code, "message": message or None})

    def _event(self, event: str, *, level: str = "info", **fields: Any) -> None:
        with self._log_lock:
            if self.runlog is not None:
                self.runlog.event_sync(event, stage=_STAGE, level=level, **fields)


def _held_reason(reason: str) -> str:
    """``react reply`` が断った理由を、即時返答で送らなかった理由にまとめる。"""
    if reason in _CHECKS:
        return "checks_failed"
    if reason in ("connection_changed", "already_handled"):
        return reason
    if reason == "busy":
        return "already_handled"  # 利用者か、ほかの実行が扱っている
    return "send_failed"  # 届かなかった（draft に戻っている）・期限切れ・ファイルが変わった など


def _spawn(argv: list[str]) -> subprocess.Popen[bytes]:
    """犬を自分のプロセスグループで起動する（止めるときに、その子孫ごと止める）。"""
    return subprocess.Popen(
        argv,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=os.name != "nt",
        creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
    )


class _Tail:
    """読んだバイト列の末尾 ``limit`` バイトだけを持つ（犬の出力が大きくても、メモリに全部は載せない）。"""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.buffer = bytearray()
        self.dropped = 0

    def drain(self, stream: Any) -> None:
        try:
            while chunk := stream.read1(65536) if hasattr(stream, "read1") else stream.read(65536):
                self.buffer += chunk
                if (over := len(self.buffer) - self.limit) > 0:
                    del self.buffer[:over]
                    self.dropped += over
        except (OSError, ValueError):
            pass  # 閉じられた・壊れた。読めた分で判断する
        finally:
            stream.close()

    def data(self) -> bytes:
        return bytes(self.buffer)


class _Pipes:
    """犬の標準入力に書いて閉じ、標準出力と標準エラーを上限付きで読み続ける。

    ``communicate`` は出力を全部メモリに読むので使わない。"""

    def __init__(self, child: subprocess.Popen[bytes], data: bytes) -> None:
        self.out = _Tail(_MAX_OUTPUT)
        self.err = _Tail(_MAX_STDERR)
        self.threads = [
            threading.Thread(target=self._write, args=(child.stdin, data), daemon=True),
            threading.Thread(target=self.out.drain, args=(child.stdout,), daemon=True),
            threading.Thread(target=self.err.drain, args=(child.stderr,), daemon=True),
        ]
        for thread in self.threads:
            thread.start()

    @staticmethod
    def _write(stdin: Any, data: bytes) -> None:
        try:
            stdin.write(data)
        except OSError:
            pass  # 犬が読まずに終わった。結果の行が無ければ no_result になる
        finally:
            try:
                stdin.close()
            except OSError:
                pass

    def join(self, timeout: float) -> bool:
        """読み終わるまで最大 ``timeout`` 秒待つ。読み終えたら真。"""
        deadline = time.monotonic() + timeout
        for thread in self.threads:
            thread.join(max(0.0, deadline - time.monotonic()))
        return not any(thread.is_alive() for thread in self.threads)


def _read_result(out: bytes, err: _Tail, record: dict[str, Any]) -> dict[str, Any]:
    """犬の標準出力の最後の結果の行。"""
    result: dict[str, Any] | None = None
    for line in out.decode("utf-8", "replace").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("event") in ("mention_answered", "mention_not_answered"):
            result = row
    if result is None or not isinstance(result.get("payload"), dict):
        # 犬が結果を返さずに終わった。本文が混ざりうるので、traceback の例外の名前と大きさだけを残す
        record |= {"stderr_bytes": len(err.buffer) + err.dropped, "exception": _exception_name(err.data())}
        return {"status": "failed", "reason": "no_result"}
    payload = result["payload"]
    if result["event"] == "mention_not_answered":
        reason = payload.get("reason")
        named = isinstance(reason, str) and 0 < len(reason) <= 40 and set(reason) <= _REASON_CHARS
        status = "not_started" if payload.get("not_started") is True else "failed"
        return {"status": status, "reason": reason if named else "invalid_reason"}
    answer = payload.get("answer")
    if not isinstance(answer, str):
        return {"status": "failed", "reason": "invalid_result"}
    text = visible(answer)
    if (problem := rejection(text, limit=ANSWER_LIMIT)) is not None:
        return {"status": "failed", "reason": f"answer_{problem}"}
    # 画面にだけ出す欄。送らないが、見えない文字を除き、大きさに上限を掛ける
    fields: dict[str, Any] = {"answer": text, "sources": _strings(payload.get("sources"), 300)[:50]}
    if isinstance(payload.get("question"), str):
        fields["question"] = visible(payload["question"])[:400]
    if "thread_notes" in payload:
        fields["thread_notes"] = _strings(payload["thread_notes"], 400)[:20]
    record |= {"answer_chars": len(text), "sources": len(fields["sources"])}
    return {"status": "draft", "fields": fields}


def _strings(value: object, limit: int) -> list[str]:
    if not isinstance(value, list):
        return []
    return [visible(item)[:limit] for item in value if isinstance(item, str)]


def _exception_name(err: bytes) -> str | None:
    """標準エラーの最後の ``SomeError: …`` の、例外の名前だけ。"""
    for line in reversed(err.decode("utf-8", "replace").splitlines()):
        name = line.split(":", 1)[0].strip()
        if name.endswith(("Error", "Exception", "Interrupt", "Exit")) and name.replace(".", "").isidentifier():
            return name
    return None


def _base(status: str, attempts: int, dog: str | None, route_kind: str) -> dict[str, Any]:
    return {"status": status, "attempts": attempts, "made_at": _now(), "dog": dog, "route": route_kind}


def _failed(attempts: int, reason: str, dog: str | None = None, route_kind: str | None = None) -> dict[str, Any]:
    return {**_base("failed", attempts, dog, route_kind or ""), "reason": reason}


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")
