"""transcribe.cpp の偽物（#3170）。

実物の native とモデルは CI で動かせないので、``transcribe_cpp`` モジュールだけを差し替える。

差し込み（``Held``・始めた印・優先度・観測の項目）は本物を通す。子プロセスのテストからも使えるよう、
pytest に依存しない形で置く。
"""

from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any


class Aborted(RuntimeError):
    pass


class OutputRepetition(RuntimeError):
    partial_result: Any = None


class ModelLoadError(RuntimeError):
    pass


class FakeTranscribeCpp:
    """``transcribe_cpp`` の、doggies が使う面だけ。"""

    def __init__(
        self,
        *,
        load_error: Exception | None = None,
        block_on: int | None = None,
        on_run: Any = None,
        text: Any = None,
    ) -> None:
        self.load_error = load_error
        self.block_on = block_on
        self.on_run = on_run
        #: 区間の番号（1 から）→ 本文。省くと ``本文{番号}（{サンプル数}）``。
        self.text = text
        self.loads: list[tuple[str, str]] = []
        self.runs: list[str] = []
        #: 区間ごとに渡された PCM（#3215。形式を直したかを試験が見る）。
        self.pcms: list[Any] = []
        self.sessions: list[FakeSession] = []
        self.closed = 0
        self.log_callback: Any = None
        self.errors = SimpleNamespace(Aborted=Aborted, ModelLoadError=ModelLoadError, OutputRepetition=OutputRepetition)

    def set_log_callback(self, handler: Any) -> None:
        self.log_callback = handler

    def Model(self, path: str, *, backend: str) -> FakeModel:  # noqa: N802 — 実物の名前に合わせる
        self.loads.append((Path(path).name, backend))
        if self.log_callback is not None:
            self.log_callback(1, "whisper: using cpu backend (strict)\n")
        if self.load_error is not None:
            raise self.load_error
        return FakeModel(self)

    def native_version(self) -> str:
        return "0.4.2"

    def native_provider(self) -> str:
        return "transcribe-cpp-native"

    def backends(self) -> list[SimpleNamespace]:
        return [SimpleNamespace(name="CPU")]


class FakeModel:
    arch = "whisper"
    variant = "whisper-large-v3"

    def __init__(self, module: FakeTranscribeCpp) -> None:
        self.module = module

    def session(self, *, n_threads: int) -> FakeSession:
        session = FakeSession(self.module, n_threads)
        self.module.sessions.append(session)
        return session

    def close(self) -> None:
        self.module.closed += 1


class FakeSession:
    def __init__(self, module: FakeTranscribeCpp, n_threads: int) -> None:
        self.module = module
        self.n_threads = n_threads
        self.cancelled = threading.Event()
        self.running = threading.Event()

    def run(self, pcm: Any, *, language: str, timestamps: str) -> SimpleNamespace:
        assert timestamps == "none"
        number = len(self.module.runs) + 1
        self.module.runs.append(language)
        self.module.pcms.append(pcm)
        if self.module.on_run is not None:
            self.module.on_run(number)
        if self.module.block_on == number:
            self.running.set()
            self.cancelled.wait(timeout=10)
            raise Aborted("cancelled")
        timings = SimpleNamespace(load_ms=120.0, mel_ms=3.5, encode_ms=2800.0, decode_ms=95.0)
        text = self.module.text(number) if self.module.text is not None else f"本文{number}（{len(pcm)}）"
        return SimpleNamespace(text=text, timings=timings)

    def cancel(self) -> None:
        self.cancelled.set()

    def close(self) -> None:
        pass


def install(monkeypatch: Any, fake: FakeTranscribeCpp) -> None:
    """``services.transcribe_cpp`` が実物の代わりに偽物を import するようにする。"""
    from doggies.services import transcribe_cpp

    monkeypatch.setattr(transcribe_cpp, "_import_module", lambda: (fake, 0.01))
    monkeypatch.setattr(transcribe_cpp, "_module", fake)
    monkeypatch.setattr(transcribe_cpp, "installed", lambda: True)
