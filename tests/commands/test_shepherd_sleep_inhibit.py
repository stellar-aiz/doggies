"""Windows sleep requests belong to individual recording sessions."""

from unittest.mock import Mock

import pytest

from doggies.commands.shepherd import listen, sleep_inhibit


@pytest.mark.skipif(sleep_inhibit.sys.platform != "win32", reason="Windows power API")
def test_windows_requests_are_independent():
    log = Mock()
    first = sleep_inhibit.SleepInhibitor(log)
    second = sleep_inhibit.SleepInhibitor(log)
    try:
        first.start()
        second.start()
        assert first._handle is not None
        assert second._handle is not None
        first.close()
        assert second._handle is not None
        assert log.event_sync.call_count == 3
    finally:
        first.close()
        second.close()


@pytest.mark.parametrize("join_url", [None, "https://teams.microsoft.com/meet/test"])
@pytest.mark.parametrize("fails", [False, True])
def test_session_releases_on_completion_or_error(tmp_path, monkeypatch, join_url, fails):
    events = []

    class Inhibitor:
        def __init__(self, _log):
            pass

        def start(self):
            events.append("start")

        def close(self):
            events.append("close")

    async def fake_listen(*_args, **kwargs):
        assert kwargs["sleep_inhibitor"] is not None
        events.append("listen")
        if fails:
            raise RuntimeError("capture failed")

    monkeypatch.setattr(listen, "SleepInhibitor", Inhibitor)
    monkeypatch.setattr(listen, "require_join_browser", lambda: object)
    monkeypatch.setattr(listen, "_listen", fake_listen)
    if fails:
        with pytest.raises(RuntimeError, match="capture failed"):
            listen.run_listen(str(tmp_path), join_url=join_url)
    else:
        listen.run_listen(str(tmp_path), join_url=join_url)
    assert events == ["start", "listen", "close"]


def test_acquisition_failure_is_logged_and_does_not_raise(monkeypatch):
    log = Mock()
    monkeypatch.setattr(sleep_inhibit.sys, "platform", "win32")
    monkeypatch.setattr(sleep_inhibit.ctypes, "WinDLL", Mock(side_effect=OSError("denied")), raising=False)
    inhibitor = sleep_inhibit.SleepInhibitor(log)
    inhibitor.start()
    inhibitor.close()
    assert log.event_sync.call_args.args[0] == "sleep_inhibit_failed"
    assert "denied" in log.event_sync.call_args.kwargs["error"]


@pytest.mark.parametrize("fails", [False, True])
def test_listen_records_the_meeting_language_before_recording(tmp_path, monkeypatch, fails):
    """#3098-AC-1: 聴取は録音の前に、session の manifest へ会議の言語を残す（途中で落ちても残る）。 # [LOGIC]"""
    from doggies.services import shepherd_session_manifest as session_manifest
    from doggies.paths import SESSIONS_DIR

    seen = {}

    async def fake_listen(*_args, **kwargs):
        session_dir = tmp_path / SESSIONS_DIR / kwargs["session_ts"]
        seen["at_start"] = session_manifest.read(session_dir)
        seen["files"] = sorted(p.name for p in session_dir.iterdir())
        if fails:
            raise RuntimeError("capture failed")

    monkeypatch.setattr(listen, "_listen", fake_listen)
    if fails:
        with pytest.raises(RuntimeError, match="capture failed"):
            listen.run_listen(str(tmp_path), language="en")
    else:
        listen.run_listen(str(tmp_path), language="en")
    # 会議の種別も録音の前に残す（#3202。議事録の frontmatter の source_type）
    # 標準選択も明示的に固定し、録音中に追加モデルを選んでも先行認識と最終認識を揃える。
    assert seen["at_start"] == {"schema": 1, "language": "en", "source_type": "live_meeting", "speech_model": ""}
    # 言語のためだけのファイルは増やさない（manifest の 1 節）
    assert seen["files"] == ["manifest.json"]
    (session,) = (tmp_path / SESSIONS_DIR).iterdir()
    assert session_manifest.read(session)["language"] == "en"


def test_listen_does_not_start_when_the_language_cannot_be_recorded(tmp_path, monkeypatch):
    """#3098: 会議の言語を残せなければ録音を始めない（残せないまま進むと会議後に既定の言語で認識する）。 # [LOGIC]"""
    from doggies.services import shepherd_session_manifest as session_manifest

    started = []

    async def fake_listen(*_args, **_kwargs):
        started.append(True)

    def refuse(_session_dir, **_sections):
        raise PermissionError("read-only")

    monkeypatch.setattr(listen, "_listen", fake_listen)
    monkeypatch.setattr(session_manifest, "update", refuse)
    with pytest.raises(PermissionError):
        listen.run_listen(str(tmp_path), language="en")
    assert not started
