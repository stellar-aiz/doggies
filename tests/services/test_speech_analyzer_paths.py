"""``services/speech_analyzer.find_binary()`` のパス解決テスト（#1557）。

配布ビルド（PyInstaller onefile）では ``__file__`` がソースツリーの位置関係を保たないため、
ルートの解決は ``paths.resolve_repo_root()``（``sys._MEIPASS`` 対応）を通す必要がある。
ここが frozen 非対応だと、同梱しても配布ビルドからは永久に見つからない。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from doggies.services import speech_analyzer

_VENDORED_REL = "vendor/doggies-speech/doggies-speech.app/Contents/MacOS/doggies-speech"
_DEV_REL = "swift/doggies-speech/.build/release/doggies-speech.app/Contents/MacOS/doggies-speech"


def _place(root: Path, rel: str, *, executable: bool = True) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n", encoding="utf-8")
    path.chmod(0o755 if executable else 0o644)
    return path


def _freeze(monkeypatch, root: Path) -> None:
    """PyInstaller onefile 実行（``sys.frozen`` / ``sys._MEIPASS``）を模す。"""
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(root), raising=False)


def test_resolves_bundled_binary_under_meipass(monkeypatch, tmp_path):
    """[LOGIC] AC-12: frozen ビルドでは sys._MEIPASS 配下の同梱物を解決する。"""
    _freeze(monkeypatch, tmp_path)
    expected = _place(tmp_path, _VENDORED_REL)

    assert speech_analyzer.find_binary() == expected
    assert speech_analyzer.is_available() is True


def test_returns_none_when_frozen_bundle_absent(monkeypatch, tmp_path):
    """同梱されていない配布ビルドは None（whisper-cli 経路へ degrade する）。"""
    _freeze(monkeypatch, tmp_path)

    assert speech_analyzer.find_binary() is None
    assert speech_analyzer.is_available() is False


def test_resolves_dev_build_from_repo_root(monkeypatch, tmp_path):
    """通常実行（非 frozen）では従来どおり make speech の成果物を見る。"""
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    monkeypatch.setattr(speech_analyzer.paths, "resolve_repo_root", lambda: tmp_path)
    expected = _place(tmp_path, _DEV_REL)

    assert speech_analyzer.find_binary() == expected


def test_prefers_bundled_over_dev_build(monkeypatch, tmp_path):
    """配布同梱物が在ればそちらを優先する（sidecar が自分の同梱物を使う）。"""
    monkeypatch.setattr(speech_analyzer.paths, "resolve_repo_root", lambda: tmp_path)
    bundled = _place(tmp_path, _VENDORED_REL)
    _place(tmp_path, _DEV_REL)

    assert speech_analyzer.find_binary() == bundled


@pytest.mark.skipif(sys.platform == "win32", reason="SpeechAnalyzer は macOS 専用（Windows に実行ビットは無い）")
def test_ignores_non_executable_candidate(monkeypatch, tmp_path):
    """実行ビットの落ちたコピーは「見つかった」と返さない（spawn 時の PermissionError を防ぐ。#1549）。"""
    monkeypatch.setattr(speech_analyzer.paths, "resolve_repo_root", lambda: tmp_path)
    _place(tmp_path, _VENDORED_REL, executable=False)
    dev = _place(tmp_path, _DEV_REL)

    assert os.access(tmp_path / _VENDORED_REL, os.X_OK) is False
    assert speech_analyzer.find_binary() == dev
