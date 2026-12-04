"""Codex の認証の配り直しを待つ再試行（#2876 AC-1〜5）。

再開は同じ thread で入力の無い turn。単体は CodexBackend の配線を、実 CLI は「依頼を送り直さず、
配り直された ``auth.json`` で続く」ことを同梱 CLI とローカルのダミー API で確かめる（外部通信なし）。
"""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from doggies.services.llm import auth_relay
from doggies.services.llm.backend import TurnAuthenticationRequired

pytestmark = pytest.mark.skipif(importlib.util.find_spec("openai_codex") is None, reason="openai_codex が無い")


def _completed(handle, status: str, *, unauthorized: bool = False):
    from openai_codex.generated.v2_all import TurnError, TurnStatus

    error = None
    if unauthorized:  # SDK の実物の型で渡す（#3496）
        error = TurnError.model_validate(
            {"message": "Your access token could not be refreshed.", "codexErrorInfo": "unauthorized"}
        )
    elif status == "failed":
        error = TurnError.model_validate({"message": "arbitrary provider failure"})
    turn = SimpleNamespace(
        id=handle.id,
        status=TurnStatus(status),
        error=error,
        started_at=None,
        completed_at=None,
        duration_ms=None,
    )
    return SimpleNamespace(method="turn/completed", payload=SimpleNamespace(thread_id="root", turn=turn))


class _Handle:
    thread_id = "root"

    def __init__(self, index: int, outcome: str) -> None:
        self.id = f"turn-{index}"
        self.outcome = outcome

    async def stream(self):
        from openai_codex.generated.v2_all import ThreadItem

        if self.outcome == "ok":
            item = ThreadItem.model_validate({"type": "agentMessage", "id": "m", "text": "OK", "phase": "final_answer"})
            yield SimpleNamespace(
                method="item/completed", payload=SimpleNamespace(thread_id="root", turn_id=self.id, item=item)
            )
            yield _completed(self, "completed")
        else:
            yield _completed(self, "failed", unauthorized=self.outcome == "unauthorized")

    async def interrupt(self):
        pass


class _Thread:
    """各 turn の入力を記録し、``outcomes`` の順に結果を返す。"""

    id = "root"

    def __init__(self, outcomes: list[str]) -> None:
        self.outcomes = outcomes
        self.inputs: list[object] = []

    async def turn(self, prompt, **_kwargs):
        self.inputs.append(prompt)
        index = len(self.inputs) - 1
        return _Handle(index, self.outcomes[min(index, len(self.outcomes) - 1)])


def _backend(monkeypatch, outcomes: list[str], *, enabled: bool = True):
    from doggies.services.llm.backend.codex import CodexBackend
    from tests.services.llm.backend.test_codex import _FakeRunLog, _spec, _StubContext

    import doggies.services.runlog as runlog_mod

    fake = _FakeRunLog()
    monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
    monkeypatch.setattr(auth_relay, "RETRY_WAIT_SECONDS", 0.001)
    monkeypatch.setattr(auth_relay, "retry_enabled", lambda provider: enabled)
    backend = CodexBackend(spec=_spec(), ctx=_StubContext())
    thread = _Thread(outcomes)
    backend._thread = thread
    return backend, thread, fake


def _retries(fake) -> list[tuple[str, int]]:
    return [(e["outcome"], e["attempt"]) for e in fake.events if e["name"] == auth_relay.RETRY_EVENT]


async def test_resumes_with_an_empty_turn_after_redelivery(monkeypatch):
    """AC-1/AC-3: 認証エラーの後は待ってから、入力の無い turn で続ける。成功したら以後は試さない。"""
    backend, thread, fake = _backend(monkeypatch, ["unauthorized", "ok"])
    result = await backend.turn("元の依頼")
    assert thread.inputs == ["元の依頼", []]  # 依頼を送り直さない
    assert result.text == "OK"
    assert _retries(fake) == [("waiting", 1), ("retrying", 1), ("recovered", 1)]
    assert all(e["provider"] == "codex" for e in fake.events if e["name"] == auth_relay.RETRY_EVENT)
    assert sum(e["name"] == "prompt_sent" for e in fake.events) == 1


async def test_gives_up_after_three_additional_attempts(monkeypatch):
    """AC-2: 追加 3 回（初回を含め 4 回）で打ち切り、認証エラーを返す。"""
    backend, thread, fake = _backend(monkeypatch, ["unauthorized"])
    with pytest.raises(TurnAuthenticationRequired, match="Codex の認証が必要です"):
        await backend.turn("元の依頼")
    assert thread.inputs == ["元の依頼", [], [], []]
    assert _retries(fake)[-1] == ("exhausted", 3)


