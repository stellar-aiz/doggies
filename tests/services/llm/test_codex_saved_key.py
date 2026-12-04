import click
import pytest
import sys
import uuid

from doggies.services import confinement
from doggies.services.llm import auth


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("DOGGIES_CODEX_USE_SAVED_API_KEY", raising=False)
    monkeypatch.delenv(confinement.IN_CONTAINER_ENV, raising=False)
    monkeypatch.setattr(auth, "claude_oauth_token_env", lambda: {})


def test_saved_key_requires_explicit_selection(monkeypatch):
    monkeypatch.setattr(auth, "lookup_doggies_keychain", lambda _: pytest.fail("unexpected credential read"))
    assert auth.codex_api_key_env() == {}


def test_existing_env_wins_without_read(monkeypatch):
    monkeypatch.setenv("DOGGIES_CODEX_USE_SAVED_API_KEY", "1")
    monkeypatch.setenv("OPENAI_API_KEY", "explicit-dummy")
    monkeypatch.setattr(auth, "lookup_doggies_keychain", lambda _: pytest.fail("unexpected credential read"))
    assert auth.codex_api_key_env() == {"OPENAI_API_KEY": "explicit-dummy"}


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_saved_key_reaches_codex_only(monkeypatch, platform):
    monkeypatch.setenv("DOGGIES_CODEX_USE_SAVED_API_KEY", "1")
    monkeypatch.setattr(auth.sys, "platform", platform)
    calls = []
    monkeypatch.setattr(auth, "lookup_doggies_keychain", lambda account: (calls.append(account) or "dummy-key", 0))
    claude = confinement.child_env({}, "claude")
    assert calls == []
    codex = confinement.child_env({}, "codex")
    assert calls == ["openai_api_key"]
    assert codex["OPENAI_API_KEY"] == "dummy-key"
    assert "OPENAI_API_KEY" not in claude
    assert "DOGGIES_CODEX_USE_SAVED_API_KEY" not in codex


@pytest.mark.parametrize(("result", "expected"), [(1168, "missing"), (44, "missing"), (5, "error"), (0, "invalid")])
def test_explicit_selection_fails_closed(monkeypatch, result, expected):
    monkeypatch.setenv("DOGGIES_CODEX_USE_SAVED_API_KEY", "1")
    monkeypatch.setattr(auth.sys, "platform", "win32")
    monkeypatch.setattr(auth, "lookup_doggies_keychain", lambda _: ("", result))
    with pytest.raises(click.ClickException, match=expected):
        auth.codex_api_key_env()


def test_confined_child_never_reads_saved_key(monkeypatch):
    monkeypatch.setenv("DOGGIES_CODEX_USE_SAVED_API_KEY", "1")
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    monkeypatch.setattr(auth, "lookup_doggies_keychain", lambda _: pytest.fail("unexpected credential read"))
    with pytest.raises(click.ClickException, match="unsupported"):
        auth.codex_api_key_env()


def test_resolution_log_has_no_key(monkeypatch):
    events = []

    class Log:
        def event_sync(self, event, **payload):
            events.append((event, payload))

    monkeypatch.setattr(auth, "current_runlog", lambda: Log())
    monkeypatch.setenv("OPENAI_API_KEY", "dummy-secret-value")
    auth.codex_api_key_env()
    assert events == [("codex_auth_resolved", {"source": "env"})]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Credential Manager required")
def test_windows_credential_store_with_isolated_account(monkeypatch):
    import win32cred

    account = f"doggies-test-{uuid.uuid4().hex}"
    target = f"{account}.doggies"
    win32cred.CredWrite(
        {
            "Type": win32cred.CRED_TYPE_GENERIC,
            "TargetName": target,
            "CredentialBlob": "dummy-key",
            "Persist": win32cred.CRED_PERSIST_SESSION,
            "UserName": account,
        },
        0,
    )
    try:
        assert auth.lookup_doggies_keychain(account) == ("dummy-key", 0)
        lookup = auth.lookup_doggies_keychain
        monkeypatch.setenv("DOGGIES_CODEX_USE_SAVED_API_KEY", "1")
        monkeypatch.setattr(auth, "lookup_doggies_keychain", lambda _: lookup(account))
        assert confinement.child_env({}, "codex")["OPENAI_API_KEY"] == "dummy-key"
    finally:
        win32cred.CredDelete(target, win32cred.CRED_TYPE_GENERIC, 0)
