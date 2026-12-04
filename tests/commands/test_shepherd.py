"""Tests for commands/shepherd/ CLI adapter package.

ドメイン層のロジックは `tests/domain/shepherd/` 側で検証する。こちらは
event → TUI のディスパッチなど CLI アダプタ固有
の責務だけを扱う。

## 音声パイプラインテスト

AudioPipeline / build_audio_source / FasterWhisperEngine の単体テストを含む。
- AudioCapture / STTEngine を mock 実装で差し替えて AudioPipeline の合成を検証する。
- build_audio_source が join_url / stt_backend の組み合わせごとに正しい型を返すことを検証する。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import patch

import pytest

from doggies.commands.shepherd.event_handlers import _dispatch
from doggies.commands.shepherd.listen import _create_session_dir
from doggies.commands.shepherd.post_meeting import _drain_post_meeting_events
from doggies.domain.shepherd import events as ev
from doggies.domain.shepherd.types import (
    AgendaPosition,
    PreMeetingContext,
    PreMeetingResult,
)
from doggies.tui.shepherd.listen import ListenTUI
from doggies.services.claude import PostMeetingMetrics
from doggies.commands.shepherd import adapters, backends, stages
from doggies.commands.shepherd.adapters import _CliAgentGateway
from doggies.commands.shepherd.prompt_context import read_charter_context, recent_minutes_titles
from doggies.services.llm.backend import TurnTransportError

from .conftest import ExplodingBackend, ScriptedBackend


def _tui() -> ListenTUI:
    return ListenTUI(project_name="proj", session_ts="20260423-120000")


def _activity_text(tui) -> str:
    return " ".join(str(line) for line in tui._activity_lines)


class TestDispatch:
    """Event → ListenTUI dispatch: each event variant routes to the right state update."""

    def test_session_started_marks_started_without_interval(self):
        tui = _tui()
        _dispatch(
            ev.SessionStarted(project_name="proj", session_ts="20260423-120000"),
            tui,
        )
        texts = [str(t) for t in tui._status_lines]
        assert not any("interval" in t for t in texts)  # 助言の間隔は #3185 で無くなった

    def test_transcript_line_appends(self):
        tui = _tui()
        _dispatch(ev.TranscriptLine("[onsite] hello"), tui)
        assert len(tui._transcript_lines) == 1

    def test_pre_meeting_loaded_sets_panel_with_structured_context(self):
        tui = _tui()
        ctx = PreMeetingContext(
            root_question="Q?",
            day_one_hypothesis=["H."],
            recent_decisions=["d1"],
            suggested_agenda=["A?"],
            position_to_agenda=[AgendaPosition(position="P", reasons=["r"])],
        )
        _dispatch(ev.PreMeetingLoaded(PreMeetingResult(context=ctx)), tui)
        assert tui._pre_meeting_loaded is True
        assert tui._pre_meeting is not None

    def test_pre_meeting_failed_routes_to_error(self):
        tui = _tui()
        _dispatch(ev.PreMeetingFailed("network error"), tui)
        # error 表示でも panel は loaded 状態（status へは戻らない）
        assert tui._pre_meeting_loaded is True

    def test_thinking_sets_thinking(self):
        tui = _tui()
        _dispatch(ev.Thinking(), tui)
        assert tui._thinking is True  # transient 行として表示（履歴には積まない、#1352）

    def test_post_meeting_completed_updates_status_and_raw(self):
        tui = _tui()
        _dispatch(ev.PostMeetingCompleted(text="議事録です", wall_ms=4321), tui)
        status_texts = [str(t) for t in tui._status_lines]
        assert any("post-meeting: 完了" in t for t in status_texts)
        assert "議事録です" in _activity_text(tui)

    def test_audio_source_failed_red_status(self):
        tui = _tui()
        _dispatch(ev.AudioSourceFailed("timeout"), tui)
        assert any("timeout" in str(t) for t in tui._status_lines)


class TestRenderPostMeetingEvents:
    """Post-meeting を通常コンソールに流すレンダラ。``display.print_post_meeting_timing``
    が metrics 付きイベントで呼ばれることを確認する（旧挙動の保存）。"""

    def test_completed_calls_print_post_meeting_timing(self):
        events_q: asyncio.Queue = asyncio.Queue()
        metrics = PostMeetingMetrics(duration_ms=5000, duration_api_ms=3000, num_turns=8, total_cost_usd=0.10)
        events_q.put_nowait(ev.PostMeetingCompleted(text="議事録", wall_ms=4321, metrics=metrics))
        with (
            patch("doggies.commands.shepherd.post_meeting.display") as mock_display,
            patch("doggies.commands.shepherd.post_meeting.console") as mock_console,
        ):
            _drain_post_meeting_events(events_q)
            mock_display.print_post_meeting_timing.assert_called_once()
            call_args = mock_display.print_post_meeting_timing.call_args
            assert call_args[0][0] == 4321
            assert call_args[0][1] is metrics
            mock_console.print.assert_any_call("議事録")

    def test_failed_prints_to_stderr(self, capsys):
        events_q: asyncio.Queue = asyncio.Queue()
        events_q.put_nowait(ev.PostMeetingFailed(error="boom"))
        _drain_post_meeting_events(events_q)
        captured = capsys.readouterr()
        assert "会議後処理でエラーが発生しました" in captured.err
        assert "boom" in captured.err

    def test_cancelled_prints_yellow_notice(self):
        events_q: asyncio.Queue = asyncio.Queue()
        events_q.put_nowait(ev.PostMeetingCancelled())
        with patch("doggies.commands.shepherd.post_meeting.console") as mock_console:
            _drain_post_meeting_events(events_q)
            printed = " ".join(str(a) for call in mock_console.print.call_args_list for a in call[0])
            assert "cancelled" in printed


class TestCreateSessionDir:
    def test_creates_dir_and_returns_transcript_path(self, tmp_path):
        transcript_path, session_ts = _create_session_dir(tmp_path)
        assert transcript_path.name == "transcript.txt"
        assert transcript_path.parent.exists()
        assert len(session_ts) == len("YYYYMMDD-HHMMSS")


class TestPostMeetingMinutesRepair:
    """#1218: minutes 応答が空（出力なし）のとき、同一 session 内の repair turn で 1 回だけ回収する。

    判定は存在チェックのみ（応答が空か否か）。体裁・品質の検分はしない — 空でない応答は
    無検分で domain に渡り、書けるかどうかは既存の ``_write_minutes_md``（#805）が決める。
    """

    def _gateway(self, tmp_path) -> _CliAgentGateway:
        return _CliAgentGateway(tmp_path, verbose=False)

    def test_empty_first_response_triggers_in_session_repair(self, tmp_path):
        """[LOGIC] 空応答（thinking のみで text ゼロ、#1218 の実事例）→ 同一 session に repair turn が 1 回入る。"""
        valid = "# 復旧議事録\n\n本文\n<!-- MINUTES:SUMMARY -->\n- 要約"
        backend = ScriptedBackend(["", valid])
        with patch("doggies.commands.shepherd.backends.resolve_backend", return_value=backend):
            result = asyncio.run(self._gateway(tmp_path).post_meeting_minutes("会議の文字起こし"))
        # 同一 backend（= 同一 session）に 2 turn: 本番 prompt → repair prompt
        assert len(backend.turn_prompts) == 2
        assert "会議の文字起こし" in backend.turn_prompts[0]
        # repair prompt は transcript を再送しない（session に残っている前提）
        assert "会議の文字起こし" not in backend.turn_prompts[1]
        assert "応答は空でした" in backend.turn_prompts[1]
        assert result.text == valid

    def test_nonempty_response_never_triggers_repair(self, tmp_path):
        """[LOGIC] 空でなければ体裁（H1 の有無等）は見ず、repair は走らない（存在チェックのみの設計境界）。"""
        backend = ScriptedBackend(["議事録は生成しませんでした"])  # H1 無しでも repair しない
        with patch("doggies.commands.shepherd.backends.resolve_backend", return_value=backend):
            result = asyncio.run(self._gateway(tmp_path).post_meeting_minutes("会議の文字起こし"))
        assert len(backend.turn_prompts) == 1
        assert result.text == "議事録は生成しませんでした"  # 書けるか否かは domain の #805 が決める

    def test_valid_first_response_skips_repair(self, tmp_path):
        """[LOGIC] 一発で応答が返れば repair turn は走らない（回帰確認）。"""
        backend = ScriptedBackend(["# 議事録\n\n本文"])
        with patch("doggies.commands.shepherd.backends.resolve_backend", return_value=backend):
            result = asyncio.run(self._gateway(tmp_path).post_meeting_minutes("会議の文字起こし"))
        assert len(backend.turn_prompts) == 1
        assert result.text == "# 議事録\n\n本文"

    def test_repair_still_empty_returns_as_is(self, tmp_path):
        """[LOGIC] repair 後も空なら 3 turn 目は投げず、そのまま返す（domain の controlled failure に委ねる）。"""
        backend = ScriptedBackend(["", ""])
        with patch("doggies.commands.shepherd.backends.resolve_backend", return_value=backend):
            result = asyncio.run(self._gateway(tmp_path).post_meeting_minutes("会議の文字起こし"))
        assert len(backend.turn_prompts) == 2
        assert result.text == ""

    def test_empty_response_recorded_in_runlog(self, tmp_path):
        """[LOGIC] 空応答での repair 発火は RunLog に ``post_meeting_minutes_empty_response`` として残る。"""
        from doggies.services.runlog import RunLog

        backend = ScriptedBackend(["", "# m"])
        with (
            patch("doggies.commands.shepherd.backends.resolve_backend", return_value=backend),
            RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog,
        ):
            asyncio.run(self._gateway(tmp_path).post_meeting_minutes("会議の文字起こし"))
            lines = runlog.events_path.read_text(encoding="utf-8").strip().splitlines()
        assert sum('"post_meeting_minutes_empty_response"' in ln for ln in lines) == 1


