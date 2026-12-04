"""shepherd join --container（stdio bridge）のテスト (#556)。

- StdioBridgeEngine: PCM を pcm_fd へ書き、stdin から転写行を読む
- build_audio_source: DOGGIES_STT_BRIDGE=stdio で StdioBridgeEngine を選ぶ
- container._docker_command: docker run 引数の組み立て
- container._run_join_with_broker: 偽 container / 偽 doggies-speech でポンプを E2E 検証（#1439）
"""

from __future__ import annotations

import asyncio
import io
import logging
import os
import struct
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.shepherd import adapters, container, engines, post_meeting
from doggies.commands.shepherd.engines import CAPTURE_ONLY_ENV
from doggies.paths import SESSIONS_DIR, user_config_dir
from doggies.services import confinement

from .conftest import patch_fake_container_join, read_runlog_events

# コンテナ（Linux）の中でだけ動く経路（#3228）。os.pipe の fd を asyncio に登録できるのは POSIX のイベントループだけ。
_CONTAINER_ONLY = pytest.mark.skipif(
    sys.platform == "win32",
    reason="コンテナ（Linux）の中でだけ動く経路: os.pipe の fd を asyncio に登録できるのは POSIX のイベントループだけ",
)


# ---------------------------------------------------------------------------
# StdioBridgeEngine
# ---------------------------------------------------------------------------


def _patch_notifications(monkeypatch, channel) -> None:
    """listen の通知先の解決を ``channel`` に差し替える（host の join は案内つきの plan を使う。#2495）。"""
    from doggies.commands.shepherd import listen

    monkeypatch.setattr(listen, "resolve_notification_plan", lambda _d: listen.NotificationPlan(channel))


def _no_post_meeting(**kwargs):
    """run_container_join の会議後の処理（``_run_post_meeting_confined``）を止める。呼び出しは記録される。"""
    return patch("doggies.commands.shepherd.post_meeting._run_post_meeting_confined", new_callable=AsyncMock, **kwargs)


def test_stdio_bridge_engine_requires_claim(monkeypatch):
    monkeypatch.setattr(engines, "_bridge_pcm_fd", None)
    with pytest.raises(RuntimeError):
        engines.StdioBridgeEngine()


@_CONTAINER_ONLY
async def test_stdio_bridge_engine_roundtrip(monkeypatch):
    """Float32 チャンク → 16kHz Int16 が pcm_fd に出て、stdin の行が text queue に届く。"""
    pcm_r, pcm_w = os.pipe()
    stdin_r, stdin_w = os.pipe()
    monkeypatch.setattr(engines, "_bridge_pcm_fd", pcm_w)
    monkeypatch.setattr(sys, "stdin", os.fdopen(stdin_r, "r"))

    engine = engines.StdioBridgeEngine()
    audio: asyncio.Queue[bytes] = asyncio.Queue()
    text: asyncio.Queue[str] = asyncio.Queue()
    stop = asyncio.Event()

    # 48kHz Float32 6 サンプル → 16kHz Int16 2 サンプル（3:1 decimation）
    chunk = struct.pack("6f", 0.5, 0.0, 0.0, -0.5, 0.0, 0.0)
    await audio.put(chunk)
    await audio.put(b"")  # _AUDIO_EOS

    # 転写行を流してから stdin を閉じる（reader 終端）
    os.write(stdin_w, "こんにちは\n".encode())
    os.close(stdin_w)

    await asyncio.wait_for(engine.transcribe(audio, text, stop), timeout=5)

    pcm = os.read(pcm_r, 1024)
    os.close(pcm_r)
    ints = struct.unpack(f"{len(pcm) // 2}h", pcm)
    assert ints == (int(0.5 * 32767), int(-0.5 * 32767))
    assert await text.get() == "こんにちは"
    # EOS 後に pcm_fd が close されている（host ポンプの EOF 契約）
    with pytest.raises(OSError):
        os.write(pcm_w, b"x")


@pytest.mark.parametrize("bridge_env", [True, False])
def test_build_audio_source_join_is_recording_only_even_with_bridge_env(monkeypatch, bridge_env):
    """#3185: コンテナの中でも会議中は録音だけ。古い host が bridge を要求しても文字起こしのエンジンを選ばない。"""
    from doggies.commands.shepherd.listen_audio import RecordingOnlyEngine

    if bridge_env:
        monkeypatch.setenv(adapters.STT_BRIDGE_ENV, "stdio")
        monkeypatch.setattr(engines, "_bridge_pcm_fd", 99)  # claim 済みを偽装
    else:
        monkeypatch.delenv(adapters.STT_BRIDGE_ENV, raising=False)
    monkeypatch.setenv("PULSE_SINK", "doggies")
    source = adapters.build_audio_source("https://zoom.us/wc/123/join", "faster-whisper")
    assert isinstance(source, adapters.AudioPipeline)
    assert isinstance(source._engine, RecordingOnlyEngine)


# ---------------------------------------------------------------------------
# container: docker コマンド組み立て
# ---------------------------------------------------------------------------


def test_docker_command_with_bridge(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    cmd = container._docker_command(
        "doggies-shepherd:latest",
        Path("/proj"),
        "https://zoom.us/j/123",
        backend_name="claude",
        bridge=True,
        name="doggies-shepherd-test",
        session_ts="20260101-120000",
    )
    assert cmd[:2] == ["docker", "run"]
    assert "-v" in cmd and f"{Path('/proj')}:/work" in cmd
    assert "DOGGIES_STT_BRIDGE=stdio" in cmd
    assert "DOGGIES_SESSION_TS=20260101-120000" in cmd  # host が決めた session_ts を渡す (#590)
    assert cmd[cmd.index("doggies-shepherd:latest") + 1] == "https://zoom.us/j/123"
    assert "--dir" in cmd and "/work" in cmd


def test_docker_command_always_passes_capture_only_env_and_never_quiet(monkeypatch):
    """#1439 / #2073: コンテナは capture 専用。常に sentinel を渡し、--quiet は渡さない。

    コンテナへ --quiet を渡すと in-container の chat-only spine へ迷入する枝があり、
    分業（capture 専用化）の方針と合わない（会議中の助言そのものは #3185 で無くなった）。

    受け渡しは env sentinel（#2073）。以前の ``--no-advice`` フラグは、この経路が無条件に
    capture 専用でフラグが情報を運んでいなかったため畳んだ。
    """
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    cmd = container._docker_command(
        "doggies-shepherd:latest",
        Path("/proj"),
        "https://zoom.us/j/123",
        backend_name="claude",
        bridge=True,
        name="doggies-shepherd-test",
        session_ts="20260101-120000",
    )
    assert f"{CAPTURE_ONLY_ENV}=1" in cmd
    assert "--no-advice" not in cmd  # CLI フラグは畳んだ（#2073）
    assert "--quiet" not in cmd


def test_capture_only_env_is_not_a_cli_flag_anymore():
    """capture 専用は CLI 面に露出しない（#2073）。

    ``--no-advice`` は内部専用でありながら ``[internal]`` と書いただけで ``join --help`` に
    出ていた。``--advice`` 系のユーザ向け opt-out と紛らわしいので、CLI から消えたことを固定する。
    """
    result = CliRunner().invoke(cli, ["shepherd", "join", "--help"], catch_exceptions=False)
    assert result.exit_code == 0
    assert "--no-advice" not in result.output


def test_container_process_resolves_capture_only_from_env(monkeypatch):
    """コンテナ内プロセスは sentinel を読んで自分を capture 専用と判定する（#2073）。 # [LOGIC]"""
    from doggies.commands.shepherd.adapters import capture_only_requested

    monkeypatch.delenv(CAPTURE_ONLY_ENV, raising=False)
    assert capture_only_requested() is False  # host join は従来どおり

    monkeypatch.setenv(CAPTURE_ONLY_ENV, "1")
    assert capture_only_requested() is True


def test_capture_only_is_not_derived_from_pulse_sink(monkeypatch):
    """``PULSE_SINK`` からは導出しない（#2073）。 # [LOGIC]

    あれは PulseAudio の標準環境変数で doggies の所有物ではなく、PulseAudio 環境の Linux
    ホストでは普通に立つ。導出すると host 実行が capture 専用へ誤誘導され advice が黙って
    出なくなる。
    """
    from doggies.commands.shepherd.adapters import capture_only_requested

    monkeypatch.delenv(CAPTURE_ONLY_ENV, raising=False)
    monkeypatch.setenv("PULSE_SINK", "doggies")
    assert capture_only_requested() is False


def test_docker_command_degraded_has_no_bridge_env(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    cmd = container._docker_command(
        "doggies-shepherd:latest",
        Path("/proj"),
        "https://zoom.us/j/123",
        backend_name="claude",
        bridge=False,
        name="doggies-shepherd-test",
        session_ts="20260101-120000",
    )
    assert "DOGGIES_STT_BRIDGE=stdio" not in cmd
    assert "--json" in cmd
    assert "DOGGIES_SESSION_TS=20260101-120000" in cmd  # degraded 経路でも session_ts は渡す (#590)


def test_docker_command_omits_every_llm_auth_env(monkeypatch):
    """コンテナは capture 専用で LLM を持たないため、``confinement.LLM_AUTH_ENV`` の
    どの名前も ``-e`` で渡らない（#1439 で前提が崩れ、#1803 で passthrough 自体を撤去）。

    docker join と OS ネイティブ confinement はかつて同じ ``LLM_AUTH_ENV`` を共有していたが、
    join 側は本 Issue でその passthrough を止めた。集合が増えても本テストは host env に
    値を入れて確認するので、将来復活させてしまった場合はここで落ちる。
    """
    for name in confinement.LLM_AUTH_ENV:
        monkeypatch.setenv(name, f"value-of-{name}")
    cmd = container._docker_command(
        "doggies-shepherd:latest",
        Path("/proj"),
        "https://zoom.us/j/123",
        backend_name="claude",
        bridge=True,
        name="doggies-shepherd-test",
        session_ts="20260101-120000",
    )
    leaked = [name for name in confinement.LLM_AUTH_ENV if name in cmd]
    assert leaked == [], f"docker join へ渡ってはいけない LLM 認証 env: {leaked}"


# ---------------------------------------------------------------------------
# container: Google Meet signed-in storage_state passthrough（#1066 AC-8 wiring）
# ---------------------------------------------------------------------------


def test_docker_command_mounts_storage_state(monkeypatch):
    """storage_state 指定時、read-only mount + in-container env で渡す（#1066）。"""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    cmd = container._docker_command(
        "doggies-shepherd:latest",
        Path("/proj"),
        "https://meet.google.com/abc-defg-hij",
        backend_name="claude",
        bridge=True,
        name="doggies-shepherd-test",
        session_ts="20260101-120000",
        storage_state=Path("/host/state.json"),
    )
    target = container._CONTAINER_STORAGE_STATE_PATH
    assert f"{Path('/host/state.json')}:{target}:ro" in cmd  # host file を read-only mount
    assert f"GOOGLE_MEET_STORAGE_STATE_PATH={target}" in cmd  # in-container パスを env で指す


def test_docker_command_omits_storage_state_when_none(monkeypatch):
    """storage_state 未指定（Teams/Zoom）なら mount も env も付かない（後方互換）。"""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    cmd = container._docker_command(
        "doggies-shepherd:latest",
        Path("/proj"),
        "https://zoom.us/j/123",
        backend_name="claude",
        bridge=True,
        name="doggies-shepherd-test",
        session_ts="20260101-120000",
    )
    assert not any("GOOGLE_MEET_STORAGE_STATE_PATH" in part for part in cmd)
    assert not any(container._CONTAINER_STORAGE_STATE_PATH in part for part in cmd)


def test_run_container_join_never_warns_about_claude_auth(monkeypatch, tmp_path, caplog):
    """#1439 でコンテナは capture 専用（LLM ゼロ）になったため、host の Claude 認証状態に
    かかわらず warn は出ない（#1803）。"""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    _patch_container_join_io(monkeypatch)

    with _no_post_meeting():
        with caplog.at_level(logging.WARNING, logger="doggies.commands.shepherd.container"):
            container.run_container_join(str(tmp_path), join_url="https://zoom.us/j/1", backend_name="claude")

    claude_warns = [r for r in caplog.records if r.levelno == logging.WARNING and "claude" in r.message.lower()]
    assert not claude_warns


# ---------------------------------------------------------------------------
# container: ~/.codex mount は行わない（#862 で導入 → #1439 で LLM ゼロ化 → #1803 で撤去）
# ---------------------------------------------------------------------------


def test_docker_command_omits_codex_mount_even_when_present(monkeypatch, tmp_path):
    """host に ~/.codex があっても、コンテナは LLM を持たないので mount しない（#1803）。"""
    codex_dir = tmp_path / ".codex"
    codex_dir.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    cmd = container._docker_command(
        "doggies-shepherd:latest",
        Path("/proj"),
        "https://zoom.us/j/123",
        backend_name="codex",
        bridge=False,
        name="doggies-shepherd-test",
        session_ts="20260101-120000",
    )
    assert "/root/.codex" not in " ".join(cmd)


def _patch_container_join_io(monkeypatch) -> dict:
    """run_container_join の docker / speech / host broker を no-op 化（warn 判定のみ走らせる）。

    戻り値の dict には ``_run_join_with_broker`` に渡された kwargs が入る（呼び出し検証用）。
    """
    seen: dict = {}

    async def _fake_broker(docker_cmd, speech_bin, container_name, **kwargs):
        seen["docker_cmd"] = docker_cmd
        seen["speech_bin"] = speech_bin
        seen.update(kwargs)
        # 参加中の送り手のダブル（会議後へ渡す）。会議後の処理は _no_post_meeting で止める。
        seen["broadcast"] = SimpleNamespace(config=object())
        return 0, seen["broadcast"]

    monkeypatch.setattr(container, "_ensure_docker", lambda image: None)
    monkeypatch.setattr("doggies.services.speech_analyzer.find_binary", lambda: None)
    monkeypatch.setattr(container, "_run_join_with_broker", _fake_broker)
    return seen


def test_run_container_join_never_warns_about_codex_auth(monkeypatch, tmp_path, caplog):
    """#1439 でコンテナは capture 専用（LLM ゼロ）になったため、host の codex 認証状態や
    backend 選択にかかわらず warn は出ない（#1803）。"""
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))  # ~/.codex なし
    _patch_container_join_io(monkeypatch)

    with _no_post_meeting():
        with caplog.at_level(logging.WARNING, logger="doggies.commands.shepherd.container"):
            container.run_container_join(str(tmp_path), join_url="https://zoom.us/j/1", backend_name="codex")

    codex_warns = [r for r in caplog.records if r.levelno == logging.WARNING and "codex" in r.message.lower()]
    assert not codex_warns


