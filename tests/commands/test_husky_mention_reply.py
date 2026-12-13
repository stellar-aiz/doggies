"""下書きを並べ、確かめた文だけをスレッドに 1 回送る（#177 第 3 段。AC-3・AC-5・AC-6・AC-9 の一部）。"""

from __future__ import annotations

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.husky import mention_reply
from doggies.commands.husky.chat_lock import acquire_chat_lock
from doggies.services import connector_runtime
from doggies.services.connector_mentions import answer_path
from tests.services.test_connector_mentions import OTHER, Chat, _at, _mention, chat  # noqa: F401

DRAFT = "15 日です（定例の議事録）。"


class Desk:
    """受け取ったメンション 1 件と、その下書き。"""

    def __init__(self, chat: Chat) -> None:  # noqa: F811
        self.chat = chat
        chat.install(provides=("conversations", "mentions", "notification"))
        self.path = self.receive(_mention())
        self.answer(status="draft", attempts=1, question="期限は", answer=DRAFT, sources=["0_KeyContext/charter.md"])

    def receive(self, row: dict[str, Any]) -> Path:
        self.chat.reply([row])
        code, payload = self.chat.run()
        assert code == 0, payload
        return Path(payload["paths"][0])

    def answer(self, **fields: Any) -> None:
        target = answer_path(self.path)
        target.parent.mkdir(exist_ok=True)
        target.write_text(json.dumps(fields), encoding="utf-8")

    def saved(self) -> dict[str, Any]:
        return json.loads(answer_path(self.path).read_text(encoding="utf-8"))

    def rows(self) -> list[dict[str, Any]]:
        result = CliRunner().invoke(cli, ["husky", "mentions", str(self.chat.project), "--json"])
        return json.loads(result.stdout)["payload"]["mentions"]

    def act(self, text: str = DRAFT, action: str = "send", sha256: str | None = None) -> dict[str, Any]:
        (row,) = [row for row in self.rows() if row["id"] == self.path.stem] or [{"sha256": "gone"}]
        argv = ["husky", "reply-mention", str(self.chat.project), self.path.stem, "--connector", "chat", "--json"]
        argv += ["--sha256", sha256 or row["sha256"], "--action", action]
        line = json.dumps({"text": text}, ensure_ascii=False) + "\n"
        result = CliRunner().invoke(cli, argv, input=line, catch_exceptions=False)
        payload = json.loads(result.stdout)["payload"]
        assert (result.exit_code == 0) == (payload["reason"] is None)
        return payload

    def posts(self) -> list[dict[str, Any]]:
        rows = [json.loads(line)["request"] for line in self.chat.record.read_text(encoding="utf-8").splitlines()]
        return [row["args"] for row in rows if row["operation"] not in ("mentions", "fetch")]

    def logs(self) -> str:
        root = self.chat.project / ".doggies/logs/husky"
        return "".join(p.read_text(encoding="utf-8") for p in sorted(root.rglob("*")) if p.is_file())


@pytest.fixture
def desk(chat: Chat) -> Desk:  # noqa: F811
    return Desk(chat)


def test_listing_shows_the_draft_and_posts_nothing(desk: Desk) -> None:
    (row,) = desk.rows()
    assert (row["status"], row["answer"], row["question"]) == ("draft", DRAFT, "期限は")
    assert row["sources"] == ["0_KeyContext/charter.md"] and row["text"]
    assert desk.posts() == []


def test_the_edited_text_is_posted_to_the_thread_once(desk: Desk) -> None:
    assert desk.act("14 日に変わりました")["status"] == "sent"
    (post,) = desk.posts()
    assert post["parent"] == _mention()["ref"] and post["broadcast"] is False
    assert [block["text"] for block in post["card"]["blocks"]] == ["14 日に変わりました"]
    assert desk.saved()["sent_text"] == "14 日に変わりました" and desk.saved()["answer"] == DRAFT
    assert desk.rows()[0]["status"] == "sent"
    assert desk.act()["reason"] == "already_handled"
    assert len(desk.posts()) == 1


def test_characters_nobody_can_see_are_not_posted(desk: Desk) -> None:
    family = "\U0001f468\u200d\U0001f469\u200d\U0001f467"
    hidden = "".join(chr(0xE0000 + ord(c)) for c in "secret")
    selectors = "".join(chr(0xE0100 + byte) for byte in b"secret")
    kanji = "葛\U000e0100城 1\ufe0f\u20e3"
    desk.act(f"14 日\u200bです。{selectors}{hidden}\u202e\u3164 {family} {kanji}")
    assert desk.posts()[0]["card"]["fallback"] == f"14 日です。 {family} {kanji}"


