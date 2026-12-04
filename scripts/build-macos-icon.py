#!/usr/bin/env python3
"""Compile the macOS app icon before Tauri bundles it (#1078).

Xcode's pooled compiler can retain invalid file descriptors under a process host.
Use a fresh compiler with closed inherited descriptors, then give Tauri the CAR;
its own .icon compilation path cannot control either setting.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile


def build_icon(source: Path, destination: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="doggies-icon-") as tmp:
        output = Path(tmp)
        command = [
            "xcrun",
            "actool",
            str(source),
            "--compile",
            str(output),
            "--output-format",
            "human-readable-text",
            "--notices",
            "--warnings",
            "--errors",
            "--output-partial-info-plist",
            str(output / "info.plist"),
            "--app-icon",
            "Icon",
            "--include-all-app-icons",
            "--enable-on-demand-resources",
            "NO",
            "--target-device",
            "mac",
            "--minimum-deployment-target",
            "26.0",
            "--platform",
            "macosx",
        ]
        print(f"macos-icon: compiling {source} -> {destination}", flush=True)
        result = subprocess.run(
            command,
            env={**os.environ, "IBToolNeverDeque": "YES"},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            close_fds=True,
            check=False,
        )
        print(result.stdout, end="")
        print(result.stderr, end="")
        artifact = output / "Assets.car"
        missing = not artifact.is_file() or artifact.stat().st_size == 0
        if result.returncode or missing:
            raise SystemExit(
                f"macos-icon: failed (exit={result.returncode}, Assets.car missing/empty={missing}); Xcode 26+ required"
            )
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(artifact, destination)
        print(f"macos-icon: ready ({destination.stat().st_size} bytes)", flush=True)


if __name__ == "__main__":
    tauri = Path(__file__).resolve().parents[1] / "desktop/src-tauri"
    build_icon(tauri / "icons/Icon.icon", tauri / "target/macos-icon/Assets.car")