# ---------------------------------------------------------------------------
# join_url の passcode は log / RunLog に生で残らない（#2237）
# ---------------------------------------------------------------------------


def test_run_container_join_redacts_passcode_in_log_and_runlog(monkeypatch, tmp_path, caplog):
    """``log.info("container: …")`` と ``container_join_start`` の RunLog はどちらも passcode
    (``pwd=``) を ``<redacted>`` へ落とす。実際に subprocess へ渡す ``docker_cmd``（broker が
    受け取る実引数）自体は無加工のまま。 # [LOGIC] AC-3"""
    seen = _patch_container_join_io(monkeypatch)
    join_url = "https://zoom.us/j/123456789?pwd=SECRET"

    with _no_post_meeting():
        with caplog.at_level(logging.INFO, logger="doggies.commands.shepherd.container"):
            container.run_container_join(str(tmp_path), join_url=join_url, backend_name="claude")

    container_logs = [r.getMessage() for r in caplog.records if r.getMessage().startswith("container:")]
    assert len(container_logs) == 1
    assert "SECRET" not in container_logs[0]
    assert "pwd=<redacted>" in container_logs[0]
    # image 名やコンテナ名等、URL 以外の要素は従来どおり出る。
    assert "doggies-shepherd" in container_logs[0]

    # 実際に broker（＝ subprocess）へ渡る docker_cmd は redact しない（動作を変えない）。
    assert any("pwd=SECRET" in part for part in seen["docker_cmd"])

    (runlog_dir,) = (tmp_path / ".doggies" / "logs" / "shepherd").glob("*-join")
    events = read_runlog_events(runlog_dir)
    assert not any("SECRET" in line for line in (runlog_dir / "events.jsonl").read_text(encoding="utf-8").splitlines())
    (start,) = [e for e in events if e["event"] == "container_join_start"]
    assert start["payload"]["join_url"] == "https://zoom.us/j/123456789?pwd=<redacted>"


# ---------------------------------------------------------------------------
# capture-only / host post-meeting 分離（#590）
# ---------------------------------------------------------------------------


def test_create_session_dir_reuses_provided_ts(tmp_path):
    """host が決めた session_ts を渡すと、コンテナはそれを流用する（場所の合意）。"""
    from doggies.commands.shepherd import listen

    transcript_path, ts = listen._create_session_dir(tmp_path, "20260101-120000")
    assert ts == "20260101-120000"
    assert transcript_path == tmp_path / ".doggies/sessions/20260101-120000/transcript.txt"
    assert transcript_path.parent.is_dir()


def test_create_session_dir_generates_when_absent(tmp_path):
    """session_ts 未指定なら従来どおりタイムスタンプを生成する。"""
    from doggies.commands.shepherd import listen

    _transcript_path, ts = listen._create_session_dir(tmp_path)
    assert len(ts) == 15 and ts[8] == "-"  # YYYYMMDD-HHMMSS


def _seed_session(tmp_path, *, transcript: str) -> str:
    ts = "20260101-120000"
    session_dir = tmp_path / ".doggies/sessions" / ts
    session_dir.mkdir(parents=True)
    (session_dir / "transcript.txt").write_text(transcript, encoding="utf-8")
    return ts


# 偽コンテナ（``sh -c``）で run_container_join を本物の host broker と会議後の処理まで通す（#3452）。
_POSIX_SH = pytest.mark.skipif(
    sys.platform == "win32",
    reason="テストの偽コンテナ（sh -c）が Windows で動かないため。製品の経路が Windows 非対応という意味ではない",
)


