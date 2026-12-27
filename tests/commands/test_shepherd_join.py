"""``shepherd join`` の会議 URL 清掃（#871）のテスト。

serve の mention dispatch（``handle_event`` / 二重 join ガード / 同時 join 上限）を検証していた
テスト群は、対象コードごと #1440 で削除した（常駐デーモン廃止 #1217 により到達不能）。
実 Teams / 実 Slack を要する入室・文字起こしは [MANUAL] 扱い（Issue の検証方針）。
"""

from __future__ import annotations

import io
import json
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from doggies.services.runlog_paths import project_logs
from doggies.cli import cli
from doggies.commands.shepherd import join as J
from doggies.commands.shepherd import listen

from .conftest import read_runlog_events


# ---------------------------------------------------------------------------
# [LOGIC] sanitize_meeting_url — 貼り付け混入物の除去（#871）
# ---------------------------------------------------------------------------


class TestSanitizeMeetingUrl:
    def test_truncates_at_first_control_char(self):
        # ESC 自体は制御文字だが後続 ``[27;2;13`` は印字可能。最初の制御文字以降を切り捨てる。
        url = "https://teams.microsoft.com/meet/1234567890123?p=TESTPASS\x1b[27;2;13"
        assert J.sanitize_meeting_url(url) == "https://teams.microsoft.com/meet/1234567890123?p=TESTPASS"

    def test_strips_surrounding_whitespace_and_trailing_newline(self):
        assert (
            J.sanitize_meeting_url("  https://teams.microsoft.com/meet/x?p=AAAA\n")
            == "https://teams.microsoft.com/meet/x?p=AAAA"
        )

    def test_leaves_clean_url_unchanged(self):
        url = "https://teams.microsoft.com/meet/1234567890123?p=TESTPASS"
        assert J.sanitize_meeting_url(url) == url


# ---------------------------------------------------------------------------
# [LOGIC] #1440: serve dispatch 由来の公開 API が消えている（再導入の回帰防止）
# ---------------------------------------------------------------------------


def test_serve_dispatch_surface_is_gone():
    """``handle_event`` / 停止 API / 同時 join レジストリを再導入していないこと。

    常駐デーモンは #1217 で廃止済み。到達不能な dispatch 経路を復活させると、
    #1438 のようなリファクタで「この経路も検証すべきか」の判断コストが再発する。
    """
    for removed in ("handle_event", "stop_join", "stop_all_joins", "_active_joins", "extract_meeting_url"):
        assert not hasattr(J, removed), f"{removed} は #1440 で削除済み"
    assert J.__all__ == ["sanitize_meeting_url"]


# ---------------------------------------------------------------------------
# [LOGIC] CLI のオプション
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("command", ["listen", "join", "listen-worker"])
@pytest.mark.parametrize("flag", ["-i", "--interval"])
def test_interval_option_is_rejected(command, flag):
    """[LOGIC] 助言の間隔（``-i/--interval``）は #3185 で無くなった。未知のオプションとして断る。"""
    args = ["shepherd", command, flag, "30"]
    args += {
        "join": ["https://teams.microsoft.com/meet/1"],
        "listen": ["."],
        "listen-worker": [".", "--session-ts", "x", "--chat-only"],
    }[command]
    result = CliRunner().invoke(cli, args)
    assert result.exit_code == 2
    assert f"No such option: {flag}" in result.output


@pytest.mark.parametrize("command", ["listen", "join"])
@pytest.mark.parametrize("mode", ["off", "backyard", "pushy"])
def test_advice_option_is_rejected(command, mode):
    """[LOGIC] 会議中の助言は #3185 で無くなった。``--advice`` は未知のオプションとして断る。"""
    args = ["shepherd", command, "--advice", mode]
    args.append("https://teams.microsoft.com/meet/1" if command == "join" else ".")
    result = CliRunner().invoke(cli, args)
    assert result.exit_code == 2
    assert "No such option: --advice" in result.output