class TestPostMeetingTransportRetry:
    """#1700: post-meeting の transport 断は新しい backend session で 1 回だけ再送する。

    2026-08-10 の実事故は 1 回の切断で 1 時間の会議の議事録が丸ごと消えた。#1218 の
    「同一 session の空応答 repair」とは別物 — 線が切れた session に turn を足しても無駄なので、
    session ごと開き直して full prompt を送り直す。
    """

    _DISCONNECT = TurnTransportError("stream disconnected before completion")

    def _gateway(self, tmp_path) -> _CliAgentGateway:
        return _CliAgentGateway(tmp_path, verbose=False)

    def _run(self, tmp_path, backends: list[object]):
        with patch("doggies.commands.shepherd.backends.resolve_backend", side_effect=backends) as resolve:
            result = asyncio.run(self._gateway(tmp_path).post_meeting_minutes("会議の文字起こし"))
        return result, resolve

    def test_transport_error_retries_once_in_a_new_session(self, tmp_path):
        """[LOGIC] AC-1: 1 回目 transport 断 → 新 session の 2 回目で議事録が返る。"""
        valid = "# 議事録\n\n本文"
        second = ScriptedBackend([valid])
        result, resolve = self._run(tmp_path, [ExplodingBackend(self._DISCONNECT), second])

        assert resolve.call_count == 2  # 同一 session の追加 turn ではなく backend ごと開き直す
        assert "会議の文字起こし" in second.turn_prompts[0]  # full prompt を再送する
        assert result.text == valid

    def test_second_transport_error_stops_and_propagates(self, tmp_path):
        """[LOGIC] AC-2: 2 回失敗したら 3 回目は実行せず、失敗を呼び元へ返す。"""
        backends = [ExplodingBackend(self._DISCONNECT), ExplodingBackend(self._DISCONNECT)]
        with (
            patch("doggies.commands.shepherd.backends.resolve_backend", side_effect=backends) as resolve,
            pytest.raises(TurnTransportError),
        ):
            asyncio.run(self._gateway(tmp_path).post_meeting_minutes("会議の文字起こし"))
        assert resolve.call_count == 2

    def test_successful_turn_never_retries(self, tmp_path):
        """[LOGIC] AC-5: 通常系は retry 0 回（余計な turn を買わない）。"""
        _result, resolve = self._run(tmp_path, [ScriptedBackend(["# 議事録\n\n本文"])])
        assert resolve.call_count == 1

    def test_non_transport_failure_is_not_retried(self, tmp_path):
        """[LOGIC] 再試行しても直らない失敗（認証・model 非互換 #1746）は 1 回で諦める。"""
        backends = [ExplodingBackend(RuntimeError("SDK 同梱 codex-cli のバージョンが古すぎます"))]
        with (
            patch("doggies.commands.shepherd.backends.resolve_backend", side_effect=backends) as resolve,
            pytest.raises(RuntimeError),
        ):
            asyncio.run(self._gateway(tmp_path).post_meeting_minutes("会議の文字起こし"))
        assert resolve.call_count == 1

    def test_error_result_is_not_retried_nor_repaired(self, tmp_path):
        """[LOGIC] CLI のエラー応答（未ログイン等）は再送も repair もせず 1 turn で呼び元へ返す（#1883）。"""
        from doggies.services.llm.backend import TurnErrorResult

        backend = ExplodingBackend(TurnErrorResult("Claude CLI にログインしていません"))
        with (
            patch("doggies.commands.shepherd.backends.resolve_backend", return_value=backend) as resolve,
            pytest.raises(TurnErrorResult),
        ):
            asyncio.run(self._gateway(tmp_path).post_meeting_minutes("会議の文字起こし"))
        assert resolve.call_count == 1  # 新 session で再送しない
        assert len(backend.turn_prompts) == 1  # 同一 session の repair turn も足さない

    def test_retry_is_recorded_in_runlog(self, tmp_path):
        """[LOGIC] 再送は RunLog に残る（成功しても「切れた」事実が消えない）。"""
        from doggies.services.runlog import RunLog

        backends = [ExplodingBackend(self._DISCONNECT), ScriptedBackend(["# 議事録"])]
        with (
            patch("doggies.commands.shepherd.backends.resolve_backend", side_effect=backends),
            RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog,
        ):
            asyncio.run(self._gateway(tmp_path).post_meeting_minutes("会議の文字起こし"))
            lines = runlog.events_path.read_text(encoding="utf-8").strip().splitlines()
        assert sum('"post_meeting_turn_transport_error"' in ln for ln in lines) == 1


