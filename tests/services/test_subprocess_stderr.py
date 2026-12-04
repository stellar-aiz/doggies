"""音声キャプチャ subprocess の stderr / exit code が診断へ届くことの検証（#552）。

実バイナリの代わりに「stderr を吐いて非 0 で即 exit する Python スクリプト」を stub として
起動し、``whisper.stream`` / ``systap.stream`` の両経路が同じ共有 seam を通って
``AudioSourceUnavailable`` になること、RunLog に exit code と stderr 末尾が残ることを見る。
"""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from unittest.mock import patch

import pytest

from doggies.domain.shepherd.ports import AudioSourceUnavailable
from doggies.services import systap, whisper
from doggies.services.runlog import RunLog
from doggies.services.subprocess_stderr import explain_stderr

_DEVICE_LESS_STDERR = [
    "load_backend: loaded CPU backend from ggml-cpu-haswell.dll",
    "init: found 0 capture devices:",
    "init: couldn't open an audio device for capture: WASAPI can't find requested audio endpoint",
    "SDL_main: audio.init() failed!",
]

_STALE_SYSTAP_STDERR = ["[systap] error: unknown argument: --stt-backend"]


async def _spawn_stub(
    *,
    stderr_lines: Sequence[str] = (),
    stdout_lines: Sequence[str] = (),
    exit_code: int = 1,
) -> asyncio.subprocess.Process:
    # 本物（whisper.cpp / systap）と同じく UTF-8 で書く。Windows の既定（cp932）にしない。
    script = (
        "import sys\n"
        "sys.stdout.reconfigure(encoding='utf-8')\n"
        "sys.stderr.reconfigure(encoding='utf-8')\n"
        f"for line in {json.dumps(list(stdout_lines))}:\n"
        "    sys.stdout.write(line + '\\n')\n"
        "sys.stdout.flush()\n"
        f"for line in {json.dumps(list(stderr_lines))}:\n"
        "    sys.stderr.write(line + '\\n')\n"
        "sys.stderr.flush()\n"
        f"sys.exit({exit_code})\n"
    )
    return await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        script,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )


def _stub_launcher(**stub_kwargs):
    async def _launch(*_args, **_kwargs):
        return await _spawn_stub(**stub_kwargs)

    return _launch


def _events(runlog: RunLog) -> list[dict]:
    return [json.loads(line) for line in runlog.events_path.read_text().splitlines() if line.strip()]


# ============================================================================
# AC-A1 / AC-A4 — whisper-stream 経路
# ============================================================================


@pytest.mark.asyncio
async def test_whisper_startup_death_raises_with_exit_code_and_stderr():
    queue: asyncio.Queue[str] = asyncio.Queue()
    launcher = _stub_launcher(stderr_lines=_DEVICE_LESS_STDERR, exit_code=1)

    with patch("doggies.services.whisper._start_whisper_process", launcher):
        with pytest.raises(AudioSourceUnavailable) as excinfo:
            await whisper.stream(queue, ready_event=asyncio.Event())

    message = excinfo.value.message
    assert "終了コード: 1" in message
    assert "found 0 capture devices" in message


@pytest.mark.asyncio
async def test_whisper_device_less_stderr_becomes_actionable_japanese():
    """AC-A4: 「録音デバイスが見つかりません」に翻訳され、「タイムアウト」とは言わない。"""
    queue: asyncio.Queue[str] = asyncio.Queue()
    launcher = _stub_launcher(stderr_lines=_DEVICE_LESS_STDERR, exit_code=1)

    with patch("doggies.services.whisper._start_whisper_process", launcher):
        with pytest.raises(AudioSourceUnavailable) as excinfo:
            await whisper.stream(queue, ready_event=asyncio.Event())

    message = excinfo.value.message
    assert "録音デバイスが見つかりません" in message
    assert "タイムアウト" not in message


@pytest.mark.asyncio
async def test_whisper_clean_exit_does_not_raise():
    queue: asyncio.Queue[str] = asyncio.Queue()
    launcher = _stub_launcher(stdout_lines=["おはようございます、始めましょう"], exit_code=0)

    with patch("doggies.services.whisper._start_whisper_process", launcher):
        await whisper.stream(queue, ready_event=asyncio.Event())

    assert queue.get_nowait() == "おはようございます、始めましょう"


