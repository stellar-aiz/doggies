"""``react watch``: 受け取り → 振り分け → 犬の起動 → 下書き（#177 の AC-2・AC-5・AC-6・AC-9 の一部・AC-12〜15）。

犬は試験用のスクリプト（``Dog``）で、LLM は使わない。届き方は待たずに届く ``Ticks`` に差し替える（AC-15）。
connector は ``tests/services/fake_connector.py``。
"""

from __future__ import annotations

import json
import os
import queue
import signal
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from doggies.commands.react import reply as reply_module
from doggies.commands.react import watch as watch_module
from doggies.commands.react.arrivals import Polling
from doggies.commands.react.routing import Responder
from doggies.commands.react.watch import run_watch
from doggies.commands.session_lock import acquire_session_lock
from doggies.services import connector_mentions
from doggies.services.connector_mentions import answer_path
from tests.services.test_connector_mentions import BODY, ME, NAME, OTHER, Chat, _at, _mention, chat  # noqa: F401

DOG_SCRIPT = r"""
import json, os, sys, time
plan = json.load(open(os.environ["FAKE_DOG_PLAN"], encoding="utf-8"))
line = sys.stdin.readline()
with open(os.environ["FAKE_DOG_RECORD"], "a", encoding="utf-8") as fh:
    fh.write(json.dumps({"name": sys.argv[1], "argv": sys.argv[2:], "stdin": json.loads(line)}) + "\n")
if plan.get("sleep"):
    open(os.environ["FAKE_DOG_RECORD"] + ".started", "w").close()
    time.sleep(plan["sleep"])
if plan.get("crash"):
    sys.stderr.write("Traceback: boom\n")
    sys.exit(3)
print("not json")
if plan.get("flood"):
    sys.stdout.write("x" * plan["flood"] + "\n")
event = "mention_not_answered" if "not_answered" in plan else "mention_answered"
payload = plan.get("not_answered") or {"answer": plan.get("answer", "15 日です。"), **plan.get("extra", {})}
print(json.dumps({"event": event, "payload": payload}, ensure_ascii=False))
"""


class Ticks:
    """待たずに ``count`` 回見に行き、終わる届き方。``delay`` は最初の 1 回の前に待つ秒（標準入力の指示を先に通す）。
    ``later`` は 2 回目の前に呼ぶ（届いたメンションを、即時返答にした後の最初の回より後にする）。"""

    def __init__(self, count: int, delay: float = 0.0, later: Callable[[], None] | None = None) -> None:
        self.left = count
        self.delay = delay
        self.later = later
        self.results: list[bool] = []
        self.closed = threading.Event()

    def wait(self) -> bool:
        if self.delay:
            self.closed.wait(self.delay)
            self.delay = 0.0
        if self.results and self.later is not None:
            later, self.later = self.later, None
            later()
        if self.closed.is_set() or self.left <= 0:
            return False
        self.left -= 1
        return True

    def settled(self, ok: bool) -> None:
        self.results.append(ok)

    def nudge(self) -> None:
        pass

    def close(self) -> None:
        self.closed.set()


class OpenStdin:
    """Desktop の標準入力の代わり。:meth:`close` まで閉じない。"""

    def __init__(self) -> None:
        self.lines: queue.Queue[str | None] = queue.Queue()

    def __iter__(self) -> Iterator[str]:
        while (line := self.lines.get()) is not None:
            yield line

    def close(self) -> None:
        self.lines.put(None)


