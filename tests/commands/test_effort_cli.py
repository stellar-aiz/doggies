"""Common ``--effort`` CLI and confined handoff contract (#2279)."""

from __future__ import annotations

from click.testing import CliRunner

from doggies.cli import cli
from doggies.domain.common.ports import current_effort_hint, set_effort_hint
from doggies.services import confinement


def test_husky_cli_sets_execution_effort(tmp_path, monkeypatch):
    captured: dict[str, str | None] = {}

    def fake_run_chat(*_args, **_kwargs):
        captured["effort"] = current_effort_hint()

    monkeypatch.setattr("doggies.commands.husky.chat.run_chat", fake_run_chat)
    try:
        result = CliRunner().invoke(cli, ["husky", "chat", str(tmp_path), "--effort", "low"])
    finally:
        set_effort_hint(None)

    assert result.exit_code == 0, result.output
    assert captured["effort"] == "low"


def test_invalid_effort_is_rejected_before_execution(tmp_path):
    result = CliRunner().invoke(cli, ["husky", "chat", str(tmp_path), "--effort", "xhigh"])

    assert result.exit_code == 2
    assert "Invalid value for '--effort'" in result.output


def test_every_llm_command_exposes_effort_option():
    missing: list[str] = []

    def walk(command, prefix=()):
        children = getattr(command, "commands", None)
        if children:
            for name, child in children.items():
                walk(child, (*prefix, name))
            return
        options = {option for param in command.params for option in getattr(param, "opts", ())}
        # fork-chat の --backend は分岐先の記録の Provider を決めるだけで、LLM を呼ばない（Issue #383）
        if (
            "--backend" in options
            and prefix
            not in {("models", "list"), ("models", "available"), ("husky", "fork-chat"), ("doberman", "fork-chat")}
            and "--effort" not in options
        ):
            missing.append(" ".join(prefix))

    walk(cli)
    assert missing == []


def test_confined_reexec_forwards_resolved_effort(tmp_path, monkeypatch):
    captured: dict[str, object] = {}

    def fake_run_confined(argv, **kwargs):
        captured["argv"] = argv
        captured["kwargs"] = kwargs
        return 0

    monkeypatch.setattr(confinement, "is_confined", lambda: False)
    monkeypatch.setattr(confinement, "run_confined", fake_run_confined)
    set_effort_hint("high")
    try:
        result = confinement.reexec_confined(
            ["husky", "chat", confinement.PROJECT_PLACEHOLDER, "--backend", "claude"],
            project_dir=tmp_path,
            backend_name="claude",
        )
    finally:
        set_effort_hint(None)

    assert result == 0
    argv = captured["argv"]
    assert isinstance(argv, list)
    assert argv[argv.index("--effort") + 1] == "high"
