"""The Claude hook guard skips unrelated commands without running checks."""

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("echo $(echo hi)", []),
        ("for i in 1 2; do echo $i; done", []),
        ('echo "${HOME}"', []),
        ("(echo a > out.txt &) ; echo b", []),
        ("L=/tmp; echo hi > $L/f.log 2>&1", []),
        ("cd . && git push --dry-run", ["push"]),
        ("git -C . commit --dry-run", ["commit"]),
    ],
)
def test_guard(tmp_path, command, expected):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    guard = Path(__file__).resolve().parents[1] / "scripts/claude-hook-guard.sh"
    shutil.copy(guard, scripts)
    for action in ("commit", "push"):
        check = scripts / f"pre-{action}.sh"
        check.write_text(f"#!/usr/bin/env bash\necho {action} >> checks.log\n")
        check.chmod(0o755)

    payload = json.dumps({"tool_input": {"command": command}})
    for action in ("commit", "push"):
        subprocess.run(
            ["bash", "scripts/claude-hook-guard.sh", action],
            input=payload,
            text=True,
            cwd=tmp_path,
            check=True,
            timeout=5,
        )
    log = tmp_path / "checks.log"
    assert (log.read_text().splitlines() if log.exists() else []) == expected


def test_unreadable_input_does_not_skip_check(tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    guard = Path(__file__).resolve().parents[1] / "scripts/claude-hook-guard.sh"
    shutil.copy(guard, scripts)
    check = scripts / "pre-push.sh"
    check.write_text("#!/usr/bin/env bash\necho checked\n")
    check.chmod(0o755)
    result = subprocess.run(
        ["bash", "scripts/claude-hook-guard.sh", "push"],
        input="not json",
        text=True,
        cwd=tmp_path,
        check=True,
        capture_output=True,
        timeout=5,
    )
    assert result.stdout.strip() == "checked"


def test_guard_skips_broken_python(tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copy(Path(__file__).resolve().parents[1] / "scripts/claude-hook-guard.sh", scripts)
    check = scripts / "pre-commit.sh"
    check.write_text("#!/usr/bin/env bash\necho checked\n")
    check.chmod(0o755)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, command in (("python", "echo Python; exit 49"), ("python3", f'exec {shlex.quote(sys.executable)} "$@"')):
        executable = bin_dir / name
        executable.write_text(f"#!/usr/bin/env bash\n{command}\n")
        executable.chmod(0o755)
    result = subprocess.run(
        ["bash", "scripts/claude-hook-guard.sh", "commit"],
        input=json.dumps({"tool_input": {"command": "git commit"}}),
        text=True,
        cwd=tmp_path,
        capture_output=True,
        timeout=5,
        env={**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"},
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "checked"
    result = subprocess.run(
        ["bash", "scripts/claude-hook-guard.sh", "commit"],
        input=json.dumps({"tool_input": {"command": "echo hello"}}),
        text=True,
        cwd=tmp_path,
        capture_output=True,
        timeout=5,
        env={**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"},
    )
    assert result.returncode == 0, result.stderr
    assert not result.stdout.strip()