class TestBackyardChatBackendIsSeparate:
    """#1347: backyard chat は専用 backend で走る。"""

    def _gateway_with_chat_backend(self, tmp_path, monkeypatch, chat_backend):
        monkeypatch.setattr(adapters, "build_chat_backend", lambda cwd, *, backend_name: chat_backend)
        return _CliAgentGateway(tmp_path, verbose=False)

    def test_chat_passes_question_without_phantom_context(self, tmp_path, monkeypatch):
        """質問を専用chatへ渡し、準備結果や助言履歴を受けたとは言わない。"""
        chat_backend = ScriptedBackend(["応答"])
        gateway = self._gateway_with_chat_backend(tmp_path, monkeypatch, chat_backend)
        asyncio.run(gateway.chat("いまの論点は？"))
        prompt = chat_backend.turn_prompts[0]
        assert "いまの論点は？" in prompt
        assert "助言履歴" not in prompt
        assert "in-meeting advice" not in prompt
        assert "pre-meeting で読み込んだ" not in prompt

    def test_chat_reuses_its_own_backend(self, tmp_path, monkeypatch):
        """chat 同士は同じ専用 backend を使い回し、会話が続く。"""
        chat_backend = ScriptedBackend(["応答", "応答2"])
        gateway = self._gateway_with_chat_backend(tmp_path, monkeypatch, chat_backend)

        async def _run():
            await gateway.chat("q1")
            await gateway.chat("q2")
            await gateway.aclose()

        asyncio.run(_run())
        assert len(chat_backend.turn_prompts) == 2  # chat 同士は同じ backend を使い回す

    def test_chat_stage_requests_no_output_schema(self, tmp_path, monkeypatch):
        """chat は自由文（#1353）。structured output を要求すると advice schema に強制される。"""
        seen: dict = {}

        def fake_resolve(spec, *, ctx, backend_name):
            seen["spec"] = spec
            seen["schema"] = ctx.output_schema()
            return ScriptedBackend([])

        monkeypatch.setattr(backends, "resolve_backend", fake_resolve)
        backends.build_chat_backend(tmp_path)
        assert seen["spec"] is stages.SHEPHERD_BACKYARD_CHAT
        assert seen["schema"] is None


# ---------------------------------------------------------------------------
# 音声パイプラインテスト
# ---------------------------------------------------------------------------


class _MockCapture:
    """テスト用 AudioCapture: 指定したバイト列を queue に流して終了する。"""

    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = chunks

    async def stream(
        self,
        queue: asyncio.Queue[bytes],
        stop: asyncio.Event,
        ready_event: asyncio.Event | None = None,
    ) -> None:
        if ready_event is not None:
            ready_event.set()
        for chunk in self._chunks:
            await queue.put(chunk)


class _MockEngine:
    """テスト用 STTEngine: バイト列を UTF-8 文字列として text_queue に流す。"""

    def __init__(self) -> None:
        self.received: list[bytes] = []

    async def transcribe(
        self,
        audio: asyncio.Queue[bytes],
        text: asyncio.Queue[str],
        stop: asyncio.Event,
    ) -> None:
        from doggies.commands.shepherd.adapters import _AUDIO_EOS

        while True:
            chunk = await audio.get()
            if chunk == _AUDIO_EOS:
                break
            self.received.append(chunk)
            await text.put(chunk.decode("utf-8", errors="replace"))


class TestAudioPipeline:
    """AudioPipeline が AudioCapture × STTEngine を正しく合成することを検証する。"""

    def test_text_flows_from_capture_through_engine(self) -> None:
        """capture → engine → text_queue の一気通しが機能する。"""
        from doggies.commands.shepherd.adapters import AudioPipeline

        payloads = [b"hello", b"world"]
        capture = _MockCapture(payloads)
        engine = _MockEngine()
        pipeline = AudioPipeline(capture, engine)

        text_queue: asyncio.Queue[str] = asyncio.Queue()

        async def run() -> list[str]:
            await pipeline.stream(text_queue)
            results = []
            while not text_queue.empty():
                results.append(text_queue.get_nowait())
            return results

        results = asyncio.run(run())
        assert results == ["hello", "world"]
        assert engine.received == payloads

    def test_ready_event_is_set_by_capture(self) -> None:
        """capture が ready_event を set することを AudioPipeline が伝搬する。"""
        from doggies.commands.shepherd.adapters import AudioPipeline

        capture = _MockCapture([b"x"])
        engine = _MockEngine()
        pipeline = AudioPipeline(capture, engine)

        text_queue: asyncio.Queue[str] = asyncio.Queue()
        ready = asyncio.Event()

        async def run() -> None:
            await pipeline.stream(text_queue, ready_event=ready)

        asyncio.run(run())
        assert ready.is_set()

    def test_empty_capture_produces_no_text(self) -> None:
        """音声チャンクが空なら text_queue に何も push しない。"""
        from doggies.commands.shepherd.adapters import AudioPipeline

        capture = _MockCapture([])
        engine = _MockEngine()
        pipeline = AudioPipeline(capture, engine)

        text_queue: asyncio.Queue[str] = asyncio.Queue()
        asyncio.run(pipeline.stream(text_queue))
        assert text_queue.empty()


