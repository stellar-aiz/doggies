"""API key は app-server のメモリ内で選択し、保存済み OAuth を置換しない。"""

import os
from types import SimpleNamespace

import pytest

from doggies.services.llm.backend import BackendFailure, TurnAuthenticationRequired
from doggies.services.llm.backend.codex import CodexBackend, _new_codex_client
from doggies.services.llm.ports import ExternalTool
from tests.services.llm.backend.test_codex import _FakeRunLog, _StubContext, _spec

#: 起動時に切る Codex の機能（#3325）。どの分岐でも渡る。
_FEATURES_OFF = ("features.plugins=false", "features.remote_plugin=false")
#: 専用 CODEX_HOME を使う（読むだけではない）道具。
_TOOL = ExternalTool(name="x", command="x", args=(), cwd=".", enabled_tools=("t",))


@pytest.mark.parametrize(
    ("api_key", "turn_env", "scoped", "expected"),
    [
        # 鍵も env も無い（以前は設定なしで AsyncCodex() を返していた分岐）
        (None, {}, False, _FEATURES_OFF),
        # env か鍵がある（config_overrides を渡す分岐）
        (None, {"DOGGIES_BIN": "/x/doggies"}, False, _FEATURES_OFF),
        ("dummy-secret", {}, False, _FEATURES_OFF + ('cli_auth_credentials_store="ephemeral"',)),
        # 専用 CODEX_HOME（MCP を絞る分岐）
        (None, {}, True, _FEATURES_OFF),
        ("dummy-secret", {}, True, _FEATURES_OFF + ('cli_auth_credentials_store="ephemeral"',)),
    ],
)
def test_every_branch_launches_with_plugins_off(monkeypatch, tmp_path, api_key, turn_env, scoped, expected):
    """#3325 AC-3: どの分岐でもプラグインの機能を切って起動し、切った名前を RunLog に残す。"""
    import openai_codex

    import doggies.services.runlog as runlog_mod

    runlog = _FakeRunLog()
    monkeypatch.setattr(runlog_mod, "current_runlog", lambda: runlog)
    if api_key:
        monkeypatch.setenv("OPENAI_API_KEY", api_key)
    else:
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setattr(openai_codex, "AsyncCodex", lambda **kwargs: kwargs["config"])
    ctx = SimpleNamespace(external_tool=lambda: _TOOL if scoped else None, env=lambda: dict(turn_env))
    config, _ = _new_codex_client(ctx, "test")
    assert config.config_overrides == expected
    (event,) = [event for event in runlog.events if event["name"] == "codex_features_disabled"]
    assert event["stage"] == "test"
    assert event["features"] == ["plugins", "remote_plugin"]


@pytest.mark.parametrize("resume", [False, True])
@pytest.mark.asyncio
async def test_api_key_login_precedes_new_and_resumed_thread(monkeypatch, resume):
    import openai_codex

    calls = []
    monkeypatch.setenv("OPENAI_API_KEY", "dummy-secret")

    class Client:
        def __init__(self, config):
            assert config.config_overrides == _FEATURES_OFF + ('cli_auth_credentials_store="ephemeral"',)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            calls.append("closed")

        async def login_api_key(self, value):
            assert value == "dummy-secret"
            calls.append("login")

        async def account(self):
            calls.append("account")
            return SimpleNamespace(account=SimpleNamespace(root=SimpleNamespace(type="apiKey")))

        async def thread_start(self, **_kwargs):
            calls.append("start")
            return SimpleNamespace(id="thread-test")

        async def thread_resume(self, _id, **_kwargs):
            calls.append("resume")
            return SimpleNamespace(id="thread-test")

    monkeypatch.setattr(openai_codex, "AsyncCodex", Client)
    backend = CodexBackend(
        spec=_spec(requires_persistent_conversation=resume),
        ctx=_StubContext(_extra={"resume": "thread-test"} if resume else {}),
    )
    async with backend:
        pass
    assert calls == ["login", "account", "resume" if resume else "start", "closed"]


@pytest.mark.parametrize("failure", ["login", "wrong_account"])
@pytest.mark.asyncio
async def test_api_key_registration_failure_closes_connection_without_leaking_value(monkeypatch, failure):
    import openai_codex

    monkeypatch.setenv("OPENAI_API_KEY", "dummy-secret")
    closed = []

    class Client:
        def __init__(self, **_):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            closed.append(True)

        async def login_api_key(self, _value):
            if failure == "login":
                raise ValueError("dummy-secret")

        async def account(self):
            return SimpleNamespace(account=SimpleNamespace(root=SimpleNamespace(type="chatgpt")))

    monkeypatch.setattr(openai_codex, "AsyncCodex", Client)
    with pytest.raises(BackendFailure) as caught:
        async with CodexBackend(spec=_spec(), ctx=_StubContext()):
            pytest.fail("認証登録失敗なら開始しない")
    assert "dummy-secret" not in str(caught.value)
    assert caught.value.phase == "api_key_login"
    assert closed == [True]


