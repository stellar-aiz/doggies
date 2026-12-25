"""音声や大きな重みを持たずに、読み込みと認識を観測する。"""

import threading
from doggies.services import file_transcription as ft


class ModelLoadError(RuntimeError):
    pass


class FakeModel:
    def __init__(self, owner, threads):
        self.owner = owner
        self.n_threads = threads
        self.running = threading.Event()
        self.cancelled = threading.Event()

    def run(self, pcm):
        f = self.owner
        f.runs.append("ja")
        f.pcms.append(pcm)
        n = len(f.runs)
        if f.on_run:
            f.on_run(n)
        if f.block_on == n:
            self.running.set()
            self.cancelled.wait(timeout=5)
        return f.text(n) if f.text else f"本文{n}（{len(pcm)}）"

    def close(self):
        self.cancelled.set()
        self.owner.closed += 1


class FakeOnnx:
    def __init__(self, *, load_error=None, block_on=None, on_run=None, text=None):
        self.load_error = load_error
        self.block_on = block_on
        self.on_run = on_run
        self.text = text
        self.loads = []
        self.sessions = []
        self.pcms = []
        self.runs = []
        self.closed = 0

    def load(self, path, threads, *, loader):
        self.loads.append((path.name, loader))
        if self.load_error:
            raise self.load_error
        item = FakeModel(self, threads)
        self.sessions.append(item)
        return item


def install(monkeypatch, fake):
    monkeypatch.setattr(ft.onnx_speech, "Loaded", fake.load)
    monkeypatch.setattr(ft, "_onnx_speech_unready", lambda *_: None)
    monkeypatch.setattr(ft.speech_analyzer, "is_available", lambda: False)
