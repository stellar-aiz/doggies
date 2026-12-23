"""文字起こしの後片付けの失敗で、できあがった本文を捨てない（Issue #504）。

debug ログは案件フォルダ（OneDrive 等の同期フォルダ）にあり、閉じるときに時間切れになることがある。
"""

from __future__ import annotations

import asyncio
import errno
import faulthandler
import os

import pytest

from doggies.commands.shepherd import doctor_facts
from doggies.domain.shepherd import session
from doggies.services import shepherd_transcription as st, transcribe_cpp
from doggies.services.runlog import RunLog
from tests.services._fake_transcribe_cpp import FakeModel, FakeTranscribeCpp, install
from tests.services.test_shepherd_transcription import _events
from tests.services.test_shepherd_transcription_in_process import TCPP, _audio, _named, _plan

TS = "20261223-162608"


class _TimesOutOnClose:
    """閉じるときだけ時間切れになるログのファイル（書き込みと、実際に閉じることは本物が行う）。"""

    def __init__(self, file):
        self._file = file

    def __getattr__(self, name):
        return getattr(self._file, name)

    def close(self):
        self._file.close()
        raise OSError(errno.ETIMEDOUT, os.strerror(errno.ETIMEDOUT), "/案件/claude-debug.log")


@pytest.fixture(autouse=True)
def _quiet_host(monkeypatch):
    monkeypatch.setattr(st.metrics, "running_transcribers", lambda: (0, "test"))


def _make_log_time_out(monkeypatch):
    original = transcribe_cpp._LogSink.__init__

    def init(self):
        original(self)
        assert self.file is not None
        self.file = _TimesOutOnClose(self.file)

    monkeypatch.setattr(transcribe_cpp._LogSink, "__init__", init)


def _use(monkeypatch, *, fail_interval: int | None = None) -> FakeTranscribeCpp:
    def on_run(number):
        if number == fail_interval:
            raise RuntimeError("認識できない区間")

    fake = FakeTranscribeCpp(on_run=on_run, text=lambda number: f"発言{number}")
    install(monkeypatch, fake)
    _plan(monkeypatch, TCPP)
    return fake


def _final(tmp_path):
    audio = _audio(tmp_path / ".doggies/sessions" / TS / "audio.wav")
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as runlog:
        text = asyncio.run(session._final_transcript(audio, "", asyncio.Queue()))
    return text, runlog


def test_log_close_timeout_keeps_the_whole_transcript(tmp_path, monkeypatch):
    """AC-1・AC-6・AC-9: 全区間の本文が返り、失敗は記録に残り、doctor が本文の喪失と区別する。 # [LOGIC]"""
    fake = _use(monkeypatch)
    _make_log_time_out(monkeypatch)
    text, runlog = _final(tmp_path)

    assert text == "発言1\n発言2\n発言3"
    assert fake.closed == 1
    events = _events(runlog)
    (event,) = [e for e in events if e["event"] == "file_transcription_cleanup_failed"]
    assert event["level"] == "warn"
    assert event["payload"] == {"target": "log", "error_type": "TimeoutError", "errno": errno.ETIMEDOUT}
    assert not _named(events, "post_meeting_transcription_failed")
    facts = "\n".join(doctor_facts.outcome_lines(doctor_facts.RunFacts("run", {}, events)))
    assert "これが原因で本文が失われることはない" in facts and "target: log" in facts
    assert "文字起こしの途中で例外が起きた" not in facts


@pytest.mark.parametrize("log_fails", [True, False])
def test_failed_interval_still_yields_the_recognized_text(tmp_path, monkeypatch, log_fails):
    """AC-2・AC-3: 1 区間だけ失敗したら、後片付けの成否によらず認識できた区間で続ける。 # [LOGIC]"""
    if log_fails:
        _make_log_time_out(monkeypatch)
    _use(monkeypatch, fail_interval=2)
    text, runlog = _final(tmp_path)

    assert text.startswith("【入力の制約】") and text.endswith("発言1\n発言3")
    events = _events(runlog)
    assert len(_named(events, "post_meeting_partial_input")) == 1
    assert len(_named(events, "file_transcription_cleanup_failed")) == int(log_fails)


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


def test_every_cleanup_step_runs_even_when_others_fail(tmp_path, monkeypatch):
    """AC-5: 途中の後片付けが失敗しても残りを終え、例外を上げない。2 回目は何もしない。 # [LOGIC]"""
    fake = _use(monkeypatch)
    _make_log_time_out(monkeypatch)
    restored, disabled = [], []
    monkeypatch.setattr(transcribe_cpp, "_lower_priority", lambda: ("below_normal", lambda: restored.append(1)))
    monkeypatch.setattr(faulthandler, "is_enabled", lambda: False)
    monkeypatch.setattr(faulthandler, "enable", lambda **_: None)
    monkeypatch.setattr(faulthandler, "disable", lambda: disabled.append(1))
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as runlog:
        loaded = transcribe_cpp.Loaded(tmp_path / "model", threads=1)

        def close():
            raise RuntimeError("閉じられない")

        fake.sessions[0].close = close
        loaded.close()
        loaded.close()

    assert (fake.closed, restored, disabled) == (1, [1], [1])
    failed = _named(_events(runlog), "file_transcription_cleanup_failed")
    assert [f["target"] for f in failed] == ["session", "log"]
    facts = "\n".join(doctor_facts.outcome_lines(doctor_facts.RunFacts("run", {}, _events(runlog))))
    assert "target: session" in facts and "target: log" in facts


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
