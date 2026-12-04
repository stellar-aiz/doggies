"""PyInstaller entrypoint（``scripts/_doggies_entrypoint.py``）の frozen 分岐のテスト（#2348）。

Windows の Python は標準ハンドルが無効だと ``sys.stdout`` / ``sys.stderr`` を ``None`` にする。
desktop の ``--json`` host から起こした confined 子がこれを踏み、entrypoint の UTF-8 化で
``AttributeError`` になって doggies のコードに入る前に死んでいた。

frozen 分岐の本体 ``_harden_frozen_stdio()`` を、stream を差し替えた**別プロセス**で呼ぶ（同じ
プロセスで差し替えると pytest 自身の捕捉を壊す）。``sys.frozen`` は立てない — 立てると
``doggies.cli`` の import が PyInstaller 前提の経路（``sys._MEIPASS``）へ入り、ここで見たいものと
無関係に落ちる。``run_name`` を ``__main__`` にしないので ``cli()`` は呼ばれない。関数を呼び終えて
後続へ進めれば成功（``reached-cli-import``）。
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ENTRYPOINT = Path(__file__).resolve().parents[2] / "scripts" / "_doggies_entrypoint.py"


def _run_frozen(setup: str) -> subprocess.CompletedProcess[str]:
    code = (
        "import runpy, sys\n"
        f"harden = runpy.run_path({str(ENTRYPOINT)!r}, run_name='entry_test')['_harden_frozen_stdio']\n"
        f"{setup}\n"
        "harden()\n"
        "sys.__stderr__.write('reached-cli-import\\n')\n"
    )
    return subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8", timeout=120, check=False
    )


def test_missing_stdout_does_not_crash_and_is_reported():
    """AC-1: ``sys.stdout = None`` でも落ちずに ``doggies.cli`` の import へ進み、stderr に事実を 1 行残す。"""
    done = _run_frozen("sys.stdout = None")

    assert done.returncode == 0, done.stderr
    assert "reached-cli-import" in done.stderr
    assert "[doggies] stdio_missing: stdout" in done.stderr
    assert "AttributeError" not in done.stderr


def test_missing_stdout_and_stderr_does_not_crash():
    """AC-1: 両方 ``None`` でも落ちない（報告先が無いので 1 行は残せない。doctor.md に明記）。"""
    done = _run_frozen("sys.stdout = None\nsys.stderr = None")

    assert done.returncode == 0, done.stderr
    assert "reached-cli-import" in done.stderr
    assert "stdio_missing" not in done.stderr


def test_valid_streams_are_utf8_and_not_reported():
    """通常の frozen 起動は従来どおり UTF-8 化され、``stdio_missing`` は出ない（回帰防止）。"""
    done = _run_frozen("")

    assert done.returncode == 0, done.stderr
    assert "stdio_missing" not in done.stderr


def test_stream_without_reconfigure_is_skipped():
    """``reconfigure`` を持たない stream（差し替え先）は素通りする。"""
    done = _run_frozen("import io\nsys.stdout = io.StringIO()")

    assert done.returncode == 0, done.stderr
    assert "reached-cli-import" in done.stderr


def test_reconfigure_failure_is_swallowed():
    """``reconfigure`` が例外を上げても起動を止めない（保険の seam で落ちない）。"""
    setup = (
        "class _Broken:\n"
        "    def reconfigure(self, **kwargs):\n"
        "        raise ValueError('boom')\n"
        "    def write(self, s):\n"
        "        return len(s)\n"
        "    def flush(self):\n"
        "        pass\n"
        "sys.stdout = _Broken()"
    )
    done = _run_frozen(setup)

    assert done.returncode == 0, done.stderr
    assert "reached-cli-import" in done.stderr
    assert "boom" not in done.stderr
