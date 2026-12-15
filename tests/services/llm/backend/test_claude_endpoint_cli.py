"""個人設定の base URL へ、実際の同梱 CLI が API キーだけを送ることを確かめる（#242 AC-10）。

ローカルの HTTP サーバーで受けるので、外部へは出ない。env は製品の経路（``_merge_env``）で組む。
"""

from __future__ import annotations

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from doggies.models.settings import Settings
from doggies.services.llm import claude_credentials, claude_endpoint
from doggies.services.llm.backend.claude import ClaudeBackend
from doggies.services.runlog import RunLog
from tests.services.llm.backend.test_claude_auth_retry_cli import _sse

pytestmark = pytest.mark.skipif(os.name == "nt", reason="同梱 CLI の起動を POSIX で確かめる")


@pytest.fixture
def gateway():
    seen: list[dict[str, str]] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            self.send_response(404)
            self.end_headers()

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if not self.path.startswith("/v1/messages") or "count_tokens" in self.path:
                self.send_response(404)
                self.end_headers()
                return
            seen.append({name.lower(): value for name, value in self.headers.items()})
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(_sse({"type": "text", "text": ""}, {"type": "text_delta", "text": "DONE"}, "end_turn"))

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", seen
    server.shutdown()


async def test_bundled_cli_sends_only_the_api_key_to_the_configured_base_url(tmp_path, gateway, monkeypatch):
    from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient, ResultMessage

    if claude_credentials.claude_cli() is None:
        pytest.skip("同梱 Claude CLI が無い環境")
    base, seen = gateway
    path = Settings.user_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"llm": {"claude_base_url": base}}), encoding="utf-8")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-gateway-probe")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "sk-ant-oat01-must-not-leave")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "bearer-must-not-leave")
    monkeypatch.delenv("ANTHROPIC_BASE_URL", raising=False)
    monkeypatch.setattr(claude_endpoint, "_recorded_runs", set())  # run_id は秒単位で、ほかのテストと重なる
    config = tmp_path / "config"
    work = tmp_path / "work"
    config.mkdir()
    work.mkdir()
    try:
        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="lead") as runlog:
            env = ClaudeBackend._merge_env(  # noqa: SLF001
                {
                    "CLAUDE_CONFIG_DIR": str(config),
                    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
                    "DISABLE_AUTOUPDATER": "1",
                    "CLAUDE_CODE_MAX_RETRIES": "0",
                }
            )
    finally:
        path.unlink(missing_ok=True)
    # host env の長命トークンと Bearer は残したまま CLI を起動する（SDK は os.environ の上に env を重ねる）。
    # 製品が空の値で上書きしているので、base URL へは出ていかない。
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "" and env["ANTHROPIC_AUTH_TOKEN"] == ""
    options = ClaudeAgentOptions(
        cwd=str(work), env=env, permission_mode="bypassPermissions", model="claude-sonnet-4-5", setting_sources=[]
    )

    async def message():
        yield {"type": "user", "message": {"role": "user", "content": "PING"}, "parent_tool_use_id": None}

    result = None
    async with ClaudeSDKClient(options) as client:
        await client.query(message())
        async for received in client.receive_response():
            if isinstance(received, ResultMessage):
                result = received
    assert result is not None and not result.is_error and result.result == "DONE"
    assert seen, "依頼が個人設定の base URL へ届いていない"
    for headers in seen:
        assert headers.get("x-api-key") == "sk-gateway-probe"
        assert "must-not-leave" not in json.dumps(headers)
    rows = [json.loads(line) for line in runlog.events_path.read_text(encoding="utf-8").splitlines()]
    resolved = [row["payload"] for row in rows if row["event"] == "claude_endpoint_resolved"]
    assert resolved and resolved[0]["base_url_host"] == "127.0.0.1"