def _fake_confined_writing_minutes(tmp_path, session_dir, calls: dict | None = None):
    """議事録 .md と生成結果 sidecar を書いて exit 0 する confined 子の偽物。"""
    import json

    minutes_dir = tmp_path / "1_Communication" / "Minutes"
    minutes_dir.mkdir(parents=True, exist_ok=True)
    minutes_md = minutes_dir / "20260101_meeting.md"
    minutes_md.write_text("# 会議\n本文\n", encoding="utf-8")

    def _run(argv, *, project_dir, backend_name, hydrate_globs, image=None, **_kwargs):
        if calls is not None:
            calls.update(argv=argv, hydrate_globs=hydrate_globs, backend_name=backend_name)
        (session_dir / ".post-meeting-result.json").write_text(
            json.dumps(
                {"minutes_rel": "1_Communication/Minutes/20260101_meeting.md", "summary_text": "・要点A"},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        return 0

    return minutes_md, _run


def _join_with_transcript(monkeypatch, tmp_path, transcript: str) -> Path:
    """会議の文字起こしを置いた偽コンテナ参加を用意する（空でない文字起こしは host が入室の観測に数える）。"""
    session_dir = patch_fake_container_join(monkeypatch, tmp_path)
    (session_dir / "transcript.txt").write_text(transcript, encoding="utf-8")
    return session_dir


def _join_run_dir(project: Path) -> Path:
    (run_dir,) = (project / ".doggies/logs/shepherd").glob("*-join")
    return run_dir


@_POSIX_SH
def test_container_join_post_meeting_delegates_to_confined_and_broadcasts_from_sidecar(tmp_path, monkeypatch):
    """host は議事録生成を confined 子へ委譲し、exit(0) 後に sidecar を読み戻して broadcast.on_minutes で
    egress する（#913 S1d）。通知先があれば、非対話の既定で Slack 投稿まで進む（#3368）。"""
    from doggies.commands.shepherd import listen

    session_dir = _join_with_transcript(monkeypatch, tmp_path, "[remote] hello\n")
    calls: dict = {}
    minutes_md, fake = _fake_confined_writing_minutes(tmp_path, session_dir, calls)
    posted: list = []

    async def _fake_on_minutes(self, minutes_path, summary_text):
        posted.append((self.parent_ref, minutes_path, summary_text))

    monkeypatch.setattr(listen.confinement, "run_confined", fake)
    monkeypatch.setattr(listen.ShepherdBroadcast, "on_minutes", _fake_on_minutes)
    _patch_notifications(monkeypatch, _RecordingChannel())

    with patch("doggies.commands.shepherd.post_meeting.console"):
        container.run_container_join(
            str(tmp_path), join_url="https://zoom.us/j/1", backend_name="claude", wire_out=io.StringIO()
        )

    assert calls["argv"][:4] == ["shepherd", "post-meeting-minutes", "/work", "--session-ts"]
    assert "--dir" not in calls["argv"]  # DIR は位置引数（--dir は shepherd join 専用）
    assert session_dir.name in calls["argv"]
    assert "--backend" in calls["argv"] and "claude" in calls["argv"]
    assert calls["hydrate_globs"] == (
        f"{SESSIONS_DIR}/{session_dir.name}/transcript.txt",  # 製品（post_meeting.py）と同じ式
        "1_Communication/Minutes/**/*.md",
    )
    # 参加中に host が開いたスレッドへ投稿する（#1439）。議事録パスは絶対に復元される。
    assert posted == [("1700000000.000700", minutes_md.resolve(), "・要点A")]


@_POSIX_SH
def test_container_join_post_meeting_started_carries_session_ts(tmp_path, monkeypatch):
    """[LOGIC][#3368 AC-1] 開始の通知に session_ts が入る（desktop が会議後の追加作成を起動する鍵、#2544）。"""
    from doggies.commands.shepherd import listen

    session_dir = _join_with_transcript(monkeypatch, tmp_path, "[remote] hello\n")
    _minutes, fake = _fake_confined_writing_minutes(tmp_path, session_dir)
    monkeypatch.setattr(listen.confinement, "run_confined", fake)
    _patch_notifications(monkeypatch, None)

    wire = io.StringIO()
    with patch("doggies.commands.shepherd.post_meeting.console"):
        container.run_container_join(str(tmp_path), join_url="https://zoom.us/j/1", wire_out=wire)

    events = _wire_events(wire)
    (started,) = [payload for name, payload in events if name == "post_meeting_started"]
    assert started == {"steps": ["minutes"], "session_ts": session_dir.name}
    assert any(name == "minutes_written" for name, _payload in events)


@_POSIX_SH
@pytest.mark.parametrize("with_wire", [False, True], ids=["console_only", "with_wire"])
def test_container_join_post_meeting_slack_failure_goes_through_step_failed_event(tmp_path, monkeypatch, with_wire):
    """[LOGIC] #2072: コンテナ参加の後の Slack 失敗も ``PostMeetingStepFailed`` の出口を通り、#1365 の診断導線
    つきで console に出る。``--json``（#2203）なら同じ event が wire にも出る。"""
    from doggies.commands.shepherd import listen

    session_dir = _join_with_transcript(monkeypatch, tmp_path, "[remote] hello\n")
    _minutes, fake = _fake_confined_writing_minutes(tmp_path, session_dir)

    async def _failing_on_minutes(self, minutes_path, summary_text):
        return "channel_not_found"

    monkeypatch.setattr(listen.confinement, "run_confined", fake)
    monkeypatch.setattr(listen.ShepherdBroadcast, "on_minutes", _failing_on_minutes)
    _patch_notifications(monkeypatch, _RecordingChannel())

    async def _default_gate(*, slack_enabled):
        return frozenset({"minutes", "slack"}), "confirmed"

    monkeypatch.setattr(post_meeting, "_select_post_meeting_outcome", _default_gate)

    wire = io.StringIO() if with_wire else None
    with patch("doggies.commands.shepherd.post_meeting.console") as mock_console:
        container.run_container_join(
            str(tmp_path), join_url="https://zoom.us/j/1", backend_name="claude", wire_out=wire
        )

    printed = "\n".join(str(a) for call in mock_console.print.call_args_list for a in call[0])
    assert "channel_not_found" in printed
    assert "doggies connector test <名前>" in printed
    if wire is not None:
        events = _wire_events(wire)
        assert ("post_meeting_step_failed", {"step": "slack", "error": "channel_not_found"}) in events
        assert any(name == "minutes_written" for name, _payload in events)


@_POSIX_SH
@pytest.mark.parametrize("rc", [0, 9], ids=["no_minutes", "child_nonzero"])
def test_container_join_post_meeting_failure_is_reported_not_raised(tmp_path, monkeypatch, rc):
    """[LOGIC][#3368 AC-2] 子が非 0 で終わっても、議事録が無くても例外を投げない。再実行の手順つきの
    ``post_meeting_failed`` を出し、join run を失敗として確定する。Slack へは投稿しない（#1700）。"""
    import json

    from doggies.commands.shepherd import listen

    session_dir = _join_with_transcript(monkeypatch, tmp_path, "[remote] hi\n")
    posted: list = []

    async def _fake_on_minutes(self, minutes_path, summary_text):
        posted.append(minutes_path)

    monkeypatch.setattr(listen.confinement, "run_confined", lambda *a, **k: rc)  # sidecar を書かない
    monkeypatch.setattr(listen.ShepherdBroadcast, "on_minutes", _fake_on_minutes)
    _patch_notifications(monkeypatch, _RecordingChannel())

    wire = io.StringIO()
    with patch("doggies.commands.shepherd.post_meeting.console"):
        container.run_container_join(str(tmp_path), join_url="https://zoom.us/j/1", wire_out=wire)

    assert posted == []
    (failed,) = [payload for name, payload in _wire_events(wire) if name == "post_meeting_failed"]
    assert str(session_dir / "transcript.txt") in failed["error"]
    assert f'doggies shepherd regenerate-minutes "{tmp_path}" --session-ts {session_dir.name}' in failed["error"]
    summary = json.loads((_join_run_dir(tmp_path) / "summary.json").read_text(encoding="utf-8"))
    assert summary["status"] == "failed"
    assert summary["failed_reasons"][0]["reason"] == post_meeting.POST_MEETING_FAILED_REASON


@_POSIX_SH
def test_container_join_post_meeting_skips_without_input(tmp_path, monkeypatch):
    """[LOGIC][#3368 AC-3] 文字起こしも録音も無いとき、議事録の処理を起動しない。wire に info、RunLog に
    ``post_meeting_skipped`` を残し、host が開いた初投稿を「途中中断」に書き換える（#2196）。

    空白だけの文字起こしは host には入室の観測になる（中身の判定は会議後の処理が持つ）ので、
    参加中の書き換えは起きず、会議後の 1 回だけになる。"""
    from doggies.commands.shepherd import listen

    _join_with_transcript(monkeypatch, tmp_path, "   \n")
    monkeypatch.setattr(listen.confinement, "run_confined", lambda *a, **k: pytest.fail("議事録生成へ委譲しない"))
    _patch_notifications(monkeypatch, _RecordingChannel())
    marked: list = []

    async def _spy(self, reason):
        marked.append((self.parent_ref, reason))

    monkeypatch.setattr(listen.ShepherdBroadcast, "mark_abandoned", _spy)

    wire = io.StringIO()
    with patch("doggies.commands.shepherd.post_meeting.console"):
        container.run_container_join(str(tmp_path), join_url="https://zoom.us/j/1", wire_out=wire)

    assert marked == [("1700000000.000700", "no_transcript_and_no_audio")]
    names = [name for name, _payload in _wire_events(wire)]
    assert "info" in names and "post_meeting_started" not in names
    skipped = [e for e in read_runlog_events(_join_run_dir(tmp_path)) if e["event"] == "post_meeting_skipped"]
    assert skipped and skipped[0]["payload"]["reason"] == "no_transcript_and_no_audio"


@_POSIX_SH
@pytest.mark.parametrize("with_wire", [False, True], ids=["terminal", "desktop"])
def test_container_join_post_meeting_selects_steps_like_listen(tmp_path, monkeypatch, with_wire):
    """[LOGIC][#3368 AC-4] 端末なら選択画面の経路を通り、wire があれば（desktop）選ばずに既定で進む。
    Slack を選ばなかったときは、スレッドにスキップを返す。"""
    from doggies.commands.shepherd import listen

    session_dir = _join_with_transcript(monkeypatch, tmp_path, "[remote] hello\n")
    _minutes, fake = _fake_confined_writing_minutes(tmp_path, session_dir)
    monkeypatch.setattr(listen.confinement, "run_confined", fake)
    _patch_notifications(monkeypatch, _RecordingChannel())
    gate_calls: list = []

    async def _gate(*, slack_enabled):
        gate_calls.append(slack_enabled)
        return frozenset({"minutes"}), "confirmed"  # 端末で Slack を外した

    skipped: list = []

    async def _on_skipped(self):
        skipped.append(self.parent_ref)

    async def _on_minutes(self, minutes_path, summary_text):
        return None

    monkeypatch.setattr(post_meeting, "_select_post_meeting_outcome", _gate)
    monkeypatch.setattr(listen.ShepherdBroadcast, "on_slack_step_skipped", _on_skipped)
    monkeypatch.setattr(listen.ShepherdBroadcast, "on_minutes", _on_minutes)

    wire = io.StringIO() if with_wire else None
    with patch("doggies.commands.shepherd.post_meeting.console"):
        container.run_container_join(str(tmp_path), join_url="https://zoom.us/j/1", wire_out=wire)

    if wire is None:
        assert gate_calls == [True]
        assert skipped == ["1700000000.000700"]
    else:
        assert gate_calls == []
        (started,) = [payload for name, payload in _wire_events(wire) if name == "post_meeting_started"]
        assert started["steps"] == ["minutes", "slack"]
        assert skipped == []


@_POSIX_SH
def test_container_join_post_meeting_records_on_the_join_run(tmp_path, monkeypatch):
    """[LOGIC][#3368 AC-6] 会議後の処理は join の run に載り、入れ子の run を作らない。"""
    from doggies.commands.shepherd import listen

    session_dir = _join_with_transcript(monkeypatch, tmp_path, "[remote] hello\n")
    _minutes, fake = _fake_confined_writing_minutes(tmp_path, session_dir)
    monkeypatch.setattr(listen.confinement, "run_confined", fake)
    _patch_notifications(monkeypatch, None)

    with patch("doggies.commands.shepherd.post_meeting.console"):
        container.run_container_join(str(tmp_path), join_url="https://zoom.us/j/1", wire_out=io.StringIO())

    run_dir = _join_run_dir(tmp_path)
    assert [d.name for d in (tmp_path / ".doggies/logs/shepherd").iterdir()] == [run_dir.name]
    names = {e["event"] for e in read_runlog_events(run_dir)}
    assert {"post_meeting_gate_skipped", "post_meeting_parent"} <= names


# ---------------------------------------------------------------------------
# #3452: 1 会議 1 送り手（参加中の送り手を会議後もそのまま使う）
# ---------------------------------------------------------------------------


@_POSIX_SH
def test_container_join_resolves_notifications_once_per_join(tmp_path, monkeypatch):
    """[LOGIC][#3452 AC-1] 通知先の決定は会議の始めの 1 回だけで、join の RunLog に ``notification_resolved`` が
    1 回だけ残る（旧設定だけが残り connector が無い project。#2495 の案内の記録）。"""
    import json

    from doggies.commands.shepherd import listen

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr("doggies.services.notifications.resolve.confinement.is_confined", lambda: False)
    project = tmp_path / "proj"
    (project / ".doggies").mkdir(parents=True)
    (project / ".doggies" / "settings.json").write_text(
        json.dumps({"project": {"slack": {"channel": {"id": "C-OLD"}}}}), encoding="utf-8"
    )
    session_dir = _join_with_transcript(monkeypatch, project, "[remote] hello\n")
    _minutes, fake = _fake_confined_writing_minutes(project, session_dir)
    monkeypatch.setattr(listen.confinement, "run_confined", fake)

    with patch("doggies.commands.shepherd.post_meeting.console"):
        container.run_container_join(str(project), join_url="https://zoom.us/j/1", wire_out=io.StringIO())

    events = read_runlog_events(_join_run_dir(project))
    resolved = [e for e in events if e["event"] == "notification_resolved"]
    assert [e["payload"].get("status") for e in resolved] == ["connector_missing"]


@_POSIX_SH
def test_container_join_posts_minutes_in_the_opened_thread_after_settings_change(tmp_path, monkeypatch):
    """[LOGIC][#3452 AC-2] 会議の途中で接続設定が変わっても、議事録は会議の始めに決めた通知先で、参加中に
    開いたスレッドへ送る（listen / Teams と同じく通知先を会議の始めに固定する）。"""
    from doggies.commands.shepherd import listen

    session_dir = _join_with_transcript(monkeypatch, tmp_path, "[remote] hello\n")
    _minutes, fake = _fake_confined_writing_minutes(tmp_path, session_dir)
    monkeypatch.setattr(listen.confinement, "run_confined", fake)
    before, after = _RecordingChannel(), _RecordingChannel()
    channels: list = [before, after]  # 1 回目は会議の始め、2 回目があれば会議後（決め直し）の通知先
    monkeypatch.setattr(listen, "resolve_notification_plan", lambda _d: listen.NotificationPlan(channels.pop(0)))
    posted: list = []

    async def _on_minutes(self, minutes_path, summary_text):
        posted.append((self._channel, self.parent_ref))

    monkeypatch.setattr(listen.ShepherdBroadcast, "on_minutes", _on_minutes)

    with patch("doggies.commands.shepherd.post_meeting.console"):
        container.run_container_join(str(tmp_path), join_url="https://zoom.us/j/1", wire_out=io.StringIO())

    assert posted == [(before, "1700000000.000700")]
    assert after.calls == []  # 会議後に通知先を決め直さない
    names = [e["event"] for e in read_runlog_events(_join_run_dir(tmp_path))]
    assert "notification_ref_rejected" not in names


@_POSIX_SH
def test_container_join_unconfirmed_without_input_rewrites_the_initial_post_once(tmp_path, monkeypatch):
    """[LOGIC][#3452 AC-3] 入室を確かめられないまま終了コード 0 で終わり、文字起こしも録音も無い →
    初投稿の書き換えは「会議に入れませんでした」の 1 回だけで、会議後の処理は書き換えずに理由を残す。"""
    from doggies.commands.shepherd.broadcast import JOIN_FAILED_TEXT

    patch_fake_container_join(monkeypatch, tmp_path)  # 入室確定ファイルも文字起こしも置かない
    channel = _RecordingChannel()
    _patch_notifications(monkeypatch, channel)

    with patch("doggies.commands.shepherd.post_meeting.console"):
        container.run_container_join(str(tmp_path), join_url="https://zoom.us/j/1", wire_out=io.StringIO())

    rewrites = [call for call in channel.calls if call[0] == "update_card"]
    assert len(rewrites) == 1
    assert rewrites[0][2].startswith(JOIN_FAILED_TEXT)
    events = read_runlog_events(_join_run_dir(tmp_path))
    (kept,) = [e for e in events if e["event"] == "slack_thread_mark_abandoned_skipped"]
    assert kept["payload"] == {"reason": "already_marked", "requested": "no_transcript_and_no_audio"}


@_POSIX_SH
def test_container_join_unconfirmed_with_empty_gate_rewrites_the_initial_post_once(tmp_path, monkeypatch):
    """[LOGIC][#3452 AC-4] 同じく入室を確かめられず、録音だけが残り、会議後の画面で何も選ばなかった →
    初投稿の書き換えは 1 回だけ（会議後の「途中中断」で上書きしない）。"""
    from doggies.commands.shepherd.broadcast import JOIN_FAILED_TEXT

    session_dir = patch_fake_container_join(monkeypatch, tmp_path)
    (session_dir / "audio.wav").write_bytes(b"RIFF")  # 録音は入室の観測に数えない
    channel = _RecordingChannel()
    _patch_notifications(monkeypatch, channel)

    async def _empty_gate(*, slack_enabled):
        return frozenset(), "submitted_empty"

    monkeypatch.setattr(post_meeting, "_select_post_meeting_outcome", _empty_gate)

    with patch("doggies.commands.shepherd.post_meeting.console"):
        container.run_container_join(str(tmp_path), join_url="https://zoom.us/j/1")  # 端末（wire なし）

    rewrites = [call for call in channel.calls if call[0] == "update_card"]
    assert len(rewrites) == 1
    assert rewrites[0][2].startswith(JOIN_FAILED_TEXT)
    events = read_runlog_events(_join_run_dir(tmp_path))
    (kept,) = [e for e in events if e["event"] == "slack_thread_mark_abandoned_skipped"]
    assert kept["payload"] == {"reason": "already_marked", "requested": "gate_submitted_empty"}


def test_run_container_join_runs_host_post_meeting_after_exit(monkeypatch, tmp_path):
    """run_container_join は container exit(rc==0) 後に host post-meeting を呼ぶ。

    参加中の送り手とその会議の設定をそのまま渡す（1 会議 1 送り手。#1439 / #3452）。
    """
    seen = _patch_container_join_io(monkeypatch)

    with _no_post_meeting() as pm:
        container.run_container_join(str(tmp_path), join_url="https://zoom.us/j/1", backend_name="claude")

    pm.assert_called_once()
    broadcast = seen["broadcast"]
    assert pm.call_args.args == (broadcast.config,)
    assert pm.call_args.kwargs["broadcast"] is broadcast
    assert pm.call_args.kwargs["backend_name"] == "claude"
    assert pm.call_args.kwargs["interactive"] is True  # wire なし（端末）
    session_ts = seen["session_ts"]
    assert len(session_ts) == 15  # host が決めた YYYYMMDD-HHMMSS
    assert pm.call_args.kwargs["transcript"]._path == tmp_path / SESSIONS_DIR / session_ts / "transcript.txt"


def test_run_container_join_records_the_meeting_language_on_the_host(monkeypatch, tmp_path):
    """#3098-AC-1: container 参加は、host が manifest に会議の言語を残す（image が古くても残る）。 # [LOGIC]"""
    from doggies.services import shepherd_session_manifest as session_manifest

    seen = _patch_container_join_io(monkeypatch)

    with _no_post_meeting() as pm:
        container.run_container_join(str(tmp_path), join_url="https://zoom.us/j/1", language="en")

    session_dir = tmp_path / SESSIONS_DIR / seen["session_ts"]
    assert session_manifest.read(session_dir)["language"] == "en"
    # 会議後の処理へは言語を運ばない（session から読む。AC-3）
    assert "language" not in pm.call_args.kwargs


def test_container_join_releases_sleep_request_before_minutes(monkeypatch, tmp_path):
    from doggies.commands.shepherd.sleep_inhibit import SleepInhibitor

    _patch_container_join_io(monkeypatch)
    events = []
    monkeypatch.setattr(SleepInhibitor, "start", lambda _self: events.append("start"))
    monkeypatch.setattr(SleepInhibitor, "close", lambda _self: events.append("close"))
    with _no_post_meeting(side_effect=lambda *a, **k: events.append("minutes")):
        container.run_container_join(str(tmp_path), join_url="https://zoom.us/j/1")
    assert events == ["start", "close", "minutes", "close"]


def test_run_container_join_has_no_advice_mode(monkeypatch, tmp_path):
    """会議中の助言は無くなった（#3185）。host broker にもコンテナ argv にも助言の指定は渡らない。"""
    seen = _patch_container_join_io(monkeypatch)

    with _no_post_meeting():
        container.run_container_join(str(tmp_path), join_url="https://zoom.us/j/1")

    assert "advice_mode" not in seen
    assert "interval" not in seen
    # 助言の間隔（-i/--interval）も #3185 で無くなった。残る -i は docker run 自身の（stdin を開く）1 個だけ。
    assert seen["docker_cmd"].count("-i") == 1 and seen["docker_cmd"][3] == "-i"
    assert "--quiet" not in seen["docker_cmd"]
    assert "--advice" not in seen["docker_cmd"]
    assert f"{CAPTURE_ONLY_ENV}=1" in seen["docker_cmd"]


# ---------------------------------------------------------------------------
# container: ポンプ E2E（偽 container / 偽 doggies-speech）
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# CLI ルーティング: -C/-H のデフォルトと明示指定（#556）
# ---------------------------------------------------------------------------


def _invoke_join(url: str, *extra: str):
    runner = CliRunner()
    with (
        patch("doggies.commands.shepherd.container.run_container_join") as rc,
        patch("doggies.commands.shepherd.listen.run_listen") as rl,
        # in_container（PULSE_SINK あり）経路は run_listen 後に os._exit(0) で
        # プロセスを即落とす（コンテナ使い捨ての cleanup）。テストでは run_listen が
        # mock で即返るためここに到達し、pytest プロセスごと殺して以降のアサート・
        # 後続テストを巻き添えにする。no-op に差し替えて command を正常終了させる。
        patch("os._exit"),
        # DOGGIES_STT_BRIDGE=stdio を立てる経路で実 claim_stdio_bridge を走らせない。
        # 中身は os.dup2(2, 1) でプロセスの stdout fd を不可逆に潰すため、そのまま走ると
        # pytest 自身の fd 1 を破壊して以降の出力・サマリが失われる（routing 検証に bridge
        # claim は無関係なので no-op で十分）。
        patch("doggies.commands.shepherd.adapters.claim_stdio_bridge"),
    ):
        result = runner.invoke(cli, ["shepherd", "join", url, *extra], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    return rc, rl


def test_zoom_defaults_to_container(monkeypatch):
    monkeypatch.delenv("PULSE_SINK", raising=False)
    monkeypatch.delenv(adapters.STT_BRIDGE_ENV, raising=False)
    rc, rl = _invoke_join("https://zoom.us/j/123")
    rc.assert_called_once()
    rl.assert_not_called()


def test_container_join_reports_chat_unavailable(monkeypatch):
    """[LOGIC] コンテナ参加はバックヤードチャットに未対応。``--backyard-chat`` に ``chat_available{false}`` を返す。"""
    import json

    monkeypatch.delenv("PULSE_SINK", raising=False)
    monkeypatch.delenv(adapters.STT_BRIDGE_ENV, raising=False)
    wire = io.StringIO()
    with (
        patch("doggies.commands.shepherd.container.run_container_join"),
        patch("doggies.commands.shepherd.event_handlers.claim_jsonl_stdout", return_value=wire),
    ):
        result = CliRunner().invoke(
            cli,
            ["shepherd", "join", "https://zoom.us/j/123", "--json", "--backyard-chat"],
            catch_exceptions=False,
        )
    assert result.exit_code == 0, result.output
    envelopes = [json.loads(line) for line in wire.getvalue().splitlines()]
    chat = [e["payload"] for e in envelopes if e["event"] == "chat_available"]
    assert chat == [{"available": False, "reason": "コンテナ参加の会議チャットは未対応です"}]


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


def test_teams_defaults_to_host(monkeypatch):
    monkeypatch.delenv("PULSE_SINK", raising=False)
    monkeypatch.delenv(adapters.STT_BRIDGE_ENV, raising=False)
    rc, rl = _invoke_join("https://teams.microsoft.com/meet/123")
    rc.assert_not_called()
    rl.assert_called_once()


def test_zoom_no_container_forces_host(monkeypatch):
    monkeypatch.delenv("PULSE_SINK", raising=False)
    monkeypatch.delenv(adapters.STT_BRIDGE_ENV, raising=False)
    rc, rl = _invoke_join("https://zoom.us/j/123", "--no-container")
    rc.assert_not_called()
    rl.assert_called_once()


def test_teams_container_flag_forces_container(monkeypatch):
    monkeypatch.delenv("PULSE_SINK", raising=False)
    monkeypatch.delenv(adapters.STT_BRIDGE_ENV, raising=False)
    rc, rl = _invoke_join("https://teams.microsoft.com/meet/123", "-C")
    rc.assert_called_once()
    rl.assert_not_called()


def test_inside_container_zoom_runs_host(monkeypatch):
    """PULSE_SINK あり（コンテナ内）では Zoom でも host 実行に固定する（再帰 docker 起動を防ぐ）。"""
    monkeypatch.setenv("PULSE_SINK", "doggies")
    monkeypatch.setenv(adapters.STT_BRIDGE_ENV, "stdio")
    monkeypatch.setattr(engines, "_bridge_pcm_fd", None)
    rc, rl = _invoke_join("https://zoom.us/j/123")
    rc.assert_not_called()
    rl.assert_called_once()


# ---------------------------------------------------------------------------
# graceful leave（#556）: _safe_leave は bounded・best-effort
# ---------------------------------------------------------------------------


async def test_safe_leave_calls_leave_fn():
    from doggies.commands.shepherd import browser

    called = {}

    async def fake_leave(page):
        called["page"] = page

    await browser._safe_leave(fake_leave, "PAGE")
    assert called["page"] == "PAGE"


async def test_safe_leave_swallows_errors():
    """退出が失敗してもブラウザ teardown を止めない（例外を伝播しない）。"""
    from doggies.commands.shepherd import browser

    async def boom(page):
        raise RuntimeError("leave button not found")

    await browser._safe_leave(boom, "PAGE")  # 例外が出ないこと


async def test_safe_leave_is_bounded(monkeypatch):
    """退出がハングしても _LEAVE_TIMEOUT で打ち切る。"""
    from doggies.commands.shepherd import browser

    monkeypatch.setattr(browser, "_LEAVE_TIMEOUT", 0.05)

    async def hang(page):
        await asyncio.sleep(10)

    await asyncio.wait_for(browser._safe_leave(hang, "PAGE"), timeout=2)


async def test_safe_leave_completes_despite_cancellation():
    """_safe_leave 自身がキャンセルされても、退出操作は完走する（shield）。

    停止が task cancel として届くという実際の teardown 経路を再現する。
    """
    from doggies.commands.shepherd import browser

    left = asyncio.Event()

    async def slow_leave(page):
        await asyncio.sleep(0.2)
        left.set()

    task = asyncio.ensure_future(browser._safe_leave(slow_leave, "PAGE"))
    await asyncio.sleep(0.05)  # 退出着手後にキャンセル
    task.cancel()
    # _safe_leave は退出を完走させてから正常 return する（自身のキャンセルは握る。
    # キャンセル伝播は呼び出し側 join() の finally 機構が担う）。
    await task
    assert left.is_set()


async def test_audiopipeline_cancel_awaits_joiner_leave():
    """AudioPipeline.stream のキャンセルが joiner の退出(finally)完了まで待つ (#556)。

    退出が gather キャンセルで打ち切られる回帰を防ぐ。joiner の finally が完了する前に
    stream() が返ってしまうと、コンテナ即終了で退出が途中で殺される。
    """
    left = asyncio.Event()

    class FakeJoiner:
        async def join(self, stop, on_joined=None):  # on_joined は #651 で追加
            if on_joined is not None:
                on_joined()
            try:
                await stop.wait()
            finally:
                await asyncio.sleep(0.2)  # 退出操作（ボタンクリック等）を模す
                left.set()

        async def post_chat(self, *a, **k):
            pass

    class FakeCapture:
        async def stream(self, queue, stop, ready_event=None):
            if ready_event:
                ready_event.set()
            await stop.wait()

    class FakeEngine:
        async def transcribe(self, audio, text, stop):
            await stop.wait()

    ap = adapters.AudioPipeline(FakeCapture(), FakeEngine(), joiner=FakeJoiner())
    task = asyncio.create_task(ap.stream(asyncio.Queue()))
    await asyncio.sleep(0.1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    # stream() が返った時点で退出は完了していること（途中で打ち切られていない）
    assert left.is_set()


class _StubBroker:
    """``_HostJoinNotifier`` のダブル。"""

    def __init__(self, **_kwargs) -> None:
        self.broadcast = object()
        self.stopped = False

    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        self.stopped = True


def _patch_stub_broker(monkeypatch) -> dict:
    made: dict = {}

    def _factory(**kwargs):
        made["broker"] = _StubBroker(**kwargs)
        return made["broker"]

    monkeypatch.setattr(container, "_HostJoinNotifier", _factory)
    return made


@pytest.mark.skipif(
    sys.platform == "win32",
    reason=(
        "テストの偽物（#!/bin/sh のスクリプト）が Windows で動かないため。製品の経路が Windows 非対応という意味ではない"
    ),
)
async def test_run_join_with_broker_pumps_both_directions(tmp_path, monkeypatch):
    """PCM が speech へ、転写行が container へ、双方向に流れて正常終了する（AC-5）。

    偽 container: PCM を吐いて stdout を閉じ、stdin の 1 行目をファイルに保存
    偽 speech:    stdin を読み切ってから転写行を 1 行出力（doggies-speech の flush 挙動）
    """
    received = tmp_path / "received.txt"
    fake_container_cmd = ["sh", "-c", f'printf FAKEPCM; exec 1>&-; head -n 1 > "{received}"']
    fake_speech = tmp_path / "fake-speech"
    fake_speech.write_text('#!/bin/sh\ncat > /dev/null\necho "transcript-line"\n')
    fake_speech.chmod(0o755)
    made = _patch_stub_broker(monkeypatch)

    rc, broadcast = await asyncio.wait_for(
        container._run_join_with_broker(
            fake_container_cmd,
            fake_speech,
            "doggies-shepherd-test",
            project=tmp_path,
            session_ts="20260101-120000",
            join_url="https://zoom.us/j/1",
            backend_name="claude",
            language="ja",
        ),
        timeout=15,
    )

    assert rc == 0
    # 転写行はプレフィックスを付けずそのまま渡る（後方互換）
    assert received.read_text(encoding="utf-8").strip() == "transcript-line"
    assert broadcast is made["broker"].broadcast  # 会議後の処理へ参加中の送り手を返す（#3452）
    assert made["broker"].stopped is True


# ---------------------------------------------------------------------------
# whole-dog-in-container: post-meeting-minutes argv builder / 実 CLI 整合 / container 入口（#913 S1d）
# ---------------------------------------------------------------------------


class TestPostMeetingMinutesArgvParse:
    """#913 S1d: コンテナ内 ``shepherd post-meeting-minutes`` の argv が実 CLI と整合すること（S1a/S1c 同流儀）。

    unit が ``runner.run_in_container`` を mock すると in-container CLI のオプション整合（``DIR`` は ``--dir``
    でなく位置引数）を検証できないため、生成 argv を実 click CLI に通して当該バグ class を回帰固定する。
    """

    def test_argv_uses_positional_dir_not_option(self):

        argv = post_meeting._container_post_meeting_argv(session_ts="20260101-120000", backend_name="claude")
        assert argv[:3] == ["shepherd", "post-meeting-minutes", "/work"]  # DIR は位置引数
        assert "--dir" not in argv
        assert "--session-ts" in argv and "20260101-120000" in argv
        assert "claude" in argv

    def test_argv_backend_is_threaded(self):

        argv = post_meeting._container_post_meeting_argv(session_ts="20260101-120000", backend_name="codex")
        assert "codex" in argv

    def test_generated_argv_parses_against_real_cli(self, monkeypatch):
        from click.testing import CliRunner

        from doggies.cli import cli
        from doggies.commands.shepherd import listen

        # run_post_meeting_minutes 本体は走らせず、click の parse 整合だけを検証する。
        monkeypatch.setattr(listen, "run_post_meeting_minutes", lambda *a, **k: 0)
        argv = post_meeting._container_post_meeting_argv(session_ts="20260101-120000", backend_name="claude")
        ok = CliRunner().invoke(cli, argv)
        assert ok.exit_code == 0, ok.output
        # 旧バグ形（--dir）は実 CLI で parse error になること（回帰ガード）。
        bad = CliRunner().invoke(
            cli, ["shepherd", "post-meeting-minutes", "--dir", "/work", "--session-ts", "20260101-120000"]
        )
        assert bad.exit_code != 0


@pytest.mark.parametrize("audio_only", [False, True])
def test_run_post_meeting_minutes_generates_md_and_writes_sidecar(tmp_path, monkeypatch, audio_only):
    """[LOGIC] container 入口は transcript を読み議事録 turn を回し、.md を project 配下へ書き、生成結果
    （議事録パス + 要約）を sidecar に書く（host が読んで egress する、#913 S1d）。LLM は stub。"""
    import json

    from doggies.commands.shepherd import listen
    from doggies.domain.common.ports import TurnResult

    ts = _seed_session(tmp_path, transcript="[remote] 議題は予算\n")
    session_dir = tmp_path / ".doggies/sessions" / ts
    if audio_only:
        from doggies.services.shepherd_transcription import TranscriptionResult

        (session_dir / "transcript.txt").unlink()
        (session_dir / "audio.wav").write_bytes(b"recorded PCM")

        async def recognize(audio, language="ja", progress=None):
            assert audio == session_dir / "audio.wav"
            return TranscriptionResult("予算を承認", True)

        monkeypatch.setattr("doggies.services.shepherd_transcription.transcribe_session_audio", recognize)

    async def _fake_run(self, build_backend, prompt, repair_prompt_for=None):
        # agent 応答 = 議事録本文 + 区切り + Slack 要約（domain が split → _write_minutes_md する）。
        body = "# 予算会議\n\n## 決定事項\n- 予算を承認\n"
        return TurnResult(text=body + "<!-- MINUTES:SUMMARY -->\n・予算を承認", session_id="s")

    monkeypatch.setattr(
        "doggies.commands.shepherd.adapters._CliAgentGateway._run_oneshot_stage", _fake_run, raising=True
    )
    monkeypatch.setattr(listen, "install_user_skills", lambda *a, **k: None)
    monkeypatch.setattr(listen, "sweep_project_skills", lambda *a, **k: None)

    rc = listen.run_post_meeting_minutes(str(tmp_path), session_ts=ts, backend_name="claude")
    assert rc == 0

    # 議事録 .md が project 配下に決定論的に書かれる（YYYYMMDD_{slug}.md）。
    written = list((tmp_path / "1_Communication" / "Minutes").glob("20260101_*.md"))
    assert len(written) == 1
    assert "予算を承認" in written[0].read_text(encoding="utf-8")
    # sidecar に project 相対パス + 要約が刻まれる（host が読み戻す）。
    payload = json.loads((session_dir / ".post-meeting-result.json").read_text(encoding="utf-8"))
    assert payload["minutes_rel"] == written[0].resolve().relative_to(tmp_path.resolve()).as_posix()
    assert payload["summary_text"] == "・予算を承認"
    # 親が子の RunLog を辿れるよう、子の run_id が返る（#2985 AC-1）。
    run_id = json.loads((session_dir / ".post-meeting-minutes-run.json").read_text(encoding="utf-8"))["run_id"]
    assert (tmp_path / ".doggies/logs/shepherd" / run_id / "events.jsonl").is_file()
    assert run_id.endswith("-post-meeting-minutes")


def test_run_post_meeting_minutes_recovers_invalid_response_via_repair(tmp_path, monkeypatch):
    """[LOGIC] 空応答（thinking のみで text ゼロ、#1218）でも、同一 session の repair turn で有効な議事録が
    返れば .md が project 配下へ書かれる（transcript 読み込み → 1st turn 無効 → repair → write の一気通貫）。"""
    from doggies.commands.shepherd import listen

    from .conftest import ScriptedBackend

    ts = _seed_session(tmp_path, transcript="[remote] 議題は予算\n")

    # 1st turn: 空応答（#1218 の実事例）→ 同一 session の repair turn で回収する
    backend = ScriptedBackend(["", "# 予算会議\n\n- 予算を承認\n"])
    monkeypatch.setattr("doggies.commands.shepherd.backends.resolve_backend", lambda *a, **k: backend)
    monkeypatch.setattr(listen, "install_user_skills", lambda *a, **k: None)
    monkeypatch.setattr(listen, "sweep_project_skills", lambda *a, **k: None)

    rc = listen.run_post_meeting_minutes(str(tmp_path), session_ts=ts, backend_name="claude")
    assert rc == 0
    assert len(backend.turn_prompts) == 2  # 本番 prompt → 同一 session への repair prompt
    written = list((tmp_path / "1_Communication" / "Minutes").glob("20260101_*.md"))
    assert len(written) == 1
    assert "予算を承認" in written[0].read_text(encoding="utf-8")


def test_run_post_meeting_minutes_noop_on_empty_transcript(tmp_path, monkeypatch):
    """[LOGIC] transcript が空なら turn を回さず sidecar も書かず exit 0（host は「議事録なし」を broadcast）。"""
    from doggies.commands.shepherd import listen

    ts = _seed_session(tmp_path, transcript="   \n")
    session_dir = tmp_path / ".doggies/sessions" / ts

    rc = listen.run_post_meeting_minutes(str(tmp_path), session_ts=ts, backend_name="claude")
    assert rc == 0
    assert not (session_dir / ".post-meeting-result.json").exists()


def test_run_post_meeting_minutes_writes_a_failure_sidecar_on_an_unhandled_exception(tmp_path, monkeypatch):
    """[LOGIC] 未捕捉例外でも失敗理由を sidecar に刻む（#2078 AC-1）。

    ``result.failed`` 分岐だけが sidecar を書いていたため、**domain が ``PostMeetingFailed`` へ
    変換できなかった例外**は confined 境界を越える経路を一切持たず、host は
    ``confined_failure_message`` の「exit N」fallback に落ちていた。子の RunLog には ``error``
    event が残るが、親と子で別ディレクトリなので親の run を読むだけでは辿れない。
    """
    import json

    from doggies.commands.shepherd import listen

    ts = _seed_session(tmp_path, transcript="[remote] 議題は予算\n")
    session_dir = tmp_path / ".doggies/sessions" / ts

    monkeypatch.setattr(listen, "install_user_skills", lambda *a, **k: None)
    monkeypatch.setattr(listen, "sweep_project_skills", lambda *a, **k: None)

    def _boom(*a, **k):
        raise FileNotFoundError(2, "No such file or directory", "_prompts/post-meeting/base.md")

    monkeypatch.setattr(listen, "_generate_minutes_in_container", _boom)

    with pytest.raises(FileNotFoundError):
        listen.run_post_meeting_minutes(str(tmp_path), session_ts=ts, backend_name="claude")

    payload = json.loads((session_dir / ".post-meeting-result.json").read_text(encoding="utf-8"))
    # 語彙は既存のまま（doctor の語彙を増やさない）。
    assert payload["error_kind"] == "post_meeting_minutes_failed"
    assert "FileNotFoundError" in payload["error_message"]
    assert "_prompts/post-meeting/base.md" in payload["error_message"]
    # 議事録パスは書かない（list-recordings は「未議事録」= regenerate 対象のまま）。
    assert "minutes_rel" not in payload


def test_confined_failure_message_carries_the_child_stderr_tail(tmp_path):
    """[LOGIC] sidecar が空のまま非 0 終了したら、真因として子の stderr 末尾を添える（#2078 AC-5）。

    これが無いと親の RunLog に残るのは「exit 1」だけで、doctor はログから原因を名指しできない
    （ja-JP Windows の実機報告がまさにこれだった）。
    """
    from doggies.commands.shepherd.post_meeting import PostMeetingResult, confined_failure_message
    from doggies.services.runlog import RunLog

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as runlog:
        runlog.ensure_dir()
        runlog.confined_stderr_path.write_text(
            "Traceback (most recent call last):\n"
            "FileNotFoundError: [Errno 2] No such file or directory: '_prompts/post-meeting/base.md'\n",
            encoding="utf-8",
        )
        message = confined_failure_message(tmp_path, session_ts="20260911-105930", rc=1, result=PostMeetingResult())

    assert "exit 1" in message
    assert "_prompts/post-meeting/base.md" in message, "真因が本文に載っていない"
    # 復旧導線は従来どおり残る（#1700）。
    assert "regenerate-minutes" in message
    assert "transcript.txt" in message


def test_confined_failure_message_prefers_the_sidecar_reason(tmp_path):
    """[LOGIC] 子が sidecar に理由を書けていれば、それを優先する（#1700 の既存契約を壊さない）。"""
    from doggies.commands.shepherd.post_meeting import PostMeetingResult, confined_failure_message
    from doggies.services.runlog import RunLog

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as runlog:
        runlog.ensure_dir()
        runlog.confined_stderr_path.write_text("noisy warning from the child\n", encoding="utf-8")
        message = confined_failure_message(
            tmp_path,
            session_ts="20260911-105930",
            rc=1,
            result=PostMeetingResult(error_kind="post_meeting_minutes_failed", error_message="transport が切れました"),
        )

    assert "transport が切れました" in message
    assert "noisy warning" not in message, "sidecar に理由があるのに stderr のノイズを混ぜている"


def test_confined_failure_message_omits_stderr_when_the_child_exited_zero(tmp_path):
    """[LOGIC] rc == 0 で議事録が無いだけのとき（transcript 空等）は stderr を添えない。

    クラッシュしていないので、無関係な警告行を真因に見せてしまう。
    """
    from doggies.commands.shepherd.post_meeting import PostMeetingResult, confined_failure_message
    from doggies.services.runlog import RunLog

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as runlog:
        runlog.ensure_dir()
        runlog.confined_stderr_path.write_text("noisy warning from the child\n", encoding="utf-8")
        message = confined_failure_message(tmp_path, session_ts="20260911-105930", rc=0, result=PostMeetingResult())

    assert "exit 0" in message
    assert "noisy warning" not in message


def test_generate_minutes_confined_installs_skills_before_spawn(tmp_path, monkeypatch):
    """[LOGIC] host は confined 子を spawn する前に user scope skills を install する（#1565 意思決定 3）。

    AC-6 は ``shepherd listen`` しか名指ししていないが、confined 子側の install が no-op になる以上、
    post-meeting 経路にも同じ保証が要る（誰も install しない経路を作らない）。
    """
    import asyncio

    order: list[str] = []

    monkeypatch.setattr(post_meeting, "install_user_skills", lambda *a, **k: order.append("install"))
    monkeypatch.setattr(post_meeting, "resolve_project_type", lambda *a, **k: "strategy")
    monkeypatch.setattr(post_meeting.confinement, "run_confined", lambda *a, **k: (order.append("run_confined"), 1)[1])

    rc, result = asyncio.run(
        post_meeting.generate_minutes_confined(
            tmp_path, session_ts="20260101-120000", agent="shepherd", backend_name="claude"
        )
    )

    assert order == ["install", "run_confined"]
    assert (rc, result.minutes_path, result.summary_text) == (1, None, "")


def test_confined_post_meeting_minutes_survives_orphaned_manifest(tmp_path, monkeypatch, confined_home_with_orphan):
    """[AC-1][LOGIC] confined 子として走る post-meeting-minutes が、user scope に orphan を抱えた
    状態でも ``PermissionError`` を出さずに完走する（#1565）。

    ``install_user_skills`` は**あえて monkeypatch しない** — 本テストの対象は「confined では
    user scope へ書かない」guard そのものだから。LLM は stub（0 ターン・$0）。
    """
    from doggies.commands.shepherd import listen
    from doggies.domain.common.ports import TurnResult

    from .conftest import read_runlog_events

    project = tmp_path / "project"
    project.mkdir()
    ts = _seed_session(project, transcript="[remote] 議題は予算\n")

    async def _fake_run(self, build_backend, prompt, repair_prompt_for=None):
        return TurnResult(text="# 予算会議\n<!-- MINUTES:SUMMARY -->\n・予算を承認", session_id="s")

    monkeypatch.setattr(
        "doggies.commands.shepherd.adapters._CliAgentGateway._run_oneshot_stage", _fake_run, raising=True
    )

    rc = listen.run_post_meeting_minutes(str(project), session_ts=ts, backend_name="claude")

    assert rc == 0
    assert (project / ".doggies/sessions" / ts / ".post-meeting-result.json").is_file()
    events = [e["event"] for e in read_runlog_events(next((project / ".doggies/logs/shepherd").iterdir()))]
    assert "run_failed" not in events  # 起動直後に死んでいない（#1565 の症状の否定）
    assert events[-1] == "post_meeting_minutes_end"


def test_read_minutes_sidecar_rejects_outside_and_missing(tmp_path):
    """[LOGIC] sidecar 欠損 / 議事録パスが project 外・存在しないなら「議事録なし」に倒す（#913 S1d）。"""
    import json

    session_dir = tmp_path / ".doggies/sessions/20260101-120000"
    session_dir.mkdir(parents=True)
    # sidecar 無し
    assert post_meeting._read_minutes_sidecar(session_dir, tmp_path) == post_meeting.PostMeetingResult()
    # 議事録パスが存在しない
    (session_dir / ".post-meeting-result.json").write_text(
        json.dumps({"minutes_rel": "1_Communication/Minutes/missing.md", "summary_text": "S"}), encoding="utf-8"
    )
    result = post_meeting._read_minutes_sidecar(session_dir, tmp_path)
    assert result.minutes_path is None and result.summary_text == "S"


# ---------------------------------------------------------------------------
# host 側 broker（#1439）。会議中の助言は #3185 で無くなり、LLM の worker は起動しない
# ---------------------------------------------------------------------------


async def test_host_broker_never_launches_a_worker_and_keeps_the_thread(tmp_path, monkeypatch):
    """[LOGIC] #3185: host は worker を起動せず、Slack スレッドだけを開いて議事録用の ref を返す。

    会議チャットへの投稿口（stdin の行）も持たない。会議チャットへの投稿（入室の同意・無音退出の予告）は
    コンテナ内のブラウザが自分で行う。
    """
    from doggies.commands.shepherd.listen_ipc import mark_join_confirmed
    from doggies.services import confinement

    async def _fail_launch(*_a, **_k):
        raise AssertionError("会議中の LLM worker を起動してはならない")

    says: list = []

    class _FakeChannel:
        def post_card(self, card):
            return "1700000000.000300"

        def say(self, parent, card, **_kwargs):
            says.append((parent, card))
            return "1700000000.000400"

        def announce(self, parent, text):
            return "ack"

    monkeypatch.setattr(confinement, "launch_confined", _fail_launch)
    _patch_notifications(monkeypatch, _FakeChannel())

    session_ts = "20260101-120000"
    session_dir = tmp_path / ".doggies/sessions" / session_ts
    session_dir.mkdir(parents=True)
    broker = container._HostJoinNotifier(
        project=tmp_path,
        session_ts=session_ts,
        join_url="https://zoom.us/j/1",
        backend_name="claude",
        language="ja",
    )
    mark_join_confirmed(session_dir)
    await broker.start()
    await asyncio.sleep(0.6)  # 入室確定の poll 1 周期
    await broker.stop()

    assert broker.broadcast.parent_ref == "1700000000.000300"  # 会議後の処理も同じ送り手でこのスレッドへ投稿する
    assert says == []  # 会議中にスレッドへ流れるカードは無い
    assert broker._broadcast is not None
    assert broker._broadcast._post_chat is None  # 会議チャットへの投稿口を持たない


async def test_host_broker_without_slack_has_no_thread(tmp_path, monkeypatch):
    """Slack 未設定なら ref は空文字列（例外は出さない）。"""
    _patch_notifications(monkeypatch, None)

    broker = container._HostJoinNotifier(
        project=tmp_path,
        session_ts="20260101-120000",
        join_url="https://zoom.us/j/1",
        backend_name="claude",
        language="ja",
    )
    await broker.start()
    await broker.stop()
    assert broker.broadcast.parent_ref == ""


# ---------------------------------------------------------------------------
# #2201: 初投稿は起動直後、入室失敗・異常終了は初投稿の書き換えで可視化する
# ---------------------------------------------------------------------------


class _RecordingChannel:
    """Slack 呼び出しを記録する ``EgressChannel`` のダブル。"""

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def post_card(self, card):
        self.calls.append(("post_card",))
        return "1700000000.000700"

    def say(self, parent, card, **_kwargs):
        self.calls.append(("say", parent))
        return "1700000000.000800"

    def announce(self, parent, text):
        self.calls.append(("announce", parent, text))
        return "ack"

    def update_card(self, parent, card):
        self.calls.append(("update_card", parent, card.fallback))


def _join_broker_env(tmp_path, monkeypatch) -> tuple[_RecordingChannel, Path]:

    channel = _RecordingChannel()
    _patch_notifications(monkeypatch, channel)
    session_dir = tmp_path / ".doggies/sessions" / "20260101-120000"
    session_dir.mkdir(parents=True)
    return channel, session_dir


async def _run_fake_join(tmp_path, script: str) -> tuple[int, str]:
    """``sh -c script`` を偽コンテナにして、本物の host broker と走らせる。戻り値は ``(rc, 初投稿のスレッド ref)``。"""
    rc, broadcast = await asyncio.wait_for(
        container._run_join_with_broker(
            ["sh", "-c", script],
            None,
            "doggies-shepherd-test",
            project=tmp_path,
            session_ts="20260101-120000",
            join_url="https://zoom.us/j/1",
            backend_name="claude",
            language="ja",
        ),
        timeout=15,
    )
    return rc, broadcast.parent_ref


async def test_join_without_confirmation_rewrites_the_initial_post(tmp_path, monkeypatch):
    """[LOGIC][AC-1] 入室確定を観測しないままコンテナが終わる → 初投稿を「会議に入れませんでした」へ書き換える。"""
    from doggies.commands.shepherd.broadcast import JOIN_FAILED_TEXT
    from doggies.services.runlog import RunLog

    channel, _session_dir = _join_broker_env(tmp_path, monkeypatch)

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="join") as runlog:
        rc, thread_ts = await _run_fake_join(tmp_path, "sleep 1")

    assert rc == 0
    assert thread_ts == "1700000000.000700"  # 初投稿は起動直後に出る（入室の成否と独立）
    kinds = [call[0] for call in channel.calls]
    assert kinds == ["post_card", "announce", "update_card"]  # 周知 → 失敗の reply → 書き換え
    assert channel.calls[2][1] == thread_ts
    assert channel.calls[2][2].startswith(JOIN_FAILED_TEXT)  # 初投稿が入室失敗のフィードバックになる
    events = read_runlog_events(runlog.dir)
    names = [(e["event"], e["payload"].get("reason")) for e in events]
    assert ("slack_thread_marked_join_failed", "join_not_confirmed") in names
    assert not [e for e in events if e["event"] in ("slack_thread_deferred", "slack_thread_skipped")]
    assert not [e for e in events if e["event"] == "container_join_confirmed"]


async def test_join_confirmed_opens_thread_once_and_normal_exit_keeps_it(tmp_path, monkeypatch):
    """[LOGIC][AC-2][AC-4] 初投稿は起動直後に 1 回だけ、入室確定は観測として残り、rc == 0 なら書き換えない。"""
    from doggies.commands.shepherd.listen_ipc import JOIN_CONFIRMED_FILENAME
    from doggies.services.runlog import RunLog

    channel, session_dir = _join_broker_env(tmp_path, monkeypatch)
    sentinel = session_dir / JOIN_CONFIRMED_FILENAME

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="join") as runlog:
        rc, thread_ts = await _run_fake_join(tmp_path, f'sleep 1; touch "{sentinel}"; sleep 1.5')

    assert rc == 0
    assert channel.calls == [("post_card",)]  # 開設 1 回。update_card（書き換え）は呼ばれない
    assert thread_ts == "1700000000.000700"  # post-meeting へ渡す ref
    events = read_runlog_events(runlog.dir)
    names = [e["event"] for e in events]
    assert names.count("slack_thread_opened") == 1
    assert "slack_thread_marked_abandoned" not in names
    assert "slack_thread_marked_join_failed" not in names
    confirmed = next(e for e in events if e["event"] == "container_join_confirmed")
    assert confirmed["payload"]["signal"] == "sentinel"
    # 初投稿は入室確定より前（起動直後の周知）
    assert names.index("slack_thread_opened") < names.index("container_join_confirmed")
    exited = next(e for e in events if e["event"] == "container_exited")
    assert exited["payload"]["exit_code"] == 0


async def test_join_confirmed_then_container_nonzero_marks_abandoned(tmp_path, monkeypatch):
    """[LOGIC][AC-3] 入室後にコンテナが rc != 0 で終わる → 初投稿を 1 回だけ書き換え、container_exit を残す。"""
    from doggies.commands.shepherd.broadcast import ABANDONED_TEXT
    from doggies.commands.shepherd.listen_ipc import JOIN_CONFIRMED_FILENAME
    from doggies.services.runlog import RunLog

    channel, session_dir = _join_broker_env(tmp_path, monkeypatch)
    sentinel = session_dir / JOIN_CONFIRMED_FILENAME

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="join") as runlog:
        rc, _thread_ts = await _run_fake_join(tmp_path, f'touch "{sentinel}"; sleep 1; exit 3')

    assert rc == 3
    assert [call[0] for call in channel.calls] == ["post_card", "update_card"]
    assert channel.calls[1][2] == ABANDONED_TEXT  # 入室後の異常終了は「途中中断」の文言
    events = read_runlog_events(runlog.dir)
    marked = [e for e in events if e["event"] == "slack_thread_marked_abandoned"]
    assert [e["payload"]["reason"] for e in marked] == ["container_exit"]
    exited = next(e for e in events if e["event"] == "container_exited")
    assert exited["payload"]["exit_code"] == 3 and exited["level"] == "error"


@pytest.mark.parametrize(
    ("raised", "reason"),
    [(RuntimeError("docker died"), "error"), (asyncio.CancelledError(), "interrupted")],
)
async def test_join_confirmed_then_exception_marks_abandoned_with_reason(tmp_path, monkeypatch, raised, reason):
    """[LOGIC][AC-3] 入室後に例外 / キャンセル（Ctrl+C の伝播）で抜ける → 対応する reason で 1 回だけ書き換える。"""
    from doggies.commands.shepherd.listen_ipc import mark_join_confirmed
    from doggies.services.runlog import RunLog

    channel, session_dir = _join_broker_env(tmp_path, monkeypatch)
    mark_join_confirmed(session_dir)

    async def _boom(self):
        await asyncio.sleep(0.8)  # 入室確定の観測（スレッド開設）が先に走る
        raise raised

    monkeypatch.setattr(asyncio.subprocess.Process, "wait", _boom)

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="join") as runlog:
        with pytest.raises(type(raised)):
            await _run_fake_join(tmp_path, "sleep 5")

    assert [call[0] for call in channel.calls] == ["post_card", "update_card"]
    marked = [e for e in read_runlog_events(runlog.dir) if e["event"] == "slack_thread_marked_abandoned"]
    assert [e["payload"]["reason"] for e in marked] == [reason]


