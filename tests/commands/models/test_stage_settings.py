"""個人の指定、隔離した実行、モデル一覧が同じ値を使うことを確かめる。"""

import json
from dataclasses import replace
from pathlib import Path
from doggies.services.llm.backend.claude import ClaudeBackend, TurnErrorResult

import pytest

from doggies.commands.models.list import collect_model_entries, stages
from doggies.commands.project_settings import SettingsKeyError, set_value
from doggies.models.settings import Settings
from doggies.services import confinement
from doggies.services.llm import factory, model_settings
from doggies.services.runlog import RunLog
from tests.services.llm.backend.test_claude import _CtxStub, _result_client
from tests.services.llm.backend.test_codex import _StubContext, _fake_codex_class

KEY = "llm.stage_models.claude.husky-chat"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(factory, "_logged_stages", set())
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    set_value(tmp_path, KEY, "sonnet")
    set_value(tmp_path, "llm.stage_models.codex.husky-chat", "gpt-6-luna")


@pytest.mark.asyncio
@pytest.mark.parametrize("resume", [None, "old"])
async def test_start_and_resume(monkeypatch, resume):
    import openai_codex

    spec = stages()["husky-chat"]
    for backend, expected in [("claude", "sonnet"), ("codex", "gpt-6-luna")]:
        entries = collect_model_entries(backend=backend)
        assert [(e["dog"], e["stage"], e["model"]) for e in entries if e["source"] == "user"] == [
            ("husky", "chat", expected)
        ]
    ctx = _CtxStub(model=None)
    if resume:
        monkeypatch.setattr(ctx, "extra_args", lambda: {"resume": resume})
    claude = factory.resolve(spec, ctx=ctx, backend_name="claude")
    assert isinstance(claude, ClaudeBackend)
    opts = claude._build_options()
    assert opts.model == "sonnet"
    captured = {}
    sdk = _fake_codex_class((), captured)

    async def reopen(self, *args, **kwargs):
        captured["resume"] = True
        return await self.thread_start(**kwargs)

    monkeypatch.setattr(sdk, "thread_resume", reopen, raising=False)
    monkeypatch.setattr(openai_codex, "AsyncCodex", sdk)
    ctx2 = _StubContext(_model="", _extra={"resume": resume})
    async with factory.resolve(spec, ctx=ctx2, backend_name="codex"):
        assert captured["thread_start"]["model"] == "gpt-6-luna"
        assert bool(captured.get("resume")) == bool(resume)
    print("AC-3", resume, opts.model, captured["thread_start"]["model"])


def test_reset_and_log(tmp_path):
    spec = stages()["husky-chat"]
    for source, expected in [("user", "sonnet"), ("frontmatter", "new-default")]:
        with RunLog(cwd=tmp_path, dog="husky", run_kind="chat") as log:
            be = factory.resolve(spec, ctx=_CtxStub(model=None), backend_name="claude")
            assert isinstance(be, ClaudeBackend)
            assert be._build_options().model == expected
            rows = [json.loads(line) for line in log.events_path.read_text(encoding="utf-8").splitlines()]
            event = next(row for row in rows if row["event"] == "llm_backend_resolved")
            assert event["payload"]["model_source"] == source
            print("AC-5/6", event["stage"], event["payload"])
        set_value(tmp_path, KEY, "")
        assert Settings.load_user().llm.stage_models == {"codex.husky-chat": "gpt-6-luna"}
        spec = replace(spec, models=replace(spec.models, claude="new-default"))


def test_handoff(monkeypatch, tmp_path):
    with pytest.raises(SettingsKeyError):
        set_value(tmp_path, KEY, "opus", layer="project")
    with pytest.raises(SettingsKeyError):
        set_value(tmp_path, KEY, "--flag")
    env = model_settings.child_models("claude")
    assert list(env.values()) == ['{"husky-chat": "sonnet"}']
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(confinement, "is_confined", lambda: True)
    monkeypatch.setattr(Settings, "load_user", lambda: pytest.fail("隔離した子からの読み取り"))
    assert model_settings.overrides("claude") == {"husky-chat": "sonnet"}


@pytest.mark.asyncio
async def test_rejected_model():
    be = factory.resolve(
        replace(stages()["husky-chat"], requires_response_stream=False), ctx=_CtxStub(model=None), backend_name="claude"
    )
    assert isinstance(be, ClaudeBackend)
    be._client = _result_client(is_error=True, result="model not found")
    with pytest.raises(TurnErrorResult) as caught:
        await be._collect_result()
    assert all(t in str(caught.value) for t in ["husky-chat", "sonnet", "claude", "Doggies に任せる"])
    print("AC-8", caught.value)


@pytest.mark.parametrize(
    ("user", "runtime", "expected", "source"),
    [(None, None, "opus", "frontmatter"), ("opus", None, "opus", "user"), ("sonnet", "haiku", "haiku", "runtime")],
)
def test_selection_precedence(user, runtime, expected, source):
    spec = stages()["husky-chat"]
    selection = model_settings.resolve_model(spec, "claude", user=user, runtime=runtime)
    assert (selection.default_model, selection.model, selection.source) == ("opus", expected, source)
    unsupported = replace(spec, models=replace(spec.models, claude=None))
    assert model_settings.resolve_model(unsupported, "claude", user=user, runtime=runtime).model is None


def test_factory_keeps_declaration_and_samples_hint_once(tmp_path, monkeypatch):
    from unittest.mock import Mock

    spec = stages()["husky-chat"]
    ctx = _CtxStub()
    hint = Mock(side_effect=["haiku", "other"])
    monkeypatch.setattr(ctx, "model_hint", hint)
    with RunLog(cwd=tmp_path, dog="husky", run_kind="chat") as log:
        backend = factory.resolve(spec, ctx=ctx, backend_name="claude")
        assert isinstance(backend, ClaudeBackend)
        assert backend._spec is spec
        assert backend._build_options().model == "haiku"
        rows = [json.loads(line) for line in log.events_path.read_text(encoding="utf-8").splitlines()]
        payload = next(row["payload"] for row in rows if row["event"] == "llm_backend_resolved")
        assert (payload["model"], payload["model_source"]) == ("haiku", "runtime")
    hint.assert_called_once_with()