async def test_other_errors_are_not_retried(monkeypatch):
    """AC-3: 再開した turn が別のエラーなら、既存のエラー処理へ戻す。"""
    from doggies.services.llm.backend import BackendFailure

    backend, thread, fake = _backend(monkeypatch, ["unauthorized", "failed"])
    with pytest.raises(BackendFailure):
        await backend.turn("元の依頼")
    assert thread.inputs == ["元の依頼", []]
    assert _retries(fake)[-1] == ("failed", 1)
    backend, thread, _ = _backend(monkeypatch, ["failed"])
    with pytest.raises(BackendFailure):
        await backend.turn("元の依頼")
    assert thread.inputs == ["元の依頼"]


async def test_routes_without_a_delivered_copy_are_not_retried(monkeypatch):
    """AC-6: API キー・非隔離など、写しを持たない経路は待たずに認証エラーで終わる。"""
    backend, thread, fake = _backend(monkeypatch, ["unauthorized", "ok"], enabled=False)
    with pytest.raises(TurnAuthenticationRequired):
        await backend.turn("元の依頼")
    assert thread.inputs == ["元の依頼"]
    assert _retries(fake) == []


async def test_stop_during_the_wait_ends_without_another_turn(monkeypatch):
    """AC-4: 待機中の停止は満了を待たずに終わり、続きの turn を送らない。"""
    backend, thread, fake = _backend(monkeypatch, ["unauthorized", "ok"])
    monkeypatch.setattr(auth_relay, "RETRY_WAIT_SECONDS", 30.0)
    task = asyncio.create_task(backend.turn("元の依頼"))
    for _ in range(200):
        if backend._auth_gate.waiting:
            break
        await asyncio.sleep(0.005)
    assert backend._auth_gate.waiting
    started = time.monotonic()
    await backend.interrupt()
    result = await asyncio.wait_for(task, 1)
    assert time.monotonic() - started < 1
    assert result.stopped
    assert thread.inputs == ["元の依頼"]
    assert _retries(fake)[-1] == ("stopped", 1)


async def test_cancel_during_the_wait_leaves_no_turn(monkeypatch):
    backend, thread, fake = _backend(monkeypatch, ["unauthorized", "ok"])
    monkeypatch.setattr(auth_relay, "RETRY_WAIT_SECONDS", 30.0)
    task = asyncio.create_task(backend.turn("元の依頼"))
    for _ in range(200):
        if backend._auth_gate.waiting:
            break
        await asyncio.sleep(0.005)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not backend._auth_gate.waiting
    assert thread.inputs == ["元の依頼"]
    assert _retries(fake)[-1] == ("cancelled", 1)


# ---------------------------------------------------------------------------
# 実際の同梱 CLI（AC-5）。ダミーの ChatGPT ログインとローカル API で、外部へは出ない
# ---------------------------------------------------------------------------