def test_capture_only_container_marks_join_confirmed_on_audio_source_ready(tmp_path):
    """[LOGIC] capture 専用コンテナは AudioSourceReady でだけ入室確定ファイルを置く（#2201）。"""
    from doggies.commands.shepherd import listen
    from doggies.commands.shepherd.listen_ipc import JOIN_CONFIRMED_FILENAME
    from doggies.domain.shepherd.events import AudioSourceLoading, AudioSourceReady

    observe_join_confirmed = container._observe_join_confirmed

    observe = listen._join_confirmed_marker(tmp_path)
    observe(AudioSourceLoading())
    assert not (tmp_path / JOIN_CONFIRMED_FILENAME).exists()
    assert observe_join_confirmed(tmp_path) is None
    observe(AudioSourceReady())
    assert (tmp_path / JOIN_CONFIRMED_FILENAME).exists()
    assert observe_join_confirmed(tmp_path) == "sentinel"


def test_observe_join_confirmed_accepts_transcript_from_old_image(tmp_path):
    """入室確定ファイルを書かない古い meeting image でも、文字起こしの出現で入室を観測する（#2201 意思決定 2）。"""
    observe_join_confirmed = container._observe_join_confirmed
    (tmp_path / "transcript.txt").write_text("", encoding="utf-8")
    assert observe_join_confirmed(tmp_path) is None
    (tmp_path / "transcript.txt").write_text("[remote] こんにちは\n", encoding="utf-8")
    assert observe_join_confirmed(tmp_path) == "transcript"


