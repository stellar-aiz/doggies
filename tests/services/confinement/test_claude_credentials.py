"""Claude provider の差し込み口（正本・写し・更新器）を実資格情報なしで検証する（#2851）。

見張り・配送・取り下げ・更新の回数は骨格の共通テスト（``tests/services/llm/test_auth_relay.py``）が持つ。
"""

import dataclasses
import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from doggies.services.llm import auth_relay
from doggies.services.llm import claude_credentials as auth

pytestmark = pytest.mark.skipif(os.name == "nt", reason="macOS 認証配送の POSIX I/O 検証（#2851）")


def credentials(token="dummy-A", *, seconds=3600):
    return json.dumps(
        {
            "claudeAiOauth": {
                "accessToken": token,
                "refreshToken": "dummy-R",
                "expiresAt": (time.time() + seconds) * 1000,
                "scopes": ["user:inference"],
                "subscriptionType": "pro",
            },
            "otherSecret": "must-not-copy",
        }
    )


@pytest.fixture
def config(tmp_path):
    p = tmp_path / "config"
    p.mkdir()
    return p


def test_projection_removes_refresh_and_unknown_secrets():
    projected, expiry = auth.access_projection(credentials())
    assert "dummy-R" not in projected
    assert "must-not-copy" not in projected
    assert json.loads(projected)["claudeAiOauth"]["scopes"] == ["user:inference"]
    assert expiry > time.time()


@pytest.mark.parametrize("raw", ["{}", "null", "broken", '{"claudeAiOauth":{"accessToken":"x","expiresAt":NaN}}'])
def test_invalid_store_does_not_deliver(raw):
    with pytest.raises(auth.CredentialError, match="invalid_credentials"):
        auth.access_projection(raw)


def test_keychain_is_canonical_even_with_stale_file(tmp_path, monkeypatch):
    monkeypatch.setattr(auth.sys, "platform", "darwin")
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / auth.FILENAME).write_text(credentials("old"))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(auth.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess([], 0, credentials("new")))
    raw = auth.read_credentials()
    assert raw is not None
    assert json.loads(raw)["claudeAiOauth"]["accessToken"] == "new"


@pytest.mark.parametrize("code", [1, 36, 128])
def test_keychain_failure_is_not_no_login(code, monkeypatch):
    monkeypatch.setattr(auth.sys, "platform", "darwin")
    monkeypatch.setattr(auth.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess([], code, ""))
    with pytest.raises(auth.CredentialError, match="store_unavailable"):
        auth.read_credentials()


def test_updater_env_excludes_project_code_and_auth_overrides(tmp_path, monkeypatch):
    for key in ("NODE_OPTIONS", "CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY", "BASH_ENV"):
        monkeypatch.setenv(key, "must-not-inherit")
    env = auth.updater_env(tmp_path)
    assert "must-not-inherit" not in env.values()
    assert env["HOME"] == str(Path.home())


@pytest.mark.parametrize("name", ["ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"])
def test_explicit_auth_never_reads_or_refreshes_normal_login(config, monkeypatch, name):
    from doggies.services import confinement
    from doggies.services.confinement import seatbelt

    monkeypatch.setattr(confinement, "child_env", lambda *a: {name: "dummy-explicit"})
    monkeypatch.setattr(seatbelt, "_read_claude_credentials", lambda: pytest.fail("通常ログインを読んだ"))
    session = config.parent
    target = seatbelt.child_config_home(session)
    target.mkdir()
    (target / auth.FILENAME).write_text(credentials())
    env = seatbelt._confined_env(session)
    assert not (target / auth.FILENAME).exists()
    assert seatbelt._start_auth_relay(env, "claude") is None


async def test_worker_exit_stops_relay_before_removing_config(config):
    from doggies.services.confinement import seatbelt
    from doggies.services.confinement.session_tmp import SessionTmp
    from unittest.mock import AsyncMock, Mock

    profile = config.parent / "p.sb"
    profile.touch()
    relay = auth_relay.CredentialRelay(config, dataclasses.replace(auth.PROVIDER, read=credentials))
    relay.start()
    worker = seatbelt.SeatbeltWorker(
        name="dummy",
        proc=Mock(wait=AsyncMock(return_value=0)),
        profile_path=str(profile),
        session=SessionTmp(config.parent, config),
        relay=relay,
    )
    await worker.wait()
    assert relay.thread is not None and not relay.thread.is_alive()
    assert not config.exists()


def test_non_macos_never_probes_keychain(tmp_path, monkeypatch):
    monkeypatch.setattr(auth.sys, "platform", "linux")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(auth.subprocess, "run", lambda *a, **k: pytest.fail("Keychain は macOS 限定"))
    assert auth.read_credentials() is None


def test_updater_sends_initialize_only_and_no_project_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "claude_cli", lambda: "/dummy/claude")
    updater = auth.updater(tmp_path)
    assert updater is not None
    assert updater.argv[0] == "/dummy/claude" and "--safe-mode" in updater.argv
    assert json.loads(updater.requests)["request"]["subtype"] == "initialize"
    monkeypatch.setattr(auth, "claude_cli", lambda: None)
    assert auth.updater(tmp_path) is None


def test_copy_is_recognised_by_missing_refresh_token():
    assert auth.is_copy(json.loads(auth.access_projection(credentials())[0]))
    assert not auth.is_copy(json.loads(credentials()))
    assert not auth.is_copy({"claudeAiOauth": {"refreshToken": "x"}})
