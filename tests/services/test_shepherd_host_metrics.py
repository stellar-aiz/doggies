"""会議後の文字起こしの観測に使う PC の状態の読み取り（#2954）。

Windows の ctypes 経路は windows-ci（windows-latest）で実際の Win32 API を呼んで確かめる。
"""

import os
import subprocess
import sys
import time

import pytest

from doggies.services import shepherd_host_metrics as metrics

_WINDOWS = sys.platform == "win32"


def test_cpu_counts_report_logical_and_physical_or_why_not():
    counts = metrics.cpu_counts()
    assert counts["logical_processors"] == os.cpu_count()
    if counts["physical_cores"] is None:
        assert counts["physical_cores_source"].startswith("unavailable")
    else:
        assert 1 <= counts["physical_cores"] <= counts["logical_processors"]


def test_awake_clock_names_the_clock_and_advances():
    first, name = metrics.awake_clock()
    time.sleep(0.02)
    second, _ = metrics.awake_clock()
    assert second > first
    assert name == ("QueryUnbiasedInterruptTime" if _WINDOWS else "monotonic")


def test_system_snapshot_names_what_it_could_not_read():
    snapshot = metrics.system_snapshot()
    if _WINDOWS:
        assert snapshot.cpu_ticks and snapshot.memory_available_mb and "system_cpu" not in snapshot.unavailable
    else:
        assert snapshot.cpu_ticks is None
        assert metrics.system_cpu_percent(snapshot, metrics.system_snapshot()) is None
    if snapshot.memory_available_mb is None:
        assert "memory" in snapshot.unavailable


def test_transcriber_names_are_matched_by_stem():
    assert metrics._stem(r"C:\tools\whisper-cli.exe") == "whisper-cli"
    assert metrics._stem("/opt/homebrew/bin/whisper-cli") == "whisper-cli"
    assert metrics._stem("Doggies-Speech") == "doggies-speech"
    count, source = metrics.running_transcribers()
    assert source in {"ps", "CreateToolhelp32Snapshot"} and isinstance(count, int) and count >= 0


@pytest.mark.skipif(_WINDOWS, reason="POSIX の子プロセスの CPU 時間")
def test_children_cpu_snapshot_grows_after_a_child_exits():
    before = metrics.children_cpu_snapshot()
    subprocess.run([sys.executable, "-c", "sum(range(3_000_000))"], check=True)
    after = metrics.children_cpu_snapshot()
    assert before is not None and after is not None and after[0] > before[0] and after[1] > 0


@pytest.mark.skipif(not _WINDOWS, reason="Win32 API")
def test_windows_system_cpu_percent_is_between_zero_and_hundred():
    before = metrics.system_snapshot()
    sum(range(2_000_000))
    percent = metrics.system_cpu_percent(before, metrics.system_snapshot())
    assert percent is None or 0 <= percent <= 100
    assert metrics.cpu_counts()["physical_cores_source"] == "GetLogicalProcessorInformationEx"


@pytest.mark.skipif(_WINDOWS, reason="POSIX の実行ファイル（shebang）")
@pytest.mark.asyncio
async def test_whisper_cli_returns_its_observations_without_changing_its_arguments(tmp_path, monkeypatch):
    """whisper-cli の起動引数は変えず、観測値を戻り値で返す（#2954 AC-14）。"""
    from doggies.services import whisper

    argv_file = tmp_path / "argv.txt"
    binary = tmp_path / "whisper-cli"
    binary.write_text(
        "#!/bin/sh\n"
        f'printf "%s\\n" "$@" > "{argv_file}"\n'
        "echo 発言\n"
        "echo 'whisper_print_timings:    total time =   10.00 ms' >&2\n"
    )
    binary.chmod(0o755)
    model = tmp_path / "model.bin"
    monkeypatch.setattr(whisper, "preflight_file", lambda language, **_: (binary, model))
    monkeypatch.setattr(whisper.os, "cpu_count", lambda: 6)
    # 偽 whisper-cli はすぐ終わるので、本物の setpriority だと下げる前に回収されうる（#3045）。
    # 優先度を下げる処理そのものは test_whisper_file_priority.py が検査する
    lowered = []
    monkeypatch.setattr(whisper.os, "setpriority", lambda *a: lowered.append(a))
    spawned = []
    run = await whisper.run_file(tmp_path / "a.wav", on_spawn=spawned.append)
    assert run.text == "発言"
    threads = "4"
    expected = ["--model", str(model), "--language", "ja", "--threads", threads, "--no-timestamps"]
    assert argv_file.read_text().splitlines() == [*expected, str(tmp_path / "a.wav")]
    assert run.engine == "whisper-cli" and run.threads == int(threads) and run.priority == "below_normal"
    assert run.returncode == 0 and b"total time" in run.stderr
    assert len(spawned) == 1 and isinstance(spawned[0], int)
    assert await whisper.transcribe_file(tmp_path / "a.wav") == "発言"
    assert [(which, nice) for which, _, nice in lowered] == [(whisper.os.PRIO_PROCESS, 10)] * 2
    assert lowered[0][1] == spawned[0]