@pytest.mark.parametrize("extra", [["--container"], ["--no-container"], ["-C"], ["-H"], ["--stt", "native"]])
def test_join_rejects_removed_options(extra):
    """[LOGIC] AC-4: 参加の経路は会議用コンテナと会議中の文字起こしの指定を持たない。未知のオプションとして断る。"""
    result = CliRunner().invoke(cli, ["shepherd", "join", *extra, "https://teams.microsoft.com/meet/1"])
    assert result.exit_code == 2
    assert "No such option" in result.output


def test_listen_rejects_the_stt_option():
    """[LOGIC] #50 AC-4: shepherd listen の --stt は効かなかったので外した。未知のオプションとして断る。"""
    result = CliRunner().invoke(cli, ["shepherd", "listen", "--stt", "native", "."])
    assert result.exit_code == 2
    assert "No such option: --stt" in result.output


def test_listen_help_lists_only_the_options_that_work():
    """[LOGIC] #50 AC-4: listen の --help に --stt が出ない（オプション名の一覧が、効くものだけ）。"""
    import click

    from doggies.cli import shepherd

    listen = shepherd.commands["listen"]
    names = sorted(opt for param in listen.params if isinstance(param, click.Option) for opt in param.opts)
    assert names == sorted(
        [
            "--audio-check",
            "--audio-control",
            "--microphone-id",
            "--playback-id",
            "--agent",
            "--verbose",
            "--system-audio",
            "--backend",
            "--effort",
            "--lang",
            "--json",
            "--backyard-chat",
        ]
    )
    result = CliRunner().invoke(cli, ["shepherd", "listen", "--help"])
    assert result.exit_code == 0, result.output