def test_run_container_join_opens_a_join_runlog(monkeypatch, tmp_path):
    """[LOGIC] host は run_kind=join の RunLog を開き、開始を残す（#2201 意思決定 3）。"""
    from tests.commands.conftest import read_runlog_events

    _patch_container_join_io(monkeypatch)
    with _no_post_meeting():
        container.run_container_join(str(tmp_path), join_url="https://zoom.us/j/1")

    (run_dir,) = (tmp_path / ".doggies/logs/shepherd").iterdir()
    assert run_dir.name.endswith("-join")
    start = next(e for e in read_runlog_events(run_dir) if e["event"] == "container_join_start")
    assert "advice" not in start["payload"]  # 会議中の助言は無い（#3185）
    assert start["payload"]["container"].startswith("doggies-shepherd-")


@pytest.mark.parametrize("value", [True, False])
def test_run_container_join_ignores_stale_live_setting_and_records_it_once(monkeypatch, tmp_path, value):
    """[LOGIC] #3185 AC-2: 古い ``whisper.realtime_transcription`` は効かせず、join の RunLog に名前を 1 回残す。

    コンテナは録音だけで起動し（speech の中継なし・env で会議中の文字起こしを頼まない）、設定ファイルは書き換えない。
    """
    import json

    from tests.commands.conftest import read_runlog_events

    home = tmp_path / "home"
    settings_path = user_config_dir(home) / "settings.json"
    settings_path.parent.mkdir(parents=True)
    stale = json.dumps({"whisper": {"realtime_transcription": value}}).encode("utf-8")
    settings_path.write_bytes(stale)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    project = tmp_path / "proj"
    project.mkdir()
    seen = _patch_container_join_io(monkeypatch)
    with _no_post_meeting():
        container.run_container_join(str(project), join_url="https://zoom.us/j/1")

    (run_dir,) = (project / ".doggies/logs/shepherd").iterdir()
    ignored = [e for e in read_runlog_events(run_dir) if e["event"] == "settings_ignored"]
    assert [e["payload"] for e in ignored] == [{"keys": ["whisper.realtime_transcription"]}]
    assert ignored[0]["stage"] == "join"
    assert seen["speech_bin"] is None
    assert not any("REALTIME" in part or "STT_BRIDGE" in part for part in seen["docker_cmd"])
    assert settings_path.read_bytes() == stale


