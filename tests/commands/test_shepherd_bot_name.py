"""#3665 — 会議の参加者一覧に、Shepherd を入れた人の名前を出す。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from doggies.commands.shepherd import bot_name
from doggies.commands.shepherd.browser import _DEFAULT_DISPLAY_NAME

TEAMS = "https://teams.microsoft.com/meet/123?p=abc"
ZOOM = "https://zoom.us/j/123"
MEET = "https://meet.google.com/abc-defg-hij"


def _names(monkeypatch, full_name, login) -> None:
    def lookup(value):
        def f() -> str:
            if isinstance(value, Exception):
                raise value
            return value

        return f

    monkeypatch.setattr(bot_name, "_os_full_name", lookup(full_name))
    monkeypatch.setattr(bot_name, "_login_name", lookup(login))


def _events(runlog) -> list[dict]:
    lines = runlog.events_path.read_text(encoding="utf-8").splitlines()
    return [e for e in map(json.loads, lines) if e.get("event") == "bot_display_name"]


@pytest.mark.parametrize("url", [TEAMS, ZOOM])
def test_full_name_is_used(monkeypatch, url):
    """AC-1: フルネームが取れれば ``Shepherd for {フルネーム}``（Teams / Zoom）。 # [LOGIC]"""
    _names(monkeypatch, "Taro YAMADA", "example-user")
    assert bot_name.host_display_name(url, stage="listen") == "Shepherd for Taro YAMADA"


@pytest.mark.parametrize("full_name", ["", "   ", OSError("no passwd entry")])
def test_login_when_full_name_unavailable(monkeypatch, full_name):
    """AC-2: フルネームが空・取れないときはログイン ID。 # [LOGIC]"""
    _names(monkeypatch, full_name, "example-user")
    assert bot_name.host_display_name(TEAMS, stage="listen") == "Shepherd for example-user"


def test_teams_japanese_only_full_name_falls_to_login(monkeypatch):
    """AC-3: Teams で日本語だけのフルネームは使えず、ログイン ID へ進む（``Shepherd for`` だけにしない）。 # [LOGIC]"""
    _names(monkeypatch, "山田 太郎", "yamada-t")
    assert bot_name.host_display_name(TEAMS, stage="listen") == "Shepherd for yamada-t"


def test_teams_partially_disallowed_name_is_trimmed(monkeypatch):
    """Teams で許されない文字だけを落とし、残りは使う。 # [LOGIC]"""
    _names(monkeypatch, "Taro YAMADA (山田)", "example-user")
    assert bot_name.host_display_name(TEAMS, stage="listen") == "Shepherd for Taro YAMADA"


def test_zoom_keeps_japanese_full_name(monkeypatch):
    """Zoom には Teams の文字規則が無いので、日本語のフルネームをそのまま使う。 # [LOGIC]"""
    _names(monkeypatch, "山田 太郎", "yamada-t")
    assert bot_name.host_display_name(ZOOM, stage="join") == "Shepherd for 山田 太郎"


@pytest.mark.parametrize("url", [TEAMS, ZOOM])
def test_default_when_nothing_usable(monkeypatch, url):
    """AC-4: フルネームもログイン ID も使えなければ、いまと同じ既定名。 # [LOGIC]"""
    _names(monkeypatch, "", KeyError("getuser"))
    assert bot_name.host_display_name(url, stage="listen") == _DEFAULT_DISPLAY_NAME


def test_teams_default_when_both_have_no_allowed_chars(monkeypatch):
    """AC-4: Teams でどちらも文字が残らなければ既定名。 # [LOGIC]"""
    _names(monkeypatch, "山田 太郎", "山田")
    assert bot_name.host_display_name(TEAMS, stage="listen") == _DEFAULT_DISPLAY_NAME


def test_google_meet_does_not_look_up_names(monkeypatch):
    """AC-7: Google Meet はアカウントの名前が出て変えられないので、名前を探さず既定名を返す。 # [LOGIC]"""
    _names(monkeypatch, AssertionError("must not look up"), AssertionError("must not look up"))
    assert bot_name.host_display_name(MEET, stage="listen") == _DEFAULT_DISPLAY_NAME


def test_runlog_records_source_and_branches_without_the_name(monkeypatch, tmp_path: Path):
    """AC-5: 出どころ・加工の有無・飛ばした候補と理由を RunLog に残し、名前そのものは出さない。 # [LOGIC]"""
    from doggies.services.runlog import RunLog

    _names(monkeypatch, "山田 太郎", "yamada-t")
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        bot_name.host_display_name(TEAMS, stage="listen")
    (event,) = _events(runlog)
    payload = event["payload"]
    assert payload["platform"] == "teams"
    assert payload["source"] == "login"
    assert payload["sanitized"] is False
    assert payload["skipped"] == {"full_name": "no_allowed_chars"}
    assert "yamada" not in runlog.events_path.read_text(encoding="utf-8")
    assert "山田" not in runlog.events_path.read_text(encoding="utf-8")


