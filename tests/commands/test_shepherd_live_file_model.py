"""ライブ文字起こし（whisper-cli）も聴き始めた時点のモデルで通す（#2993）。"""

from __future__ import annotations

import asyncio
import struct

import pytest

from doggies.commands.shepherd import engines
from doggies.models.settings import Settings
from doggies.services import whisper


@pytest.mark.asyncio
async def test_live_whisper_keeps_the_model_chosen_at_start(monkeypatch):
    """#2993-AC-3: 会議の途中で設定を変えても、ライブの窓はすべて最初のモデルで認識する。 # [LOGIC]"""
    current = {"ja": "medium-q5_0"}

    def load_user():
        settings = Settings()
        settings.whisper.model = dict(current)
        return settings

    monkeypatch.setattr(Settings, "load_user", staticmethod(load_user))
    used: list[str | None] = []

    async def transcribe_file(path, language="ja", *, model_key=None):
        used.append(model_key)
        current["ja"] = "kotoba-v2"  # 1 つ目の窓のあとで利用者が設定を変えた
        return "発言"

    monkeypatch.setattr(whisper, "transcribe_file", transcribe_file)
    audio: asyncio.Queue = asyncio.Queue()
    text: asyncio.Queue = asyncio.Queue()
    window = struct.pack("<240000f", *([0.1] * 240000))  # 48 kHz の 5 秒
    for _ in range(2):
        await audio.put(window)
    await audio.put(engines._AUDIO_EOS)
    await engines.FileSTTEngine("ja").transcribe(audio, text, asyncio.Event())
    assert used == ["medium-q5_0", "medium-q5_0"]
