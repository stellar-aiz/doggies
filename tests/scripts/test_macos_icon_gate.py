"""署名が通っても、新アイコンの欠落を配布前に止める（#1078）。"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.skipif(os.name == "nt", reason="macOS artifact verification is a bash gate")
@pytest.mark.parametrize("missing", [None, "Assets.car", "icon.icns", "CFBundleIconName"])
def test_native_and_fallback_icons_are_required(tmp_path: Path, missing: str | None) -> None:
    app = tmp_path / "doggies.app"
    resources = app / "Contents/Resources"
    resources.mkdir(parents=True)
    for name in ("Assets.car", "icon.icns"):
        if name != missing:
            (resources / name).write_bytes(b"fixture")
    tools = tmp_path / "bin"
    tools.mkdir()
    codesign = tools / "codesign"
    codesign.write_text("#!/bin/sh\nexit 0\n")
    codesign.chmod(0o755)
    plutil = tools / "plutil"
    plutil.write_text(
        '#!/bin/sh\ncase "$2" in\n'
        "NSMicrophoneUsageDescription) echo microphone;;\n"
        f"CFBundleIconName) {'exit 1' if missing == 'CFBundleIconName' else 'echo Icon'};;\n"
        "*) exit 1;;\nesac\n"
    )
    plutil.chmod(0o755)
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/verify-macos-signature.sh"), str(app)],
        env={**os.environ, "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}"},
        text=True,
        capture_output=True,
        check=False,
    )
    assert (result.returncode == 0) == (missing is None), result.stdout + result.stderr
    assert "icon assets" in result.stdout
    if missing:
        assert "FAILED:" in result.stdout


@pytest.mark.parametrize("outcome", ["success", "missing", "empty", "compiler_error"])
def test_icon_compiler_cannot_accept_missing_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    import runpy

    build_icon = runpy.run_path(str(ROOT / "scripts/build-macos-icon.py"))["build_icon"]
    destination = tmp_path / "Assets.car"
    destination.write_bytes(b"previous build")

    def compile_fixture(command: list[str], **options: object) -> subprocess.CompletedProcess[str]:
        assert options["close_fds"] is True
        compiler_env = options["env"]
        assert isinstance(compiler_env, dict)
        assert compiler_env["IBToolNeverDeque"] == "YES"
        output = Path(command[command.index("--compile") + 1])
        if outcome in ("success", "empty"):
            (output / "Assets.car").write_bytes(b"new build" if outcome == "success" else b"")
        return subprocess.CompletedProcess(command, 1 if outcome == "compiler_error" else 0, "compiler output\n", "")

    monkeypatch.setattr(subprocess, "run", compile_fixture)
    if outcome == "success":
        build_icon(tmp_path / "Icon.icon", destination)
        assert destination.read_bytes() == b"new build"
    else:
        with pytest.raises(SystemExit, match="macos-icon: failed"):
            build_icon(tmp_path / "Icon.icon", destination)
        assert destination.read_bytes() == b"previous build"