def test_run_container_join_without_stale_setting_records_nothing(monkeypatch, tmp_path):
    """[LOGIC] #3185: 古い値が無ければ ``settings_ignored`` は出さない。"""
    from tests.commands.conftest import read_runlog_events

    _patch_container_join_io(monkeypatch)
    with _no_post_meeting():
        container.run_container_join(str(tmp_path), join_url="https://zoom.us/j/1")

    (run_dir,) = (tmp_path / ".doggies/logs/shepherd").iterdir()
    assert not [e for e in read_runlog_events(run_dir) if e["event"] == "settings_ignored"]


# ---------------------------------------------------------------------------
# #2203: コンテナ join を --json（desktop wire）に載せる
# ---------------------------------------------------------------------------


def _wire_events(wire) -> list[tuple[str, dict]]:
    """wire に書かれた JSONL を ``(event 名, payload)`` の列にする。"""
    import json

    return [(r["event"], r.get("payload") or {}) for r in (json.loads(line) for line in wire.getvalue().splitlines())]


def test_container_join_with_json_is_not_rejected_anymore(monkeypatch, tmp_path):
    """[LOGIC][AC-1] `--json` + Zoom URL が exit 2 にならず、wire を持ったまま container join へ入る。"""
    monkeypatch.delenv("PULSE_SINK", raising=False)
    monkeypatch.delenv(adapters.STT_BRIDGE_ENV, raising=False)
    runner = CliRunner()
    with (
        patch("doggies.commands.shepherd.container.run_container_join") as run_join,
        patch("doggies.commands.shepherd.event_handlers.claim_jsonl_stdout", lambda: io.StringIO()) as _claim,
    ):
        result = runner.invoke(cli, ["shepherd", "join", "https://zoom.us/j/123", "--json"], catch_exceptions=False)

    assert result.exit_code == 0, result.output
    run_join.assert_called_once()
    assert run_join.call_args.kwargs["wire_out"] is not None  # wire がコンテナ経路まで通る


