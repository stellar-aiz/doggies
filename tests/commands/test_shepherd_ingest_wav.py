"""#3291: 認識手段の利用可否に応じた取り込み前の WAV 検証。原本とセッションを実測する。"""

from __future__ import annotations

import io
import json
import struct
from pathlib import Path

import pytest

from doggies.commands.shepherd.recordings import run_ingest
from doggies.services.onnx_speech import MAX_SOURCE_RATE


def wav_bytes(
    *, width: int = 2, rate: int = 16_000, channels: int = 1, floating: bool = False, extended=False
) -> bytes:
    """PCM / IEEE_FLOAT の最小 WAV。拡張形式もヘッダだけ変え、実モデルを使わない。"""
    tag = 3 if floating else 1
    fmt = struct.pack(
        "<HHIIHH", 0xFFFE if extended else tag, channels, rate, rate * channels * width, channels * width, width * 8
    )
    if extended:
        fmt += struct.pack("<HHI", 22, width * 8, 0) + struct.pack(
            "<IHH8s", tag, 0, 0x10, bytes.fromhex("800000aa00389b71")
        )
    data = bytes(width * max(1, channels) * 4)
    body = b"WAVEfmt " + struct.pack("<I", len(fmt)) + fmt + b"data" + struct.pack("<I", len(data)) + data
    return b"RIFF" + struct.pack("<I", len(body)) + body


@pytest.fixture
def standard_only(monkeypatch):
    monkeypatch.setattr("doggies.services.file_transcription.unavailable_reason", lambda: None)
    monkeypatch.setattr("doggies.services.speech_analyzer.is_available", lambda: False)
    monkeypatch.setattr("doggies.commands.shepherd.recordings.run_regenerate_minutes", lambda *a, **kw: 0)


def ingest(project: Path, src: Path, *, move=False) -> tuple[int, list[dict]]:
    out = io.StringIO()
    code = run_ingest(str(project), file=str(src), move_source=move, wire_out=out)
    return code, [json.loads(line) for line in out.getvalue().splitlines()]


@pytest.mark.parametrize("move", [False, True])
@pytest.mark.parametrize(
    ("data", "reason"),
    [
        (wav_bytes(width=3), "24 bit"),
        (wav_bytes(width=1), "8 bit"),
        (wav_bytes(width=4, floating=True), "浮動小数"),
        (wav_bytes(width=4, floating=True, extended=True), "浮動小数"),
        (b"RIFF\x00\x00\x00\x00WAVEbroken", "読めません"),
        (b"not a wave", "読めません"),
        (b"RIFF\x10\x00\x00\x00WAVEJUNK\xff\xff\xff\xff", "読めません"),
        (wav_bytes(rate=0), "0 Hz"),
        (wav_bytes(rate=MAX_SOURCE_RATE + 1), f"{MAX_SOURCE_RATE + 1} Hz"),
        (wav_bytes(channels=0), "読めません"),
    ],
)
def test_standard_refuses_unsupported_before_copy_move_or_session(tmp_path, standard_only, data, reason, move):
    """AC-1/2/4: 理由と対応形式を返し、移動指定でも原本もセッションも変更しない。"""
    project = tmp_path / "project"
    project.mkdir()
    src = tmp_path / "source.wav"
    src.write_bytes(data)
    before = src.stat()

    code, events = ingest(project, src, move=move)

    assert code == 1
    assert events[-1]["event"] == "post_meeting_failed"
    error = events[-1]["payload"]["error"]
    assert reason in error
    assert "16 bit PCM の WAV" in error
    assert src.read_bytes() == data
    assert src.stat().st_mtime_ns == before.st_mtime_ns
    assert not (project / ".doggies" / "sessions").exists()


@pytest.mark.parametrize(("rate", "channels", "extended"), [(16_000, 1, False), (48_000, 2, False), (48_000, 2, True)])
def test_standard_accepts_16bit_pcm_without_changing_source(tmp_path, standard_only, rate, channels, extended):
    """AC-3: 対応PCMを元のレート・チャンネル数・内容のまま取り込む。"""
    src = tmp_path / "source.wav"
    data = wav_bytes(rate=rate, channels=channels, extended=extended)
    src.write_bytes(data)

    code, _ = ingest(tmp_path, src)

    assert code == 0
    copies = list((tmp_path / ".doggies" / "sessions").glob("*/audio.wav"))
    assert len(copies) == 1
    assert copies[0].read_bytes() == src.read_bytes() == data


@pytest.mark.parametrize("data", [wav_bytes(width=3), wav_bytes(width=4, floating=True), b"broken WAV"])
def test_native_rescue_does_not_bypass_format_check(tmp_path, standard_only, monkeypatch, data):
    """AC-4: 内蔵認識の有無に関わらず標準モデルの入力形式を要求する。"""
    monkeypatch.setattr("doggies.services.speech_analyzer.is_available", lambda: True)
    src = tmp_path / "source.wav"
    src.write_bytes(data)

    code, _ = ingest(tmp_path, src)

    assert code != 0
    assert not list((tmp_path / ".doggies" / "sessions").glob("*/audio.wav"))


def test_text_ingest_needs_no_audio_runtime(tmp_path, standard_only, monkeypatch):
    """AC-3: 文字起こしテキストは音声の利用可否・形式検証を通らない。"""

    def unexpected():
        raise AssertionError("テキストで音声runtimeを調べてはいけない")

    monkeypatch.setattr("doggies.services.file_transcription.unavailable_reason", unexpected)
    src = tmp_path / "source.txt"
    src.write_text("合成の文字起こし", encoding="utf-8")

    code, _ = ingest(tmp_path, src)

    assert code == 0
    assert (
        next((tmp_path / ".doggies" / "sessions").glob("*/transcript.txt")).read_text(encoding="utf-8")
        == "合成の文字起こし"
    )
