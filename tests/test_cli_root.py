"""root の CLI の入口（``doggies.cli._RootGroup``）。"""

from __future__ import annotations

import importlib
import os

import pytest
from click.testing import CliRunner

HANDOFF_ENV = "DOGGIES_PLUGIN_SECRETS"


@pytest.mark.parametrize("option", ["--version", "--help"])
def test_root_drops_old_secret_handoff_before_eager_options(option: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """eager option は通常の root callback を通らず、version は git の子も起動しうる（#2944）。"""
    cli_module = importlib.import_module("doggies.cli")
    monkeypatch.setenv(HANDOFF_ENV, '{"plugin.hello.hello.api": "value"}')
    observed: list[bool] = []

    def build_info() -> tuple[str, str]:
        observed.append(HANDOFF_ENV in os.environ)
        return "test-sha", "2026-10-08"

    monkeypatch.setattr(cli_module, "build_info", build_info)
    result = CliRunner().invoke(cli_module.cli, [option])
    assert result.exit_code == 0, result.output
    assert HANDOFF_ENV not in os.environ
    assert observed == ([False] if option == "--version" else [])