class Desk:
    def __init__(self, chat: Chat, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
        self.chat = chat
        chat.install(provides=("conversations", "mentions", "notification"))
        self.plan = tmp_path / "dog-plan.json"
        self.record = tmp_path / "dog-record.jsonl"
        script = tmp_path / "dog.py"
        script.write_text(DOG_SCRIPT, encoding="utf-8")
        monkeypatch.setenv("FAKE_DOG_PLAN", str(self.plan))
        monkeypatch.setenv("FAKE_DOG_RECORD", str(self.record))
        self.responders = {name: Responder(name, (sys.executable, str(script), name)) for name in ("shepherd",)}
        self.dog()

    def dog(self, **plan: Any) -> None:
        self.plan.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")

    def watch(
        self,
        ticks: int = 1,
        *,
        stdin: OpenStdin | None = None,
        capsys: Any = None,
        instant: bool | None = None,
        later: Callable[[], None] | None = None,
    ) -> list[dict[str, Any]]:
        stdin = stdin or OpenStdin()
        if instant is not None:  # Desktop と同じく、起動直後の 1 行でモードを渡す
            stdin.lines.put(json.dumps({"command": "mode", "instant": instant}) + "\n")
        timer = threading.Timer(60, stdin.close)  # 止まらないときの保険
        timer.start()
        try:
            code = run_watch(
                str(self.chat.project),
                responders=self.responders,
                default="shepherd",
                known=("shepherd", "husky", "doberman"),
                json_output=True,
                arrivals=Ticks(ticks, delay=0.3 if instant is not None else 0.0, later=later),
                stdin=stdin,
            )
        finally:
            timer.cancel()
            stdin.close()
        assert code == 0
        out = capsys.readouterr().out if capsys else ""
        return [json.loads(line) for line in out.splitlines()]

    def asked(self) -> list[dict[str, Any]]:
        if not self.record.exists():
            return []
        return [json.loads(line) for line in self.record.read_text(encoding="utf-8").splitlines()]

    def mention_paths(self) -> list[Path]:
        return sorted(p for p in self.chat.base.glob("*/*.json") if p.name != "state.json")

    def posts(self) -> list[dict[str, Any]]:
        """チャットに送った返事。"""
        if not self.chat.record.exists():
            return []
        rows = [json.loads(line)["request"] for line in self.chat.record.read_text(encoding="utf-8").splitlines()]
        return [row for row in rows if row["operation"] == "say"]

    def mention_now(self, **fields: Any) -> None:
        """即時返答に切り替えた後に送ったメンション。"""
        self.chat.reply([_mention(at=_at(seconds=-30), **fields)])

    def watch_instant(self, ticks: int = 3, **kwargs: Any) -> list[dict[str, Any]]:
        """即時返答で起動し、最初の回は何も無く、2 回目にメンションが届く。"""
        self.chat.reply([])
        return self.watch(ticks, instant=True, later=self.mention_now, **kwargs)

    def answer(self, index: int = 0) -> dict[str, Any]:
        return json.loads(answer_path(self.mention_paths()[index]).read_text(encoding="utf-8"))

    def logs(self) -> tuple[str, list[dict[str, Any]]]:
        root = self.chat.project / ".doggies/logs/react"
        files = [p for p in sorted(root.rglob("*")) if p.is_file()]
        events = [json.loads(line) for p in files if p.name == "events.jsonl" for line in p.read_text().splitlines()]
        return "".join(p.read_text(encoding="utf-8") for p in files), events


@pytest.fixture
def desk(chat: Chat, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Desk:  # noqa: F811
    return Desk(chat, tmp_path, monkeypatch)


def _events(lines: list[dict[str, Any]], name: str) -> list[dict[str, Any]]:
    return [line["payload"] for line in lines if line["event"] == name]


# --- 1 件の流れ ---


def test_an_own_mention_without_a_name_goes_to_shepherd_and_becomes_a_draft(desk: Desk, capsys) -> None:
    """AC-12（指定なし）・AC-14: 犬はコマンドとして起動され、答えは標準出力で戻る"""
    desk.dog(answer="15 日です。", extra={"sources": ["0_KeyContext/charter.md"], "question": "期限は"})
    lines = desk.watch(capsys=capsys)
    (asked,) = desk.asked()
    (path,) = desk.mention_paths()
    relative = path.relative_to(desk.chat.project).as_posix()
    assert asked["name"] == "shepherd" and asked["stdin"] == {"request": BODY}
    assert asked["argv"][0] == str(desk.chat.project) and asked["argv"][-1] == "--json"
    assert asked["argv"][1:3] == ["--mention", f"{relative}:{asked['argv'][2].rsplit(':', 1)[1]}"]
    answer = desk.answer()
    assert (answer["status"], answer["dog"], answer["route"], answer["attempts"]) == ("draft", "shepherd", "default", 1)
    assert answer["answer"] == "15 日です。" and answer["sources"] == ["0_KeyContext/charter.md"]
    assert _events(lines, "react_status")[0]["state"] == "watching"
    assert _events(lines, "react_received") == [{"connector": "chat", "received": 1}]
    (drafted,) = _events(lines, "react_drafted")
    assert drafted == {"id": path.stem, "connector": "chat", "dog": "shepherd", "status": "draft", "reason": None}
    assert lines[-1]["event"] == "react_stopped"
    assert all(BODY not in json.dumps(line, ensure_ascii=False) for line in lines)


def test_a_named_dog_gets_the_request_without_its_name(desk: Desk) -> None:
    """AC-12（/名前）・AC-14: 表に 1 行足した犬にも、同じ経路で届く"""
    desk.responders["helper"] = Responder("helper", (*desk.responders["shepherd"].argv[:-1], "helper"))
    desk.chat.reply([_mention(request="/Helper  表を見て")])
    desk.watch()
    (asked,) = desk.asked()
    assert asked["name"] == "helper" and asked["stdin"] == {"request": "表を見て"}
    assert (desk.answer()["dog"], desk.answer()["route"]) == ("helper", "named")


@pytest.mark.parametrize(("request_text", "reason"), [("/husky 作って", "not_ready"), ("/poodle 作って", "unknown")])
def test_a_dog_that_cannot_answer_gets_a_guide_without_starting_anything(
    desk: Desk, request_text: str, reason: str
) -> None:
    """AC-13"""
    desk.chat.reply([_mention(request=request_text)])
    desk.watch()
    assert desk.asked() == []
    answer = desk.answer()
    assert (answer["status"], answer["dog"], answer["route"]) == ("draft", None, reason)
    assert "/shepherd" in answer["answer"] and "poodle" not in answer["answer"]


# --- 応えない ---


def test_someone_elses_mention_is_not_answered_and_the_count_is_logged(desk: Desk) -> None:
    """AC-2"""
    desk.chat.reply([_mention("o1", OTHER)])
    desk.watch()
    assert desk.asked() == [] and desk.mention_paths() == []
    _text, events = desk.logs()
    (round_,) = [e for e in events if e["event"] == "react_round"]
    assert round_["payload"]["connectors"]["chat"]["others"] == 1


def test_without_my_id_nothing_is_received_and_the_watch_says_why(desk: Desk, capsys) -> None:
    """AC-2"""
    desk.chat.configure(user=None)
    lines = desk.watch(capsys=capsys)
    assert desk.asked() == [] and desk.chat.requested() == []
    assert _events(lines, "react_status")[-1]["state"] == "blocked"
    assert _events(lines, "react_status")[-1]["detail_code"] == "no_user_id"
    _text, events = desk.logs()
    assert any(e["event"] == "connector_mentions" and e["payload"]["status"] == "no_user_id" for e in events)


def test_without_any_connector_the_watch_is_quietly_not_configured(desk: Desk, capsys) -> None:
    import shutil

    shutil.rmtree(desk.chat.home / ".doggies" / "connectors")
    lines = desk.watch(capsys=capsys)
    expected = {"state": "not_configured", "detail_code": "no_connector", "message": None}
    assert _events(lines, "react_status")[-1] == expected


def test_a_mention_older_than_a_day_is_not_answered(desk: Desk) -> None:
    """AC-6: 閉じていた間の分も、24 時間より前の物には応えない"""
    desk.watch()
    path = desk.mention_paths()[0]
    answer_path(path).unlink()
    path.write_text(json.dumps(_mention(at=_at(hours=25)), indent=2), encoding="utf-8")
    desk.chat.reply([])
    desk.watch()
    assert len(desk.asked()) == 1 and not answer_path(path).exists()


# --- 二重にしない ---


def test_the_same_mention_is_answered_once_across_rounds_and_restarts(desk: Desk) -> None:
    """AC-5"""
    desk.watch(ticks=2)
    desk.chat.reply([_mention()])  # もう一度届いても
    desk.watch(ticks=2)
    assert len(desk.asked()) == 1


def test_a_run_that_died_halfway_is_retried_once_then_given_up(desk: Desk) -> None:
    """AC-5: 途中で落ちた回も数え、打ち切る"""
    desk.chat.reply([_mention()])
    desk.chat.run()
    path = desk.mention_paths()[0]
    answer_path(path).parent.mkdir(exist_ok=True)
    answer_path(path).write_text(json.dumps({"status": "failed", "attempts": 1, "reason": "interrupted"}))
    desk.chat.reply([])
    desk.dog(crash=True)
    desk.watch(ticks=3)
    assert len(desk.asked()) == 1
    assert (desk.answer()["status"], desk.answer()["attempts"], desk.answer()["reason"]) == ("failed", 2, "no_result")


def test_a_mention_being_answered_elsewhere_is_skipped(desk: Desk) -> None:
    desk.chat.reply([_mention()])
    desk.chat.run()
    path = desk.mention_paths()[0]
    desk.chat.reply([])
    with acquire_session_lock(desk.chat.project, f"sk1-{path.stem}", dog="react"):
        desk.watch()
    assert desk.asked() == []
    desk.watch()
    assert len(desk.asked()) == 1


def test_a_second_watch_of_the_same_project_waits(desk: Desk, capsys) -> None:
    with acquire_session_lock(desk.chat.project, "watch", dog="react"):
        lines = desk.watch(ticks=2, capsys=capsys)
    assert [s["state"] for s in _events(lines, "react_status")] == ["busy"]
    assert desk.asked() == [] and desk.chat.requested() == []


# --- 犬の失敗 ---


def test_no_connection_costs_no_attempt_and_leaves_the_rest_for_later(desk: Desk) -> None:
    desk.chat.reply([_mention("m1"), _mention("m2")])
    desk.dog(not_answered={"reason": "connect_failed", "not_started": True})
    desk.watch()
    assert len(desk.asked()) == 1
    failed = [json.loads(answer_path(p).read_text()) for p in desk.mention_paths() if answer_path(p).exists()]
    assert [(a["status"], a["attempts"], a["reason"]) for a in failed] == [("failed", 0, "connect_failed")]
    desk.dog()
    desk.chat.reply([])
    desk.watch()
    assert len(desk.asked()) == 3 and {desk.answer(i)["status"] for i in range(2)} == {"draft"}


@pytest.mark.parametrize(
    ("plan", "reason"),
    [
        ({"answer": "詳しくは https://evil.example を"}, "answer_url"),
        ({"answer": "   "}, "answer_empty"),
        ({"not_answered": {"reason": "answer_too_long"}}, "answer_too_long"),
        ({"not_answered": {"reason": "Bad Reason!"}}, "invalid_reason"),
        ({"crash": True}, "no_result"),
    ],
)
def test_a_dog_answer_that_cannot_be_used_is_a_counted_failure(desk: Desk, plan: dict, reason: str) -> None:
    desk.dog(**plan)
    desk.watch()
    answer = desk.answer()
    assert (answer["status"], answer["attempts"], answer["reason"]) == ("failed", 1, reason)
    assert "answer" not in answer


def test_a_dog_that_takes_too_long_is_stopped(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(watch_module, "CHILD_TIMEOUT", 1.0)
    desk.dog(sleep=30)
    started = time.monotonic()
    desk.watch()
    assert time.monotonic() - started < 20
    assert (desk.answer()["status"], desk.answer()["reason"]) == ("failed", "timeout")
    _text, events = desk.logs()
    (answered,) = [e for e in events if e["event"] == "react_answer"]
    assert answered["payload"]["killed"]["result"] in ("sent", "already_gone")


def test_closing_stdin_stops_the_dog_and_does_not_count_the_attempt(desk: Desk, capsys) -> None:
    desk.dog(sleep=30)
    stdin = OpenStdin()
    started = Path(str(desk.record) + ".started")

    def close_when_started() -> None:
        for _ in range(300):
            if started.exists():
                break
            time.sleep(0.1)
        stdin.close()

    threading.Thread(target=close_when_started, daemon=True).start()
    began = time.monotonic()
    lines = desk.watch(ticks=5, stdin=stdin, capsys=capsys)
    assert time.monotonic() - began < 20
    assert (desk.answer()["status"], desk.answer()["attempts"], desk.answer()["reason"]) == ("failed", 0, "stopped")
    assert lines[-1]["event"] == "react_stopped" and _events(lines, "react_drafted") == []
    _text, events = desk.logs()
    assert any(e["payload"].get("status") == "child_killed" for e in events if e["event"] == "react_watch")


@pytest.mark.parametrize(
    "how",
    [
        "stop_command",
        pytest.param(
            "terminated", marks=pytest.mark.skipif(sys.platform == "win32", reason="Windows には SIGTERM が届かない")
        ),
    ],
)
def test_a_stop_line_or_sigterm_stops_like_closing_stdin_and_does_not_count_the_attempt(
    desk: Desk, capsys, how: str
) -> None:
    desk.dog(sleep=30)
    stdin = OpenStdin()
    started = Path(str(desk.record) + ".started")
    before = signal.getsignal(signal.SIGTERM)

    def stop_when_started() -> None:
        for _ in range(300):
            if started.exists():
                break
            time.sleep(0.1)
        if how == "terminated":
            os.kill(os.getpid(), signal.SIGTERM)
        else:
            stdin.lines.put(json.dumps({"command": "stop"}) + "\n")

    threading.Thread(target=stop_when_started, daemon=True).start()
    began = time.monotonic()
    lines = desk.watch(ticks=5, stdin=stdin, capsys=capsys)
    assert time.monotonic() - began < 20
    assert (desk.answer()["status"], desk.answer()["attempts"], desk.answer()["reason"]) == ("failed", 0, "stopped")
    assert lines[-1]["event"] == "react_stopped"
    _text, events = desk.logs()
    watch_events = [e["payload"] for e in events if e["event"] == "react_watch"]
    stopping = next(p for p in watch_events if p.get("status") == "stopping")
    assert stopping["reason"] == how
    assert any(p.get("status") == "child_killed" for p in watch_events)
    assert signal.getsignal(signal.SIGTERM) is before  # 終わったら元に戻す


def test_a_deeply_nested_line_on_stdin_stops_the_watch_instead_of_killing_the_reader(desk: Desk) -> None:
    reasons: list[str] = []
    watch = watch_module._Watch(desk.chat.project, {}, "shepherd", (), Ticks(0), lambda *_: None)
    watch.stop = reasons.append  # type: ignore[method-assign]
    watch.read_commands(["[" * 200_000 + "]" * 200_000 + "\n", json.dumps({"command": "check"}) + "\n"])
    assert reasons == ["stdin_unreadable"]


# --- 記録 ---


# --- 即時返答（第 5 段） ---


def _answers(desk: Desk) -> list[dict[str, Any]]:
    _text, events = desk.logs()
    return [e["payload"] for e in events if e["event"] == "react_answer"]


def test_instant_sends_a_mention_received_after_the_switch_once(desk: Desk, capsys) -> None:
    lines = desk.watch_instant(capsys=capsys)
    assert _events(lines, "react_mode") == [{"instant": True}]  # 効いたモードを Desktop に返す
    assert [post["args"]["card"]["fallback"] for post in desk.posts()] == ["15 日です。"]
    answer = desk.answer()
    assert (answer["status"], answer["auto"], answer["sent_text"]) == ("sent", "sent", "15 日です。")
    assert {"outcome": "draft", "auto": "sent", "auto_status": "sent"}.items() <= _answers(desk)[0].items()
    _text, events = desk.logs()
    assert {"status": "mode", "instant": True}.items() <= next(
        e["payload"] for e in events if e["payload"].get("status") == "mode"
    ).items()
    desk.watch(ticks=2, instant=True)  # 起動し直しても送り直さない
    assert len(desk.posts()) == 1


def test_the_auto_reply_is_shown_as_from_the_dog_the_watch_asked(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    shown: list[str] = []
    real = reply_module.send_reply

    def spy(*args: Any, **kwargs: Any) -> Any:
        shown.append(kwargs["dog"])
        return real(*args, **kwargs)

    monkeypatch.setattr(reply_module, "send_reply", spy)
    desk.watch_instant()
    assert shown == ["shepherd"]


def test_two_watches_of_the_same_project_send_once(desk: Desk) -> None:
    desk.chat.reply([])

    def one() -> None:
        stdin = OpenStdin()
        stdin.lines.put(json.dumps({"command": "mode", "instant": True}) + "\n")
        threading.Timer(30, stdin.close).start()
        run_watch(
            str(desk.chat.project),
            responders=desk.responders,
            default="shepherd",
            known=("shepherd",),
            json_output=False,
            arrivals=Ticks(3, delay=0.3, later=desk.mention_now),
            stdin=stdin,
        )
        stdin.close()

    threads = [threading.Thread(target=one) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert len(desk.posts()) == 1
    assert desk.answer()["status"] == "sent"


def test_what_the_first_look_after_the_switch_finds_stays_a_draft(desk: Desk) -> None:
    """即時返答のまま起動した watch の最初の回（閉じていた間の分）は、時刻を比べずに全部送らない。"""
    before, clock_ahead = _mention("m1", at=_at(minutes=1)), _mention("m2", at=_at(seconds=-30))
    desk.chat.reply([before, clock_ahead])
    desk.watch(ticks=2, instant=True)
    assert desk.posts() == []
    assert [(desk.answer(i)["status"], desk.answer(i)["auto"]) for i in range(2)] == [("draft", "before_switch")] * 2
    assert [a["auto"] for a in _answers(desk)] == ["before_switch"] * 2


def _switch_then(desk: Desk, stdin: OpenStdin, mention: dict[str, Any]) -> Callable[[], None]:
    """確認モードで動いている watch を、次の回の前に即時返答へ切り替え、メンションを 1 件届ける。"""

    def later() -> None:
        stdin.lines.put(json.dumps({"command": "mode", "instant": True}) + "\n")
        time.sleep(0.3)  # 読み手のスレッドが切り替えを通すのを待つ
        desk.chat.reply([mention])

    return later


def test_a_mention_sent_right_after_switching_is_sent_on_the_next_look(desk: Desk) -> None:
    """実機（12/15）：確認モードで動いている間に切り替え、すぐ投稿した物が、切り替えた後の最初の回で確認に回っていた。"""
    desk.chat.reply([])
    stdin = OpenStdin()
    desk.watch(ticks=2, instant=False, stdin=stdin, later=_switch_then(desk, stdin, _mention(at=_at(seconds=-30))))
    assert len(desk.posts()) == 1
    assert (desk.answer()["status"], desk.answer()["auto"]) == ("sent", "sent")


def test_the_first_look_after_switching_keeps_what_was_sent_before_the_switch(desk: Desk) -> None:
    desk.chat.reply([])
    stdin = OpenStdin()
    desk.watch(ticks=2, instant=False, stdin=stdin, later=_switch_then(desk, stdin, _mention(at=_at(seconds=5))))
    assert desk.posts() == []
    assert (desk.answer()["status"], desk.answer()["auto"]) == ("draft", "before_switch")


class _Steps(Ticks):
    """回ごとに、その回の前に手順を 1 つ流す届き方。"""

    def __init__(self, steps: list[Callable[[], None]]) -> None:
        super().__init__(len(steps))
        self.steps = list(steps)

    def wait(self) -> bool:
        if self.steps and not self.closed.is_set():
            self.steps.pop(0)()
        return super().wait()


def test_a_mention_sent_before_the_switch_but_seen_late_is_not_sent(desk: Desk) -> None:
    """チャットの側で遅れて見え、切り替えた後の 2 回目に届いた、切り替える前の投稿は送らない。"""
    desk.chat.reply([])
    stdin = OpenStdin()
    late = _mention(at=_at(seconds=20))  # 切り替える前の投稿

    def switch() -> None:
        stdin.lines.put(json.dumps({"command": "mode", "instant": True}) + "\n")
        time.sleep(0.3)

    timer = threading.Timer(60, stdin.close)
    timer.start()
    try:
        run_watch(
            str(desk.chat.project),
            responders=desk.responders,
            default="shepherd",
            known=("shepherd",),
            json_output=False,
            arrivals=_Steps([lambda: None, switch, lambda: desk.chat.reply([late])]),
            stdin=stdin,
        )
    finally:
        timer.cancel()
        stdin.close()
    assert desk.posts() == []
    assert (desk.answer()["status"], desk.answer()["auto"]) == ("draft", "before_switch")


def test_the_confirm_mode_never_sends_and_records_why(desk: Desk) -> None:
    desk.mention_now()
    desk.watch(ticks=2, instant=False)
    assert desk.posts() == []
    assert desk.answer()["status"] == "draft" and "auto" not in desk.answer()
    assert _answers(desk)[0]["auto"] == "not_instant"


def test_a_draft_made_too_late_is_not_sent(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(watch_module, "INSTANT_LIMIT", watch_module.timedelta(seconds=-60))
    desk.watch_instant()
    assert desk.posts() == []
    assert (desk.answer()["status"], desk.answer()["auto"]) == ("draft", "too_late")


def _switchable_destination(monkeypatch: pytest.MonkeyPatch) -> dict[str, bool]:
    """``changed`` を立てると、案件の設定で宛先を書き換えたのと同じになる。"""
    real = connector_mentions.connection_of
    state = {"changed": False}
    monkeypatch.setattr(
        connector_mentions, "connection_of", lambda *a: "another-channel" if state["changed"] else real(*a)
    )
    return state


def test_a_destination_changed_before_sending_is_not_sent(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    state = _switchable_destination(monkeypatch)
    real = reply_module.rejection

    def change_then_check(text: str, limit: int) -> str | None:
        state["changed"] = True  # 下書きができた後、送る前に書き換えた
        return real(text, limit=limit)

    monkeypatch.setattr(reply_module, "rejection", change_then_check)
    desk.watch_instant()
    assert desk.posts() == []
    assert (desk.answer()["status"], desk.answer()["auto"]) == ("draft", "connection_changed")
    assert {"auto": "connection_changed", "auto_reason": "connection_changed"}.items() <= _answers(desk)[0].items()


def test_a_mention_received_at_another_destination_than_the_first_look_is_not_sent(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """即時返答の間に宛先を書き換えると、新しい宛先で受け取った物は送らない（受け取った時の宛先とは一致しても）。"""
    state = _switchable_destination(monkeypatch)
    desk.chat.reply([])

    def change_then_mention() -> None:
        state["changed"] = True
        desk.mention_now()

    desk.watch(ticks=3, instant=True, later=change_then_mention)
    assert desk.posts() == []
    assert (desk.answer()["status"], desk.answer()["auto"]) == ("draft", "connection_changed")
    assert "auto_reason" not in _answers(desk)[0]


def test_an_answer_the_send_check_refuses_is_not_sent(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reply_module, "rejection", lambda _text, limit: "url")
    desk.watch_instant()
    assert desk.posts() == []
    assert (desk.answer()["status"], desk.answer()["auto"]) == ("draft", "checks_failed")
    assert _answers(desk)[0]["auto_reason"] == "url"


def test_switching_back_while_the_dog_answers_sends_nothing(desk: Desk) -> None:
    desk.dog(sleep=2)
    stdin = OpenStdin()
    started = Path(str(desk.record) + ".started")

    def back_when_started() -> None:
        for _ in range(300):
            if started.exists():
                break
            time.sleep(0.05)
        stdin.lines.put(json.dumps({"command": "mode", "instant": False}) + "\n")

    threading.Thread(target=back_when_started, daemon=True).start()
    desk.watch_instant(ticks=2, stdin=stdin)
    assert desk.posts() == []
    assert (desk.answer()["status"], desk.answer()["auto"]) == ("draft", "mode_changed")
    assert _answers(desk)[0]["auto"] == "mode_changed"


def test_switching_off_and_on_again_or_stopping_is_told_apart(desk: Desk) -> None:
    watch = watch_module._Watch(desk.chat.project, {}, "shepherd", (), Ticks(0), lambda *_: None)
    watch.set_instant(True)
    placed = watch_module._Placed("sha", watch._mode_epoch, None, "c")
    assert watch._changed_since(placed) is None
    watch.set_instant(False)
    watch.set_instant(True)
    assert watch._changed_since(placed) == "mode_changed"
    watch.stop("stdin_closed")
    assert watch._changed_since(placed) == "stopped"


def test_every_mode_line_is_answered_with_the_mode_in_effect(desk: Desk) -> None:
    told: list[tuple[str, Any]] = []
    watch = watch_module._Watch(desk.chat.project, {}, "shepherd", (), Ticks(0), lambda e, p: told.append((e, p)))
    lines = [json.dumps({"command": "mode", "instant": v}) + "\n" for v in (True, True, False)]
    watch.read_commands(lines)
    assert told == [("react_mode", {"instant": v}) for v in (True, True, False)]


def test_an_unknown_send_result_is_unconfirmed_and_not_sent_again(desk: Desk) -> None:
    desk.dog(answer="crash")
    desk.watch_instant()
    assert len(desk.posts()) == 1
    assert (desk.answer()["status"], desk.answer()["auto"]) == ("unconfirmed", "sent")
    desk.watch(ticks=2, instant=True)
    assert len(desk.posts()) == 1


def test_the_list_shows_what_was_sent_by_itself_and_why_a_draft_was_held(desk: Desk, capsys) -> None:
    desk.watch_instant()
    capsys.readouterr()
    reply_module.run_list(str(desk.chat.project), json_output=True)
    rows = json.loads(capsys.readouterr().out.splitlines()[-1])["payload"]["mentions"]
    assert [row["auto"] for row in rows] == ["sent"]


def test_logs_have_counts_routes_and_results_but_no_text_names_or_ids(desk: Desk) -> None:
    """AC-9 の一部"""
    desk.chat.reply([_mention(), _mention("o1", OTHER)])
    desk.dog(answer="15 日です。")
    desk.watch()
    desk.chat.reply([])
    desk.watch(ticks=2)
    text, events = desk.logs()
    for secret in (BODY, NAME, ME, OTHER, "15 日です。", "初稿は 15 日まで"):
        assert secret not in text
    (answered,) = [e["payload"] for e in events if e["event"] == "react_answer"]
    assert (answered["outcome"], answered["dog"], answered["route"]) == ("draft", "shepherd", "default")
    assert answered["answer_chars"] == len("15 日です。")
    stopped = [e["payload"] for e in events if e["payload"].get("status") == "stopped"]
    assert [(s["rounds"], s["quiet_rounds"]) for s in stopped] == [(1, 0), (2, 2)]
    rounds = [e["payload"] for e in events if e["event"] == "react_round"]
    assert len(rounds) == 1 and rounds[0]["connectors"]["chat"]["others"] == 1


# --- 届き方（AC-15） ---


def test_polling_waits_doubles_on_failure_and_can_be_nudged_or_closed() -> None:
    polling = Polling(interval=60, longest=200)
    assert polling.wait() is True  # 始めてすぐ
    polling.settled(False)
    assert polling.delay == 120
    polling.settled(False)
    assert polling.delay == 200
    polling.settled(True)
    assert polling.delay == 60
    polling.nudge()
    began = time.monotonic()
    assert polling.wait() is True and time.monotonic() - began < 5
    polling.close()
    assert polling.wait() is False


def test_check_on_stdin_nudges_the_arrivals(desk: Desk) -> None:
    nudged = threading.Event()

    class Recording(Ticks):
        def nudge(self) -> None:
            nudged.set()

    stdin = OpenStdin()
    stdin.lines.put(json.dumps({"command": "check"}) + "\n")
    stdin.lines.put("garbage\n")
    watch = watch_module._Watch(desk.chat.project, {}, "shepherd", (), Recording(0), lambda *_: None)
    thread = threading.Thread(target=watch.read_commands, args=(stdin,))
    thread.start()
    assert nudged.wait(10)
    stdin.close()
    thread.join(10)
    assert watch.stopping


def test_a_dog_that_prints_a_lot_is_read_only_up_to_the_limit(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """犬の出力は末尾の上限までしか持たない。結果の行は最後なので、それでも下書きになる。"""
    monkeypatch.setattr(watch_module, "_MAX_OUTPUT", 4096)
    desk.dog(flood=200_000)
    desk.watch()
    assert desk.answer()["status"] == "draft"
    (answered,) = [e["payload"] for e in desk.logs()[1] if e["event"] == "react_answer"]
    assert answered["stdout_dropped"] >= 200_000 - 4096


def test_tail_keeps_only_the_last_bytes() -> None:
    import io

    tail = watch_module._Tail(5)
    tail.drain(io.BufferedReader(io.BytesIO(b"0123456789abc")))
    assert (tail.data(), tail.dropped) == (b"89abc", 8)


def test_a_lone_surrogate_in_the_request_does_not_stop_the_watch(desk: Desk) -> None:
    """チャットの JSON の ``\\ud800`` は読めるが UTF-8 にできない。犬へは ASCII に逃がして渡す。"""
    desk.dog(not_answered={"reason": "connect_failed", "not_started": True})
    desk.watch()  # 受け取って置き場に置く。数えない失敗なので、次の回にまた拾う
    (path,) = desk.mention_paths()
    raw = path.read_text(encoding="utf-8")
    path.write_text(raw.replace(json.dumps(BODY)[1:-1], "\\ud800" + BODY), encoding="utf-8")
    answer_path(path).unlink()
    desk.chat.reply([])
    desk.dog()
    desk.watch()
    assert desk.asked()[-1]["stdin"] == {"request": "\ud800" + BODY}
    assert desk.answer()["status"] == "draft"
