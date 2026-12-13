"""会話の取り込み（能力 ``conversations``・操作 ``fetch``。#151 AC-1〜AC-6）。

fake connector（``tests/services/fake_connector.py``）を本物と同じ ``doggies tool exec --python`` で起動する。
``HOME`` は tmp に向ける。
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.services import connector_conversations, connector_runtime
from doggies.services.project_registry import add_project, org_storage_dir

from . import fake_connector
from .fake_connector import setting

BODY = "来週の定例は木曜に変更です 議題は見積もり"
AUTHOR = "山田 花子"


def _thread(name: str = "t1", **message: Any) -> dict[str, Any]:
    row = {
        "id": f"{name}-m1",
        "author": {"id": "U1", "name": AUTHOR},
        "on": "2026-12-10",
        "text": BODY,
        "edited": False,
        "reply": False,
        "files": [{"name": "見積もり.xlsx"}],
    }
    return {"thread": name, "started_on": "2026-12-10", "messages": [{**row, **message}]}


class Chat:
    """1 つの project と、``plan`` で応答を変えられる fake connector。"""

    def __init__(self, tmp_path: Path, home: Path) -> None:
        self.home = home
        self.record = tmp_path / "record.jsonl"
        self.plan = tmp_path / "plan.json"
        self.project = tmp_path / "proj"
        (self.project / "0_KeyContext").mkdir(parents=True)
        add_project(self.project, org_id="acme")
        self.install("chat", provides=["notification", "conversations"])
        self.configure()
        self.reply([_thread()], cursor="bookmark-one")

    def install(self, name: str, *, provides: list[str]) -> None:
        declared = {
            "token": setting("org", secret=True),
            **{key: setting("project") for key in ("channel", "plan", "record")},
        }
        fake_connector.install(self.home / ".doggies" / "connectors", name, declared, provides=provides)

    def configure(self, *, channel: str = "C1", token: str = "s3cret-token") -> None:
        org = org_storage_dir("acme") / "settings.json"
        org.parent.mkdir(parents=True, exist_ok=True)
        org.write_text(json.dumps({"connectors": {"chat": {"token": token}}}), encoding="utf-8")
        values = {"channel": channel, "plan": str(self.plan), "record": str(self.record)}
        mine = self.project / ".doggies" / "settings.json"
        mine.parent.mkdir(exist_ok=True)
        mine.write_text(json.dumps({"project": {"connectors": {"chat": values}}}), encoding="utf-8")

    def reply(self, rows: list[Any], *, cursor: Any = "bookmark", raw: str | None = None, **plan: Any) -> None:
        response = {
            "ok": True,
            "cursor": cursor,
            "threads": len(rows),
            "messages": sum(len(row["messages"]) for row in rows),
            "range": {"from": "2026-12-04", "to": "2026-12-11"},
            "message": BODY,  # connector が応答の短文に本文を写しても、記録に残さない
        }
        response.update(plan.pop("response", {}))
        text = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows) if raw is None else raw
        self.plan.write_text(json.dumps({"raw": text, "response": response, **plan}), encoding="utf-8")

    def fetch(self, name: str = "chat") -> tuple[int, dict[str, Any]]:
        result = CliRunner().invoke(
            cli, ["connector", "fetch", name, "--dir", str(self.project), "--json"], catch_exceptions=False
        )
        return result.exit_code, json.loads(result.stdout)["payload"]

    @property
    def base(self) -> Path:
        return self.project / ".doggies" / "connector" / "chat"

    def saved_cursor(self) -> str | None:
        path = self.base / "fetch.json"
        return json.loads(path.read_text(encoding="utf-8"))["cursor"] if path.exists() else None

    def requested(self) -> list[Any]:
        """これまでの要求の ``cursor``。"""
        if not self.record.exists():
            return []
        return [json.loads(line)["request"]["args"]["cursor"] for line in self.record.read_text().splitlines()]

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


# --- AC-1: 続きから取る ---


def test_second_fetch_continues_from_the_returned_cursor(chat):
    code, payload = chat.fetch()
    assert code == 0, payload
    assert (payload["threads"], payload["messages"]) == (1, 1)
    placed = Path(payload["path"])
    assert placed.parent.parent == chat.base / "fetched"
    assert [json.loads(line) for line in placed.read_text(encoding="utf-8").split("\n") if line] == [_thread()]
    chat.reply([_thread("t2")], cursor="bookmark-two")
    assert chat.fetch()[0] == 0
    assert chat.requested() == [None, "bookmark-one"]
    assert chat.saved_cursor() == "bookmark-two"
    assert len(list((chat.base / "fetched").iterdir())) == 2


def test_nothing_new_moves_the_cursor_without_placing_a_file(chat):
    chat.reply([], cursor="bookmark-later")
    code, payload = chat.fetch()
    assert code == 0 and payload["path"] is None and payload["threads"] == 0
    assert chat.saved_cursor() == "bookmark-later"
    assert not (chat.base / "fetched").exists()


def test_out_dir_is_empty_outside_the_project_and_removed(chat):
    chat.fetch()
    out_dir = Path(json.loads(chat.record.read_text())["request"]["args"]["out_dir"])
    assert not out_dir.is_relative_to(chat.project) and not out_dir.exists()


def test_leftovers_of_a_killed_fetch_are_removed_by_the_next_one(chat, tmp_path, monkeypatch):
    """強制終了で残った会話は消し、動いているかもしれない物・別の物・リンクの先には触らない（#164）。"""
    temp = tmp_path / "os-temp"
    temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    old = time.time() - connector_conversations.LEFTOVER_AFTER_S - 60

    def folder(name: str, *, aged: bool = True) -> Path:
        path = temp / name
        path.mkdir()
        (path / "threads.jsonl").write_text(BODY, encoding="utf-8")
        if aged:
            os.utime(path, (old, old))
        return path

    prefix = connector_conversations.OUT_DIR_PREFIX
    left, running, other = folder(f"{prefix}left"), folder(f"{prefix}running", aged=False), folder("other-tool")
    linked = temp / f"{prefix}linked"
    if os.name != "nt":
        linked.symlink_to(other, target_is_directory=True)
        os.utime(linked, (old, old), follow_symlinks=False)

    assert chat.fetch()[0] == 0
    assert not left.exists()
    assert (running / "threads.jsonl").exists() and (other / "threads.jsonl").exists()
    payload = chat.log()[1]["connector_fetch"][0]["payload"]
    assert (payload["leftovers_removed"], payload["leftovers_failed"]) == (1, 0)


