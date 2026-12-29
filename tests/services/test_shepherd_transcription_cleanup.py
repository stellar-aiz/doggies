"""文字起こしの後片付けの失敗で、できあがった本文を捨てない（Issue #504）。

debug ログは案件フォルダ（OneDrive 等の同期フォルダ）にあり、閉じるときに時間切れになることがある。
"""

from __future__ import annotations

import asyncio
import errno

import pytest

from doggies.domain.shepherd import session
from doggies.services import shepherd_transcription as st
from doggies.services.runlog import RunLog
from tests.services._fake_onnx_speech import FakeModel, FakeOnnx, install
from tests.services.test_shepherd_transcription import _events
from tests.services.test_shepherd_transcription_in_process import _audio, _named, _plan, tcpp

TS = "20261223-162608"


@pytest.fixture(autouse=True)
def _quiet_host(monkeypatch):
    monkeypatch.setattr(st.metrics, "running_transcribers", lambda: (0, "test"))


def _use(monkeypatch, *, fail_interval: int | None = None) -> FakeOnnx:
    def on_run(number):
        if number == fail_interval:
            raise RuntimeError("認識できない区間")

    fake = FakeOnnx(on_run=on_run, text=lambda number: f"発言{number}")
    install(monkeypatch, fake)
    _plan(monkeypatch, tcpp())
    return fake


def _final(tmp_path):
    audio = _audio(tmp_path / ".doggies/sessions" / TS / "audio.wav")
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as runlog:
        text = asyncio.run(session._final_transcript(audio, "", asyncio.Queue()))
    return text, runlog


def test_model_close_error_keeps_the_result(tmp_path, monkeypatch):
    """AC-4: モデルを閉じる処理が失敗しても、本文と complete が返る。 # [LOGIC]"""
    _use(monkeypatch)

    def close(self):
        raise RuntimeError("閉じられない")

    monkeypatch.setattr(FakeModel, "close", close)
    audio = _audio(tmp_path / "audio.wav")
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as runlog:
        result = asyncio.run(st.transcribe_session_audio(audio))

    assert result == st.TranscriptionResult("発言1\n発言2\n発言3", True)
    (failed,) = _named(_events(runlog), "file_transcription_cleanup_failed")
    assert failed == {"target": "model", "error_type": "RuntimeError", "errno": None}


def test_transcription_error_records_where_it_was_raised(tmp_path, monkeypatch):
    """AC-7: 文字起こし自体の例外は、型・errno・発生箇所（パスを含まない）が残る。 # [LOGIC]"""
    _use(monkeypatch)

    def bounds(*_):
        raise OSError(errno.ETIMEDOUT, "timed out", str(tmp_path / "audio.wav"))

    monkeypatch.setattr(st, "_bounds", bounds)
    text, runlog = _final(tmp_path)

    assert text == ""
    (failed,) = _named(_events(runlog), "post_meeting_transcription_failed")
    assert (failed["error_type"], failed["errno"]) == ("TimeoutError", errno.ETIMEDOUT)
    # 別 thread で上がった TimeoutError は asyncio が作り直すので、残るのは待っていた行まで。
    assert "shepherd_transcription.py:" in failed["where"]
    assert "/" not in failed["where"] and "\\" not in failed["where"]
