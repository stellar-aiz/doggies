"""session.py の join retry 規律 / _classify_capture_failure / listen_start_failed の回帰テスト (#689)。

検証する不変則:
- 遅くても正常な join は retry されない（_stream_audio 呼び出しは 1 回）。
- post_click 失敗は retry されない (#688②)。
- pre_click 非終端失敗は _JOIN_MAX_ATTEMPTS 回 retry される。
- _classify_capture_failure の 4 分岐が正しく動く。
- _listen_start_monitor: hook_silent で stop.set() と listen_start_failed が記録される。
- _IDLE_AUTO_EXIT_S / _LISTEN_START_TIMEOUT_S が別事象として独立した値を持つ。
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest


from doggies.domain.shepherd import session as session_mod
from doggies.domain.shepherd.session import (
    _classify_capture_failure,
    _listen_start_monitor,
    _start_audio_capture,
)
from doggies.domain.shepherd.events import ShepherdEvent, Info
from doggies.domain.shepherd.ports import JoinFailed, SttEngineDied
from doggies.domain.shepherd.types import ListenSessionConfig


# ---------------------------------------------------------------------------
# テスト用 ShepherdRuntime 最小実装
# ---------------------------------------------------------------------------


def _cfg(tmp_path, *, join_url: str | None = None) -> ListenSessionConfig:
    return ListenSessionConfig(
        abs_dir=tmp_path,
        session_ts="20260611-120000",
        agent="shepherd",
        verbose=False,
        slack_enabled=False,
        join_url=join_url,
    )


class _FakeRuntime:
    """_start_audio_capture が必要とする最小 ShepherdRuntime。"""

    def __init__(self, cfg: ListenSessionConfig, stream_audio_mock: AsyncMock) -> None:
        self._cfg = cfg
        self._stream_audio_mock = stream_audio_mock

    @property
    def is_join(self) -> bool:
        return bool(self._cfg.join_url)

    @property
    def abs_dir(self):
        return self._cfg.abs_dir

    @property
    def session_ts(self) -> str:
        return self._cfg.session_ts

    async def stream_audio(self, queue, ready_event=None, on_audio=None) -> None:
        await self._stream_audio_mock(queue, ready_event, on_audio)


def _rt(
    tmp_path, *, stream_audio_mock: AsyncMock, join_url: str | None = "https://teams.microsoft.com/l/meetup-join/x"
) -> _FakeRuntime:
    return _FakeRuntime(_cfg(tmp_path, join_url=join_url), stream_audio_mock)


def _collect(events: asyncio.Queue[ShepherdEvent]) -> list:
    out = []
    while not events.empty():
        out.append(events.get_nowait())
    return out


# ---------------------------------------------------------------------------
# item 3: 遅くても正常な join は retry されない
# ---------------------------------------------------------------------------


class TestSlowNormalJoinNotRetried:
    async def test_slow_but_normal_join_not_retried(self, tmp_path):
        """ready が遅くても set されれば _stream_audio は 1 回だけ呼ばれる。 # [LOGIC]"""
        from doggies.services.runlog import RunLog

        call_count = 0

        async def _stream_audio_impl(queue, ready_event, on_audio):
            nonlocal call_count
            call_count += 1
            if ready_event is not None:
                ready_event.set()
            # 生存し続ける（cancel されるまで）
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                return

        mock = AsyncMock(side_effect=_stream_audio_impl)
        rt = _rt(tmp_path, stream_audio_mock=mock)
        q: asyncio.Queue[str] = asyncio.Queue(maxsize=8)
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()

        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
            task, fail = await _start_audio_capture(rt, q, events)

        try:
            assert task is not None, "ready が set されたので生存タスクが返る"
            assert fail is None, "成功時はエラーメッセージも None"
            assert call_count == 1, "_stream_audio は 1 回だけ呼ばれる（retry なし）"
        finally:
            if task is not None:
                task.cancel()


# ---------------------------------------------------------------------------
# item 4: retry 規律
# ---------------------------------------------------------------------------


