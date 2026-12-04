"""#2470: 依存版の差をログに残し、検査・配布を止める。"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/report_python_environment.py"
spec = importlib.util.spec_from_file_location("report_python_environment", SCRIPT)
assert spec and spec.loader
reporter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reporter)


@pytest.fixture
def environment(tmp_path, monkeypatch):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    monkeypatch.setattr(reporter, "__file__", str(scripts / SCRIPT.name))
    (tmp_path / "uv.lock").write_text(
        '[[package]]\nname="claude-agent-sdk"\nversion="0.2.139"\n[[package]]\nname="pyright"\nversion="1.1.410"\n'
    )
    monkeypatch.setattr(reporter.subprocess, "run", lambda *args, **kwargs: None)
    return tmp_path


def install(monkeypatch, sdk_version):
    distributions = [
        SimpleNamespace(metadata={"Name": "claude_agent_sdk"}, version=sdk_version),
        SimpleNamespace(metadata={"Name": "Pyright"}, version="1.1.410"),
    ]
    monkeypatch.setattr(reporter.importlib.metadata, "distributions", lambda: distributions)


def test_locked_versions_are_recorded_without_changing_lock(environment, monkeypatch, capsys):
    install(monkeypatch, "0.2.139")
    before = (environment / "uv.lock").read_bytes()
    assert reporter.report("dev") == 0
    output = capsys.readouterr().out
    assert "claude-agent-sdk=0.2.139" in output
    assert "pyright=1.1.410" in output
    assert "uv.lock.sha256=" in output
    assert "extras=dev" in output
    assert (environment / "uv.lock").read_bytes() == before


def test_unexpected_installed_version_fails_with_expected_and_actual(environment, monkeypatch, capsys):
    install(monkeypatch, "0.2.166")
    assert reporter.report("dev") == 1
    error = capsys.readouterr().err
    assert "installed=0.2.166" in error
    assert "locked=['0.2.139']" in error


def test_sbom_version_mismatch_fails(environment, monkeypatch, capsys):
    install(monkeypatch, "0.2.139")
    sbom = environment / "sbom.cdx.json"
    sbom.write_text(
        json.dumps(
            {
                "components": [
                    {"name": "claude-agent-sdk", "version": "0.2.166", "purl": "pkg:pypi/claude-agent-sdk@0.2.166"},
                    {"name": "other-platform", "version": "1.0", "purl": "pkg:pypi/other-platform@1.0"},
                    {"name": "external-tool", "version": "1.0", "purl": "pkg:npm/external-tool@1.0"},
                ]
            }
        )
    )
    assert reporter.report("build", sbom) == 1
    assert "SBOM=['0.2.166']" in capsys.readouterr().err


def test_sbom_platform_variants_accept_the_installed_locked_version(environment, monkeypatch):
    install(monkeypatch, "0.2.139")
    sbom = environment / "sbom.cdx.json"
    sbom.write_text(
        json.dumps(
            {
                "components": [
                    {"name": "claude-agent-sdk", "version": version, "purl": f"pkg:pypi/claude-agent-sdk@{version}"}
                    for version in ("0.2.139", "0.2.166")
                ]
            }
        )
    )
    assert reporter.report("build", sbom) == 0


def test_requirements_limit_the_comparison_to_what_this_path_installed(environment, monkeypatch, capsys):
    """system Python / uv tool: lock に同名があっても、export の requirements に無い前入りの distribution は照合しない。

    Windows の runner の system Python に元から入っていた filelock（lock 3.29.0、runner 4.0.3）で落ちた事故の再現。
    """
    (environment / "uv.lock").write_text(
        '[[package]]\nname="claude-agent-sdk"\nversion="0.2.139"\n[[package]]\nname="filelock"\nversion="3.29.0"\n'
    )
    distributions = [
        SimpleNamespace(metadata={"Name": "filelock"}, version="4.0.3"),  # runner に元から入っている
        SimpleNamespace(metadata={"Name": "claude_agent_sdk"}, version="0.2.139"),
    ]
    monkeypatch.setattr(reporter.importlib.metadata, "distributions", lambda: distributions)
    requirements = environment / "requirements.txt"
    requirements.write_text(
        "# uv export --locked\n"
        "claude-agent-sdk==0.2.139 \\\n    --hash=sha256:abc\n"
        "pywin32==311 ; sys_platform == 'win32'\n"
    )
    assert reporter.report("dev", requirements=requirements) == 0
    out = capsys.readouterr().out
    assert "compared_against=requirements" in out
    # lock 全体と比べる経路（venv）では同じ環境が不一致になる = 照合先の違いが効いている
    assert reporter.report("dev") == 1


def test_requirements_mismatch_still_fails(environment, monkeypatch, capsys):
    install(monkeypatch, "0.2.166")
    requirements = environment / "requirements.txt"
    requirements.write_text("claude-agent-sdk==0.2.139\n")
    assert reporter.report("dev", requirements=requirements) == 1
    assert "installed=0.2.166" in capsys.readouterr().err


def test_duplicate_distribution_uses_the_one_python_imports_first(environment, monkeypatch):
    """同名が複数の site-packages にあれば sys.path の先頭側（import される物）を見る。"""
    distributions = [
        SimpleNamespace(metadata={"Name": "claude-agent-sdk"}, version="0.2.139"),
        SimpleNamespace(metadata={"Name": "claude_agent_sdk"}, version="0.2.166"),
    ]
    monkeypatch.setattr(reporter.importlib.metadata, "distributions", lambda: distributions)
    assert reporter.report("dev") == 0