def test_runlog_records_default_with_error_reasons(monkeypatch, tmp_path: Path):
    """AC-5: 既定名に落ちたときも、どの候補がなぜ使えなかったかを残す。 # [LOGIC]"""
    from doggies.services.runlog import RunLog

    _names(monkeypatch, "", KeyError("getuser"))
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        bot_name.host_display_name(ZOOM, stage="join")
    (event,) = _events(runlog)
    assert event["payload"]["source"] == "default"
    assert event["payload"]["skipped"] == {"full_name": "empty", "login": "error:KeyError"}


def test_container_uses_only_the_name_from_host(monkeypatch):
    """AC-6: コンテナの中は host が渡した名前だけを使い、OS を見ない。 # [LOGIC]"""
    _names(monkeypatch, AssertionError("must not look up"), AssertionError("must not look up"))
    monkeypatch.setenv(bot_name.DISPLAY_NAME_ENV, "Shepherd for Taro YAMADA")
    assert bot_name.container_display_name(stage="listen") == "Shepherd for Taro YAMADA"
    monkeypatch.delenv(bot_name.DISPLAY_NAME_ENV)
    assert bot_name.container_display_name(stage="listen") == _DEFAULT_DISPLAY_NAME


def test_docker_command_passes_display_name(monkeypatch):
    """AC-6: host が決めた名前を ``docker run -e`` で渡す。決められなかったら渡さない。 # [LOGIC]"""
    from doggies.commands.shepherd import container

    def build(display_name):
        return container._docker_command(
            "doggies-shepherd:latest",
            Path("/proj"),
            ZOOM,
            backend_name="claude",
            bridge=False,
            name="n",
            session_ts="20260101-120000",
            display_name=display_name,
        )

    cmd = build("Shepherd for Taro YAMADA")
    i = cmd.index(f"{bot_name.DISPLAY_NAME_ENV}=Shepherd for Taro YAMADA")
    assert cmd[i - 1] == "-e"
    assert cmd.index("doggies-shepherd:latest") > i  # image より前（docker の option）
    assert not any(part.startswith(f"{bot_name.DISPLAY_NAME_ENV}=") for part in build(None))
    # log に出すときは人名を伏せる
    assert container._redact_docker_arg(cmd[i]) == f"{bot_name.DISPLAY_NAME_ENV}=<redacted>"


def test_container_audio_source_gives_host_name_to_zoom_joiner(monkeypatch):
    """AC-6: コンテナ内（PULSE_SINK あり）で、host が渡した名前が ZoomSession の参加者名になる。 # [LOGIC]"""
    from doggies.commands.shepherd.adapters import AudioPipeline, build_audio_source
    from doggies.commands.shepherd.browser import ZoomSession

    monkeypatch.setenv("PULSE_SINK", "doggies")
    monkeypatch.setenv(bot_name.DISPLAY_NAME_ENV, "Shepherd for Taro YAMADA")
    src = build_audio_source(join_url=ZOOM, stt_backend=None)
    assert isinstance(src, AudioPipeline)
    joiner = src._joiner
    assert isinstance(joiner, ZoomSession)
    assert joiner._display_name == "Shepherd for Taro YAMADA"


def test_host_audio_source_gives_name_to_joiner(monkeypatch):
    """AC-1: host の参加経路で、決めた名前が参加処理（TeamsSession）まで届く。 # [LOGIC]"""
    from doggies.commands.shepherd import browser
    from doggies.commands.shepherd.adapters import AudioPipeline, build_audio_source

    monkeypatch.delenv("PULSE_SINK", raising=False)
    _names(monkeypatch, "Taro YAMADA", "example-user")
    src = build_audio_source(join_url=TEAMS, stt_backend=None)
    assert isinstance(src, AudioPipeline)
    capture = src._capture
    assert isinstance(capture, browser.WebRTCBrowserCapture)

    # stream() が参加処理を作るときに、その名前を渡す
    seen: dict = {}

    class _Stop(Exception):
        pass

    def fake_resolve(url, **kwargs):
        seen.update(kwargs)
        raise _Stop

    monkeypatch.setattr(browser, "resolve_meeting_joiner", fake_resolve)
    with pytest.raises(_Stop):
        asyncio.run(capture.stream(asyncio.Queue(), asyncio.Event()))
    assert seen["display_name"] == "Shepherd for Taro YAMADA"


def test_consent_message_and_meet_joiner_unchanged():
    """AC-7: 入室時の会議チャットの文は変えず、Google Meet の参加処理にも名前を渡さない。 # [LOGIC]"""
    from doggies.commands.shepherd import browser

    assert browser._CONSENT_MESSAGE.startswith("Shepherd (ステラアイズ) が入室しました。")
    joiner = browser.resolve_meeting_joiner(MEET, display_name="Shepherd for Taro YAMADA")
    assert isinstance(joiner, browser.GoogleMeetSession)
    assert joiner._display_name == _DEFAULT_DISPLAY_NAME
