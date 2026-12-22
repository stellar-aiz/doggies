"""会議前の確認と開始の境界。"""

import json
from unittest.mock import AsyncMock, Mock, call

from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.shepherd import audio_devices, listen


def _snapshot():
    return {
        "devices": [
            dict(source="remote", id="x", name="機器A", default=True, peak=0.9),
            dict(source="remote", id="y", name="機器B", default=False, peak=None),
        ],
        "inputs": {
            "onsite": dict(state="failed", peak=None, name=None, id=None),
            "remote": dict(state="silent", peak=0.0, name="機器B", id="y"),
        },
        "errors": {"onsite": "マイクを確認してください"},
    }


def test_audio_check_json(monkeypatch):
    inspect = AsyncMock(return_value=_snapshot())
    monkeypatch.setattr(audio_devices, "inspect_audio", inspect)
    runner = CliRunner()
    result = runner.invoke(cli, ["shepherd", "audio-check", "--json", "--tone"])
    assert result.exit_code == 2
    inspect.assert_not_called()
    result = runner.invoke(cli, ["shepherd", "audio-check", "--json", "--test", "--tone"])
    assert result.exit_code == 0, result.output
    assert len(result.stdout.splitlines()) == 1
    assert json.loads(result.stdout) == _snapshot()
    inspect.assert_awaited_once_with(test=True, tone=True, devices={})


def test_listen_audio_check_prompt(monkeypatch):
    inspect = AsyncMock(return_value=_snapshot())
    start = Mock()
    monkeypatch.setattr(audio_devices, "inspect_audio", inspect)
    monkeypatch.setattr(listen, "run_listen", start)
    runner = CliRunner()
    result = runner.invoke(cli, ["shepherd", "listen", "--audio-check"], input="m\nt\nr\nq\n")
    assert result.exit_code == 0, result.output
    for word in ("機器A", "機器B", "未測定", "無音", "取得失敗", "実収音", "0.9"):
        assert word in result.output
    assert "入力あり" not in result.output
    start.assert_not_called()
    assert inspect.await_args_list == [
        call(test=False, tone=False, devices={}),
        call(test=True, tone=False, devices={}),
        call(test=True, tone=True, devices={}),
        call(test=False, tone=False, devices={}),
    ]
    result = runner.invoke(cli, ["shepherd", "listen", "--audio-check"], input="s\n")
    assert result.exit_code == 0, result.output
    start.assert_called_once()


def test_selected_devices_are_used_for_test_and_recording(monkeypatch):
    inspect = AsyncMock(return_value=_snapshot())
    start = Mock()
    monkeypatch.setattr(audio_devices, "inspect_audio", inspect)
    monkeypatch.setattr(listen, "run_listen", start)
    result = CliRunner().invoke(
        cli, ["shepherd", "listen", "--audio-check", "--microphone-id", "mic1"], input="d\n4\nm\nd\n1\ns\n"
    )
    assert result.exit_code == 0, result.output
    assert call(test=True, tone=False, devices={"onsite": "mic1", "remote": "y"}) in inspect.await_args_list
    assert start.call_args.kwargs["devices"] == {"remote": "y"}
    assert not start.call_args.kwargs["audio_control"]


def test_bad_id_and_control_outside_json_are_refused(monkeypatch):
    start = Mock()
    monkeypatch.setattr(listen, "run_listen", start)
    for args in (["--audio-control"], ["--microphone-id=--help"], ["--microphone-id", "https://bad.test"]):
        result = CliRunner().invoke(cli, ["shepherd", "listen", *args])
        assert result.exit_code == 2
        assert "bad.test" not in result.output
    start.assert_not_called()


async def test_audio_control_validates_bounded_utf8_lines_and_never_logs_their_values(monkeypatch):
    import asyncio
    from doggies.commands.shepherd import audio_control

    selected = Mock()
    log = Mock()
    monkeypatch.setattr(audio_control, "current_runlog", lambda: log)
    monkeypatch.setattr(audio_control.sys, "stdin", Mock(fileno=lambda: 0))
    read = Mock(
        side_effect=[
            b'{"source":"onsite","device_id":"mic1"}\n{"source":"re',
            b'mote","device_id":"{0.0.0.00000000}.{A-B}"}\r\n'
            b'{"source":"remote","device_id":"https://secret.test"}\n'
            b'{"source":"remote","device_id":"--help"}\n'
            b'{"source":"remote","device_id":1}\n'
            b'{"source":"remote","device_id":null,"device_id":null}\n'
            b'{"source":"remote","device_id":null,"extra":true}\n'
            b'{"source":"meeting","device_id":null}\n'
            b'{"source":"remote"}\n\xff\n',
            b"x" * 4096,
            b'{"source":"onsite","device_id":null}\n{"source":"remote","device_id":null}\n',
            OSError(),
        ]
    )
    monkeypatch.setattr(audio_control, "_read_pipe", read)
    await audio_control.read_audio_control(selected, asyncio.Event())
    assert selected.call_args_list == [
        call("onsite", "mic1"),
        call("remote", "{0.0.0.00000000}.{A-B}"),
        call("remote", None),
    ]
    assert log.event_sync.call_count == 10
    assert "secret.test" not in str(log.mock_calls)
    assert "--help" not in str(log.mock_calls)


def test_selection_is_separate_from_live_signal():
    import io
    from doggies.commands.shepherd.event_handlers import emit_wire_event
    from doggies.domain.shepherd.events import AudioDeviceSelected, AudioInputStatus

    out = io.StringIO()
    emit_wire_event(AudioDeviceSelected("remote", None), out)
    emit_wire_event(AudioInputStatus("remote", "waiting"), out)
    selection, status = map(json.loads, out.getvalue().splitlines())
    assert selection["event"] == "audio_device_selected"
    assert selection["payload"] == {"source": "remote", "device_id": None}
    assert status["payload"]["state"] == "waiting"


async def test_only_interactive_windows_listen_can_wait_for_reselection(monkeypatch):
    import asyncio
    from doggies.commands.shepherd import audio_control

    stop, mic, app = asyncio.Event(), Mock(), Mock()
    read = AsyncMock()
    monkeypatch.setattr(audio_control, "read_audio_control", read)
    monkeypatch.setattr(listen, "sys", Mock(platform="darwin"))
    assert listen._audio_controls(app, mic, stop, enabled=True) is None
    monkeypatch.setattr(listen, "sys", Mock(platform="win32"))
    assert listen._audio_controls(None, mic, stop, enabled=False) is None
    mic.enable_device_selection.assert_not_called()
    assert listen._audio_controls(app, mic, stop, enabled=False) is None
    mic.enable_device_selection.assert_called_once()
    app.enable_audio_selection.assert_called_once_with(audio_devices.inspect_audio, mic.select_device)
    read.assert_not_called()
    task = listen._audio_controls(None, mic, stop, enabled=True)
    assert task is not None
    await task
    assert mic.enable_device_selection.call_count == 2
    read.assert_awaited_once_with(mic.select_device, stop)


def test_fixed_device_setup_error_reaches_python():
    from doggies.commands.shepherd.pcm_capture import SystemPCMCapture

    capture = SystemPCMCapture()
    line = '[systap] error: capture setup failed: Ok(Err("fixed_device_lost: disconnected"))'
    capture._diagnostic(line, None)
    assert capture.last_error == "[systap] error: capture setup failed: fixed_device_lost"