class TestBuildAudioSource:
    """build_audio_source が正しい AudioSource 実装を返すことを検証する。"""

    def test_no_join_url_returns_local_mic_source(self) -> None:
        from doggies.commands.shepherd.adapters import LocalMicSource, build_audio_source

        src = build_audio_source(join_url=None, stt_backend="whisper")
        assert isinstance(src, LocalMicSource)

    def test_no_join_url_native_returns_local_mic_source(self) -> None:
        from doggies.commands.shepherd.adapters import LocalMicSource, build_audio_source

        src = build_audio_source(join_url=None, stt_backend="native")
        assert isinstance(src, LocalMicSource)

    def test_join_url_returns_audio_pipeline(self) -> None:
        from doggies.commands.shepherd.adapters import AudioPipeline, build_audio_source

        src = build_audio_source(
            join_url="https://teams.microsoft.com/meet/xxx",
            stt_backend="faster-whisper",
        )
        assert isinstance(src, AudioPipeline)

    def test_join_url_zoom_returns_audio_pipeline(self) -> None:
        from doggies.commands.shepherd.adapters import AudioPipeline, build_audio_source

        src = build_audio_source(
            join_url="https://zoom.us/j/1234567890",
            stt_backend="faster-whisper",
        )
        assert isinstance(src, AudioPipeline)

    def test_audio_pipeline_has_browser_capture(self) -> None:
        from doggies.commands.shepherd.adapters import AudioPipeline, build_audio_source
        from doggies.commands.shepherd.browser import WebRTCBrowserCapture

        src = build_audio_source(
            join_url="https://teams.microsoft.com/meet/xxx",
            stt_backend="faster-whisper",
        )
        assert isinstance(src, AudioPipeline)
        assert isinstance(src._capture, WebRTCBrowserCapture)

    @pytest.mark.parametrize("stt", [None, "native", "faster-whisper", "whisper"])
    def test_join_records_only_regardless_of_stt(self, stt, monkeypatch) -> None:
        """#3185: 会議中は録音だけ。``--stt`` の値や OS 内蔵の認識の有無に関わらずエンジンを選ばない。"""
        from doggies.commands.shepherd.adapters import AudioPipeline, build_audio_source
        from doggies.commands.shepherd.listen_audio import RecordingOnlyEngine

        monkeypatch.delenv("PULSE_SINK", raising=False)
        src = build_audio_source(join_url="https://teams.microsoft.com/meet/xxx", stt_backend=stt)
        assert isinstance(src, AudioPipeline)
        assert isinstance(src._engine, RecordingOnlyEngine)

    def test_join_always_returns_audio_pipeline(self) -> None:
        """--join は --stt に関わらず常に AudioPipeline(WebRTCBrowserCapture) を返す。
        --use-null-audio-device により host Audio interface 不使用・並列対応。"""
        from doggies.commands.shepherd.adapters import AudioPipeline, build_audio_source
        from doggies.commands.shepherd.browser import WebRTCBrowserCapture

        for stt in ("whisper", "native", "faster-whisper"):
            src = build_audio_source(
                join_url="https://teams.microsoft.com/meet/xxx",
                stt_backend=stt,
            )
            assert isinstance(src, AudioPipeline), f"--stt={stt} with --join should return AudioPipeline"
            assert isinstance(src._capture, WebRTCBrowserCapture)


class TestListenSessionConfigJoinUrl:
    """ListenSessionConfig に join_url が正しく格納されることを検証する。"""

    def test_default_join_url_is_none(self) -> None:
        from pathlib import Path

        from doggies.domain.shepherd.types import ListenSessionConfig

        config = ListenSessionConfig(abs_dir=Path("/tmp"))
        assert config.join_url is None

    def test_join_url_is_stored(self) -> None:
        from pathlib import Path

        from doggies.domain.shepherd.types import ListenSessionConfig

        url = "https://teams.microsoft.com/meet/abc123"
        config = ListenSessionConfig(abs_dir=Path("/tmp"), join_url=url)
        assert config.join_url == url


