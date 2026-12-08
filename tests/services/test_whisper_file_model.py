"""1 つの録音は始めた時点のモデルで通す（#2993）: whisper-cli に渡すモデルを呼び出し側が固定できる。"""

from __future__ import annotations

from pathlib import Path

import pytest

from doggies.models.settings import Settings
from doggies.models.transcription import model_dir
from doggies.services import whisper


@pytest.fixture
def settings_say(monkeypatch):
    """利用者の設定を差し替え、whisper-cli とモデルの存在確認は通す。"""
    current = {"ja": "kotoba-v2"}

    def load_user():
        settings = Settings()
        settings.whisper.model = dict(current)
        return settings

    monkeypatch.setattr(Settings, "load_user", staticmethod(load_user))
    monkeypatch.setattr(whisper, "require_whisper_binary", lambda name: Path(name))
    monkeypatch.setattr(whisper, "_require_model", lambda *a, **k: None)
    return current


def test_preflight_uses_the_given_model_over_settings(settings_say):
    """#2993-AC-3: 設定が変わっても、渡したモデルのファイルを使う。 # [LOGIC]"""
    settings_say["ja"] = "kotoba-v2"
    _, path = whisper.preflight_file("ja", model_key="medium-q5_0")
    assert path == model_dir() / "ggml-medium-q5_0.bin"


def test_preflight_without_model_reads_settings(settings_say):
    """モデルを渡さなければ、その時点の設定から決める（従来どおり）。 # [LOGIC]"""
    settings_say["ja"] = "medium-q5_0"
    _, path = whisper.preflight_file("ja")
    assert path == model_dir() / "ggml-medium-q5_0.bin"