def test_run_container_join_writes_the_same_envelopes_as_teams_host_join(monkeypatch, tmp_path):
    """[LOGIC][AC-1] stream_started で始まり session_ended(completed) で終わる（Teams host join と同じ名前）。"""
    wire = io.StringIO()
    seen = _patch_container_join_io(monkeypatch)

    with _no_post_meeting() as pm:
        container.run_container_join(
            str(tmp_path), join_url="https://zoom.us/j/1", backend_name="claude", wire_out=wire
        )

    assert seen["wire_out"] is wire  # broker まで wire が届く
    assert pm.call_args.kwargs["wire_out"] is wire  # post-meeting にも届く
    events = _wire_events(wire)
    assert events[0][0] == "stream_started"
    assert events[0][1]["runlog_dir"].endswith("-join")
    assert events[-1] == ("session_ended", {"reason": "completed"})


def test_run_container_join_reports_a_failed_session_end_on_container_error(monkeypatch, tmp_path):
    """[LOGIC][AC-1] コンテナが非 0 で終わると error + session_ended(error) を出してから落ちる。"""
    import click

    wire = io.StringIO()

    async def _fake_broker(docker_cmd, speech_bin, container_name, **kwargs):
        return 3, ""

    monkeypatch.setattr(container, "_ensure_docker", lambda image: None)
    monkeypatch.setattr("doggies.services.speech_analyzer.find_binary", lambda: None)
    monkeypatch.setattr(container, "_run_join_with_broker", _fake_broker)

    with pytest.raises(click.ClickException):
        container.run_container_join(str(tmp_path), join_url="https://zoom.us/j/1", wire_out=wire)

    events = _wire_events(wire)
    assert ("session_ended", {"reason": "error"}) == events[-1]
    assert any(name == "error" and "exited with code 3" in payload["message"] for name, payload in events)