class TestPostMeetingSelectGate:
    """#567 / #2038: 会議後処理のチェックボックス gate（候補生成 / 既定 / minutes 必須 / 非対話経路）。"""

    def test_step_vocabulary(self):
        """#1532 で github を撤去、#2038 で pdf、#2540 で meeting_diagram を追加。順序 = 表示順。"""
        from doggies.commands.shepherd.post_meeting import _STEP_LABELS

        assert list(_STEP_LABELS) == ["minutes", "slack", "pdf", "meeting_diagram"]

    def test_available_steps_full(self):
        from doggies.commands.shepherd.post_meeting import _available_steps

        assert _available_steps(slack_enabled=True) == ["minutes", "slack", "pdf", "meeting_diagram"]

    def test_available_steps_without_slack_keeps_pdf(self):
        """#2038 AC-18: pdf は Slack の有効/無効に依存しない。"""
        from doggies.commands.shepherd.post_meeting import _available_steps

        assert _available_steps(slack_enabled=False) == ["minutes", "pdf", "meeting_diagram"]

    def test_default_steps_exclude_pdf(self):
        """#2038 AC-11 / AC-12、#2540 AC-1 / AC-6: 既定（＝非対話経路の自動選択）に pdf も図解も含めない。"""
        from doggies.commands.shepherd.post_meeting import _available_steps, _default_steps

        assert _default_steps(_available_steps(slack_enabled=True)) == frozenset({"minutes", "slack"})
        assert _default_steps(_available_steps(slack_enabled=False)) == frozenset({"minutes"})

    def test_number_input_parser_is_gone(self):
        """#2038 AC-17: 番号入力の残骸を残さない。"""
        from doggies.commands.shepherd import post_meeting

        assert not hasattr(post_meeting, "_parse_step_selection")

    def test_enforce_minutes_dependency(self):
        """#2038 AC-8 / AC-9: slack も pdf も議事録 md を入力に使う。"""
        from doggies.commands.shepherd.post_meeting import _enforce_minutes_dependency

        assert _enforce_minutes_dependency(frozenset({"slack"})) == frozenset({"slack", "minutes"})
        assert _enforce_minutes_dependency(frozenset({"pdf"})) == frozenset({"pdf", "minutes"})
        assert _enforce_minutes_dependency(frozenset({"meeting_diagram"})) == frozenset({"meeting_diagram", "minutes"})
        assert _enforce_minutes_dependency(frozenset({"minutes"})) == frozenset({"minutes"})

    def test_registry_single_entry_addition_propagates_to_all_derivations(self, monkeypatch):
        """#2043 AC-7: レジストリに 1 エントリ足すだけで「候補に出る・既定・前提・実行順」が
        すべての導出関数に反映されることを、ダミー step を足して確認する（monkeypatch なので
        テスト終了時に自動で元へ戻る）。
        """
        from doggies.commands.shepherd import post_meeting
        from doggies.commands.shepherd.post_meeting import _Step

        dummy = _Step("dummy", label="ダミー", default_on=True, requires=("minutes",))
        new_steps = (*post_meeting._STEPS, dummy)
        monkeypatch.setattr(post_meeting, "_STEPS", new_steps)
        monkeypatch.setattr(post_meeting, "_STEP_LABELS", {s.name: s.label for s in new_steps})

        # 候補に出る（_available_steps）
        assert post_meeting._available_steps(slack_enabled=True) == [
            "minutes",
            "slack",
            "pdf",
            "meeting_diagram",
            "dummy",
        ]
        # 既定に出る（_default_steps）
        assert "dummy" in post_meeting._default_steps(post_meeting._available_steps(slack_enabled=True))
        # 前提が効く（_enforce_minutes_dependency、推移解決）
        assert post_meeting._enforce_minutes_dependency(frozenset({"dummy"})) == frozenset({"dummy", "minutes"})
        # 実行順 = 表示順に反映される（_STEP_LABELS の並び）
        assert list(post_meeting._STEP_LABELS) == ["minutes", "slack", "pdf", "meeting_diagram", "dummy"]

    async def test_non_tty_selects_defaults_without_pdf(self, monkeypatch):
        """#2038 AC-11: 非TTY は gate を出さず既定チェックへ倒す（pdf は含まない）。"""
        import io

        from doggies.commands.shepherd.post_meeting import _select_post_meeting_outcome

        monkeypatch.setattr("sys.stdin", io.StringIO())  # StringIO.isatty() → False

        steps, reason = await _select_post_meeting_outcome(slack_enabled=True)
        assert steps == frozenset({"minutes", "slack"})
        assert reason == "not_a_tty"

    async def test_gate_failure_falls_back_to_defaults(self, monkeypatch):
        """gate を描けなくても議事録を捨てない（#1700 と同じ損失を作らない）。"""
        from doggies.commands.shepherd import post_meeting

        _install_gate(monkeypatch, raises=RuntimeError("no driver"))

        steps, reason = await post_meeting._select_post_meeting_outcome(slack_enabled=True)
        assert steps == frozenset({"minutes", "slack"})
        assert reason == "gate_render_failed"


def _install_gate(monkeypatch, *, outcome=None, raises=None):
    """gate App を差し替えて TTY を装う（gate の分岐を実 TUI 無しで回すための seam）。

    ``post_meeting._select_post_meeting_outcome`` は #2044 で ``PostMeetingGateApp`` の import を
    isatty 判定後の遅延 import に変えた（textual を非対話経路で読まないため）。そのため
    ``post_meeting`` モジュール自体はもう ``PostMeetingGateApp`` を属性として持たず、差し替えは
    import 元の ``doggies.tui.shepherd.post_meeting_gate`` 側に対して行う（``from ... import``
    は呼び出し時点の属性を読むため、ここを monkeypatch すれば遅延 import 後も差し替えが効く）。
    """
    from doggies.commands.shepherd import post_meeting
    from doggies.tui.shepherd import post_meeting_gate

    monkeypatch.setattr(post_meeting.sys.stdin, "isatty", lambda: True, raising=False)

    class _Gate:
        def __init__(self, **kwargs):
            pass

        async def run_async(self, **kwargs):
            if raises is not None:
                raise raises
            return outcome

    monkeypatch.setattr(post_meeting_gate, "PostMeetingGateApp", _Gate)


class TestAbandonOnEmptyGate:
    """#2196 AC-5: gate の空確定は理由つきで初投稿を「途中中断」に書き換える。"""

    @pytest.mark.parametrize(
        ("outcome_reason", "raises", "expected"),
        [
            ("submitted_empty", None, "gate_submitted_empty"),
            ("quit_key", None, "gate_quit_key"),
            ("interrupt", None, "gate_interrupt"),
            (None, EOFError(), "gate_eof"),
            ("no_result", None, "gate_no_result"),
        ],
    )
    async def test_empty_gate_marks_abandoned_with_reason(
        self, tmp_path, monkeypatch, outcome_reason, raises, expected
    ):
        from unittest.mock import AsyncMock

        from doggies.commands.shepherd import post_meeting
        from doggies.tui.shepherd.post_meeting_gate import GateOutcome

        from .conftest import FakeTranscript

        # no_result は App が結果を返さず終わったケース（outcome=None）
        outcome = None if outcome_reason in (None, "no_result") else GateOutcome(frozenset(), outcome_reason)
        _install_gate(monkeypatch, outcome=outcome, raises=raises)
        broadcast = AsyncMock()
        with patch("doggies.commands.shepherd.post_meeting.console"):
            steps = await post_meeting._begin_post_meeting(
                FakeTranscript(),
                interactive=True,
                slack_enabled=True,
                wire_out=None,
                session_dir=tmp_path,
                broadcast=broadcast,
            )
        assert steps is None
        broadcast.mark_abandoned.assert_awaited_once_with(expected)

    async def test_selected_gate_does_not_mark(self, tmp_path, monkeypatch):
        from unittest.mock import AsyncMock

        from doggies.commands.shepherd import post_meeting
        from doggies.tui.shepherd.post_meeting_gate import GateOutcome

        from .conftest import FakeTranscript

        _install_gate(monkeypatch, outcome=GateOutcome(frozenset({"minutes"}), "submitted"))
        broadcast = AsyncMock()
        with patch("doggies.commands.shepherd.post_meeting.console"):
            steps = await post_meeting._begin_post_meeting(
                FakeTranscript(),
                interactive=True,
                slack_enabled=True,
                wire_out=None,
                session_dir=tmp_path,
                broadcast=broadcast,
            )
        assert steps == frozenset({"minutes"})
        broadcast.mark_abandoned.assert_not_awaited()