class TestRetryDiscipline:
    async def test_post_click_failure_no_retry(self, tmp_path, monkeypatch):
        """JoinFailed(phase='post_click') は retry しない（幽霊 Bot 防止 #688②）。 # [LOGIC]"""
        from doggies.services.runlog import RunLog

        call_count = 0

        async def _stream_audio_impl(queue, ready_event, on_audio):
            nonlocal call_count
            call_count += 1
            raise JoinFailed("unknown", phase="post_click")

        mock = AsyncMock(side_effect=_stream_audio_impl)
        rt = _rt(tmp_path, stream_audio_mock=mock)
        q: asyncio.Queue[str] = asyncio.Queue(maxsize=8)
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()

        # _JOIN_CONFIRM_TIMEOUT_S を小さくして万が一の本物 wait を防ぐ
        monkeypatch.setattr(session_mod, "_JOIN_CONFIRM_TIMEOUT_S", 1.0)

        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
            task, fail = await _start_audio_capture(rt, q, events)

        assert task is None, "post_click 失敗は None を返す"
        assert fail is not None, "post_click 失敗はエラーメッセージを返す"
        assert call_count == 1, "post_click 失敗は retry しない（_stream_audio 呼び出しは 1 回）"

    async def test_stt_engine_died_no_retry(self, tmp_path, monkeypatch):
        """SttEngineDied は retry しない＝2 匹目が入室しない (#1097 AC-1)。 # [LOGIC] #2241 AC-1/AC-4

        抑止経路は ``phase == "post_click"`` から ``_TERMINAL_JOIN_FAILURES``
        （``reason == "stt_engine_died"``）へ移した (#2241)。不変則は同じ。
        """
        from doggies.services.runlog import RunLog

        call_count = 0

        async def _stream_audio_impl(queue, ready_event, on_audio):
            nonlocal call_count
            call_count += 1
            # AudioPipeline が engine 由来の bare 例外を stderr_summary 付きで包んだ結果として
            # 届く型（実際は adapters._run_engine が getattr で lift する。#1267）。
            raise SttEngineDied(
                ConnectionResetError("Connection lost"),
                stderr_summary="No GeneralASR asset for language ja",
                join_reached=True,
            )

        mock = AsyncMock(side_effect=_stream_audio_impl)
        rt = _rt(tmp_path, stream_audio_mock=mock)
        q: asyncio.Queue[str] = asyncio.Queue(maxsize=8)
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()

        monkeypatch.setattr(session_mod, "_JOIN_CONFIRM_TIMEOUT_S", 1.0)

        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
            task, fail = await _start_audio_capture(rt, q, events)
            events_text = runlog.events_path.read_text()

        assert task is None, "STT 死は None を返す"
        assert call_count == 1, "STT 死は non-retryable ＝ _join_page 再実行（2 匹目の click）が起きない"
        # audio_source_not_ready の detail に死因（元例外型 + stderr 由来の真因）が載る。
        assert "audio_source_not_ready" in events_text
        assert "ConnectionResetError" in events_text
        assert "No GeneralASR asset for language ja" in events_text
        # #2241 AC-1/AC-2: phase ではなく reason で STT 死と分かり、到達段は join_reached が持つ。
        assert '"reason": "stt_engine_died"' in events_text
        assert '"phase": null' in events_text
        assert '"join_reached": true' in events_text
        # #1267 AC-1/AC-2: _start_audio_capture の戻り値（呼び出し元が summary.json の
        # error にそのまま使う文字列）にも stderr 由来の真因が乗る。
        assert fail is not None and "No GeneralASR asset for language ja" in fail, (
            "真因（stderr 由来）が最終エラーメッセージまで届く"
        )

    async def test_stt_engine_died_before_join_records_join_reached_false(self, tmp_path, monkeypatch):
        """join 確定前に死んだ STT は ``join_reached=false`` で記録される。 # [LOGIC] #2241 AC-2

        RunLog に ``join_failed`` / ``join_phase`` が 1 行も無いまま失敗する実例（#2240 の 2 run）が
        「click 後の失敗」と読まれないことを固定する。
        """
        from doggies.services.runlog import RunLog

        async def _stream_audio_impl(queue, ready_event, on_audio):
            raise SttEngineDied(ValueError("bad value(s) in fds_to_keep"), join_reached=False)

        mock = AsyncMock(side_effect=_stream_audio_impl)
        rt = _rt(tmp_path, stream_audio_mock=mock)
        q: asyncio.Queue[str] = asyncio.Queue(maxsize=8)
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()

        monkeypatch.setattr(session_mod, "_JOIN_CONFIRM_TIMEOUT_S", 1.0)

        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
            task, fail = await _start_audio_capture(rt, q, events)
            events_text = runlog.events_path.read_text()

        assert task is None
        assert '"reason": "stt_engine_died"' in events_text
        assert '"join_reached": false' in events_text
        # #2241 AC-3: 4 秒で死んだ run が「タイムアウト」と表示され続けない。
        assert fail is not None and "タイムアウト" not in fail
        assert "音声認識エンジンが停止しました" in fail
        assert "fds_to_keep" in fail, "真因（detail）は利用者向け文言にも届く（#1267 非退行）"

    async def test_pre_click_transient_retries_up_to_max_attempts(self, tmp_path, monkeypatch):
        """JoinFailed(phase='pre_click') の非終端失敗は _JOIN_MAX_ATTEMPTS 回 retry される。 # [LOGIC]"""
        from doggies.services.runlog import RunLog

        call_count = 0

        async def _stream_audio_impl(queue, ready_event, on_audio):
            nonlocal call_count
            call_count += 1
            raise JoinFailed("unknown", phase="pre_click")

        mock = AsyncMock(side_effect=_stream_audio_impl)
        rt = _rt(tmp_path, stream_audio_mock=mock)
        q: asyncio.Queue[str] = asyncio.Queue(maxsize=8)
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()

        # タイムアウトを小さくして万が一の本物 wait を防ぐ
        monkeypatch.setattr(session_mod, "_JOIN_CONFIRM_TIMEOUT_S", 1.0)

        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
            task, _fail = await _start_audio_capture(rt, q, events)

        assert task is None
        assert call_count == session_mod._JOIN_MAX_ATTEMPTS, (
            f"pre_click 非終端は _JOIN_MAX_ATTEMPTS={session_mod._JOIN_MAX_ATTEMPTS} 回 retry する "
            f"（実際: {call_count} 回）"
        )