def test_run_container_join_reports_a_failed_session_end_when_post_meeting_raises(monkeypatch, tmp_path):
    """[LOGIC][AC-1] post-meeting が例外で落ちても終端（session_ended(error)）を 1 回だけ出す。"""
    wire = io.StringIO()
    _patch_container_join_io(monkeypatch)

    with _no_post_meeting(side_effect=RuntimeError("議事録が壊れた")):
        with pytest.raises(RuntimeError):
            container.run_container_join(str(tmp_path), join_url="https://zoom.us/j/1", wire_out=wire)

    events = _wire_events(wire)
    assert [name for name, _payload in events].count("session_ended") == 1
    assert events[-1] == ("session_ended", {"reason": "error"})
    assert any(name == "error" and "議事録が壊れた" in payload["message"] for name, payload in events)


async def test_host_broker_streams_listen_started_and_join_confirmed_to_wire(tmp_path, monkeypatch):
    """[LOGIC][AC-1] broker は listen_started / bot_joined / audio ready を wire へ出す（Slack の見え方は不変）。"""
    from doggies.commands.shepherd.listen_ipc import mark_join_confirmed

    wire = io.StringIO()
    channel, session_dir = _join_broker_env(tmp_path, monkeypatch)
    broker = container._HostJoinNotifier(
        project=tmp_path,
        session_ts="20260101-120000",
        join_url="https://zoom.us/j/1",
        backend_name="claude",
        language="ja",
        wire_out=wire,
    )
    await broker.start()
    mark_join_confirmed(session_dir)
    await asyncio.sleep(0.6)
    await broker.stop()

    names = [name for name, _payload in _wire_events(wire)]
    assert names[0] == "listen_started"
    assert "realtime_transcription" not in _wire_events(wire)[0][1]  # 会議中の文字起こしは無い（#3185）
    assert "bot_joined" in names
    assert ("bot_joined", {"provider": "zoom"}) in _wire_events(wire)
    # 初投稿は起動直後の 1 回だけ。入室確定の通知を Slack へ増やさない（意思決定 3）
    assert channel.calls == [("post_card",)]
    assert names.index("listen_started") < names.index("bot_joined")


# ---------------------------------------------------------------------------
# #1700: 議事録生成の失敗が confined 境界で成功へ反転しない
# ---------------------------------------------------------------------------


def _run_child_post_meeting(project, ts, monkeypatch, backends: list):
    """confined 子（``shepherd post-meeting-minutes``）を、scripted な backend 列で 1 回走らせる。"""
    from unittest.mock import patch

    from doggies.commands.shepherd import listen

    monkeypatch.setattr(listen, "install_user_skills", lambda *a, **k: None)
    monkeypatch.setattr(listen, "sweep_project_skills", lambda *a, **k: None)
    with patch("doggies.commands.shepherd.backends.resolve_backend", side_effect=backends):
        return listen.run_post_meeting_minutes(str(project), session_ts=ts, backend_name="codex")


def test_child_recovers_when_the_retry_turn_succeeds(tmp_path, monkeypatch):
    """[LOGIC][AC-1] 1 回目 transport 断 → 2 回目成功なら議事録が生まれ、子は成功のまま終わる。"""
    import json

    from doggies.services.llm.backend import TurnTransportError

    from .conftest import ExplodingBackend, ScriptedBackend

    project = tmp_path / "project"
    project.mkdir()
    ts = _seed_session(project, transcript="[remote] 議題は予算\n")
    minutes = "# 予算会議\n本文\n<!-- MINUTES:SUMMARY -->\n・予算を承認"

    rc = _run_child_post_meeting(
        project,
        ts,
        monkeypatch,
        [ExplodingBackend(TurnTransportError("stream disconnected before completion")), ScriptedBackend([minutes])],
    )

    assert rc == 0
    assert list((project / "1_Communication" / "Minutes").glob("*.md"))  # 議事録が実在する
    sidecar = json.loads((project / ".doggies/sessions" / ts / ".post-meeting-result.json").read_text(encoding="utf-8"))
    assert sidecar["minutes_rel"].startswith("1_Communication/Minutes/")


def test_child_fails_loudly_when_both_turns_disconnect(tmp_path, monkeypatch):
    """[LOGIC][AC-2][AC-6] 2 回とも transport 断 → 子は非 0 で終わり、理由が sidecar と RunLog に残る。

    従来はここが ``post_meeting_no_minutes`` warning + exit 0 で、親は rc=0 を成功と解釈していた。
    transcript / audio は触らない（``regenerate-minutes`` の入力として無傷で残る）。
    """
    import json

    from tests.commands.conftest import read_runlog_events
    from doggies.services.llm.backend import TurnTransportError

    from .conftest import ExplodingBackend

    project = tmp_path / "project"
    project.mkdir()
    transcript_text = "[remote] 議題は予算\n"
    ts = _seed_session(project, transcript=transcript_text)
    disconnect = TurnTransportError("stream disconnected before completion")

    rc = _run_child_post_meeting(project, ts, monkeypatch, [ExplodingBackend(disconnect), ExplodingBackend(disconnect)])

    assert rc == 1  # 非 0 で失敗を外形化する
    session_dir = project / ".doggies/sessions" / ts
    # 失敗理由が confined 境界を越える唯一の経路（sidecar）に残る
    sidecar = json.loads((session_dir / ".post-meeting-result.json").read_text(encoding="utf-8"))
    assert sidecar["error_kind"] == "post_meeting_minutes_failed"
    assert "stream disconnected" in sidecar["error_message"]
    assert "minutes_rel" not in sidecar  # 「議事録済み」にはしない（regenerate の対象に残す）
    # RunLog も failed（events を遡らず summary.json だけで真因に届く）
    runlog_dir = next((project / ".doggies/logs/shepherd").iterdir())
    summary = json.loads((runlog_dir / "summary.json").read_text(encoding="utf-8"))
    assert summary["status"] == "failed"
    assert summary["failed_reasons"][0]["reason"] == "post_meeting_minutes_failed"
    assert "post_meeting_minutes_failed" in [e["event"] for e in read_runlog_events(runlog_dir)]
    # AC-6: 保存済み transcript は変更されない
    assert (session_dir / "transcript.txt").read_text(encoding="utf-8") == transcript_text


# ---------------------------------------------------------------------------
# #3185: コンテナ内の前段は、無音退出の予告をブラウザ（mic.post_chat）から直接会議チャットへ出す
# ---------------------------------------------------------------------------


async def test_capture_only_front_posts_idle_exit_warning_through_mic_post_chat(tmp_path, monkeypatch):
    """[LOGIC] 予告は host からの stdin 中継（#3185 で撤去）を通らず、コンテナ内の ``mic.post_chat`` で投稿される。"""
    from doggies.commands.shepherd import listen
    from doggies.domain.shepherd.events import IdleExitWarning

    posted: list[str] = []

    class _JoinMic:
        async def post_chat(self, text, html=None):  # noqa: ARG002
            posted.append(text)

    async def _fake_inprocess(*_a, events, **_k):
        await events.put(IdleExitWarning(remaining_s=120.0))
        await asyncio.sleep(0.5)  # consumer が配信し終えるまで待つ
        return None

    monkeypatch.setattr(listen, "sweep_project_skills", lambda *_a, **_k: None)
    monkeypatch.setattr(listen, "_install_stop_signal_handlers", lambda _stop: None)
    monkeypatch.setattr(listen, "_build_listen_ports", lambda *_a, **_k: (_JoinMic(), None, object(), None))
    monkeypatch.setattr(listen, "_run_listen_inprocess", _fake_inprocess)
    monkeypatch.setattr(listen, "_run_listen_broker", lambda *_a, **_k: pytest.fail("前段は broker を使わない"))

    result = await listen._listen(
        tmp_path,
        project_type="strategy",
        join_url="https://zoom.us/j/1",
        post_meeting=False,
        capture_only=True,
        wire_out=io.StringIO(),
    )

    assert result is None
    assert len(posted) == 1 and "あと約 2 分で退出します" in posted[0]


@pytest.mark.parametrize("state,peak", [("active", 0.5), ("silent", 0.0)])
async def test_recording_container_forwards_audio_status(tmp_path, monkeypatch, state, peak):
    """偽コンテナの録音 JSONL を host wire と RunLog に渡し、他イベントは混ぜない。"""
    import json
    from doggies.services.runlog import RunLog

    _patch_notifications(monkeypatch, None)
    status = {"event": "audio_input_status", "payload": {"source": "meeting", "state": state, "peak": peak}}
    code = "import json,time; " + "; ".join(
        [
            f"print(json.dumps({status!r}), flush=True)",
            "time.sleep(1)",
            f"print(json.dumps({status!r}), flush=True)",
            "print(json.dumps({'event': 'session_ended', 'payload': {'reason': 'completed'}}), flush=True)",
            "print('invalid json', flush=True)",
        ]
    )
    wire = io.StringIO()
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="join") as runlog:
        rc, _ = await container._run_join_with_broker(
            [sys.executable, "-c", code],
            None,
            "fake",
            project=tmp_path,
            session_ts="20261117-120000",
            join_url="https://zoom.us/j/123",
            backend_name="claude",
            language="ja",
            wire_out=wire,
        )
    events = [json.loads(line) for line in wire.getvalue().splitlines()]
    statuses = [e for e in events if e["event"] == "audio_input_status"]
    assert rc == 0
    assert len(statuses) == 2
    assert all(e["payload"] == {"source": "meeting", "state": state, "peak": peak} for e in statuses)
    assert not any(e["event"] == "session_ended" for e in events)
    logged = [e for e in read_runlog_events(runlog.dir) if e["event"] == "audio_input_status"]
    assert len(logged) == 2
    assert all(e["stage"] == "join" for e in logged)
