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
    inspect.assert_awaited_once_with(test=True, tone=True)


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
        call(test=False, tone=False),
        call(test=True, tone=False),
        call(test=True, tone=True),
        call(test=False, tone=False),
    ]
    result = runner.invoke(cli, ["shepherd", "listen", "--audio-check"], input="s\n")
    assert result.exit_code == 0, result.output
    start.assert_called_once()
