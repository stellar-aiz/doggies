"""macOS で台本の音声ファイルを用意する step 定義（#3449。scenario は ``behavior/features/smoke.feature``）。

共通の scenario の「この OS の音声合成」「台本を合成した音声ファイル」を、macOS では ``say`` で受け持つ。

macOS でない・日本語の声が無いときは ``pytest.skip`` に理由を書き、scenario は ``not_run`` になる。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pytest_bdd import given, when

from behavior.macos.support import fixtures
from behavior.support import measures

_WAV = "script_ja.wav"


def _synthesize_into(script: str, voice: str, work_dir: Path, detail: dict[str, Any]) -> Path:
    wav = work_dir / _WAV
    fixtures.synthesize(script, wav, voice)
    detail.update(voice=voice, path=str(wav), format=measures.wav_format(wav))
    return wav


@given("この OS の音声合成で日本語の声が使える", target_fixture="voice")
def _voice() -> str:
    voice, reason = fixtures.japanese_voice()
    if voice is None:
        pytest.skip(reason or "日本語の声が使えない")
    return voice


@when("台本を音声ファイルに合成する", target_fixture="speech")
def _synthesize(script: str, voice: str, work_dir: Path, detail: dict[str, Any]) -> Path:
    return _synthesize_into(script, voice, work_dir, detail)


@given("台本を合成した音声ファイルがある", target_fixture="speech")
def _speech_ready(script: str, work_dir: Path, detail: dict[str, Any]) -> Path:
    voice, reason = fixtures.japanese_voice()
    if voice is None:
        pytest.skip(f"前提の音声を合成できない: {reason}")
    try:
        return _synthesize_into(script, voice, work_dir, detail)
    except fixtures.SynthesisError as exc:
        pytest.skip(f"前提の音声を合成できない: {exc}")
