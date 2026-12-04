"""Codex provider の差し込み口（正本・写し・更新器）（#2831、契約は #2827 のコメント）。

見張り・配送・取り下げ・更新の回数は骨格の共通テスト（``test_auth_relay.py``）が持つ。
"""

from __future__ import annotations

import base64
import json
import threading
import time
from pathlib import Path

import pytest

from doggies.services import confinement
from doggies.services.llm import auth_relay
from doggies.services.llm import codex_credentials as cc


def _jwt(label: str, exp: float) -> str:
    def part(data: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()

    return part({"alg": "none"}) + "." + part({"exp": int(exp), "label": label}) + ".c2ln"


def _auth(label: str = "A", *, exp_in: float = 3600, refresh: str = "R1", **extra) -> str:
    token = _jwt(label, time.time() + exp_in)
    data = {
        "auth_mode": "chatgpt",
        "OPENAI_API_KEY": None,
        "tokens": {"id_token": token, "access_token": token, "refresh_token": refresh, "account_id": "acct"},
        "last_refresh": "2026-11-06T00:00:00Z",
        **extra,
    }
    return json.dumps(data)


def _label(path: Path) -> str:
    access = json.loads(path.read_text(encoding="utf-8"))["tokens"]["access_token"]
    payload = access.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["label"]


def test_projection_blanks_refresh_token_and_keeps_only_login_fields():
    projected, expiry = cc.access_projection(_auth(unknown_secret="x"))
    data = json.loads(projected)
    assert data["tokens"]["refresh_token"] == ""
    assert "R1" not in projected
    assert "unknown_secret" not in data
    assert set(data["tokens"]) == {"id_token", "access_token", "account_id", "refresh_token"}
    assert expiry > time.time()


@pytest.mark.parametrize(
    "raw",
    [json.dumps({"auth_mode": "apikey", "OPENAI_API_KEY": "sk"}), json.dumps({"OPENAI_API_KEY": "sk", "tokens": None})],
)
def test_projection_refuses_non_chatgpt_login(raw):
    with pytest.raises(cc.CredentialError, match="not_chatgpt_login"):
        cc.access_projection(raw)


@pytest.mark.parametrize("raw", ["{", json.dumps({"tokens": {"access_token": "not-a-jwt"}})])
def test_projection_classifies_broken_files_without_values(raw):
    with pytest.raises(cc.CredentialError, match="invalid_credentials"):
        cc.access_projection(raw)


def _store_reads(monkeypatch, contents: list[str]) -> list[str]:
    """正本の読みが ``contents`` を順に返す（最後の値を繰り返す）。読んだ内容を返り値に積む。"""
    monkeypatch.setattr(cc, "REREAD_INTERVAL", 0)
    reads: list[str] = []

    def read_once():
        raw = contents[min(len(reads), len(contents) - 1)]
        reads.append(raw)
        return raw

    monkeypatch.setattr(cc, "_read_once", read_once)
    return reads


@pytest.mark.parametrize("partial", ["", '{"auth_mode": "chat'])
def test_read_rereads_a_store_caught_mid_write(monkeypatch, partial):
    """#3552: CLI は auth.json を切り詰めてから書き直す。書きかけを読んだら読み直す。"""
    whole = _auth("B")
    reads = _store_reads(monkeypatch, [partial, partial, whole])
    assert cc.read_credentials() == whole
    assert len(reads) == 3


def test_read_leaves_a_broken_store_to_the_projection(monkeypatch):
    reads = _store_reads(monkeypatch, ["{"])
    raw = cc.read_credentials()
    assert len(reads) == cc.REREAD_LIMIT + 1
    with pytest.raises(cc.CredentialError, match="invalid_credentials"):
        cc.access_projection(raw or "")


def test_read_of_a_whole_store_does_not_reread(monkeypatch, tmp_path):
    whole = _auth("A")
    (tmp_path / cc.FILENAME).write_text(whole, encoding="utf-8")
    monkeypatch.setattr(confinement, "codex_home", lambda: tmp_path)
    monkeypatch.setattr(cc.time, "sleep", lambda _s: pytest.fail("読み直さない"))
    assert cc.read_credentials() == whole


def test_updater_env_points_at_the_host_login_without_api_keys(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    monkeypatch.setattr(confinement, "codex_home", lambda: tmp_path / ".codex")
    env = cc._updater_env(tmp_path)  # noqa: SLF001
    assert env["CODEX_HOME"] == str(tmp_path / ".codex")
    assert "OPENAI_API_KEY" not in env
    assert confinement.IN_CONTAINER_ENV not in env


@pytest.fixture
def local_auth_server():
    """OAuth 更新だけを受けるローカルサーバー。受けた refresh token の名前と回数を記録する。"""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    received: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):  # workspace の問い合わせ等。ダミーなので応じない
            self.send_response(404)
            self.end_headers()

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            if "oauth/token" not in self.path:
                self.send_response(404)
                self.end_headers()
                return
            received.append(body.get("refresh_token"))
            token = _jwt("B", time.time() + 3600)
            payload = json.dumps({"id_token": token, "access_token": token, "refresh_token": "R2"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(payload)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}", received
    server.shutdown()


def test_refresh_drives_the_bundled_app_server_and_confirms_the_save(tmp_path, monkeypatch, local_auth_server):
    """#2831 AC-6: 同梱 CLI の app-server が host の正本を更新し、保存を読み直しで確認する（外部通信なし）。"""
    if cc.bundled_cli() is None:
        pytest.skip("同梱 Codex CLI が無い環境")
    base, received = local_auth_server
    host = tmp_path / ".codex"
    host.mkdir()
    (host / cc.FILENAME).write_text(_auth("A", exp_in=60), encoding="utf-8")
    (host / "config.toml").write_text(f'chatgpt_base_url = "{base}/backend-api/"\n', encoding="utf-8")
    monkeypatch.setattr(confinement, "codex_home", lambda: host)
    monkeypatch.setenv("CODEX_REFRESH_TOKEN_URL_OVERRIDE", f"{base}/oauth/token")
    before = cc.access_projection(_auth("A", exp_in=60))[0]
    outcome = auth_relay.refresh(cc.PROVIDER, before, threading.Event())
    assert outcome == "saved"
    # ダミー環境では workspace の問い合わせが失敗し、CLI が更新をもう一度試みることがある。
    # 判定は回数ではなく、正本の refresh token で更新が始まり新しい世代が保存されたこと。
    assert received[0] == "R1"
    saved = json.loads((host / cc.FILENAME).read_text(encoding="utf-8"))
    assert saved["tokens"]["refresh_token"] not in ("R1", "")
    assert _label(host / cc.FILENAME) == "B"


def test_copy_is_recognised_by_blank_refresh_token():
    assert cc.is_copy(json.loads(cc.access_projection(_auth())[0]))
    assert not cc.is_copy(json.loads(_auth()))
    assert not cc.is_copy({"auth_mode": "apikey", "tokens": {"refresh_token": ""}})
