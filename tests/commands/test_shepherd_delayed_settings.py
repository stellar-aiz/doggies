"""user設定の保存・不正値・録音開始時のスナップショット。"""

import json
from pathlib import Path

import pytest

from doggies.commands import project_settings as settings_command
from doggies.commands.shepherd.listen_audio import ListenAudioSource
from doggies.models.settings import Settings

KEY = "shepherd.delayed_transcription_minutes"


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    return tmp_path


@pytest.mark.parametrize("value", [0, 1, 8, 60])
def test_user_round_trip_and_project_override_ignored(isolated, value):
    settings_command.set_value(isolated, KEY, str(value))
    assert Settings.load_user().delayed_transcription_minutes == value
    (isolated / ".doggies").mkdir(exist_ok=True)
    (isolated / ".doggies/settings.json").write_text(json.dumps({"shepherd": {"delayed_transcription_minutes": 5}}))
    spec = settings_command.FIELDS[KEY]
    assert settings_command._resolve_read(isolated, None, spec=spec).delayed_transcription_minutes == value
    with pytest.raises(settings_command.SettingsKeyError, match="user"):
        settings_command.set_value(isolated, KEY, "8", layer="project")


@pytest.mark.parametrize("value", ["true", "false", "8.0", "-1", "61", '"8"', "null", "abc"])
def test_invalid_cli_value_does_not_replace_setting(isolated, value):
    settings_command.set_value(isolated, KEY, "8")
    before = Settings.user_path().read_bytes()
    with pytest.raises(settings_command.SettingsKeyError):
        settings_command.set_value(isolated, KEY, value)
    assert Settings.user_path().read_bytes() == before


@pytest.mark.parametrize("value", [True, False, 8.0, -1, 61, "8", None, {}, []])
def test_invalid_direct_edit_disables_with_reason(value):
    loaded = Settings.from_dict({"shepherd": {"delayed_transcription_minutes": value}})
    assert loaded.delayed_transcription_minutes == 0
    assert loaded.delayed_transcription_invalid == "invalid_minutes"


def test_missing_is_off_and_changes_apply_only_to_next_recording(isolated):
    assert Settings.load_user().delayed_transcription_minutes == 0
    settings_command.set_value(isolated, KEY, "8")
    source = ListenAudioSource(isolated / "session", language="ja")
    settings_command.set_value(isolated, KEY, "0")
    assert source._delayed_minutes == 8
    assert ListenAudioSource(isolated / "next", language="ja")._delayed_minutes == 0
    facts = settings_command.FIELDS[KEY].facts
    assert facts is not None
    assert facts() == {"default_on_minutes": 8, "max_minutes": 60}