class TestPostMeetingGateObservability:
    """#2038 AC-16: gate の結末をログだけで再構成できる（空集合を unknown に丸めない）。"""

    def _events(self, tmp_path):
        import json

        return [
            json.loads(line)
            for path in sorted((tmp_path / ".doggies" / "logs").rglob("events.jsonl"))
            for line in path.read_text(encoding="utf-8").splitlines()
        ]

    async def test_each_empty_reason_is_distinguishable(self, tmp_path, monkeypatch):
        """submitted_empty / quit_key / interrupt / eof が別々の理由として残る。"""
        from doggies.commands.shepherd import post_meeting
        from doggies.services.runlog import RunLog
        from doggies.tui.shepherd.post_meeting_gate import GateOutcome

        reasons = ["submitted_empty", "quit_key", "interrupt"]

        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
            for reason in reasons:
                _install_gate(monkeypatch, outcome=GateOutcome(frozenset(), reason))
                steps, got_reason = await post_meeting._select_post_meeting_outcome(slack_enabled=True)
                assert steps == frozenset()
                assert got_reason == reason

            _install_gate(monkeypatch, raises=EOFError())
            steps, got_reason = await post_meeting._select_post_meeting_outcome(slack_enabled=True)
            assert steps == frozenset()
            assert got_reason == "eof"

        logged = [e["payload"]["reason"] for e in self._events(tmp_path) if e["event"] == "post_meeting_gate_selected"]
        assert logged == [*reasons, "eof"]

    async def test_selected_steps_are_logged(self, tmp_path, monkeypatch):
        from doggies.commands.shepherd import post_meeting
        from doggies.services.runlog import RunLog
        from doggies.tui.shepherd.post_meeting_gate import GateOutcome

        _install_gate(monkeypatch, outcome=GateOutcome(frozenset({"pdf"}), "submitted"))

        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
            steps, reason = await post_meeting._select_post_meeting_outcome(slack_enabled=True)
            assert steps == frozenset({"minutes", "pdf"})
            assert reason == "submitted"

        selected = [e for e in self._events(tmp_path) if e["event"] == "post_meeting_gate_selected"]
        assert selected[0]["payload"]["steps"] == ["minutes", "pdf"]


class TestPostMeetingPdfStep:
    """#2038 / #2042: pdf ステップ（md の隣に .pdf / soft-fail / Slack 添付は不変 / 両経路）。

    実装は domain の ``run_pdf_step`` 1 箇所。in-process 経路は domain が自分の queue へ emit し、
    confined 経路は親（``_run_post_meeting_confined``）が同じ関数を呼んで event を描画する
    （檻から親へ event は返せないため。#2042 意思決定 B）。
    """

    def _result(self, minutes_path):
        from doggies.commands.shepherd.post_meeting import PostMeetingResult

        return PostMeetingResult(minutes_path=minutes_path, summary_text="summary")

    def test_writes_pdf_next_to_minutes(self, tmp_path):
        """#2042 AC-2: 議事録 md と同じ場所に同 stem の .pdf が出る。"""
        from doggies.domain.shepherd.session import run_pdf_step

        minutes = tmp_path / "20260910_1200_定例.md"
        minutes.write_text("# 定例\n\n- 決めた\n", encoding="utf-8")

        events = run_pdf_step(frozenset({"minutes", "pdf"}), minutes)

        assert (tmp_path / "20260910_1200_定例.pdf").is_file()
        assert [type(e).__name__ for e in events] == ["PostMeetingStepStarted"]
        assert events[0].step == "pdf"

    def test_not_selected_writes_nothing(self, tmp_path):
        from doggies.domain.shepherd.session import run_pdf_step

        minutes = tmp_path / "m.md"
        minutes.write_text("# m\n", encoding="utf-8")

        assert run_pdf_step(frozenset({"minutes", "slack"}), minutes) == []
        assert not (tmp_path / "m.pdf").exists()

    def test_failure_is_soft_and_reported_as_event(self, tmp_path, monkeypatch):
        """#2042 AC-4: 例外を上げず ``PostMeetingStepFailed`` を返す（run は失敗にしない）。"""
        from doggies.domain.shepherd.session import run_pdf_step
        from doggies.services import markdown_pdf

        minutes = tmp_path / "m.md"
        minutes.write_text("# m\n", encoding="utf-8")

        def _boom(*args, **kwargs):
            raise RuntimeError("reportlab exploded")

        monkeypatch.setattr(markdown_pdf, "render_minutes_pdf", _boom)

        events = run_pdf_step(frozenset({"minutes", "pdf"}), minutes)

        from doggies.domain.shepherd.events import PostMeetingStepFailed

        assert [type(e).__name__ for e in events] == ["PostMeetingStepStarted", "PostMeetingStepFailed"]
        failed = events[1]
        assert isinstance(failed, PostMeetingStepFailed)
        assert failed.step == "pdf"
        assert "reportlab exploded" in failed.error
        assert not (tmp_path / "m.pdf").exists()

    async def _run_confined_and_capture_wire(self, tmp_path, monkeypatch, minutes, *, pdf_boom=False):
        """檻経路を 1 回回して wire の envelope を返す（2 つの檻テストの共通配管）。"""
        import io
        import json

        from doggies.commands.shepherd import post_meeting
        from doggies.domain.shepherd.types import ListenSessionConfig
        from doggies.services import markdown_pdf

        async def _fake_confined(*args, **kwargs):
            return 0, self._result(minutes)

        async def _fake_begin(*args, **kwargs):
            return frozenset({"minutes", "pdf"})

        monkeypatch.setattr(post_meeting, "_begin_post_meeting", _fake_begin)
        monkeypatch.setattr(post_meeting, "generate_minutes_confined", _fake_confined)
        if pdf_boom:

            def _boom(*args, **kwargs):
                raise RuntimeError("reportlab exploded")

            monkeypatch.setattr(markdown_pdf, "render_minutes_pdf", _boom)
        wire = io.StringIO()

        await post_meeting._run_post_meeting_confined(
            ListenSessionConfig(abs_dir=tmp_path, session_ts="20260910-120000"),
            broadcast=None,
            transcript=None,
            wire_out=wire,
        )
        return [json.loads(ln) for ln in wire.getvalue().strip().splitlines() if ln]

    async def test_confined_path_writes_pdf_and_emits_to_wire(self, tmp_path, monkeypatch):
        """#2042 AC-5 / AC-7: 檻経路でも親が pdf を回し、wire に step イベントが出る。"""
        minutes = tmp_path / "20260910_1200_定例.md"
        minutes.write_text("# 定例\n\n- 決めた\n", encoding="utf-8")

        events = await self._run_confined_and_capture_wire(tmp_path, monkeypatch, minutes)

        assert (tmp_path / "20260910_1200_定例.pdf").is_file()
        started = [e for e in events if e["event"] == "post_meeting_step_started"]
        assert {e["payload"]["step"] for e in started} == {"pdf"}

    async def test_confined_path_pdf_failure_reaches_wire(self, tmp_path, monkeypatch):
        """#2042 AC-6: 檻経路の PDF 失敗が wire（desktop）へ届く。RunLog だけに落ちない。"""
        minutes = tmp_path / "m.md"
        minutes.write_text("# m\n", encoding="utf-8")

        events = await self._run_confined_and_capture_wire(tmp_path, monkeypatch, minutes, pdf_boom=True)

        failed = [e for e in events if e["event"] == "post_meeting_step_failed"]
        assert len(failed) == 1
        assert failed[0]["payload"]["step"] == "pdf"
        assert "reportlab exploded" in failed[0]["payload"]["error"]
        assert failed[0]["level"] == "warn"
        # 議事録の結末は反転しない（soft-fail）。
        assert [e["event"] for e in events if e["event"] == "post_meeting_failed"] == []

    def test_commands_layer_has_no_pdf_implementation(self):
        """#2042 AC-3: commands に PDF 実装が残っていない（実装は domain 1 箇所）。"""
        from doggies.commands.shepherd import post_meeting

        assert not hasattr(post_meeting, "_render_minutes_pdf")

    def test_slack_attachment_stays_markdown_outside_trial(self, tmp_path):
        """#2042 AC-8: 通常 org の Slack 添付は ``.md`` のまま（PDF 差し替えはトライアル契約のみ）。"""
        from types import SimpleNamespace
        from typing import cast

        from doggies.commands.shepherd.broadcast import ShepherdBroadcast

        minutes = tmp_path / "m.md"
        minutes.write_text("# m\n", encoding="utf-8")
        stub = SimpleNamespace(_config=SimpleNamespace(abs_dir=tmp_path))

        assert ShepherdBroadcast._trial_minutes_pdf(cast(ShepherdBroadcast, stub), minutes) is None


