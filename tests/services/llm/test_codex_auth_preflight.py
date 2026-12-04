"""Codex login state is checked before a confined request is sent."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from doggies.commands import doctor_env
from doggies.services import confinement
from doggies.services.llm import auth, factory
from doggies.services.llm.manifest import load_stage_manifest
from doggies.services.runlog import RunLog
from tests.services.llm.test_factory import _StubContext


@pytest.mark.parametrize(
    ("returncode", "message", "expected"),
    [(0, "Logged in", "authenticated"), (1, "Not logged in", "unauthenticated"), (2, "failed", "unknown")],
)
def test_bundled_cli_status_has_three_states(monkeypatch, returncode, message, expected):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(
        auth.importlib.util, "find_spec", lambda _: SimpleNamespace(origin="/bundled/codex_cli_bin/__init__.py")
    )
    calls = []

    def fake_run(argv, **kwargs):
        calls.append((argv, kwargs))
        return SimpleNamespace(returncode=returncode, stdout=message, stderr="")

    monkeypatch.setattr(auth.subprocess, "run", fake_run)
    status = auth.codex_auth_status()
    assert status.state == expected
    codex = Path("/bundled/codex_cli_bin/bin") / ("codex.exe" if os.name == "nt" else "codex")
    assert calls[0][0] == [str(codex), "login", "status"]
    assert calls[0][1]["timeout"] == 8


def test_api_key_presence_remains_unverified_without_cli_login(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-value")
    monkeypatch.setattr(
        auth.importlib.util,
        "find_spec",
        lambda _: SimpleNamespace(origin="/bundled/codex_cli_bin/__init__.py"),
    )
    monkeypatch.setattr(
        auth.subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(returncode=1, stdout="Not logged in", stderr=""),
    )
    status = auth.codex_auth_status()
    assert status == auth.CodexAuthStatus("unknown", "api_key_not_verified")
    assert "test-value" not in repr(status)


@pytest.mark.parametrize("state", ["unauthenticated", "unknown"])
def test_confined_factory_rejects_unverified_login_and_records_reason(tmp_path, monkeypatch, state):
    monkeypatch.setattr(confinement, "is_confined", lambda: True)
    monkeypatch.setattr(auth, "codex_auth_status", lambda: auth.CodexAuthStatus(state, "test_reason"))
    spec = load_stage_manifest("doberman-digest")
    with RunLog(cwd=tmp_path, dog="doberman", run_kind="digest") as log:
        with pytest.raises(factory.IncompatibleBackendError, match="Codex 認証"):
            factory.resolve(spec, ctx=_StubContext(), backend_name="codex")
    rows = [json.loads(line) for line in log.events_path.read_text(encoding="utf-8").splitlines()]
    event = next(row for row in rows if row["event"] == "codex_auth_preflight")
    assert event["payload"]["state"] == state
    assert event["payload"]["reason"] == "test_reason"
    assert "secret" not in event["payload"]


def test_doctor_uses_the_same_login_probe(monkeypatch):
    monkeypatch.setattr(auth, "codex_auth_status", lambda: auth.CodexAuthStatus("unknown", "timeout"))
    info = doctor_env._probe_codex()
    assert info["codex_auth_state"] == "unknown"
    assert info["codex_auth_reason"] == "timeout"
    assert info["codex_auth_ok"] is False


def test_api_key_never_reports_stored_subscription_as_authenticated(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "dummy")
    monkeypatch.setattr(auth.subprocess, "run", lambda *_a, **_k: pytest.fail("保存ログインを検査しない"))
    assert auth.codex_auth_status() == auth.CodexAuthStatus("unknown", "api_key_not_verified")


def test_factory_defers_api_key_validation_to_backend(monkeypatch):
    monkeypatch.setattr(confinement, "is_confined", lambda: True)
    monkeypatch.setenv("OPENAI_API_KEY", "dummy")
    sentinel = object()
    monkeypatch.setattr(factory, "_build_codex", lambda *_: sentinel)
    assert factory.resolve(load_stage_manifest("doberman-digest"), ctx=_StubContext(), backend_name="codex") is sentinel