# ---------------------------------------------------------------------------
# item 5: _classify_capture_failure の 4 分岐
# ---------------------------------------------------------------------------


class TestClassifyCaptureFailure:
    """``_classify_capture_failure`` の 4 分岐を実 asyncio.Task で検証する。"""

    async def _make_done_task(self, exc: BaseException | None) -> asyncio.Task:
        """完了済み asyncio.Task を asyncio.create_task で生成する。"""
        if exc is None:

            async def _noop() -> None:
                pass

            task = asyncio.create_task(_noop())
        else:
            _exc = exc

            async def _raise() -> None:
                raise _exc

            task = asyncio.create_task(_raise())
        # task が完了するまで待つ（例外は握り潰す）
        try:
            await task
        except Exception:
            pass
        return task

    async def test_timed_out_returns_unknown_confirm_timeout(self):
        """timed_out=True → ('unknown', 'confirm timeout', None)。 # [LOGIC]"""
        task = await self._make_done_task(RuntimeError("anything"))
        reason, detail, phase = _classify_capture_failure(task, timed_out=True)
        assert reason == "unknown"
        assert detail == "confirm timeout"
        assert phase is None

    async def test_join_failed_post_click_returns_phase(self):
        """JoinFailed(post_click) → phase='post_click' が伝播する。 # [LOGIC]"""
        exc = JoinFailed("unknown", "missed markers", phase="post_click")
        task = await self._make_done_task(exc)
        reason, detail, phase = _classify_capture_failure(task, timed_out=False)
        assert reason == "unknown"
        assert phase == "post_click"

    async def test_stt_engine_died_classified_as_own_reason_without_phase(self):
        """SttEngineDied → ('stt_engine_died', <死因>, None)。 # [LOGIC] #2241 AC-1

        ``phase`` は「join click を通過したか」だけを表す軸なので、click 前にも起こる STT 死には
        値を持たせない。retry 抑止は ``_TERMINAL_JOIN_FAILURES`` が引き受ける（#1097 の不変則は維持）。
        """
        exc = SttEngineDied(ConnectionResetError("Connection lost"))
        task = await self._make_done_task(exc)
        reason, detail, phase = _classify_capture_failure(task, timed_out=False)
        assert reason == "stt_engine_died"
        assert phase is None, "click 通過を意味しない失敗に post_click を付けない"
        assert reason in session_mod._TERMINAL_JOIN_FAILURES, "retry 抑止は terminal 集合で等価に保つ"
        assert "ConnectionResetError" in detail and "Connection lost" in detail

    async def test_bare_exception_returns_phase_none(self):
        """JoinFailed 以外の例外 → phase=None（click 前とみなせる）。 # [LOGIC]"""
        task = await self._make_done_task(RuntimeError("goto failed"))
        reason, detail, phase = _classify_capture_failure(task, timed_out=False)
        assert reason == "unknown"
        # detail は例外型名 + メッセージを含む（同期ログだけで原因層を診断するため）。
        assert detail == "RuntimeError: goto failed"
        assert phase is None

    async def test_clean_finish_returns_ended(self):
        """例外なし終了 → ('ended', ..., None)。 # [LOGIC]"""
        task = await self._make_done_task(None)
        reason, detail, phase = _classify_capture_failure(task, timed_out=False)
        assert reason == "ended"
        assert phase is None


# ---------------------------------------------------------------------------
# item 6: _listen_start_monitor
# ---------------------------------------------------------------------------