def test_leftover_that_cannot_be_removed_is_counted_and_does_not_stop_the_fetch(chat, tmp_path, monkeypatch):
    temp = tmp_path / "os-temp"
    left = temp / f"{connector_conversations.OUT_DIR_PREFIX}left"
    left.mkdir(parents=True)
    os.utime(left, (0, 0))
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    rmtree = connector_conversations.shutil.rmtree

    def refuse(path: Any, *args: Any, **kwargs: Any) -> None:
        if Path(path) == left:
            raise PermissionError
        rmtree(path, *args, **kwargs)

    monkeypatch.setattr(connector_conversations.shutil, "rmtree", refuse)
    assert chat.fetch()[0] == 0
    payload = chat.log()[1]["connector_fetch"][0]["payload"]
    assert (payload["leftovers_removed"], payload["leftovers_failed"]) == (0, 1)


# --- AC-2: 形の違う結果 ---

_NO_TEXT = _thread()
del _NO_TEXT["messages"][0]["text"]


@pytest.mark.parametrize(
    "rows,raw",
    [
        ([_NO_TEXT], None),
        ([_thread()], "not json\n"),
        ([_thread()], json.dumps(_thread()) + "\n\n"),
        ([_thread(on="2026-13-40")], None),
        ([_thread(on="2026-12-10T09:00:00")], None),
        ([{**_thread(), "extra": 1}], None),
        ([_thread(), _thread()], None),  # 同じスレッドが 2 行
        ([_thread()], ""),  # 件数が応答と合わない
    ],
)
def test_malformed_threads_fail_and_keep_the_cursor(chat, rows, raw):
    assert chat.fetch()[0] == 0
    chat.reply(rows, cursor="bookmark-bad", raw=raw)
    code, payload = chat.fetch()
    assert code == 1 and payload["detail_code"] == "invalid_response"
    assert chat.saved_cursor() == "bookmark-one"
    assert len(list((chat.base / "fetched").iterdir())) == 1
    text, events = chat.log()
    (call,) = events["connector_call"]
    assert call["payload"]["ok"] is False and call["payload"]["cursor_updated"] is False
    assert BODY not in text and AUTHOR not in text


