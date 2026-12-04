"""台本・音声ファイル・文字起こしの step 定義のうち OS に依らないもの（#3449）。

音声ファイルを用意する step（``speech`` を返す）は OS ごとの ``<os>/steps/`` にある。前提が足りないとき
（文字起こしの手段がそろっていないなど）は ``pytest.skip`` に理由を書き、scenario は ``not_run`` になる。
合否に使わない値（台本との誤り率など）は ``detail`` に残す。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pytest_bdd import given, parsers, then, when

from behavior.support import drivers, measures

LANGUAGE = "ja"


@given("次の台本がある", target_fixture="script")
def _script(docstring: str) -> str:
    return docstring.replace("\n", "")


@then(parsers.parse("音声ファイルは {rate:d} Hz・{channels:d} チャンネル・{bits:d} bit である"))
def _format(speech: Path, rate: int, channels: int, bits: int) -> None:
    found = measures.wav_format(speech)
    expected = {"sample_rate": rate, "channels": channels, "bits": bits}
    actual = {k: found[k] for k in expected}
    assert actual == expected, f"形式が違う: {actual}（期待: {expected}）"


@then(parsers.parse("音声ファイルの長さは {seconds:g} 秒以上である"))
def _length(speech: Path, seconds: float) -> None:
    found = measures.wav_format(speech)["seconds"]
    assert found >= seconds, f"長さ {found} 秒が {seconds} 秒未満"


@given("会議後の文字起こしの手段がこの PC でそろっている")
def _recognizer_ready() -> None:
    reason = drivers.transcription_unavailable(LANGUAGE)
    if reason is not None:
        pytest.skip(reason)


@when("音声ファイルを文字起こしする", target_fixture="transcript")
def _transcribe(speech: Path, script: str, detail: dict[str, Any]) -> str:
    run = drivers.transcribe(speech, LANGUAGE)
    detail.update(run)
    text = run["text"] or ""
    if text:
        match = measures.char_error_rate(script, text)
        detail.update(script_match=match, metrics={"cer": match["cer"]})
    return text


@then(parsers.parse("文字起こしに、次のキーワードの {threshold:g} 以上が含まれる"))
def _keywords(transcript: str, threshold: float, datatable: list[list[str]], detail: dict[str, Any]) -> None:
    assert transcript, f"本文が得られなかった（engine={detail.get('engine')} returncode={detail.get('returncode')}）"
    keywords = [cell for row in datatable for cell in row]
    ratio = measures.keyword_hit_ratio(transcript, keywords)
    detail["keyword_hit_ratio"] = round(ratio, 2)
    detail["keywords_missed"] = [k for k in keywords if k not in transcript]
    assert ratio >= threshold, (
        f"キーワードの拾い率 {ratio:.2f} が {threshold} 未満（拾えなかった: {detail['keywords_missed']}）"
    )
