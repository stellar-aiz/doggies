"""公開 Slack connector との結合試験（#2495 PR3。AC-6・AC-7・AC-10）。

``DOGGIES_SLACK_CONNECTOR_DIR`` に stellar-aiz/doggies-slack-connector の checkout（git repo）を指したときだけ走る
（本体の CI は外部 repo を取りに行かない）。``doggies connector add`` で本物の導入経路を通し、Slack Web API の
代わりに loopback の偽サーバを立て、旧設定（入れ直していない Slack の設定）のまま shepherd の通知の操作を流す。
実サービスへは接続しない。
"""

from __future__ import annotations

import json
import os
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, cast

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.services import connector_runtime
from doggies.services.notifications import Block, Card
from doggies.services.notifications.resolve import resolve_notifications
from doggies.services.project_registry import add_project, org_storage_dir
from doggies.services.runlog import RunLog

CHECKOUT = os.environ.get("DOGGIES_SLACK_CONNECTOR_DIR", "")
pytestmark = pytest.mark.skipif(not CHECKOUT, reason="DOGGIES_SLACK_CONNECTOR_DIR が無い（公開 connector の checkout）")


class _FakeSlack(BaseHTTPRequestHandler):
    calls: list[tuple[str, dict[str, str], str]] = []

    def do_POST(self) -> None:  # noqa: N802
        body = self.rfile.read(int(self.headers["Content-Length"]))
        method = self.path.rsplit("/", 1)[1]
        if method == "upload":
            self.calls.append(("<upload>", {"bytes": str(len(body))}, ""))
            self._reply(b"OK")
            return
        form = dict(urllib.parse.parse_qsl(body.decode()))
        self.calls.append((method, form, self.headers.get("Authorization", "")))
        port = cast(HTTPServer, self.server).server_port
        result: dict[str, Any] = {"ok": True, "ts": f"{len(self.calls)}.0"}
        if method == "files.getUploadURLExternal":
            result = {"ok": True, "upload_url": f"http://127.0.0.1:{port}/upload", "file_id": "F1"}
        elif method == "auth.test":
            result = {"ok": True, "user": "doggies", "team": "acme"}
        elif method == "conversations.info":
            result = {"ok": True, "channel": {"name": "general", "is_member": True}}
        self._reply(json.dumps(result).encode())

    def _reply(self, body: bytes) -> None:
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: Any) -> None:
        pass


@pytest.fixture
def slack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr("doggies.services.notifications.resolve.confinement.is_confined", lambda: False)
    monkeypatch.setattr("doggies.services.confinement.is_confined", lambda: False)
    server = HTTPServer(("127.0.0.1", 0), _FakeSlack)
    _FakeSlack.calls = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("DOGGIES_SLACK_API_BASE", f"http://127.0.0.1:{server.server_port}/api/")
    allow = (*connector_runtime.ENV_ALLOWLIST, "DOGGIES_SLACK_API_BASE")  # 偽サーバの場所だけ足す
    monkeypatch.setattr(connector_runtime, "ENV_ALLOWLIST", allow)
    yield home
    server.shutdown()


def _old_settings(tmp_path: Path) -> Path:
    project = tmp_path / "proj"
    (project / "0_KeyContext").mkdir(parents=True)
    add_project(project, org_id="acme")
    org = org_storage_dir("acme") / "settings.json"
    org.parent.mkdir(parents=True, exist_ok=True)
    org.write_text(json.dumps({"env": {"SLACK_BOT_USER_OAUTH_TOKEN": "xoxb-old"}}), encoding="utf-8")
    (project / ".doggies").mkdir()
    (project / ".doggies" / "settings.json").write_text(
        json.dumps({"project": {"slack": {"channel": {"id": "C-OLD"}}}}), encoding="utf-8"
    )
    return project


def test_published_connector_carries_shepherd_notifications_with_old_settings(slack, tmp_path):
    project = _old_settings(tmp_path)
    assert resolve_notifications(project) is None  # 入れるまでは送らない
    added = CliRunner().invoke(cli, ["connector", "add", CHECKOUT, "--json"], catch_exceptions=False)
    assert added.exit_code == 0, added.output

    blocks = (Block(kind="header", text="見出し"), Block(kind="section", label="論点", text="本文"))
    card = Card(blocks, fallback="要約")
    minutes = tmp_path / "minutes.md"
    minutes.write_text("議事録", encoding="utf-8")
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        sender = resolve_notifications(project)
        assert sender is not None
        parent = sender.post_card(card)
        sender.say(parent, card, broadcast=True)
        sender.update_card(parent, card)
        thread, error = sender.document(parent, card, minutes, "fallback")
        sender.delete(parent)
    assert error is None and thread

    methods = [c[0] for c in _FakeSlack.calls]
    assert methods == [
        "chat.postMessage",  # 初投稿
        "chat.postMessage",  # 返信（broadcast）
        "chat.update",
        "chat.postMessage",  # 議事録のカード（スレッドへ broadcast）
        "files.getUploadURLExternal",
        "<upload>",
        "files.completeUploadExternal",
        "chat.delete",
    ]
    first, reply = _FakeSlack.calls[0], _FakeSlack.calls[1]
    assert first[2] == "Bearer xoxb-old" and first[1]["channel"] == "C-OLD"  # 旧設定をそのまま使う
    assert (first[1]["username"], first[1]["icon_emoji"]) == ("Shepherd", ":shepherd:")
    assert json.loads(first[1]["blocks"])[0]["type"] == "header"
    assert (reply[1]["thread_ts"], reply[1]["reply_broadcast"]) == ("1.0", "true")
    assert _FakeSlack.calls[6][1]["thread_ts"] == "1.0"
    assert "xoxb-old" not in runlog.events_path.read_text()


def test_connector_test_command_against_published_connector(slack, tmp_path):
    project = _old_settings(tmp_path)
    CliRunner().invoke(cli, ["connector", "add", CHECKOUT, "--json"], catch_exceptions=False)
    for post, expected in ((False, ["auth.test", "conversations.info"]), (True, ["chat.postMessage"])):
        _FakeSlack.calls = []
        args = ["connector", "test", "slack", "--dir", str(project), *([] if post else ["--no-post"])]
        result = CliRunner().invoke(cli, args, catch_exceptions=False)
        assert result.exit_code == 0, result.output
        assert "#general" in result.output
        assert [c[0] for c in _FakeSlack.calls][-len(expected) :] == expected
