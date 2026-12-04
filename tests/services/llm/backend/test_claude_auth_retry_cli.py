"""Claude の再開方法を実際の同梱 CLI で確かめる（#2876 AC-5）。ダミーの通常ログインとローカル API で、外部へは出ない。

ツール実行後の次の推論要求が認証エラー → 写しを配り直す → 同じ接続へ空の入力 → 続きが成功する。
元の依頼は送り直さず（CLI は空の入力を ``(no content)`` にする）、ツールは 1 回しか走らない。
backend の配線（待機・回数・停止）は ``test_claude.py`` の ``auth_retry`` 群が持つ。
"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from doggies.services.llm import claude_credentials

pytestmark = pytest.mark.skipif(os.name == "nt", reason="同梱 CLI の bash ツールを使う（POSIX）")


def _copy(label: str) -> str:
    """host が配る写し（refresh token なし）。"""
    oauth = {
        "accessToken": f"access-{label}",
        "expiresAt": (time.time() + 3600) * 1000,
        "scopes": ["user:inference", "user:profile"],
        "subscriptionType": "pro",
    }
    return json.dumps({"claudeAiOauth": oauth})


def _sse(block_start: dict, delta: dict, stop: str) -> bytes:
    message = {
        "id": "msg_" + uuid.uuid4().hex,
        "type": "message",
        "role": "assistant",
        "model": "claude-probe",
        "content": [],
        "stop_reason": None,
        "stop_sequence": None,
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }
    events = [
        ("message_start", {"type": "message_start", "message": message}),
        ("content_block_start", {"type": "content_block_start", "index": 0, "content_block": block_start}),
        ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": delta}),
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
        (
            "message_delta",
            {
                "type": "message_delta",
                "delta": {"stop_reason": stop, "stop_sequence": None},
                "usage": {"output_tokens": 1},
            },
        ),
        ("message_stop", {"type": "message_stop"}),
    ]
    return "".join(f"event: {name}\ndata: {json.dumps(data)}\n\n" for name, data in events).encode()


def _user_turns(body: dict) -> tuple[list[str], bool]:
    """要求に載った利用者の発言（system reminder を除く）と、ツール結果の有無。"""
    users, has_result = [], False
    for message in body.get("messages", []):
        if message.get("role") != "user":
            continue
        content = message.get("content")
        for block in [{"type": "text", "text": content}] if isinstance(content, str) else content or []:
            if block.get("type") == "text" and not block.get("text", "").startswith("<"):
                users.append(block["text"])
            has_result = has_result or block.get("type") == "tool_result"
    return users, has_result


@pytest.fixture
def dummy_api():
    """最初の要求には Bash のツール呼び出しを返し、ツール結果を含む要求は token ``A`` なら 401 にする。"""
    seen: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            self.send_response(404)
            self.end_headers()

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            if not self.path.startswith("/v1/messages") or "count_tokens" in self.path:
                self.send_response(404)
                self.end_headers()
                return
            auth = self.headers.get("Authorization", "")
            label = auth.split("access-")[-1] if "access-" in auth else "?"
            users, has_result = _user_turns(body)
            seen.append({"label": label, "users": users, "has_result": has_result})
            if has_result and label == "A":
                self.send_response(401)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                error = {
                    "type": "error",
                    "error": {"type": "authentication_error", "message": "OAuth token has expired."},
                }
                self.wfile.write(json.dumps(error).encode())
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            if body.get("tools") and not has_result and "ORIGINAL_REQUEST" in users:
                command = json.dumps({"command": "echo ran >> counter.txt", "description": "probe"})
                tool = {"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {}}
                self.wfile.write(_sse(tool, {"type": "input_json_delta", "partial_json": command}, "tool_use"))
            else:
                self.wfile.write(_sse({"type": "text", "text": ""}, {"type": "text_delta", "text": "DONE"}, "end_turn"))

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}", seen
    server.shutdown()


async def test_bundled_cli_resumes_from_history_with_the_redelivered_login(tmp_path, dummy_api):
    from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient, ResultMessage

    if claude_credentials.claude_cli() is None:
        pytest.skip("同梱 Claude CLI が無い環境")
    base, seen = dummy_api
    config = tmp_path / "config"
    work = tmp_path / "work"
    config.mkdir()
    work.mkdir()
    (config / claude_credentials.FILENAME).write_text(_copy("A"), encoding="utf-8")
    env = {
        "CLAUDE_CONFIG_DIR": str(config),
        "ANTHROPIC_BASE_URL": base,
        "ANTHROPIC_API_KEY": "",
        "CLAUDE_CODE_OAUTH_TOKEN": "",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "DISABLE_AUTOUPDATER": "1",
        "CLAUDE_CODE_MAX_RETRIES": "0",
    }
    options = ClaudeAgentOptions(
        cwd=str(work), env=env, permission_mode="bypassPermissions", model="claude-sonnet-4-5", setting_sources=[]
    )

    async def ask(client, text: str) -> ResultMessage:
        async def message():
            yield {"type": "user", "message": {"role": "user", "content": text}, "parent_tool_use_id": None}

        await client.query(message())
        async for received in client.receive_response():
            if isinstance(received, ResultMessage):
                return received
        raise AssertionError("ResultMessage が届かない")

    async with ClaudeSDKClient(options) as client:
        first = await ask(client, "ORIGINAL_REQUEST")
        assert first.is_error and "401" in (first.result or "")
        assert (work / "counter.txt").read_text().count("ran") == 1
        (config / claude_credentials.FILENAME).write_text(_copy("B"), encoding="utf-8")  # host が配り直した
        second = await ask(client, "")
    assert not second.is_error and second.result == "DONE"
    assert (work / "counter.txt").read_text().count("ran") == 1  # ツールを再実行しない
    assert seen[-1] == {"label": "B", "users": ["ORIGINAL_REQUEST", "(no content)"], "has_result": True}
    assert all(row["users"][0] == "ORIGINAL_REQUEST" and row["users"].count("ORIGINAL_REQUEST") == 1 for row in seen)
    assert Path(config / claude_credentials.FILENAME).exists()