class TestListenStartMonitor:
    async def test_hook_never_fires_sets_stop_and_records_event(self, tmp_path, monkeypatch):
        """activity が timeout 内に set されない → stop が set され listen_start_failed が記録される。 # [LOGIC]"""
        from doggies.services.runlog import RunLog

        monkeypatch.setattr(session_mod, "_LISTEN_START_TIMEOUT_S", 0.02)

        activity = asyncio.Event()  # 一切 set しない
        stop = asyncio.Event()
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()

        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
            await _listen_start_monitor(activity, stop, events)
            events_text = runlog.events_path.read_text()

        assert stop.is_set(), "stop が set される"
        collected = _collect(events)
        assert any(isinstance(e, Info) for e in collected), "Info イベントが発火される"
        assert "listen_start_failed" in events_text, "RunLog に listen_start_failed が記録される"
        assert '"reason": "hook_silent"' in events_text

    async def test_activity_set_immediately_does_not_stop(self, tmp_path, monkeypatch):
        """activity がすぐ set される → stop は set されず listen_start_failed も記録されない。 # [LOGIC]"""
        from doggies.services.runlog import RunLog

        monkeypatch.setattr(session_mod, "_LISTEN_START_TIMEOUT_S", 0.02)

        activity = asyncio.Event()
        activity.set()  # 即 set
        stop = asyncio.Event()
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()

        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
            await _listen_start_monitor(activity, stop, events)
            events_text = runlog.events_path.read_text() if runlog.events_path.exists() else ""

        assert not stop.is_set(), "activity が来たので stop は set されない"
        assert "listen_start_failed" not in events_text

    def test_idle_auto_exit_and_listen_start_are_distinct_mechanisms(self):
        """_IDLE_AUTO_EXIT_S と _LISTEN_START_TIMEOUT_S は別事象として独立した値を持つ。 # [LOGIC]"""
        assert session_mod._IDLE_AUTO_EXIT_S == 300.0
        assert session_mod._LISTEN_START_TIMEOUT_S < session_mod._IDLE_AUTO_EXIT_S


# ---------------------------------------------------------------------------
# #664 — meeting_not_found の語彙・終端区分・session dispatch (AC#5/#6)
# ---------------------------------------------------------------------------


class TestMeetingNotFoundVocabulary:
    def test_meeting_not_found_is_terminal(self):
        """meeting_not_found が _TERMINAL_JOIN_FAILURES に含まれ retry しない。 # [LOGIC] AC#6"""
        assert "meeting_not_found" in session_mod._TERMINAL_JOIN_FAILURES

    def test_meeting_not_found_has_human_readable_message(self):
        """meeting_not_found に人間可読文言がある。 # [LOGIC] AC#6"""
        msg = session_mod._JOIN_FAILURE_MESSAGES.get("meeting_not_found", "")
        assert msg, "空文字ではいけない"
        assert "パスコード" in msg or "URL" in msg or "見つかりません" in msg

    def test_requires_signin_is_terminal(self):
        """requires_signin が _TERMINAL_JOIN_FAILURES に含まれ retry しない。 # [LOGIC]"""
        assert "requires_signin" in session_mod._TERMINAL_JOIN_FAILURES

    def test_requires_signin_has_human_readable_message(self):
        """requires_signin に Zoom サインイン壁固有の人間可読文言がある。 # [LOGIC]"""
        msg = session_mod._JOIN_FAILURE_MESSAGES.get("requires_signin", "")
        assert msg, "空文字ではいけない"
        assert "Zoom" in msg or "サインイン" in msg

    @pytest.mark.parametrize(
        "reason,phase",
        [
            ("meeting_not_found", "post_click"),
            ("declined", "pre_click"),
            ("requires_signin", "pre_click"),
        ],
    )
    async def test_terminal_reason_no_retry(self, tmp_path, monkeypatch, reason, phase):
        """終端 reason は retry せず 1 回で終わる。 # [LOGIC] AC#5"""
        from doggies.services.runlog import RunLog

        call_count = 0

        async def _stream_audio_impl(queue, ready_event, on_audio):
            nonlocal call_count
            call_count += 1
            raise JoinFailed(reason, phase=phase)

        mock = AsyncMock(side_effect=_stream_audio_impl)
        rt = _rt(tmp_path, stream_audio_mock=mock)
        q: asyncio.Queue[str] = asyncio.Queue(maxsize=8)
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()

        monkeypatch.setattr(session_mod, "_JOIN_CONFIRM_TIMEOUT_S", 1.0)

        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
            task, _fail = await _start_audio_capture(rt, q, events)

        assert task is None
        assert call_count == 1, f"{reason} は終端なので retry しない"
