"""``shepherd listen`` のローカル録音（``audio.wav``）が sounddevice 未導入で無言スキップ
される件の予告（#1937）。

従来は ``_record_local_audio``（adapters.py）が ``log.debug`` 1 行で無言 return し、
録音が残っていないことに誰も気づけなかった（再議事録化 = ``shepherd ingest`` / regenerate が
成立しない）。セッションは止めず、開始時に TUI / wire へ 1 回だけ知らせる。
"""

from __future__ import annotations

import io
import json

import pytest

from doggies.commands.shepherd import listen
from doggies.paths import user_config_dir


def _run(tmp_path, monkeypatch, *, sounddevice: bool, join_url: str | None = None) -> list[dict]:
    async def noop(*_args, **_kwargs):
        return None

    monkeypatch.setattr(listen, "_listen", noop)
    monkeypatch.setattr(listen, "sounddevice_available", lambda: sounddevice)

    wire = io.StringIO()
    listen.run_listen(str(tmp_path), join_url=join_url, wire_out=wire)
    return [json.loads(line) for line in wire.getvalue().splitlines() if line.strip()]


def _warnings(envelopes: list[dict]) -> list[str]:
    return [e["payload"]["message"] for e in envelopes if e["event"] == "warning"]


def test_missing_sounddevice_warns_once_at_session_start(tmp_path, monkeypatch):
    """未導入なら listen（--join なし）開始時に warning が 1 本出る（セッションは止まらない）。"""
    envelopes = _run(tmp_path, monkeypatch, sounddevice=False)

    messages = [m for m in _warnings(envelopes) if "sounddevice" in m]
    assert len(messages) == 1
    assert "再議事録化" in messages[0]
    # 開始側に出ること（走り切ってから知らせても手遅れ）。
    assert [e["event"] for e in envelopes].index("warning") < [e["event"] for e in envelopes].index("session_ended")