class TestRunListenCwdGuard:
    """AC-4 / AC-5: run_listen がファイルシステムのルート、または存在しないパスで sys.exit(1) する (#848)。

    **ルートは「その OS のルート」で渡す**（#2088）。``"/"`` 固定で渡していた頃は、Windows で
    ``Path("/").resolve()`` が ``C:\\`` になる一方ガードは ``Path("/")`` と比べていたため素通りし、
    **テスト自身が実 listen セッションを起こして固まっていた**（実測 39 分・実 worker 起動）。
    pytest 上は赤にならず「全 suite が完走しない」形で出るため、気づくのに時間がかかる。
    """

    def test_ac4_root_path_exits(self, tmp_path):
        """AC-4: その OS のルートで、副作用を起こす前に sys.exit(1) する。 # [LOGIC]

        ``RunLog`` を**爆発させて**渡すのが要点。2 つの役割がある（#2088）:

        1. **副作用の不在を固定する。** 「exit した」だけでは、その手前で ``.doggies/`` を
           作っていないことを保証できない。実際 #2088 では ``C:\\.doggies/`` に 543KB の
           RunLog が溜まっていた。RunLog はセッション生成の起点なので、ここに到達しない
           ことがそのまま「ルートを汚さない」になる。
        2. **回帰をハングではなく失敗として出す。** ガードが素通りすると listen は実 worker を
           起こして**戻ってこない**（実測 39 分）。pytest は赤にならず「全 suite が完走しない」
           形になるため原因に辿り着けない。爆発する RunLog を挟めば即座に赤で落ちる。
        """
        import pytest
        from unittest.mock import patch as _patch

        from doggies.commands.shepherd import listen as listen_module

        root = Path(tmp_path.anchor)  # 実行中の OS のルート（POSIX ``/`` / Windows ``C:\\``）
        exploding_runlog = AssertionError("ガードが素通りし、ルート配下で RunLog を作ろうとした")
        with _patch.object(listen_module, "console"):
            with _patch.object(listen_module, "RunLog", side_effect=exploding_runlog):
                with pytest.raises(SystemExit) as exc_info:
                    listen_module.run_listen(str(root))

        assert exc_info.value.code == 1

    def test_ac5_nonexistent_path_exits(self, monkeypatch, tmp_path):
        """AC-5: 存在しないディレクトリのとき sys.exit(1) する。"""
        import pytest

        from doggies.commands.shepherd.listen import run_listen

        nonexistent = str(tmp_path / "no_such_dir")
        with __import__("unittest.mock", fromlist=["patch"]).patch("doggies.commands.shepherd.listen.console"):
            with pytest.raises(SystemExit) as exc_info:
                run_listen(nonexistent)
        assert exc_info.value.code == 1


class TestReadCharterContext:
    """post-meeting minutes の背景資料 host 注入（#1279）。"""

    def test_reads_and_concatenates_charter_and_stakeholders(self, tmp_path: "Path"):
        # 実プロジェクトの大文字始まりファイル名（Charter.md / Stakeholders.md）も拾う。
        charter_dir = tmp_path / "0_KeyContext"
        charter_dir.mkdir()
        (charter_dir / "Charter.md").write_text("サンプル社向け新規事業", encoding="utf-8")
        (charter_dir / "Stakeholders.md").write_text("山田CFO", encoding="utf-8")

        result = read_charter_context(tmp_path)

        assert "### Charter.md" in result
        assert "サンプル社向け新規事業" in result
        assert "### Stakeholders.md" in result
        assert "山田CFO" in result

    def test_degrades_to_empty_when_charter_dir_absent(self, tmp_path: "Path"):
        # 0_KeyContext/ が無いプロジェクトでも例外を投げず空文字で degrade する（AC-2）。
        assert read_charter_context(tmp_path) == ""

    def test_confined_to_project_dir_charter(self, tmp_path: "Path"):
        # #869 再発防止: project_dir/0_KeyContext 配下のみ読み、外（兄弟 project の機密）は読まない。
        project = tmp_path / "my_project"
        (project / "0_KeyContext").mkdir(parents=True)
        (project / "0_KeyContext" / "Charter.md").write_text("自社の文脈", encoding="utf-8")

        other = tmp_path / "other_client"
        (other / "0_KeyContext").mkdir(parents=True)
        (other / "0_KeyContext" / "Charter.md").write_text("他クライアントの機密", encoding="utf-8")

        result = read_charter_context(project)

        assert "自社の文脈" in result
        assert "他クライアントの機密" not in result