@pytest.mark.parametrize("url", ["https://teams.microsoft.com/meet/123", "https://meet.google.com/abc-defg-hij"])
def test_join_runs_listen_on_the_host_without_stt(url):
    """[LOGIC] 参加は常にこのプロセスで run_listen を呼ぶ。会議中の文字起こしの指定は渡さない。"""
    with patch("doggies.commands.shepherd.listen.run_listen") as run_listen:
        result = CliRunner().invoke(cli, ["shepherd", "join", url], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    run_listen.assert_called_once()
    assert run_listen.call_args.kwargs["join_url"] == url
    assert sorted(run_listen.call_args.kwargs) == sorted(
        ["join_url", "headless", "backend_name", "language", "wire_out", "backyard_chat"]
    )


# ---------------------------------------------------------------------------
# [LOGIC] 入口の検査: 対応していない会議 URL はセッションもブラウザも作る前に断る（#47）
# ---------------------------------------------------------------------------


def _forbid_meeting_start(monkeypatch) -> None:
    """断るべき URL で会議の準備（Google Meet のセッション・session フォルダ・ブラウザ）に進んだら落とす。"""

    def forbidden(*_a, **_k):
        raise AssertionError("対応していない URL で会議の準備に進んだ")

    monkeypatch.setattr(listen, "meeting_session_env", forbidden)
    monkeypatch.setattr(listen, "_create_session_dir", forbidden)
    monkeypatch.setattr(listen, "build_audio_source", forbidden)


def _join_json(project: Path, url: str):
    wire = io.StringIO()
    with patch("doggies.commands.shepherd.event_handlers.claim_jsonl_stdout", return_value=wire):
        result = CliRunner().invoke(cli, ["shepherd", "join", "--json", "--dir", str(project), "--", url])
    return result, [json.loads(line) for line in wire.getvalue().splitlines()]


_UNSUPPORTED = ["https://zoom.us/j/1234567890?pwd=SECRET", "https://example.com/meeting"]


@pytest.mark.parametrize("url", _UNSUPPORTED)
def test_unsupported_meeting_url_is_refused_before_the_session(tmp_path, monkeypatch, url):
    """[LOGIC] AC-1 / AC-13: error → session_ended、非 0 終了。対応の一覧は Teams と Google Meet だけ。"""
    _forbid_meeting_start(monkeypatch)
    result, envelopes = _join_json(tmp_path, url)

    assert result.exit_code == 1
    events = [e["event"] for e in envelopes]
    assert events[-2:] == ["error", "session_ended"]
    error = envelopes[-2]["payload"]
    assert error == {
        "message": "サポートされていない会議 URL です（対応: teams.microsoft.com / teams.live.com / meet.google.com）",
        "reason": "unsupported_meeting_url",
    }
    assert envelopes[-1]["payload"] == {"reason": "error"}
    assert not (tmp_path / ".doggies" / "sessions").exists()


@pytest.mark.parametrize("url", _UNSUPPORTED)
def test_unsupported_meeting_url_is_recorded_without_the_passcode(tmp_path, monkeypatch, capsys, url):
    """[LOGIC] AC-2 / AC-12: RunLog に listen_failed(reason=unsupported_meeting_url)。

    出力にも記録にもパスコードが出ない。
    """
    _forbid_meeting_start(monkeypatch)
    result, envelopes = _join_json(tmp_path, url)

    runlog_dirs = list((project_logs(tmp_path) / "shepherd").iterdir())
    assert len(runlog_dirs) == 1
    failed = [e for e in read_runlog_events(runlog_dirs[0]) if e["event"] == "listen_failed"]
    assert [e["payload"]["reason"] for e in failed] == ["unsupported_meeting_url"]
    texts = [result.output, json.dumps(envelopes, ensure_ascii=False), capsys.readouterr().err]
    texts += [f.read_text(encoding="utf-8") for f in runlog_dirs[0].rglob("*") if f.is_file()]
    assert all("SECRET" not in text for text in texts)


@pytest.mark.parametrize("url", ["https://teams.microsoft.com/meet/123?p=x", "https://meet.google.com/abc-defg-hij"])
def test_supported_meeting_urls_pass_the_entry_check(tmp_path, monkeypatch, url):
    """[LOGIC] AC-3: Teams と Google Meet の URL は入口で断られず、会議の準備に進む。"""
    reached: list[str] = []

    def stop_here(*_a, **_k):
        reached.append("meeting_session_env")
        raise KeyboardInterrupt

    monkeypatch.setattr(listen, "require_join_browser", lambda: object)
    monkeypatch.setattr(listen, "meeting_session_env", stop_here)
    result, envelopes = _join_json(tmp_path, url)

    assert reached == ["meeting_session_env"]
    assert "unsupported_meeting_url" not in json.dumps(envelopes)
    assert result.exit_code == 0


def test_meeting_joiner_class_keeps_teams_and_google_meet():
    """[LOGIC] AC-3: 参加処理の選び方は Teams と Google Meet で変わらない。対応外は None。"""
    from doggies.commands.shepherd.browser import GoogleMeetSession, TeamsSession, meeting_joiner_class

    assert meeting_joiner_class("https://teams.microsoft.com/meet/1?p=x") is TeamsSession
    assert meeting_joiner_class("https://teams.live.com/meet/1") is TeamsSession
    assert meeting_joiner_class("https://meet.google.com/abc-defg-hij") is GoogleMeetSession
    assert meeting_joiner_class("https://example.com/meeting") is None


def test_missing_playwright_refuses_join_before_session(tmp_path, monkeypatch):
    """依存欠落時は会議準備・LLM 呼び出し・再試行を行わず終了する。"""
    import sys

    _forbid_meeting_start(monkeypatch)
    monkeypatch.setitem(sys.modules, "playwright.async_api", None)
    result, envelopes = _join_json(tmp_path, "https://teams.microsoft.com/meet/123?p=SECRET")

    assert result.exit_code == 1
    assert [e["event"] for e in envelopes][-2:] == ["error", "session_ended"]
    error = envelopes[-2]["payload"]
    assert error["reason"] == "playwright_unavailable"
    assert "この場の会議を聴く" in error["message"]
    assert "タイムアウト" not in error["message"]
    (run,) = (project_logs(tmp_path) / "shepherd").iterdir()
    events = read_runlog_events(run)
    assert [e["payload"]["reason"] for e in events if e["event"] == "listen_failed"] == ["playwright_unavailable"]
    assert not any(e["event"] == "audio_source_not_ready" for e in events)
    assert "SECRET" not in result.output + json.dumps(envelopes) + json.dumps(events)


@pytest.mark.parametrize(("has_cdp", "reason"), [(False, "cdp_unavailable"), (True, "edge_unavailable")])
def test_missing_windows_dependency_refuses_join_before_session(tmp_path, monkeypatch, has_cdp, reason):
    import sys
    from unittest.mock import MagicMock
    from doggies.commands.shepherd import browser

    _forbid_meeting_start(monkeypatch)
    monkeypatch.setitem(sys.modules, "playwright.async_api", None)
    monkeypatch.setitem(sys.modules, "doggies.commands.shepherd.edge_cdp", MagicMock() if has_cdp else None)
    monkeypatch.setattr(browser, "sys", MagicMock(platform="win32", frozen=True, _MEIPASS=tmp_path))
    for key in ("LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "HOMEDRIVE"):
        monkeypatch.setenv(key, str(tmp_path))
    result, envelopes = _join_json(tmp_path, "https://teams.microsoft.com/meet/123?p=SECRET")
    assert result.exit_code == 1
    assert envelopes[-2]["payload"]["reason"] == reason
    assert "この場の会議を聴く" in envelopes[-2]["payload"]["message"]


@pytest.mark.parametrize("stage", ["起動", "初期化", "成功"])
async def test_edge_control_without_playwright(monkeypatch, tmp_path, stage):
    import sys
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    from doggies.commands.shepherd import browser
    from doggies.domain.shepherd.ports import AudioSourceUnavailable

    executable = tmp_path / "Microsoft/Edge/Application/msedge.exe"
    executable.parent.mkdir(parents=True)
    executable.touch()
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(browser, "sys", MagicMock(platform="win32", frozen=True))
    monkeypatch.setitem(sys.modules, "playwright.async_api", None)
    monkeypatch.setitem(sys.modules, "cdp_use", MagicMock())
    phases = []
    context = AsyncMock()

    @asynccontextmanager
    async def launch(path, args, state, progress):
        assert path == executable
        assert "--mute-audio" in args and "--headless=new" in args
        assert "--no-sandbox" not in args
        if stage == "起動":
            raise PermissionError("private-token")
        progress("controlled")
        if stage == "初期化":
            context.add_init_script.side_effect = RuntimeError("private-token")
        try:
            yield context, object()
        finally:
            phases.append("closed")

    monkeypatch.setitem(sys.modules, "doggies.commands.shepherd.edge_cdp", SimpleNamespace(edge_context=launch))
    if stage == "成功":
        async with browser._browser_context(on_progress=phases.append):
            context.add_init_script.assert_awaited_once()
        assert phases == ["controlled", "closed"]
        return
    with pytest.raises(AudioSourceUnavailable, match="Edge.*この場の会議を聴く") as caught:
        async with browser._browser_context(on_progress=phases.append):
            pytest.fail()
    assert "private-token" not in str(caught.value)
    assert phases == (["control_failed"] if stage == "起動" else ["controlled", "control_failed", "closed"])


async def test_disconnected_before_audio_flush(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from doggies.commands.shepherd import browser

    record = Mock()
    monkeypatch.setattr(browser, "_record_listen_event", record)
    assert not await browser._flush_webrtc_audio(SimpleNamespace(frames=[]))
    record.assert_called_once_with(
        "audio_recording_incomplete", level="error", source="webrtc", reason="flush_failed", error="NoFrame"
    )
