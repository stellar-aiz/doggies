"""課金を伴う semantic canary の実行ゲートを収集のみで検証する。"""

import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize("gate", [None, "yes", "1"])
def test_semantic_canary_collection_gate(gate: str | None) -> None:
    env = os.environ.copy()
    env.pop("DOGGIES_CONFINEMENT_SEMANTIC_CANARY", None)
    if gate is not None:
        env["DOGGIES_CONFINEMENT_SEMANTIC_CANARY"] = gate
    env["PYTHONIOENCODING"] = "utf-8"
    target = Path(__file__).with_name("test_canary_semantic.py")
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-n0", "--collect-only", "-q", "-rs", str(target)],
        env=env,
        capture_output=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    if gate != "1":
        assert result.returncode == 5, result.stdout + result.stderr
        assert "SKIPPED" in result.stdout
    elif sys.platform in ("darwin", "linux"):
        assert result.returncode == 0, result.stdout + result.stderr
        assert "2 tests collected" in result.stdout
    else:
        assert result.returncode == 2, result.stdout + result.stderr
        assert "semantic canary" in result.stdout and sys.platform in result.stdout