def test_scoped_mcp_uses_ephemeral_store_with_api_key(monkeypatch, tmp_path):
    import openai_codex

    monkeypatch.setenv("OPENAI_API_KEY", "dummy-secret")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setattr(openai_codex, "AsyncCodex", lambda **kwargs: kwargs["config"])
    ctx = SimpleNamespace(external_tool=lambda: _TOOL, env=dict)
    config, _ = _new_codex_client(ctx, "test")
    assert config.config_overrides == _FEATURES_OFF + ('cli_auth_credentials_store="ephemeral"',)
    assert config.env["OPENAI_API_KEY"] == "dummy-secret"
    assert not (tmp_path / "doggies-scoped-mcp" / "auth.json").exists()


def test_scoped_mcp_keeps_its_codex_home_over_the_turn_env(monkeypatch, tmp_path):
    """``ctx.env()`` が ``dict(os.environ)`` を返す犬でも、専用 ``CODEX_HOME`` は戻らない（#2933 の意思決定 6）。"""
    import openai_codex

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setattr(openai_codex, "AsyncCodex", lambda **kwargs: kwargs["config"])
    turn_env = {**os.environ, "DOGGIES_BIN": "/x/doggies"}
    ctx = SimpleNamespace(external_tool=lambda: _TOOL, env=lambda: turn_env)
    config, _ = _new_codex_client(ctx, "test")
    assert config.env["CODEX_HOME"] == str(tmp_path / "doggies-scoped-mcp")
    assert config.env["DOGGIES_BIN"] == "/x/doggies"


def test_invalid_key_has_actionable_secret_free_error(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "dummy-secret")
    backend = CodexBackend(spec=_spec(), ctx=_StubContext())
    result = backend._augment_turn_error(ValueError("401 invalid dummy-secret"), model=None)
    assert isinstance(result, TurnAuthenticationRequired)
    assert "OpenAI API Key" in str(result)
    assert "dummy-secret" not in str(result)


@pytest.mark.asyncio
async def test_failed_turn_notification_is_auth_error_without_secret_traceback(monkeypatch):
    import traceback
    from openai_codex.generated.v2_all import TurnStatus
    from tests.services.llm.backend.test_codex import _DoneTurn

    monkeypatch.setenv("OPENAI_API_KEY", "dummy-secret")

    async def turn(*_args, **_kwargs):
        return _DoneTurn(SimpleNamespace(status=TurnStatus.failed, error=SimpleNamespace(message="401 dummy-secret")))

    backend = CodexBackend(spec=_spec(), ctx=_StubContext())
    backend._thread = SimpleNamespace(turn=turn)
    with pytest.raises(TurnAuthenticationRequired) as caught:
        await backend.turn("test")
    assert "dummy-secret" not in "".join(traceback.format_exception(caught.value))
    assert "OpenAI API Key" in str(caught.value)


def test_environment_free_policy_applies_to_each_model_turn():
    from doggies.services.llm.backend.codex import _environment_free_config

    calls = []

    def request(method, params=None, **kwargs):
        calls.append((method, params, kwargs))

    sync = SimpleNamespace(request=request, _runtime_version="0.160.0")
    codex = SimpleNamespace(_client=SimpleNamespace(_sync=sync))
    ctx = SimpleNamespace(without_execution_environment=lambda: True)
    config = _environment_free_config(codex, ctx)
    assert config is not None and config["features"]["multi_agent"] is False
    sync.request("thread/start", {"model": "test"}, response_model=dict)
    sync.request("thread/resume", {"threadId": "saved"})
    sync.request("turn/start", {"threadId": "saved", "input": []}, response_model=dict)
    assert calls == [
        ("thread/start", {"model": "test", "environments": []}, {"response_model": dict}),
        ("thread/resume", {"threadId": "saved"}, {}),
        ("turn/start", {"threadId": "saved", "input": [], "environments": []}, {"response_model": dict}),
    ]


def test_environment_free_policy_rejects_an_older_runtime():
    from doggies.services.llm.backend.codex import _environment_free_config

    sync = SimpleNamespace(request=lambda *_: None, _runtime_version="0.159.0")
    codex = SimpleNamespace(_client=SimpleNamespace(_sync=sync))
    ctx = SimpleNamespace(without_execution_environment=lambda: True)
    with pytest.raises(BackendFailure, match="does not support environment-free turns"):
        _environment_free_config(codex, ctx)