@pytest.mark.parametrize("content", [b"\xef\xbb\xbf", "utf-16-le", b"["])
def test_other_encodings_and_deep_nesting_are_invalid(tmp_path, content):
    line = json.dumps(_thread()).encode()
    raw = {"utf-16-le": json.dumps(_thread()).encode("utf-16-le"), b"[": b"[" * 200_000}.get(content)
    (tmp_path / "threads.jsonl").write_bytes(raw if raw is not None else content + line)
    with pytest.raises(connector_runtime.ConnectorCallError) as caught:
        connector_conversations._check_threads(tmp_path, 1, 1)
    assert caught.value.code == "invalid_response"


def test_unreadable_result_file_is_recorded_as_a_failure(chat, monkeypatch):
    def refuse(*_: Any) -> bytes:
        raise PermissionError("locked")

    monkeypatch.setattr(connector_conversations, "_check_threads", refuse)
    assert chat.fetch()[1]["detail_code"] == "invalid_response"
    assert chat.log()[1]["connector_call"][0]["payload"]["ok"] is False


@pytest.mark.parametrize(
    "response",
    [
        {"cursor": None},
        {"cursor": ""},
        {"cursor": "x\ud800"},
        {"threads": "1"},
        {"messages": True},
        {"threads": -1},
        {"range": None},
        {"range": {"from": "昨日", "to": "2026-12-11"}},
    ],
)
def test_malformed_response_is_invalid(chat, response):
    chat.reply([_thread()], response=response)
    code, payload = chat.fetch()
    assert code == 1 and payload["detail_code"] == "invalid_response"
    assert chat.saved_cursor() is None


def test_oversized_result_is_refused(chat, monkeypatch):
    monkeypatch.setattr(connector_conversations, "MAX_THREADS_BYTES", 10)
    assert chat.fetch()[1]["detail_code"] == "response_too_large"
    assert chat.saved_cursor() is None


# --- AC-3: 失敗したら同じところから ---


@pytest.mark.parametrize(
    "plan,code",
    [
        ({"response": {"ok": False, "error": {"code": "fetch_failed", "message": "ratelimited"}}}, "fetch_failed"),
        ({"exit": 3}, "crashed"),
        ({"sleep": 30}, "timeout"),
    ],
)
def test_failures_keep_the_cursor_and_the_next_fetch_reuses_it(chat, monkeypatch, plan, code):
    assert chat.fetch()[0] == 0
    chat.reply([_thread("t2")], cursor="bookmark-lost", **plan)
    with monkeypatch.context() as patched:
        if code == "timeout":
            patched.setitem(connector_runtime._TIMEOUTS, "fetch", 3.0)
        exit_code, payload = chat.fetch()
    assert exit_code == 1 and payload["detail_code"] == code
    assert chat.saved_cursor() == "bookmark-one"
    chat.reply([_thread("t2")], cursor="bookmark-two")
    assert chat.fetch()[0] == 0
    assert chat.requested() == [None, "bookmark-one", "bookmark-one"]


def test_result_is_taken_back_when_the_cursor_cannot_be_saved(chat, monkeypatch):
    real = connector_conversations.write_file

    def write(path: Path, content: bytes) -> None:
        if path.name == "fetch.json":
            raise PermissionError("denied")
        real(path, content)

    monkeypatch.setattr(connector_conversations, "write_file", write)
    assert chat.fetch()[1]["detail_code"] == "store_failed"
    assert chat.saved_cursor() is None and list((chat.base / "fetched").iterdir()) == []


def test_unusable_cursor_tells_how_to_start_over(chat):
    chat.fetch()
    chat.reply([], response={"ok": False, "error": {"code": "invalid_cursor", "message": "expired"}})
    code, payload = chat.fetch()
    assert code == 1 and payload["detail_code"] == "invalid_cursor"
    assert str(chat.base / "fetch.json") in payload["message"] and "抜ける" in payload["message"]


def test_failure_message_never_repeats_the_cursor(chat):
    chat.reply([_thread()], cursor="1733900000abc")
    chat.fetch()
    chat.reply([], response={"ok": False, "error": {"code": "invalid_cursor", "message": "1733900000abc"}})
    assert "1733900000abc" not in chat.fetch()[1]["message"]
    assert "1733900000abc" not in chat.log()[0]