def test_what_was_shown_is_sent_even_if_the_stored_draft_changed(desk: Desk) -> None:
    desk.answer(status="draft", attempts=1, answer="すり替えた文")
    desk.act(DRAFT)
    assert desk.posts()[0]["card"]["fallback"] == DRAFT


def test_two_sends_at_once_post_once(desk: Desk) -> None:
    (row,) = desk.rows()

    def act(_: int) -> str:
        record: dict[str, Any] = {}
        try:
            return mention_reply._act(desk.chat.project, "chat", desk.path.stem, row["sha256"], "send", DRAFT, record)
        except mention_reply._Refused as exc:
            return exc.reason

    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(act, range(4)))
    assert results.count("sent") == 1 and set(results) <= {"sent", "busy", "already_handled"}
    assert len(desk.posts()) == 1


@pytest.mark.parametrize("mode", ["crash", "ok_then_fail", "garbage", "timeout"])
def test_an_unknown_result_is_never_sent_again_by_itself(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    monkeypatch.setattr(connector_runtime, "DEFAULT_TIMEOUT_S", 2.0)
    assert desk.act(mode)["status"] == "unconfirmed"
    assert desk.act()["reason"] == "already_handled"
    assert len(desk.posts()) == 1
    assert desk.rows()[0]["sent_text"] == mode
    assert desk.act(action="delivered")["status"] == "sent"


def test_a_failure_that_surely_did_not_arrive_goes_back_to_the_draft(desk: Desk) -> None:
    assert desk.act("unsupported")["reason"] == "unsupported"
    assert desk.saved()["status"] == "draft" and desk.saved()["answer"] == DRAFT
    assert desk.act()["status"] == "sent"


def test_a_send_that_died_halfway_is_unconfirmed(desk: Desk) -> None:
    desk.answer(status="sending", attempts=1, answer=DRAFT, sent_text=DRAFT)
    with acquire_chat_lock(desk.chat.project, f"sk1-{desk.path.stem}"):
        assert desk.rows()[0]["status"] == "sending"
        assert desk.act()["reason"] == "busy"
    assert desk.rows()[0]["status"] == "unconfirmed"
    assert desk.act()["reason"] == "already_handled" and desk.posts() == []
    assert desk.act(action="resend")["status"] == "sent" and len(desk.posts()) == 1


@pytest.mark.parametrize(
    ("text", "reason"),
    [("", "empty"), ("https://evil.example", "url"), ("@here 15 日", "broadcast"), ("/Users/a/b.md", "local_path")],
)
def test_text_that_must_not_be_posted_is_refused_with_a_reason(desk: Desk, text: str, reason: str) -> None:
    payload = desk.act(text)
    assert payload["reason"] == reason and payload["message"]
    assert desk.posts() == [] and desk.saved()["status"] == "draft"


def test_a_changed_mention_is_not_answered(desk: Desk) -> None:
    (row,) = desk.rows()
    desk.path.write_text(json.dumps(_mention(ref="another-thread")), encoding="utf-8")
    assert desk.act(sha256=row["sha256"])["reason"] == "mention_changed"
    assert desk.posts() == []


def test_old_mentions_leave_the_list_unless_unconfirmed(desk: Desk) -> None:
    desk.path.write_text(json.dumps(_mention(at=_at(hours=25))), encoding="utf-8")
    assert desk.rows() == []
    desk.answer(status="unconfirmed", attempts=1, answer=DRAFT, sent_text=DRAFT)
    assert [row["status"] for row in desk.rows()] == ["unconfirmed"]


def test_an_old_draft_is_not_sent(desk: Desk) -> None:
    desk.path.write_text(json.dumps(_mention(at=_at(hours=25))), encoding="utf-8")
    sha256 = mention_reply.list_mentions(desk.chat.project, mention_reply.providers("mentions")[0])[0].found.sha256
    assert desk.act(sha256=sha256)["reason"] == "expired"
    assert desk.posts() == []


def test_discarding_posts_nothing_and_cannot_be_undone_by_sending(desk: Desk) -> None:
    assert desk.act(action="discard")["status"] == "discarded"
    assert desk.act()["reason"] == "already_handled"
    assert desk.posts() == []


@pytest.mark.parametrize(
    ("answer", "status"),
    [
        (None, "waiting"),
        ({"status": "failed", "attempts": 1, "reason": "timeout"}, "waiting"),
        ({"status": "failed", "attempts": 2, "reason": "timeout"}, "failed"),
        ({"status": "failed", "attempts": 1, "reason": "interrupted"}, "waiting"),
        ({"status": ["x"]}, "failed"),
    ],
)
def test_states_without_a_draft(desk: Desk, answer: dict[str, Any] | None, status: str) -> None:
    answer_path(desk.path).unlink()
    if answer is not None:
        desk.answer(**answer)
    assert desk.rows()[0]["status"] == status
    assert desk.act()["reason"] == "already_handled" and desk.posts() == []


def test_nothing_is_posted_when_the_state_cannot_be_stored(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    def full(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(mention_reply, "publish_document", full)
    assert desk.act()["reason"] == "store_failed"
    assert desk.posts() == []


def test_logs_have_the_result_but_no_text_or_names(desk: Desk) -> None:
    desk.act("14 日に変わりました")
    logs = desk.logs()
    message = _mention()["thread"]["messages"][0]
    for secret in ("14 日に変わりました", DRAFT, message["text"], message["author"]["name"], message["author"]["id"]):
        assert secret not in logs
    assert '"mention_reply"' in logs and '"edited": true' in logs


def _round(chat: Chat) -> list[dict[str, Any]]:  # noqa: F811
    """Desktop が 1 分ごとに呼ぶ形。別のプロセスで動かし、stdout に JSON だけが出ることも見る。"""
    argv = [
        sys.executable,
        "-c",
        "from doggies.cli import cli; cli()",
        "husky",
        "answer-mentions",
        str(chat.project),
        "--receive",
        "--json",
    ]
    done = subprocess.run([*argv, "--backend", "claude"], capture_output=True, encoding="utf-8", timeout=60)
    lines = [json.loads(line) for line in done.stdout.splitlines()]
    assert lines[-1]["event"] == "husky_mentions_finished", done.stderr
    assert lines[-1]["payload"]["ok"] == (done.returncode == 0)
    return lines


def _runs(chat: Chat) -> list[Path]:  # noqa: F811
    root = chat.project / ".doggies/logs/husky"
    return sorted(root.iterdir()) if root.exists() else []


def test_a_round_with_nothing_new_leaves_no_run_folder(chat: Chat) -> None:  # noqa: F811
    chat.reply([])
    received, _finished = _round(chat)
    assert received["payload"] == {
        **{"connector": "chat", "ok": True, "received": 0, "others": 0, "expired": 0, "duplicates": 0},
        "restarted": None,
    }
    assert _runs(chat) == []


def test_a_broken_mention_is_counted_without_a_folder_every_minute(chat: Chat) -> None:  # noqa: F811
    chat.reply([_mention()])
    chat.run()
    (stored,) = [path for path in chat.base.glob("*/*.json") if path.name != "state.json"]
    stored.write_text("{", encoding="utf-8")
    chat.reply([])
    assert _round(chat)[-1]["payload"] == {"ok": True, "unusable": 1}
    assert _runs(chat) == []


def test_a_round_that_dropped_or_failed_keeps_its_run_folder(chat: Chat) -> None:  # noqa: F811
    chat.reply([_mention("o1", OTHER)])
    assert _round(chat)[0]["payload"]["others"] == 1
    assert len(_runs(chat)) == 1
    chat.configure(user=None)
    received, finished = _round(chat)
    assert received["payload"]["detail_code"] == "no_user_id" and finished["payload"]["ok"] is False
    assert len(_runs(chat)) == 2


def test_desktop_input_is_one_json_line_and_is_not_read_to_the_end(desk: Desk) -> None:
    """Desktop は子の標準入力を閉じない。1 行だけ読んで送り、改行を含む文もそのまま届く。"""
    (row,) = desk.rows()
    argv = [
        sys.executable,
        "-c",
        "from doggies.cli import cli; cli()",
        "husky",
        "reply-mention",
        str(desk.chat.project),
        row["id"],
    ]
    argv += ["--connector", "chat", "--sha256", row["sha256"], "--json"]
    child = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    assert child.stdin is not None and child.stdout is not None
    try:
        child.stdin.write(json.dumps({"text": "1 行目\n2 行目"}).encode() + b"\n")
        child.stdin.flush()
        assert child.wait(timeout=60) == 0
        assert json.loads(child.stdout.read())["payload"]["status"] == "sent"
    finally:
        child.kill()
        child.stdin.close()
        child.stdout.close()
    assert desk.posts()[0]["card"]["blocks"][0]["text"] == "1 行目\n2 行目"
