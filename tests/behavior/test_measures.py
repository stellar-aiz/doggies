"""behavior/support/measures.py: OS に依らない計測（#3449）。"""

from __future__ import annotations

import wave

from behavior.support.measures import char_error_rate, keyword_hit_ratio, normalize_for_cer, wav_format


def test_keyword_hit_ratio():
    assert keyword_hit_ratio("本日の議題は新規事業です", ["議題", "新規事業", "競合", "来週"]) == 0.5
    assert keyword_hit_ratio("", ["議題"]) == 0.0
    assert keyword_hit_ratio("議題", []) == 0.0


def test_normalize_for_cer_aligns_notation():
    text = "【録音の制約】途中で欠けた\n[話者1] 十二月三日に、ＡＢＣ社と　会います。"
    assert normalize_for_cer(text) == "12月3日にABC社と会います"


def test_char_error_rate_counts_edits_after_normalizing():
    got = char_error_rate("来週までの宿題を決めましょう。", "来週までの出題を決めましょう")
    assert got["edits"] == 1
    assert got["script_chars"] == 14
    assert got["cer"] == round(1 / 14, 4)
    assert got["diffs"] == [{"op": "replace", "script": "宿", "recognized": "出"}]


def test_char_error_rate_empty_script():
    assert char_error_rate("", "何か")["cer"] is None


def test_wav_format(tmp_path):
    path = tmp_path / "a.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * 24000)
    assert wav_format(path) == {"channels": 1, "sample_rate": 16000, "bits": 16, "seconds": 1.5}