def _jwt(label: str) -> str:
    def part(data: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()

    claims = {
        "exp": int(time.time()) + 3600,
        "iat": int(time.time()),
        "probe_label": label,
        "email": "probe@example.invalid",
        "https://api.openai.com/auth": {
            "chatgpt_account_id": "acct",
            "chatgpt_plan_type": "plus",
            "chatgpt_user_id": "user",
        },
        "https://api.openai.com/profile": {"email": "probe@example.invalid"},
    }
    return part({"alg": "none", "typ": "JWT"}) + "." + part(claims) + ".c2ln"


def _copy(label: str) -> str:
    token = _jwt(label)
    tokens = {"id_token": token, "access_token": token, "refresh_token": "", "account_id": "acct"}  # 配送された写し
    data = {"auth_mode": "chatgpt", "OPENAI_API_KEY": None, "tokens": tokens, "last_refresh": "2026-11-07T00:00:00Z"}
    return json.dumps(data)


def _sse(item: dict, rid: str) -> bytes:
    usage = {
        "input_tokens": 1,
        "input_tokens_details": {"cached_tokens": 0},
        "output_tokens": 1,
        "output_tokens_details": {"reasoning_tokens": 0},
        "total_tokens": 2,
    }
    events = [
        ("response.created", {"type": "response.created", "response": {"id": rid}}),
        ("response.output_item.done", {"type": "response.output_item.done", "output_index": 0, "item": item}),
        ("response.completed", {"type": "response.completed", "response": {"id": rid, "usage": usage}}),
    ]
    return "".join(f"event: {name}\ndata: {json.dumps(data)}\n\n" for name, data in events).encode()


@pytest.fixture
def dummy_api():
    """最初の要求にはツール呼び出しを返し、ツール結果を含む要求は token ``A`` なら 401 にする。"""
    seen: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            self.send_response(404)
            self.end_headers()

        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if "responses" not in self.path:
                self.send_response(400 if "oauth" in self.path else 404)
                self.end_headers()
                return
            try:
                payload = self.headers.get("Authorization", "").split()[-1].split(".")[1]
                label = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["probe_label"]
            except (IndexError, ValueError, KeyError):
                label = "?:" + self.headers.get("Authorization", "")[:12]
            items = json.loads(body).get("input", [])
            users = [
                c.get("text", "")
                for i in items
                if i.get("role") == "user"
                for c in i.get("content") or []
                if not c.get("text", "").startswith("<")
            ]
            has_output = any(i.get("type") == "function_call_output" for i in items)
            seen.append({"label": label, "users": users, "has_output": has_output})
            if has_output and label == "A":
                self.send_response(401)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"error":{"message":"expired","code":"token_expired"}}')
                return
            if has_output:
                item = {
                    "type": "message",
                    "role": "assistant",
                    "id": "m",
                    "content": [{"type": "output_text", "text": "DONE"}],
                }
            else:
                args = json.dumps({"cmd": "echo ran >> counter.txt"})
                item = {
                    "type": "function_call",
                    "id": "fc",
                    "call_id": "call_1",
                    "name": "exec_command",
                    "arguments": args,
                }
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(_sse(item, "r"))

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}", seen
    server.shutdown()


@pytest.mark.skipif(os.name == "nt", reason="ツールの shell と redirect が違う（Windows 実機は #3062 の系統）")
async def test_bundled_cli_resumes_from_history_with_the_redelivered_login(tmp_path, dummy_api):
    """AC-5（Codex）: ツール実行後の次の要求が認証エラー → 写しを配り直す → 入力の無い turn で続く。

    利用者の発言は 1 回のまま（依頼を送り直さない）で、ツールは 1 回しか走らず、続きの要求は
    配り直した token ``B`` で送られる。
    """
    from openai_codex import AsyncCodex, CodexConfig
    from openai_codex._approval_mode import ApprovalMode
    from openai_codex._sandbox import Sandbox

    from doggies.services.llm import codex_credentials

    if codex_credentials.bundled_cli() is None:
        pytest.skip("同梱 Codex CLI が無い環境")
    base, seen = dummy_api
    home = tmp_path / "home"
    work = tmp_path / "work"
    home.mkdir()
    work.mkdir()
    (home / "auth.json").write_text(_copy("A"), encoding="utf-8")
    provider = (
        f'model_providers.probe={{name="probe",base_url="{base}/v1",wire_api="responses",'
        "requires_openai_auth=true,request_max_retries=0,stream_max_retries=0}"
    )
    overrides = (
        f'chatgpt_base_url="{base}/backend-api/"',
        "check_for_update_on_startup=false",
        "model_provider=probe",
        provider,
        "features.plugins=false",
        "analytics.enabled=false",
        'cli_auth_credentials_store="file"',
    )
    env = {
        "CODEX_HOME": str(home),
        "CODEX_REFRESH_TOKEN_URL_OVERRIDE": f"{base}/oauth/token",
        "OPENAI_API_KEY": "",
        "CODEX_API_KEY": "",
    }
    async with AsyncCodex(config=CodexConfig(env=env, config_overrides=overrides, cwd=str(work))) as codex:
        thread = await codex.thread_start(
            cwd=str(work), model="probe-model", sandbox=Sandbox.full_access, approval_mode=ApprovalMode.deny_all
        )
        with pytest.raises(RuntimeError, match="refresh"):  # 空の refresh token では更新できない
            await thread.run("ORIGINAL_REQUEST")
        assert (work / "counter.txt").read_text().count("ran") == 1
        (home / "auth.json").write_text(_copy("B"), encoding="utf-8")  # host が配り直した
        result = await thread.run([])
    assert result.final_response == "DONE"
    assert (work / "counter.txt").read_text().count("ran") == 1  # ツールを再実行しない
    assert all(row["users"] == ["ORIGINAL_REQUEST"] for row in seen)  # 依頼を送り直さず、発言も増えない
    assert seen[-1] == {"label": "B", "users": ["ORIGINAL_REQUEST"], "has_output": True}
    assert Path(home / "auth.json").exists()
