"""The CI gate rejects a newly introduced import or provider branch."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from scripts.check_provider_boundaries import scan_source, scan_tree


ROOT = Path(__file__).resolve().parents[1]
CHECKER = ROOT / "scripts" / "check_provider_boundaries.py"


def test_current_commands_and_domain_have_no_unapproved_provider_references():
    assert scan_tree(ROOT) == []


def test_ci_command_rejects_an_injected_import_and_branch_then_passes_without_them(tmp_path):
    dog = tmp_path / "src" / "doggies" / "commands" / "new_dog"
    domain = tmp_path / "src" / "doggies" / "domain" / "new_dog"
    dog.mkdir(parents=True)
    domain.mkdir(parents=True)
    source = dog / "stage.py"
    source.write_text(
        "from doggies.services.llm.backend.claude import ClaudeBackend\n"
        "def run(backend_name):\n"
        "    if backend_name == 'claude':\n"
        "        return True\n",
        encoding="utf-8",
    )
    result = subprocess.run([sys.executable, str(CHECKER), "--root", str(tmp_path)], capture_output=True, text=True)
    assert result.returncode == 1
    assert "forbidden import" in result.stdout and "backend-name branch" in result.stdout
    source.write_text("def run():\n    return True\n", encoding="utf-8")
    result = subprocess.run([sys.executable, str(CHECKER), "--root", str(tmp_path)], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout


def test_new_comparison_inside_existing_exception_is_still_rejected():
    source = "def run(backend_name):\n    if backend_name == 'codex':\n        return True\n"
    violations = scan_source(source, "commands/doberman/chat.py")
    assert len(violations) == 1 and "backend-name branch" in violations[0]


def test_plugin_delivery_path_does_not_know_the_provider() -> None:
    """[LOGIC] #2768 AC-3: 配送は backend 名も Claude 名の module も知らない（公式 skill の取得は #1540 で別）。"""
    src = ROOT / "src" / "doggies"
    assert "DELIVERY_BACKENDS" not in (src / "services" / "plugin_skills.py").read_text(encoding="utf-8")
    assert "backend_name" not in (src / "services" / "plugin_skills.py").read_text(encoding="utf-8")
    for rel in ("commands/husky/chat.py", "commands/husky/preflight.py"):
        assert "claude_plugins" not in (src / rel).read_text(encoding="utf-8"), rel