class TestRecentMinutesTitles:
    """#1383: post-meeting へ注入する「既存議事録の命名規則の手本」を host が集める。"""

    def test_strips_date_prefix_and_extension_in_date_desc_order(self, tmp_path: "Path"):
        # 日付ごと渡すと agent が H1 に日付を書き、保存時の prefix と二重になる（実測）。
        minutes_dir = tmp_path / "1_Communication" / "Minutes"
        minutes_dir.mkdir(parents=True)
        for name in ("20260701_社内PS_a.md", "20260705_社内PS_b.md", "20260703_社内PS_c.md"):
            (minutes_dir / name).write_text("# x", encoding="utf-8")

        assert recent_minutes_titles(tmp_path) == ["社内PS_b", "社内PS_c", "社内PS_a"]

    def test_strips_time_prefix_of_both_naming_formats(self, tmp_path: "Path"):
        """時刻ありの新形式（#1873）と移行前の旧形式が混在しても slug だけを手本に渡す。

        ``HHMM_`` が残ると、日付で起きたのと同じ理屈で agent が H1 に時刻を書き、保存時の
        prefix と二重になる。
        """
        minutes_dir = tmp_path / "1_Communication" / "Minutes"
        minutes_dir.mkdir(parents=True)
        for name in ("20260704_定例会議.md", "20260826_1030_定例会議.md"):
            (minutes_dir / name).write_text("# x", encoding="utf-8")

        assert recent_minutes_titles(tmp_path) == ["定例会議", "定例会議"]

    def test_caps_at_limit_keeping_newest(self, tmp_path: "Path"):
        # 件数に比例してトークンを消費させない。規則の推定に要るのは最新の運用だけ。
        minutes_dir = tmp_path / "1_Communication" / "Minutes"
        minutes_dir.mkdir(parents=True)
        for day in range(1, 16):
            (minutes_dir / f"202607{day:02d}_社内PS_{day}.md").write_text("# x", encoding="utf-8")

        result = recent_minutes_titles(tmp_path)

        assert len(result) == 10
        assert result[0] == "社内PS_15"
        assert result[-1] == "社内PS_6"

    def test_keeps_stem_when_no_date_prefix(self, tmp_path: "Path"):
        minutes_dir = tmp_path / "1_Communication" / "Minutes"
        minutes_dir.mkdir(parents=True)
        (minutes_dir / "kickoff_memo.md").write_text("# x", encoding="utf-8")

        assert recent_minutes_titles(tmp_path) == ["kickoff_memo"]

    def test_degrades_to_empty_when_minutes_dir_absent(self, tmp_path: "Path"):
        assert recent_minutes_titles(tmp_path) == []

    def test_ignores_non_markdown(self, tmp_path: "Path"):
        minutes_dir = tmp_path / "1_Communication" / "Minutes"
        minutes_dir.mkdir(parents=True)
        (minutes_dir / "20260701_社内PS_a.md").write_text("# x", encoding="utf-8")
        (minutes_dir / "20260702_notes.txt").write_text("x", encoding="utf-8")

        assert recent_minutes_titles(tmp_path) == ["社内PS_a"]


class TestResolveChatChannel:
    """#1353: チャット queue は「interactive App が存在する in-process 経路」でのみ作られる。"""

    def test_interactive_gets_queue(self):
        """#1356: interactive な経路（join / plain listen）は等しく queue を得る。"""
        from doggies.commands.shepherd.listen import _resolve_chat_channel

        inbound, hint = _resolve_chat_channel(headless=False)
        assert inbound is not None
        assert hint is None

    def test_headless_never_creates_orphan_queue(self):
        """--json（App 非起動）では producer 不在の queue を作らない。"""
        from doggies.commands.shepherd.listen import _resolve_chat_channel

        assert _resolve_chat_channel(headless=True) == (None, None)

    def test_quiet_still_gets_queue(self):
        """#1357: --quiet でもチャットは有効（interactive なら queue を得る。lazy 起動は host 層が担う）。"""
        from doggies.commands.shepherd.listen import _resolve_chat_channel

        inbound, hint = _resolve_chat_channel(headless=False)
        assert inbound is not None  # quiet でも queue を作る
        assert hint is None  # 入力欄は通常 placeholder（AC-5）


class TestUseBroker:
    """#1439 / #1438: advice の LLM をどこで回すかの判定（``_use_broker``）。"""

    def test_capture_only_short_circuits_before_broker(self, monkeypatch):
        """capture 専用（``DOGGIES_MEETING_CAPTURE_ONLY``）は broker 判定より手前で短絡する。

        コンテナ前段は LLM を一切持たない。meeting image は bwrap を持たないため、
        ``launch_confined`` へ到達すると即座に失敗する。``DOGGIES_IN_CONTAINER`` が
        立っていない（実際の join コンテナはこれを立てない）状況でも False であること。
        """
        from doggies.commands.shepherd.listen import _use_broker

        monkeypatch.delenv("DOGGIES_IN_CONTAINER", raising=False)
        assert _use_broker(capture_only=True) is False

    def test_in_container_uses_in_process(self, monkeypatch):
        """既コンテナ内（nested 起動）は従来の in-process 経路に残る。"""
        from doggies.commands.shepherd.listen import _use_broker

        monkeypatch.setenv("DOGGIES_IN_CONTAINER", "1")
        assert _use_broker(capture_only=False) is False

    def test_listen_and_join_both_use_broker(self, monkeypatch):
        """#1438: join も listen と同じ broker 経路に乗る（join 特例は #869 クラスの穴だった）。"""
        from doggies.commands.shepherd.listen import _use_broker

        monkeypatch.delenv("DOGGIES_IN_CONTAINER", raising=False)
        assert _use_broker(capture_only=False) is True


class TestCaptureOnlyIsolation:
    """capture 専用では通知接続を解決しない。"""

    def test_capture_only_never_resolves_slack_credentials(self, tmp_path, monkeypatch):
        from doggies.services.notifications.resolve import resolve_notifications

        def forbidden(*a, **k):
            raise AssertionError("資格情報を読んではいけない")

        monkeypatch.setattr("doggies.services.connector_store.discover", forbidden)
        assert resolve_notifications(tmp_path, capture_only=True) is None
