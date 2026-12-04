"""behavior/macos/support/fixtures.py: 日本語の声の選び方と合成の失敗（#3449）。say は呼ばない。"""

from __future__ import annotations

import subprocess

import pytest

from behavior.macos.support import fixtures

_VOICES = """\
Albert              en_US    # Hello! My name is Albert.
Eddy (Japanese (Japan)) ja_JP    # こんにちは! 私の名前はEddyです。
Kyoko               ja_JP    # こんにちは! 私の名前はKyokoです。
"""


def _fake_run(stdout: str = "", returncode: int = 0):
    def run(*args, **kwargs):
        return subprocess.CompletedProcess(args, returncode, stdout=stdout, stderr="失敗した")

    return run


@pytest.fixture
def darwin(monkeypatch):
    monkeypatch.setattr(fixtures.sys, "platform", "darwin")


def test_japanese_voice_prefers_kyoko(monkeypatch, darwin):
    monkeypatch.setattr(fixtures.subprocess, "run", _fake_run(_VOICES))
    assert fixtures.japanese_voice() == ("Kyoko", None)


def test_japanese_voice_falls_back_to_first_japanese(monkeypatch, darwin):
    monkeypatch.setattr(fixtures.subprocess, "run", _fake_run(_VOICES.replace("Kyoko", "Otoya")))
    assert fixtures.japanese_voice() == ("Eddy", None)


def test_japanese_voice_reports_missing_voice(monkeypatch, darwin):
    monkeypatch.setattr(fixtures.subprocess, "run", _fake_run("Albert  en_US  # Hello!\n"))
    assert fixtures.japanese_voice() == (None, "日本語（ja_JP）の声が入っていない")


def test_japanese_voice_outside_macos(monkeypatch):
    monkeypatch.setattr(fixtures.sys, "platform", "win32")
    voice, reason = fixtures.japanese_voice()
    assert voice is None
    assert reason is not None
    assert "win32" in reason


def test_synthesize_raises_on_failure(monkeypatch, tmp_path):
    monkeypatch.setattr(fixtures.subprocess, "run", _fake_run(returncode=1))
    with pytest.raises(fixtures.SynthesisError, match="returncode=1"):
        fixtures.synthesize("台本", tmp_path / "a.wav", "Kyoko")
