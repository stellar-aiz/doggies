"""メンションの受け取り（能力・操作 ``mentions``。#177 第 1 段。AC-2・AC-5・AC-7・AC-9 のうち受け取るまで）。

fake connector（``tests/services/fake_connector.py``）を本物と同じ ``doggies tool exec --python`` で起動する。
``HOME`` は tmp に向ける。
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.services import connector_mentions, connector_runtime
from doggies.services.project_registry import add_project, org_storage_dir

from . import fake_connector
from .fake_connector import setting

ME, OTHER = "UHANAKO0001", "UTAROU00002"
BODY = "初稿の期限はいつですか"
NAME = "山田 花子"


def _at(**ago: float) -> str:
    return (datetime.now(UTC) - timedelta(**ago)).isoformat()


def _message(name: str, author: str, text: str, *, reply: bool) -> dict[str, Any]:
    return {
        "id": name,
        "author": {"id": author, "name": NAME},
        "on": "2026-12-13",
        "text": text,
        "edited": False,
        "reply": reply,
        "files": [],
    }


def _mention(name: str = "m1", author: str = ME, **fields: Any) -> dict[str, Any]:
    thread = {
        "thread": f"t-{name}",
        "started_on": "2026-12-13",
        "messages": [
            _message(f"parent-{name}", OTHER, "初稿は 15 日まで", reply=False),
            _message(name, author, BODY, reply=True),
        ],
    }
    return {"id": name, "ref": f"t-{name}", "at": _at(minutes=1), "request": BODY, "thread": thread, **fields}


class Chat:
    """1 つの project と、``mention_plan`` で応答を変えられる fake connector。"""

    def __init__(self, tmp_path: Path, home: Path) -> None:
        self.home = home
        self.record = tmp_path / "record.jsonl"
        self.mention_plan = tmp_path / "mention-plan.json"
        self.plan = tmp_path / "plan.json"
        self.project = tmp_path / "proj"
        (self.project / "0_KeyContext").mkdir(parents=True)
        add_project(self.project, org_id="acme")
        self.install()
        self.configure()
        self.reply([_mention()], cursor="bookmark-one")

    def install(self, *, provides: tuple[str, ...] = ("conversations", "mentions"), user_id: Any = "org") -> None:
        declared = {
            "token": setting("org", secret=True),
            **{key: setting("project") for key in ("channel", "plan", "mention_plan", "record")},
        }
        if user_id is not None:
            declared["user_id"] = setting(user_id, required=False)
        fake_connector.install(self.home / ".doggies" / "connectors", "chat", declared, provides=list(provides))

    def configure(self, *, user: str | None = ME, channel: str = "C1") -> None:
        mine = {"token": "s3cret-token", **({"user_id": user} if user is not None else {})}
        org = org_storage_dir("acme") / "settings.json"
        org.parent.mkdir(parents=True, exist_ok=True)
        org.write_text(json.dumps({"connectors": {"chat": mine}}), encoding="utf-8")
        values = {
            "channel": channel,
            "plan": str(self.plan),
            "mention_plan": str(self.mention_plan),
            "record": str(self.record),
        }
        path = self.project / ".doggies" / "settings.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps({"project": {"connectors": {"chat": values}}}), encoding="utf-8")

    def reply(self, rows: list[Any], *, cursor: Any = "bookmark", raw: str | None = None, **plan: Any) -> None:
        response = {"ok": True, "cursor": cursor, "mentions": len(rows), "message": BODY}
        response.update(plan.pop("response", {}))
        text = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows) if raw is None else raw
        self.mention_plan.write_text(json.dumps({"raw": text, "response": response, **plan}), encoding="utf-8")

    def run(self, operation: str = "mentions") -> tuple[int, dict[str, Any]]:
        result = CliRunner().invoke(
            cli, ["connector", operation, "chat", "--dir", str(self.project), "--json"], catch_exceptions=False
        )
        return result.exit_code, json.loads(result.stdout)["payload"]

    @property
    def base(self) -> Path:
        return self.project / ".doggies" / "connector" / "chat" / "mentions"

    def stored(self) -> list[dict[str, Any]]:
        """案件に置いてあるメンション（全員の分）。"""
        files = [path for path in self.base.glob("*/*.json") if path.name != "state.json"]
        return sorted((json.loads(path.read_text(encoding="utf-8")) for path in files), key=lambda row: row["id"])

    def saved_cursor(self) -> str | None:
        states = list(self.base.glob("*/state.json"))
        return json.loads(states[0].read_text(encoding="utf-8"))["cursor"] if states else None

    def requested(self, operation: str = "mentions") -> list[Any]:
        """これまでの要求の ``cursor``。"""
        if not self.record.exists():
            return []
        requests = [json.loads(line)["request"] for line in self.record.read_text(encoding="utf-8").splitlines()]
        return [request["args"]["cursor"] for request in requests if request["operation"] == operation]

    def log(self) -> tuple[str, dict[str, list[dict[str, Any]]]]:
        """最後の RunLog の全ファイルの中身と、event ごとの payload。"""
        newest = max((self.project / ".doggies" / "logs" / "connector").iterdir(), key=lambda p: p.stat().st_mtime_ns)
        events: dict[str, list[dict[str, Any]]] = {}
        for line in (newest / "events.jsonl").read_text(encoding="utf-8").splitlines():
            event = json.loads(line)
            events.setdefault(event["event"], []).append(event)
        return "".join(p.read_text(encoding="utf-8") for p in newest.rglob("*") if p.is_file()), events


@pytest.fixture
def chat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Chat:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr("doggies.services.confinement.is_confined", lambda: False)
    return Chat(tmp_path, home)


# --- 受け取り ---


def test_own_mention_is_stored_with_its_thread_and_the_next_call_continues(chat):
    code, payload = chat.run()
    assert code == 0, payload
    assert payload["received"] == 1 and payload["start"] == "first"
    (stored,) = chat.stored()
    assert stored["id"] == "m1" and stored["ref"] == "t-m1" and stored["request"] == BODY
    assert [message["text"] for message in stored["thread"]["messages"]] == ["初稿は 15 日まで", BODY]
    assert [json.loads(Path(path).read_text(encoding="utf-8")) for path in payload["paths"]] == [stored]
    chat.reply([], cursor="bookmark-two")
    assert chat.run()[1]["received"] == 0
    assert chat.requested() == [None, "bookmark-one"] and chat.saved_cursor() == "bookmark-two"


def test_mentions_of_others_are_counted_but_not_stored(chat):
    chat.reply([_mention("m1"), _mention("m2", OTHER), _mention("m3", "")], cursor="bookmark-one")
    code, payload = chat.run()
    assert code == 0 and (payload["received"], payload["others"]) == (1, 2)
    assert [row["id"] for row in chat.stored()] == ["m1"]
    assert chat.log()[1]["connector_call"][0]["payload"]["others"] == 2


def test_only_the_last_24_hours_are_kept(chat):
    recent = (datetime.now(UTC) - timedelta(hours=23, minutes=50)).strftime("%Y-%m-%dT%H:%M:%SZ")
    chat.reply([_mention("m1", at=recent), _mention("m2", at=_at(hours=24, minutes=1))])
    payload = chat.run()[1]
    assert (payload["received"], payload["expired"]) == (1, 1)
    assert [row["id"] for row in chat.stored()] == ["m1"]


def test_same_mention_again_is_not_stored_twice_or_changed(chat):
    chat.run()
    before = chat.stored()
    again = _mention()
    again["thread"]["messages"][1]["text"] = "書き直した"
    chat.reply([again, _mention("m2")])
    payload = chat.run()[1]
    assert (payload["received"], payload["duplicates"]) == (1, 1)
    assert chat.stored()[0] == before[0] and len(chat.stored()) == 2


def test_same_mention_after_a_settings_change_is_not_stored_twice(chat):
    chat.run()
    chat.configure(channel="C2")
    payload = chat.run()[1]
    assert (payload["start"], payload["received"], payload["duplicates"]) == ("connection_changed", 0, 1)


def test_stored_names_stay_short_for_windows_paths(chat):
    chat.run()
    (path,) = [path for path in chat.base.glob("*/*.json") if path.name != "state.json"]
    assert len(str(path.relative_to(chat.project))) <= 90


def test_two_people_sharing_the_project_each_get_their_own(chat):
    chat.reply([_mention("m1"), _mention("m2", OTHER)])
    assert chat.run()[1]["received"] == 1
    chat.configure(user=OTHER)
    assert chat.run()[1]["received"] == 1
    assert chat.requested() == [None, None]  # 相手のしおりを使わない
    assert [row["id"] for row in chat.stored()] == ["m1", "m2"]
    assert not any(ME in str(path) or OTHER in str(path) for path in chat.base.rglob("*"))


# --- 呼ばない場合 ---


@pytest.mark.parametrize("user", [None, "", "  "])
def test_without_the_own_id_nothing_is_called(chat, user):
    chat.configure(user=user)
    code, payload = chat.run()
    assert code == 1 and payload["detail_code"] == "no_user_id"
    assert "connectors.chat.user_id" in payload["message"]
    assert chat.requested() == [] and not chat.base.exists()
    assert chat.log()[1]["connector_mentions"][0]["payload"]["status"] == "no_user_id"


def test_the_shown_command_sets_the_id_next_to_the_token(chat):
    """token を user 層に置いた端末で、案内どおりに入れれば動く（一式が org 層と分かれない）。"""
    org = org_storage_dir("acme") / "settings.json"
    user = chat.home / ".doggies" / "config" / "settings.json"
    user.write_text(json.dumps({"connectors": {"chat": {"token": "s3cret-token"}}}), encoding="utf-8")
    org.unlink()
    shown = chat.run()[1]["message"].split("`")[1]
    words = shown.replace("<project>", str(chat.project)).replace("<自分の ID>", ME).split()
    assert words[0] == "doggies" and words[-2:] == ["--layer", "user"]
    result = CliRunner().invoke(cli, words[1:], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    assert chat.run()[1]["received"] == 1


@pytest.mark.parametrize("layer", [None, "project"])
def test_own_id_must_be_declared_for_this_machine(chat, layer):
    chat.install(user_id=layer)
    assert chat.run()[1]["detail_code"] == "user_id_undeclared"
    assert chat.requested() == []


def test_connector_without_the_capability_is_not_called(chat):
    chat.install(provides=("conversations",))
    code, payload = chat.run()
    assert code == 1 and payload["detail_code"] == "no_capability" and "mentions" in payload["message"]
    assert chat.requested() == []
    assert chat.log()[1]["connector_mentions"][0]["payload"]["status"] == "no_capability"


def test_missing_settings_are_not_called(chat):
    (chat.project / ".doggies" / "settings.json").unlink()
    assert chat.run()[1]["detail_code"] == "missing_settings"
    assert chat.log()[1]["connector_mentions"][0]["payload"]["status"] == "missing_settings"


def test_refused_inside_the_cage(chat, monkeypatch):
    monkeypatch.setattr("doggies.services.confinement.is_confined", lambda: True)
    assert chat.run()[1]["detail_code"] == "confined"
    assert chat.requested() == []


@pytest.mark.skipif(os.name == "nt", reason="symlink を作れる権限が要る")
@pytest.mark.parametrize("place", ["connector", "connector/chat/mentions"])
def test_linked_place_is_refused_before_calling(chat, tmp_path, place):
    outside = tmp_path / "outside"
    outside.mkdir()
    link = chat.project / ".doggies" / place
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(outside, target_is_directory=True)
    assert chat.run()[1]["detail_code"] == "unsafe_path"
    assert chat.requested() == [] and list(outside.iterdir()) == []


# --- 失敗したら同じところから ---

_BAD_THREAD = _mention()
del _BAD_THREAD["thread"]["messages"][0]["text"]
_NO_REQUEST = _mention()
del _NO_REQUEST["request"]


@pytest.mark.parametrize(
    "rows,raw",
    [
        ([_BAD_THREAD], None),
        ([_mention(id="not-in-thread")], None),
        ([_mention(ref="")], None),
        ([_NO_REQUEST], None),
        ([_mention(request=None)], None),
        ([_mention(at="2026-12-13")], None),
        ([_mention(at="2026-12-13T10:00:00")], None),  # 時差が無い
        ([_mention(at="2026-13-40T10:00:00Z")], None),
        ([_mention(extra=1)], None),
        ([_mention(), _mention()], None),  # 同じメンションが 2 行
        ([_mention()], "not json\n"),
        ([_mention()], ""),  # 件数が応答と合わない
    ],
)
def test_malformed_mentions_fail_and_keep_the_cursor(chat, rows, raw):
    chat.reply([], cursor="bookmark-one")
    chat.run()
    chat.reply(rows, cursor="bookmark-bad", raw=raw)
    code, payload = chat.run()
    assert code == 1 and payload["detail_code"] == "invalid_response"
    assert chat.saved_cursor() == "bookmark-one" and chat.stored() == []
    text, events = chat.log()
    assert events["connector_call"][0]["payload"]["cursor_updated"] is False
    assert BODY not in text and NAME not in text


@pytest.mark.parametrize("response", [{"cursor": None}, {"cursor": ""}, {"mentions": "1"}, {"mentions": -1}])
def test_malformed_response_is_invalid(chat, response):
    chat.reply([_mention()], response=response)
    assert chat.run()[1]["detail_code"] == "invalid_response"
    assert chat.saved_cursor() is None and chat.stored() == []


@pytest.mark.parametrize(
    "plan,code",
    [
        ({"response": {"ok": False, "error": {"code": "fetch_failed", "message": "ratelimited"}}}, "fetch_failed"),
        ({"exit": 3}, "crashed"),
        ({"sleep": 30}, "timeout"),
    ],
)
def test_failures_keep_the_cursor_and_the_next_call_reuses_it(chat, monkeypatch, plan, code):
    chat.run()
    chat.reply([_mention("m2")], cursor="bookmark-lost", **plan)
    with monkeypatch.context() as patched:
        if code == "timeout":
            patched.setitem(connector_runtime._TIMEOUTS, "mentions", 3.0)
        assert chat.run()[1]["detail_code"] == code
    chat.reply([_mention("m2")], cursor="bookmark-two")
    assert chat.run()[1]["received"] == 1
    assert chat.requested() == [None, "bookmark-one", "bookmark-one"]


def test_mentions_are_taken_back_when_the_cursor_cannot_be_saved(chat, monkeypatch):
    real = connector_mentions.write_file

    def write(path: Path, content: bytes) -> None:
        if path.name == "state.json":
            raise PermissionError("denied")
        real(path, content)

    with monkeypatch.context() as patched:
        patched.setattr(connector_mentions, "write_file", write)
        assert chat.run()[1]["detail_code"] == "store_failed"
        assert chat.saved_cursor() is None and chat.stored() == []
    assert chat.run()[1]["received"] == 1


def test_unusable_cursor_tells_how_to_start_over(chat):
    chat.run()
    chat.reply([], response={"ok": False, "error": {"code": "invalid_cursor", "message": "expired"}})
    payload = chat.run()[1]
    (state,) = chat.base.glob("*/state.json")
    assert payload["detail_code"] == "invalid_cursor" and str(state) in payload["message"]


# --- 会話の取り込みと混ざらない（AC-7） ---


def test_fetch_and_mentions_keep_their_own_cursors_even_when_the_id_is_added_later(chat):
    def conversations(cursor: str) -> None:
        span = {"from": "2026-12-06", "to": "2026-12-13"}
        response = {"ok": True, "cursor": cursor, "threads": 0, "messages": 0, "range": span}
        chat.plan.write_text(json.dumps({"raw": "", "response": response}), encoding="utf-8")

    chat.configure(user=None)
    conversations("talk-one")
    assert chat.run("fetch")[0] == 0
    chat.configure()
    assert chat.run()[0] == 0
    conversations("talk-two")
    assert chat.run("fetch")[1]["start"] == "continued"
    chat.reply([_mention("m2")], cursor="bookmark-two")
    assert chat.run()[1]["received"] == 1
    chat.run("fetch")
    assert chat.requested("fetch") == [None, "talk-one", "talk-two"]
    assert chat.requested() == [None, "bookmark-one"]


def test_changed_channel_starts_over(chat):
    chat.run()
    chat.configure(channel="C2")
    assert chat.run()[1]["start"] == "connection_changed"
    assert chat.requested() == [None, None]


# --- 記録（AC-9 の一部） ---


def test_runlog_has_counts_but_no_content(chat):
    chat.reply([_mention("m1"), _mention("m2", OTHER)], cursor="bookmark-one")
    chat.run()
    text, events = chat.log()
    (before,), (call,) = events["connector_mentions"], events["connector_call"]
    assert before["stage"] == call["stage"] == "connector"
    assert before["payload"]["status"] == "ready" and before["payload"]["cursor"] == "first"
    expected = {"operation": "mentions", "ok": True, "mentions": 2, "received": 1, "others": 1}
    expected |= {"expired": 0, "duplicates": 0, "cursor_updated": True, "timeout_s": 60}
    assert {key: call["payload"][key] for key in expected} == expected
    for hidden in (BODY, NAME, ME, OTHER, "bookmark-one", "s3cret-token"):
        assert hidden not in text and json.dumps(hidden)[1:-1] not in text


@pytest.mark.parametrize("message", [f"{NAME}: {BODY}", ME])
def test_failure_message_never_repeats_people_or_text(chat, message):
    chat.reply([], response={"ok": False, "error": {"code": "fetch_failed", "message": message}})
    assert message not in chat.run()[1]["message"]
    assert message not in chat.log()[0]