def test_failure_code_of_another_type_is_an_invalid_response(chat):
    chat.reply([], response={"ok": False, "error": {"code": ["x"]}})
    assert chat.fetch()[1]["detail_code"] == "invalid_response"


def test_failure_message_keeps_only_a_reason_name(chat):
    for message, kept in ((f"{AUTHOR}: {BODY}", False), ("ratelimited", True)):
        chat.reply([], response={"ok": False, "error": {"code": "fetch_failed", "message": message}})
        shown = chat.fetch()[1]["message"]
        assert (message in shown) is kept
        logged = chat.log()[1]["connector_call"][0]["payload"]["message"]
        assert (logged == message) is kept
        assert kept or (AUTHOR not in shown + logged and BODY not in shown + logged)


# --- AC-4: 宛先が変わったら初回 ---


def test_changed_destination_starts_over_but_a_new_token_does_not(chat):
    chat.fetch()
    chat.configure(token="rotated-token")
    chat.fetch()
    chat.configure(token="rotated-token", channel="C2")
    assert chat.fetch()[1]["start"] == "connection_changed"
    assert chat.requested() == [None, "bookmark-one", None]
    assert chat.log()[1]["connector_fetch"][0]["payload"]["cursor"] == "connection_changed"
    state = (chat.base / "fetch.json").read_text(encoding="utf-8")
    assert "rotated-token" not in state


@pytest.mark.parametrize("content", ["{", "[" * 200_000, '{"cursor": "x\\ud800"}'])
def test_unreadable_state_starts_over_and_is_named(chat, content):
    chat.fetch()
    (chat.base / "fetch.json").write_text(content, encoding="utf-8")
    shown = CliRunner().invoke(cli, ["connector", "fetch", "chat", "--dir", str(chat.project)], catch_exceptions=False)
    assert shown.exit_code == 0 and "初回として取りました" in shown.output.replace("\n", "")
    assert chat.requested() == [None, None]
    assert chat.log()[1]["connector_fetch"][0]["payload"]["cursor"] == "unreadable"


# --- AC-5: 能力・設定が無い ---


def test_connector_without_the_capability_is_not_called(chat):
    chat.install("chat", provides=["notification"])
    code, payload = chat.fetch()
    assert code == 1 and payload["detail_code"] == "no_capability" and "conversations" in payload["message"]
    assert chat.requested() == []
    events = chat.log()[1]
    assert events["connector_fetch"][0]["payload"]["status"] == "no_capability"
    assert "connector_call" not in events


def test_missing_settings_and_unknown_names_are_not_called(chat):
    (chat.project / ".doggies" / "settings.json").unlink()
    code, payload = chat.fetch()
    assert code == 1 and payload["detail_code"] == "missing_settings"
    assert chat.fetch("nope")[1]["detail_code"] == "not_installed"
    assert chat.requested() == []


def test_fetch_is_refused_inside_the_cage(chat, monkeypatch):
    monkeypatch.setattr("doggies.services.confinement.is_confined", lambda: True)
    assert chat.fetch()[1]["detail_code"] == "confined"
    assert chat.requested() == []


@pytest.mark.skipif(os.name == "nt", reason="symlink を作れる権限が要る")
def test_linked_place_is_refused_before_calling(chat, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (chat.project / ".doggies" / "connector").symlink_to(outside, target_is_directory=True)
    assert chat.fetch()[1]["detail_code"] == "unsafe_path"
    assert chat.requested() == [] and list(outside.iterdir()) == []


# --- AC-6: 記録 ---


def test_runlog_has_counts_and_range_but_no_content(chat):
    chat.fetch()
    text, events = chat.log()
    (call,) = events["connector_call"]
    assert call["stage"] == "connector"
    assert {
        key: call["payload"][key] for key in ("operation", "ok", "threads", "messages", "range", "cursor_updated")
    } == {
        "operation": "fetch",
        "ok": True,
        "threads": 1,
        "messages": 1,
        "range": {"from": "2026-12-04", "to": "2026-12-11"},
        "cursor_updated": True,
    }
    (before,) = events["connector_fetch"]
    assert before["payload"]["status"] == "ready" and before["payload"]["cursor"] == "first"
    for hidden in (BODY, AUTHOR, "見積もり.xlsx", "bookmark-one", "s3cret-token"):
        assert hidden not in text and json.dumps(hidden)[1:-1] not in text