def test_missing_sounddevice_is_recorded_in_the_runlog(tmp_path, monkeypatch):
    """事後診断が ``events.jsonl`` だけで「予告は出ていた」に届く。"""
    _run(tmp_path, monkeypatch, sounddevice=False)

    (events_path,) = (tmp_path / ".doggies" / "logs" / "shepherd").glob("*-listen/events.jsonl")
    records = [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    warned = [r for r in records if r["event"] == "preflight_warning" and r["payload"]["key"] == "sounddevice"]
    assert len(warned) == 1


def test_available_sounddevice_is_silent(tmp_path, monkeypatch):
    """sounddevice が使えるなら listen（--join なし）でも警告は出ない（回帰防止）。"""
    envelopes = _run(tmp_path, monkeypatch, sounddevice=True)

    assert [m for m in _warnings(envelopes) if "sounddevice" in m] == []


def test_join_mode_is_silent_regardless_of_sounddevice(tmp_path, monkeypatch):
    """--join は AudioPipeline の tee で保存し sounddevice を使わないため、未導入でも対象外。"""
    envelopes = _run(tmp_path, monkeypatch, sounddevice=False, join_url="https://teams.microsoft.com/meet/xxx")

    assert [m for m in _warnings(envelopes) if "sounddevice" in m] == []


# ---------------------------------------------------------------------------
# listen_start は会議中の助言の配信先（#1951 の ``advice``）をもう持たない（#3185）
# ---------------------------------------------------------------------------
# doctor.md は「``advice`` キーがあれば #3185 より前の run」と読む。新しい run に残すと誤読させる。


def _listen_start_payload(tmp_path, monkeypatch, *, listen_fn=None) -> dict:
    async def noop(*_args, **_kwargs):
        return None

    monkeypatch.setattr(listen, "_listen", listen_fn or noop)
    monkeypatch.setattr(listen, "sounddevice_available", lambda: True)

    listen.run_listen(str(tmp_path))

    (events_path,) = (tmp_path / ".doggies" / "logs" / "shepherd").glob("*-listen/events.jsonl")
    records = [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    (start,) = [r for r in records if r["event"] == "listen_start"]
    return start["payload"]


def test_listen_start_has_no_advice_field(tmp_path, monkeypatch):
    """会議中の助言は無くなった（#3185）。新しい run の ``listen_start`` に ``advice`` は無い。 # [LOGIC]"""
    payload = _listen_start_payload(tmp_path, monkeypatch)
    assert "advice" not in payload
    assert "interval" not in payload  # 助言の間隔も #3185 で無くなった


# ---------------------------------------------------------------------------
# 会議中の文字起こしの設定（``whisper.realtime_transcription``）は撤去した（#3185）。古い値が残っていても
# 効かせず、RunLog に名前を 1 回残す。設定ファイルは書き換えない。
# ---------------------------------------------------------------------------


def _runlog_records(tmp_path) -> list[dict]:
    (events_path,) = (tmp_path / ".doggies" / "logs" / "shepherd").glob("*-listen/events.jsonl")
    return [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines() if line.strip()]


@pytest.mark.parametrize("value", [True, False])
@pytest.mark.parametrize("join_url", [None, "https://teams.microsoft.com/meet/xxx"])
def test_stale_live_setting_is_ignored_and_recorded_once(tmp_path, monkeypatch, value, join_url):
    """listen と host の join で、古い値を効かせず ``settings_ignored`` を 1 回残し、ファイルを変えない。 # [LOGIC]"""
    from pathlib import Path

    home = tmp_path / "home"
    settings_path = user_config_dir(home) / "settings.json"
    settings_path.parent.mkdir(parents=True)
    stale = json.dumps({"whisper": {"system_audio": True, "realtime_transcription": value}}).encode("utf-8")
    settings_path.write_bytes(stale)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    project = tmp_path / "proj"
    project.mkdir()
    seen: dict = {}

    async def capture(*_args, **kwargs):
        seen.update(kwargs)
        return None

    monkeypatch.setattr(listen, "_listen", capture)
    monkeypatch.setattr(listen, "sounddevice_available", lambda: True)
    listen.run_listen(str(project), join_url=join_url)

    records = _runlog_records(project)
    ignored = [r for r in records if r["event"] == "settings_ignored"]
    assert [r["payload"] for r in ignored] == [{"keys": ["whisper.realtime_transcription"]}]
    (start,) = [r for r in records if r["event"] == "listen_start"]
    assert "realtime_transcription" not in start["payload"]
    assert "realtime_transcription" not in seen
    assert settings_path.read_bytes() == stale


def test_no_stale_setting_records_nothing(tmp_path, monkeypatch):
    """古い値が無ければ ``settings_ignored`` は出さない。 # [LOGIC]"""
    _listen_start_payload(tmp_path, monkeypatch)
    assert not [r for r in _runlog_records(tmp_path) if r["event"] == "settings_ignored"]


def test_capture_only_pre_stage_does_not_read_the_setting(tmp_path, monkeypatch):
    """コンテナ内の前段はコンテナの HOME を読むことになるので記録しない（host の join が記録する）。 # [LOGIC]"""
    from doggies.models.settings import Settings

    def fail():
        raise AssertionError("capture_only で user 層の設定を読んだ")

    monkeypatch.setattr(Settings, "load_user", staticmethod(fail))

    async def noop(*_args, **_kwargs):
        return None

    monkeypatch.setattr(listen, "_listen", noop)
    monkeypatch.setattr(listen, "sounddevice_available", lambda: True)
    listen.run_listen(str(tmp_path), join_url="https://zoom.us/j/1", capture_only=True, post_meeting=False)
    assert not [r for r in _runlog_records(tmp_path) if r["event"] == "settings_ignored"]


# ---------------------------------------------------------------------------
# listen_start.join_url は passcode を redact 済みで残る（RunLog は project 配下 = OneDrive
# 同期先になりうる #2237）
# ---------------------------------------------------------------------------


def test_listen_start_redacts_join_url_passcode(tmp_path, monkeypatch):
    """招待 URL の ``p=`` は ``<redacted>`` に落ち、生の passcode は RunLog に一切残らない。

    # [LOGIC] AC-2
    """

    async def noop(*_args, **_kwargs):
        return None

    monkeypatch.setattr(listen, "_listen", noop)
    monkeypatch.setattr(listen, "sounddevice_available", lambda: True)

    join_url = "https://teams.microsoft.com/meet/123456789012345?p=TESTPASSCODE"
    listen.run_listen(str(tmp_path), join_url=join_url)

    (events_path,) = (tmp_path / ".doggies" / "logs" / "shepherd").glob("*-listen/events.jsonl")
    text = events_path.read_text(encoding="utf-8")
    assert "TESTPASSCODE" not in text

    records = [json.loads(line) for line in text.splitlines() if line.strip()]
    (start,) = [r for r in records if r["event"] == "listen_start"]
    assert start["payload"]["join_url"] == "https://teams.microsoft.com/meet/123456789012345?p=<redacted>"