@pytest.mark.asyncio
async def test_whisper_death_after_ready_is_not_reported_as_startup_failure():
    """ready 到達後の死は ``SttEngineDied`` 経路（#1097 / #1267）の担当なので送出しない。"""
    queue: asyncio.Queue[str] = asyncio.Queue()
    ready = asyncio.Event()
    launcher = _stub_launcher(
        stdout_lines=["先に一行だけ喋ってから落ちるケース"],
        stderr_lines=["something exploded mid-session"],
        exit_code=1,
    )

    with patch("doggies.services.whisper._start_whisper_process", launcher):
        await whisper.stream(queue, ready_event=ready)

    assert ready.is_set()


# ============================================================================
# AC-A2 — systap 経路（同じ seam を通る）
# ============================================================================


@pytest.mark.asyncio
async def test_systap_startup_death_raises_with_exit_code_and_stderr():
    queue: asyncio.Queue[str] = asyncio.Queue()
    launcher = _stub_launcher(stderr_lines=_STALE_SYSTAP_STDERR, exit_code=1)

    with patch("doggies.services.systap._start_systap_process", launcher):
        with pytest.raises(AudioSourceUnavailable) as excinfo:
            await systap.stream(queue, ready_event=asyncio.Event())

    message = excinfo.value.message
    assert "終了コード: 1" in message
    assert "unknown argument: --stt-backend" in message
    assert "make systap" in message


@pytest.mark.asyncio
async def test_systap_ready_signal_suppresses_startup_failure():
    queue: asyncio.Queue[str] = asyncio.Queue()
    launcher = _stub_launcher(
        stdout_lines=[systap.READY_SIGNAL],
        stderr_lines=["late failure"],
        exit_code=1,
    )

    with patch("doggies.services.systap._start_systap_process", launcher):
        await systap.stream(queue, ready_event=asyncio.Event())


# ============================================================================
# AC-A3 — RunLog に exit code と stderr 末尾が残る
# ============================================================================


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("module", "target", "stderr_lines"),
    [
        ("whisper", "doggies.services.whisper._start_whisper_process", _DEVICE_LESS_STDERR),
        ("systap", "doggies.services.systap._start_systap_process", _STALE_SYSTAP_STDERR),
    ],
)
async def test_startup_death_is_recorded_in_runlog(tmp_path: Path, module, target, stderr_lines):
    queue: asyncio.Queue[str] = asyncio.Queue()
    stream = whisper.stream if module == "whisper" else systap.stream

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as runlog:
        with patch(target, _stub_launcher(stderr_lines=stderr_lines, exit_code=1)):
            with pytest.raises(AudioSourceUnavailable):
                await stream(queue, ready_event=asyncio.Event())

    died = [e for e in _events(runlog) if e["event"] == "audio_subprocess_died"]
    assert len(died) == 1
    payload = died[0]["payload"]
    assert payload["returncode"] == 1
    assert stderr_lines[-1] in payload["stderr_tail"]


# ============================================================================
# explain_stderr — 既知パターンの翻訳表
# ============================================================================


class TestExplainStderr:
    def test_capture_device_absence(self):
        assert "録音デバイスが見つかりません" in (explain_stderr("init: found 0 capture devices:") or "")

    def test_sdl_audio_init_failure(self):
        assert "録音デバイス" in (explain_stderr("SDL_main: audio.init() failed!") or "")

    def test_stale_systap_binary(self):
        assert "make systap" in (explain_stderr("[systap] error: unknown argument: --source") or "")

    def test_corrupted_ggml_model(self):
        """#1755-AC5: テンソル読み込み失敗を取り直し導線つきの日本語へ変換する。 # [LOGIC]"""
        # 報告された whisper-stream の stderr 末尾（#1755）。
        tail = "\n".join(
            [
                "whisper_model_load: model size    =  590.74 MB",
                "whisper_model_load: ERROR not all tensors loaded from model file - expected 587, got 223",
                "whisper_init_with_params_no_state: failed to load model",
                "error: failed to initialize whisper context",
            ]
        )
        message = explain_stderr(tail)
        assert message is not None
        assert "壊れています" in message
        assert "doggies deps ensure --stt-models" in message

    def test_unknown_pattern_is_not_guessed(self):
        assert explain_stderr("segmentation fault") is None
