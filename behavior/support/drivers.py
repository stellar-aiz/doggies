"""製品を動かす部品のうち OS に依らないもの（#3449）。

製品のコード経路をそのまま呼ぶ。試験の側に転写や可用性の判定を書き直すと、「試験は通るのに製品は落ちる」
というすれ違いが起きる（``scripts/win_probe.py`` と同じ原則）。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any


def transcription_unavailable(language: str) -> str | None:
    """会議後の文字起こしの手段がこの PC でそろっていない理由（取得の案内つき）。そろっていれば ``None``。"""
    from doggies.services import file_transcription

    if file_transcription.plan(language).chosen is not None:
        return None
    return file_transcription.unavailable_reason() or "そろっている文字起こしの手段が無い"


def transcribe(wav: Path, language: str) -> dict[str, Any]:
    """音声ファイルを、ingest・会議後の文字起こしと同じ経路（``plan`` と ``run_file``）で転写する。

    制限時間は製品の文字起こしが持つもの（``FILE_TRANSCRIBE_TIMEOUT_SEC``）に任せる。製品は時間切れでも例外を
    出さず本文なしを返すので、その回は Then が ``fail`` にする（``returncode`` と ``stderr_tail`` を残す）。
    """
    from doggies.services import file_transcription

    found = file_transcription.plan(language)
    run = asyncio.run(file_transcription.run_file(wav, language, recognizers=found.candidates))
    return {
        "recognizer": found.chosen.id if found.chosen else None,
        "candidates": [r.id for r in found.candidates],
        "engine": run.engine,
        "model": run.model,
        "returncode": run.returncode,
        "text": run.text,
        "stderr_tail": run.stderr.decode("utf-8", errors="replace")[-400:] if run.stderr else "",
    }
