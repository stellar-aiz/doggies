"""Integration tests for domain/shepherd/session.py.

All external dependencies are driven through ``ShepherdRuntime`` (the single
executor context). The session never touches rich / signal / sys, so the test
doubles below are enough to drive the state machine end-to-end.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from doggies.domain.shepherd import events as ev
from doggies.domain.shepherd.events import ShepherdEvent
from doggies.domain.shepherd import session as session_mod
from doggies.domain.shepherd.session import (
    _run_chat_only_spine,
    _run_pre_meeting,
    _start_audio_capture,
    run_listen_session,
    run_post_meeting_session,
)
from doggies.domain.shepherd.types import ListenSessionConfig
from doggies.domain.common.ports import TurnResult

# pre_meeting が成功する最小の合法 JSON（schema 準拠）。
# _FakeClaude のデフォルト pre_result として使い、run_listen_session の
# in-meeting フェーズへ進むテストが pre_meeting abort に巻き込まれないようにする。
_VALID_PRE_RESULT = (
    '{"root_question": "Q?", '
    '"day_one_hypothesis": ["H."], '
    '"recent_decisions": ["d1"], '
    '"suggested_agenda": ["A?"], '
    '"position_to_agenda": [{"position": "P", "reasons": ["r"]}]}'
)


def _turn_result(text: str, structured: object | None = None) -> TurnResult:
    """parser に渡す最小の ``TurnResult``（#1347）。既定は text だけを持つ turn。"""
    return TurnResult(text=text, session_id="sid", structured_output=structured)


class _FakeMic:
    """音声はすぐに 1 行流して ready する。"""

    def __init__(self, lines: list[str] | None = None) -> None:
        self._lines = lines or []

    async def stream(self, queue: asyncio.Queue[str], ready_event=None, on_audio=None) -> None:
        if ready_event is not None:
            ready_event.set()
        for line in self._lines:
            await queue.put(line)
        # keep the task alive until cancelled (session cancels us during cleanup)
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            return


class _DelayedMic:
    """1 行を ``delay`` 秒後に出す ``AudioSource``。echo gate のテストで
    remote / onsite の到着順を確実に制御するために使う。"""

    def __init__(self, *, line: str, delay: float) -> None:
        self._line = line
        self._delay = delay

    async def stream(self, queue: asyncio.Queue[str], ready_event=None, on_audio=None) -> None:
        if ready_event is not None:
            ready_event.set()
        if self._delay > 0:
            await asyncio.sleep(self._delay)
        await queue.put(self._line)
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            return


class _NeverReadyMic:
    """ready_event を一切 set しない ``AudioSource``。

    join 立ち上がりがハングして音声が流れてこない状況を模す。各 attempt の
    stream タスクが何回作られたかを ``starts`` でカウントする。"""

    def __init__(self) -> None:
        self.starts = 0

    async def stream(self, queue: asyncio.Queue[str], ready_event=None, on_audio=None) -> None:
        self.starts += 1
        try:
            await asyncio.Event().wait()  # ready にせず、キャンセルされるまで生き続ける
        except asyncio.CancelledError:
            return


class _JoinFailingMic:
    """指定 reason の ``JoinFailed`` を送出する join mic ダブル (#651)。

    各 attempt の起動回数を ``starts`` で数え、reason 駆動の retry/即終了を検証する。
    """

    def __init__(self, reason: str) -> None:
        self._reason = reason
        self.starts = 0

    async def stream(self, queue: asyncio.Queue[str], ready_event=None, on_audio=None) -> None:
        from doggies.domain.shepherd.ports import JoinFailed

        self.starts += 1
        raise JoinFailed(self._reason)  # type: ignore[arg-type]


class _DepMissingMic:
    """STT 依存欠落（バイナリ/モデル未取得）を ``AudioSourceUnavailable`` で送出する mic ダブル (#799, #898)。

    whisper adapter が preflight で送出する source-neutral 例外を模す。session がこの例外の
    ``message`` を不透明に ``AudioSourceFailed`` に載せ、「タイムアウト」誤誘導にしないことを検証する。
    """

    def __init__(self, message: str) -> None:
        self._message = message
        self.starts = 0

    async def stream(self, queue: asyncio.Queue[str], ready_event=None, on_audio=None) -> None:
        from doggies.domain.shepherd.ports import AudioSourceUnavailable

        self.starts += 1
        raise AudioSourceUnavailable(self._message)


class _DepMissingSystemAudio:
    """systap whisper モデル未DLを ``AudioSourceUnavailable`` で送出する system_audio ダブル (#901)。

    system 音声は ``on_audio`` を取らない（idle pulse 源ではない）。起動前 preflight 失敗を模し、
    session が ready ゲートでない system 音声として graceful に畳む
    （``SystapUnavailable`` で取得導線を可視化し、session は殺さない）ことを検証する。
    """

    def __init__(self, message: str) -> None:
        self._message = message
        self.starts = 0

    async def stream(self, queue: asyncio.Queue[str], ready_event=None) -> None:
        from doggies.domain.shepherd.ports import AudioSourceUnavailable

        self.starts += 1
        raise AudioSourceUnavailable(self._message)


class _SilentJoinedMic:
    """参加確定（ready set）だけして音声チャンクを一切流さない join mic ダブル。

    「join 確認後は無音でも殺さない」「on_audio が来なければ idle が満了する」を検証する。
    ``on_audio`` を保持して、テストから手動で pulse できるようにする (#651)。
    """

    def __init__(self) -> None:
        self.on_audio = None

    async def stream(self, queue: asyncio.Queue[str], ready_event=None, on_audio=None) -> None:
        self.on_audio = on_audio
        if ready_event is not None:
            ready_event.set()  # 参加確定。音声チャンクは流さない。
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            return


class _FakeClaude:
    """最小 ``AgentGateway``。pre-meeting / chat / 議事録の応答を返す。"""

    def __init__(
        self,
        *,
        pre_result: str = _VALID_PRE_RESULT,
        pre_repair_result: str = "",  # repair turn の応答。既定は空（invalid のまま→degrade 経路）。#906
        post_result: str = "# 議事録\n\n本文",  # H1 付きの有効な議事録（本番 agent は必ず H1 を出す）
        minutes_should_raise: bool = False,
    ) -> None:
        self._pre_result = pre_result
        self._pre_repair_result = pre_repair_result
        self._post_result = post_result
        self._minutes_should_raise = minutes_should_raise
        self.pre_calls = 0
        self.pre_repair_calls = 0
        self.pre_repair_invalid_args: list[str] = []
        self.chat_questions: list[str] = []
        # post-meeting の呼び出し順を記録する。
        self.call_order: list[str] = []
        self.post_minutes_calls = 0
        self.last_transcript = ""  # minutes に渡された全文（入力の由来を検証するため保持する）

    @property
    def post_calls(self) -> int:
        # 後方互換: 旧 post_meeting 呼び出し回数 = minutes 呼び出し回数。
        return self.post_minutes_calls

    async def pre_meeting(self) -> TurnResult:
        self.pre_calls += 1
        return TurnResult(session_id="pre", text=self._pre_result)

    async def pre_meeting_repair(self, invalid_response: str) -> TurnResult:
        self.pre_repair_calls += 1
        self.pre_repair_invalid_args.append(invalid_response)
        return TurnResult(session_id="pre-repair", text=self._pre_repair_result)

    async def chat(self, question: str) -> TurnResult:
        self.chat_questions.append(question)
        return TurnResult(session_id="chat", text="応答")

    async def post_meeting_minutes(self, full_transcript: str) -> TurnResult:
        self.post_minutes_calls += 1
        self.last_transcript = full_transcript
        self.call_order.append("minutes")
        if self._minutes_should_raise:
            raise RuntimeError("minutes boom")
        return TurnResult(session_id="post-minutes", text=self._post_result)


class _MemTranscript:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def append(self, line: str) -> None:
        self.lines.append(line)

    def read_all(self) -> str:
        return "\n".join(self.lines)


def _cfg(
    tmp_path,
    *,
    slack_enabled: bool = False,
    verbose: bool = False,
    join_url: str | None = None,
) -> ListenSessionConfig:
    return ListenSessionConfig(
        abs_dir=tmp_path,
        session_ts="20260423-120000",
        agent="shepherd",
        verbose=verbose,
        slack_enabled=slack_enabled,
        join_url=join_url,
    )


class _FakeRuntime:
    """ShepherdRuntime のテスト用実装。"""

    def __init__(
        self,
        *,
        cfg: ListenSessionConfig,
        mic=None,
        system_audio=None,
        claude: _FakeClaude,
        transcript: _MemTranscript,
    ) -> None:
        self._cfg = cfg
        self._mic = mic or _FakeMic()
        self._system_audio = system_audio
        self._claude = claude
        self._transcript = transcript

    @property
    def project_name(self) -> str:
        return self._cfg.abs_dir.name

    @property
    def session_ts(self) -> str:
        return self._cfg.session_ts

    @property
    def verbose(self) -> bool:
        return self._cfg.verbose

    @property
    def slack_enabled(self) -> bool:
        return self._cfg.slack_enabled

    @property
    def dual_mode(self) -> bool:
        return self._cfg.dual_mode

    @property
    def is_join(self) -> bool:
        return bool(self._cfg.join_url)

    @property
    def agent(self) -> str:
        return self._cfg.agent

    @property
    def backend_name(self) -> str:
        return self._cfg.backend_name

    @property
    def language(self) -> str:
        return self._cfg.language

    @property
    def abs_dir(self):
        return self._cfg.abs_dir

    async def stream_audio(self, queue, ready_event=None, on_audio=None) -> None:
        await self._mic.stream(queue, ready_event, on_audio)

    @property
    def has_system_audio(self) -> bool:
        return self._system_audio is not None

    async def stream_system_audio(self, queue, ready_event=None) -> None:
        if self._system_audio is not None:
            await self._system_audio.stream(queue, ready_event)

    async def pre_meeting(self):
        return await self._claude.pre_meeting()

    async def pre_meeting_repair(self, invalid_response: str):
        return await self._claude.pre_meeting_repair(invalid_response)

    async def chat(self, question: str):
        return await self._claude.chat(question)

    async def post_meeting_minutes(self, full_transcript: str):
        return await self._claude.post_meeting_minutes(full_transcript)

    def append_transcript(self, line: str) -> None:
        self._transcript.append(line)

    def read_transcript(self) -> str:
        return self._transcript.read_all()


def _rt(
    tmp_path,
    *,
    mic=None,
    system_audio=None,
    claude=None,
    transcript=None,
    slack_enabled=False,
    verbose=False,
    join_url=None,
) -> _FakeRuntime:
    """テスト用 ShepherdRuntime の簡易ファクトリ。"""
    return _FakeRuntime(
        cfg=_cfg(tmp_path, slack_enabled=slack_enabled, verbose=verbose, join_url=join_url),
        mic=mic,
        system_audio=system_audio,
        claude=claude or _FakeClaude(),
        transcript=transcript or _MemTranscript(),
    )


def _collect(events: asyncio.Queue[ShepherdEvent]) -> list[Any]:
    out: list[Any] = []
    while not events.empty():
        out.append(events.get_nowait())
    return out


async def _stop_when(predicate, stop: asyncio.Event, *, settle: float = 0.0) -> None:
    """``predicate()`` が真になるまで poll し、（任意で ``settle`` 秒待ってから）``stop`` を立てる。

    session 寿命は deliverable spine の stop が握る (#910) ため、テストは「観測したい挙動が起きたら
    stop」で session を畳む。``settle`` は drainer が数 tick 流れ切るのを待つ猶予。
    """
    while not predicate():
        await asyncio.sleep(0.02)
    if settle:
        await asyncio.sleep(settle)
    stop.set()


class TestStartAudioCapture:
    """``_start_audio_capture`` の ready ゲート / join リトライ / RunLog 記録 (#591)。"""

    async def test_returns_live_task_when_ready(self, tmp_path):
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()
        q: asyncio.Queue[str] = asyncio.Queue(maxsize=8)
        rt = _rt(tmp_path, mic=_FakeMic())

        task, _fail = await _start_audio_capture(rt, q, events)
        try:
            assert task is not None
            assert any(isinstance(e, ev.AudioSourceReady) for e in _collect(events))
        finally:
            if task is not None:
                task.cancel()

    async def test_local_timeout_records_runlog_and_fails(self, tmp_path, monkeypatch):
        """listen モード: 1 回でタイムアウトし、RunLog に痕跡を残して失敗を返す。"""
        from doggies.services.runlog import RunLog

        monkeypatch.setattr(session_mod, "_AUDIO_READY_TIMEOUT_S", 0.02)
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()
        q: asyncio.Queue[str] = asyncio.Queue(maxsize=8)
        mic = _NeverReadyMic()
        rt = _rt(tmp_path, mic=mic)  # join_url なし → local

        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
            task, _fail = await _start_audio_capture(rt, q, events)
            events_text = runlog.events_path.read_text(encoding="utf-8")

        assert task is None
        assert mic.starts == 1  # local は 1 回勝負
        collected = _collect(events)
        assert any(isinstance(e, ev.AudioSourceFailed) for e in collected)
        assert not any(isinstance(e, ev.AudioSourceRetrying) for e in collected)
        # 失敗が events.jsonl に残る（従来は無痕跡だった）
        assert "audio_source_not_ready" in events_text
        assert '"source": "local"' in events_text

    async def test_dependency_missing_surfaces_message_not_timeout(self, tmp_path):
        """listen モード: STT 依存欠落は「タイムアウト」ではなく adapter の実行可能メッセージを surface する。

        #799-AC1 / #898-AC1: AudioSourceUnavailable の message を AudioSourceFailed.error にそのまま
        載せ、固定文言「音声ソースの準備がタイムアウトしました」にしない。retry もしない。 # [LOGIC]"""
        from doggies.services.runlog import RunLog

        message = (
            "音声認識バイナリ whisper-stream が見つかりません。\n"
            "→ brew install whisper-cpp でインストールしてください。"
        )
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()
        q: asyncio.Queue[str] = asyncio.Queue(maxsize=8)
        mic = _DepMissingMic(message)
        rt = _rt(tmp_path, mic=mic)  # join_url なし → local

        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
            task, _fail = await _start_audio_capture(rt, q, events)
            events_text = runlog.events_path.read_text(encoding="utf-8")

        assert task is None
        assert mic.starts == 1  # 依存欠落は terminal、retry しない
        collected = _collect(events)
        assert not any(isinstance(e, ev.AudioSourceRetrying) for e in collected)
        failed = next(e for e in collected if isinstance(e, ev.AudioSourceFailed))
        assert failed.error == message
        assert "brew install whisper-cpp" in failed.error
        assert "タイムアウト" not in failed.error  # 誤誘導文言にならない
        # source-neutral な runlog 痕跡が残る
        assert "audio_source_unavailable" in events_text

    async def test_local_timeout_message_unchanged(self, tmp_path, monkeypatch):
        """listen モード: 依存はあるが ready しない真の timeout は従来文言のまま（依存欠落と出し分け）。

        #799-AC2 回帰防止: preflight 追加後も、真の timeout（_NeverReadyMic）は依存欠落分岐を
        スルーして「音声ソースの準備がタイムアウトしました」を出す。 # [LOGIC]"""
        from doggies.services.runlog import RunLog

        monkeypatch.setattr(session_mod, "_AUDIO_READY_TIMEOUT_S", 0.02)
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()
        q: asyncio.Queue[str] = asyncio.Queue(maxsize=8)
        rt = _rt(tmp_path, mic=_NeverReadyMic())  # join_url なし → local

        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
            task, _fail = await _start_audio_capture(rt, q, events)

        assert task is None
        collected = _collect(events)
        failed = next(e for e in collected if isinstance(e, ev.AudioSourceFailed))
        assert failed.error == "音声ソースの準備がタイムアウトしました"

    async def test_join_net_timeout_does_not_retry(self, tmp_path, monkeypatch):
        """join モード: net timeout（安全網）発火時は retry せず 1 回で失敗する (#689 ②)。

        net timeout は phase 不明（click 後で hung している恐れがある）ため、再 click は
        幽霊参加者を生む。よって安全網が発火したら retry せず即終了する。健全だが遅い join は
        joiner 内部予算（< net）内で ready になり、この net には到達しない。
        """
        from doggies.services.runlog import RunLog

        monkeypatch.setattr(session_mod, "_JOIN_CONFIRM_TIMEOUT_S", 0.02)
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()
        q: asyncio.Queue[str] = asyncio.Queue(maxsize=8)
        mic = _NeverReadyMic()
        rt = _rt(tmp_path, mic=mic, join_url="https://teams.microsoft.com/l/meetup-join/x")

        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
            task, _fail = await _start_audio_capture(rt, q, events)
            events_text = runlog.events_path.read_text(encoding="utf-8")

        assert task is None
        assert mic.starts == 1  # net 発火は非 retry（再 click による幽霊防止 #688②）
        collected = _collect(events)
        assert not any(isinstance(e, ev.AudioSourceRetrying) for e in collected)
        assert any(isinstance(e, ev.AudioSourceFailed) for e in collected)
        # join 失敗メッセージは whisper 文言ではなくブラウザ参加を表す
        failed = next(e for e in collected if isinstance(e, ev.AudioSourceFailed))
        assert "ブラウザ会議" in failed.error
        assert events_text.count("audio_source_not_ready") == 1
        assert '"source": "join"' in events_text


class TestJoinLivenessAndReason:
    """#651: liveness を join 確認へ移管し、失敗理由を reason 駆動で扱う。"""

    async def test_join_confirmed_stays_alive_without_audio(self, tmp_path):
        """参加確定（ready set）すれば音声チャンクが 1 つも来なくても殺さない。"""
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()
        q: asyncio.Queue[str] = asyncio.Queue(maxsize=8)
        rt = _rt(tmp_path, mic=_SilentJoinedMic(), join_url="https://teams.microsoft.com/l/meetup-join/x")

        task, _fail = await _start_audio_capture(rt, q, events)
        try:
            assert task is not None  # 無音でも生存タスクが返る
            assert any(isinstance(e, ev.AudioSourceReady) for e in _collect(events))
        finally:
            if task is not None:
                task.cancel()

    async def test_declined_fast_fails_without_retry(self, tmp_path):
        """終端理由（declined）は retry せず理由つきで即終了する（admit 再請求ループを断つ）。"""
        from doggies.services.runlog import RunLog

        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()
        q: asyncio.Queue[str] = asyncio.Queue(maxsize=8)
        mic = _JoinFailingMic("declined")
        rt = _rt(tmp_path, mic=mic, join_url="https://teams.microsoft.com/l/meetup-join/x")

        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
            task, _fail = await _start_audio_capture(rt, q, events)
            events_text = runlog.events_path.read_text(encoding="utf-8")

        assert task is None
        assert mic.starts == 1  # 終端理由は retry しない
        collected = _collect(events)
        assert not any(isinstance(e, ev.AudioSourceRetrying) for e in collected)
        failed = next(e for e in collected if isinstance(e, ev.AudioSourceFailed))
        assert "拒否" in failed.error
        assert '"reason": "declined"' in events_text

    async def test_lobby_waiting_retries_then_fails(self, tmp_path):
        """非終端理由（lobby_waiting）は admit 待ちを告知しつつ retry する。"""
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()
        q: asyncio.Queue[str] = asyncio.Queue(maxsize=8)
        mic = _JoinFailingMic("lobby_waiting")
        rt = _rt(tmp_path, mic=mic, join_url="https://teams.microsoft.com/l/meetup-join/x")

        task, _fail = await _start_audio_capture(rt, q, events)

        assert task is None
        assert mic.starts == 2  # 非終端なので _JOIN_MAX_ATTEMPTS まで retry
        collected = _collect(events)
        assert any(isinstance(e, ev.AudioSourceRetrying) for e in collected)
        assert any(isinstance(e, ev.Info) and "Admit" in e.message for e in collected)


class TestIdleMonitor:
    """#651: 参加確定後の idle 自動退出（graceful, 即死ではない）。"""

    async def test_auto_exits_when_no_audio(self, tmp_path):
        from doggies.domain.shepherd.session import _idle_monitor
        from doggies.services.runlog import RunLog

        activity = asyncio.Event()
        stop = asyncio.Event()
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()

        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
            await _idle_monitor(activity, stop, events, idle_s=0.04, warn_s=0.02)
            events_text = runlog.events_path.read_text(encoding="utf-8")

        assert stop.is_set()  # graceful 停止（即死 AudioSourceFailed ではない）
        collected = _collect(events)
        # 2 段化（#785）: warn 段で予告 → exit 段で退出。
        assert any(isinstance(e, ev.IdleExitWarning) for e in collected)
        assert any(isinstance(e, ev.AutoExitIdle) for e in collected)
        assert not any(isinstance(e, ev.AudioSourceFailed) for e in collected)
        assert "idle_exit_warning" in events_text
        assert "auto_exit_idle" in events_text

    async def test_does_not_exit_while_audio_flows(self, tmp_path):
        """activity が立ち続ける限り退出しない（無音だが在室の会議を誤退出しない）。"""
        from doggies.domain.shepherd.session import _idle_monitor

        activity = asyncio.Event()
        stop = asyncio.Event()
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()

        # 間隔は Windows の timer の刻み（約 15ms）で延びても warn を超えない幅にする。
        monitor = asyncio.create_task(_idle_monitor(activity, stop, events, idle_s=0.5, warn_s=0.4))
        # warn 満了より短い間隔で pulse し続ける（activity が来れば測り直し = 予告も退出もしない）。
        for _ in range(5):
            activity.set()
            await asyncio.sleep(0.1)
        still_running = not monitor.done()
        stop.set()  # テスト終了。monitor を解く。
        activity.set()
        await asyncio.wait_for(monitor, timeout=1.0)

        assert still_running  # pulse 中は退出していなかった
        assert not any(isinstance(e, ev.AutoExitIdle) for e in _collect(events))
        assert not any(isinstance(e, ev.IdleExitWarning) for e in _collect(events))

    async def test_warning_then_recovery_cancels_exit(self, tmp_path):
        """#785: warn 段で予告した後に音声が復帰したら退出をキャンセルする（誤退出しない）。"""
        from doggies.domain.shepherd.session import _idle_monitor

        activity = asyncio.Event()
        stop = asyncio.Event()
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()

        monitor = asyncio.create_task(_idle_monitor(activity, stop, events, idle_s=0.5, warn_s=0.03))
        await asyncio.sleep(0.06)  # warn_s 経過 → IdleExitWarning emit、退出待ち中
        activity.set()  # 音声復帰 → 退出キャンセル（測り直し）
        await asyncio.sleep(0.05)
        still_running = not monitor.done()
        stop.set()
        activity.set()
        await asyncio.wait_for(monitor, timeout=1.0)

        collected = _collect(events)
        assert any(isinstance(e, ev.IdleExitWarning) for e in collected)  # 予告は出た
        assert not any(isinstance(e, ev.AutoExitIdle) for e in collected)  # が退出はしていない
        assert still_running

    async def test_max_duration_monitor_exits(self, tmp_path):
        """#785: 会議時間が max_s を超えたら音声有無に関わらず graceful 退出する。"""
        from doggies.domain.shepherd.session import _max_duration_monitor
        from doggies.services.runlog import RunLog

        stop = asyncio.Event()
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()
        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
            await _max_duration_monitor(stop, events, max_s=0.02)
            events_text = runlog.events_path.read_text(encoding="utf-8")

        assert stop.is_set()
        assert any(isinstance(e, ev.AutoExitMaxDuration) for e in _collect(events))
        assert "auto_exit_max_duration" in events_text

    async def test_max_duration_monitor_noop_when_stopped_first(self, tmp_path):
        """#785: 先に stop が立っていればキャップは何もしない（idle/退室が先に畳んだ会議）。"""
        from doggies.domain.shepherd.session import _max_duration_monitor

        stop = asyncio.Event()
        stop.set()
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()
        await _max_duration_monitor(stop, events, max_s=5.0)

        assert not any(isinstance(e, ev.AutoExitMaxDuration) for e in _collect(events))


class TestRunListenSession:
    async def test_emits_session_started_and_calls_pre_meeting(self, tmp_path):
        # session 寿命は deliverable spine の stop が握る (#910)。chat 子タスクが pre_meeting を
        # 走らせたら stop を立てて session を畳む（stop 先行だと chat が走る前に cancel されるため）。
        claude = _FakeClaude()
        transcript = _MemTranscript()
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()
        stop = asyncio.Event()

        asyncio.create_task(_stop_when(lambda: claude.pre_calls > 0, stop))
        await run_listen_session(
            _rt(tmp_path, claude=claude, transcript=transcript),
            events=events,
            stop=stop,
            chat_inbound=asyncio.Queue(),
        )

        collected = _collect(events)
        assert any(isinstance(e, ev.SessionStarted) for e in collected)
        assert any(isinstance(e, ev.AudioSourceReady) for e in collected)
        assert claude.pre_calls == 1

    async def test_records_teardown_timing_per_task(self, tmp_path):
        """[AC-1] 停止確定後の各 task の畳みが、停止確定からの経過 ms 付きで RunLog に残る（#2784）。"""
        import json

        from doggies.services.runlog import RunLog

        claude = _FakeClaude()
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()
        stop = asyncio.Event()

        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as runlog:
            asyncio.create_task(_stop_when(lambda: claude.pre_calls > 0, stop))
            runtime = _rt(tmp_path, claude=claude, transcript=_MemTranscript())
            await run_listen_session(runtime, events=events, stop=stop, chat_inbound=asyncio.Queue())  # type: ignore[arg-type]

        recorded = [
            json.loads(line)
            for line in (runlog.dir / "events.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        names = [e["event"] for e in recorded]
        assert "listen_teardown_started" in names
        assert names.index("listen_teardown_started") < names.index("listen_teardown_done")
        cancelled = {e["payload"]["task"] for e in recorded if e["event"] == "listen_task_cancelled"}
        assert {"spine", "mic", "drainer"} <= cancelled
        # #2986: スリープを除く時計の読みと、片付けの経過のスリープの内訳も残る。
        started = next(e["payload"] for e in recorded if e["event"] == "listen_teardown_started")
        assert {"awake_clock_s", "clock"} <= set(started)
        done = next(e["payload"] for e in recorded if e["event"] == "listen_teardown_done")
        assert {"since_stop_ms", "awake_since_stop_ms", "slept_ms", "clock"} <= set(done)

    def test_teardown_timing_separates_sleep(self, monkeypatch):
        """[AC-1] 停止確定からの経過を、スリープを除いた時間とスリープしていた時間に分ける（#2986）。"""
        import time

        from doggies.domain.shepherd import session

        monkeypatch.setattr(session, "awake_clock", lambda: (110.0, "fake"))
        # 壁時計で 60 秒前に停止確定、そのときスリープを除く時計は 100 秒 = 50 秒スリープしていた。
        timing = session._StopMark(time.monotonic(), time.time() - 60, 100.0, "fake").since()
        assert timing["awake_since_stop_ms"] == 10_000
        slept_ms = timing["slept_ms"]
        assert slept_ms is not None and 49_900 <= slept_ms <= 50_100
        assert timing["clock"] == "fake"

    @pytest.mark.parametrize(
        ("start_clock", "now_clock", "expected_clock"),
        [
            ("monotonic_fallback", "monotonic_fallback", "monotonic_fallback"),
            ("QueryUnbiasedInterruptTime", "monotonic_fallback", "QueryUnbiasedInterruptTime->monotonic_fallback"),
        ],
    )
    def test_teardown_timing_without_awake_clock_is_none_not_zero(
        self, monkeypatch, start_clock, now_clock, expected_clock
    ):
        """[AC-3] スリープを除く時計が取れない・途中で替わったときは 0 でなく None と時計の名前を残す（#2986）。"""
        import time

        from doggies.domain.shepherd import session

        monkeypatch.setattr(session, "awake_clock", lambda: (110.0, now_clock))
        timing = session._StopMark(time.monotonic(), time.time() - 60, 100.0, start_clock).since()
        assert timing["awake_since_stop_ms"] is None and timing["slept_ms"] is None
        assert timing["clock"] == expected_clock
        assert isinstance(timing["since_stop_ms"], int)

    async def test_pre_meeting_loaded_carries_parsed_context(self, tmp_path):
        """schema 準拠 JSON を返すと PreMeetingLoaded.result.context が埋まる。"""
        valid_json = (
            '{"root_question": "Q?", '
            '"day_one_hypothesis": ["H."], '
            '"recent_decisions": ["d1"], '
            '"suggested_agenda": ["A?"], '
            '"position_to_agenda": [{"position": "P", "reasons": ["r"]}]}'
        )
        claude = _FakeClaude(pre_result=valid_json)
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()

        await _run_pre_meeting(_rt(tmp_path, claude=claude), events)

        loaded = next(e for e in _collect(events) if isinstance(e, ev.PreMeetingLoaded))
        assert loaded.result.context is not None
        assert loaded.result.context.root_question == "Q?"
        assert loaded.result.context.day_one_hypothesis == ["H."]
        assert loaded.result.context.recent_decisions == ["d1"]
        assert loaded.result.context.suggested_agenda == ["A?"]
        assert loaded.result.context.position_to_agenda[0].position == "P"
        assert loaded.result.invalid_response is None

    async def test_pre_meeting_loaded_soft_fails_on_invalid_response(self, tmp_path):
        """JSON 化されていない応答は soft-fail で context=None になる。

        AC-1: repair turn が **元（root）の** invalid 応答を引数に 1 回呼ばれ、それでも回収できなければ
        ``PreMeetingLoaded`` の invalid_response には repair の出力でなく root が温存される（degrade/継続の
        挙動そのものは TestPreMeetingRepairAndDegrade が担う）。
        """
        claude = _FakeClaude(pre_result="not json at all", pre_repair_result="still not json")
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()

        await _run_pre_meeting(_rt(tmp_path, claude=claude), events)

        collected = _collect(events)
        loaded = next(e for e in collected if isinstance(e, ev.PreMeetingLoaded))
        assert loaded.result.context is None
        # repair は root の invalid を引数に 1 回呼ばれ、回収不能でも root を温存する（list 等価が回数も pin）
        assert claude.pre_repair_invalid_args == ["not json at all"]
        assert loaded.result.invalid_response == "not json at all"

    async def test_drains_transcript(self, tmp_path):
        claude = _FakeClaude()
        transcript = _MemTranscript()
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()
        stop = asyncio.Event()

        asyncio.create_task(_stop_when(lambda: bool(transcript.lines), stop))
        await run_listen_session(
            _rt(tmp_path, mic=_FakeMic(lines=["hello world testing"]), claude=claude, transcript=transcript),
            events=events,
            stop=stop,
        )
        assert any("[onsite] hello world" in ln for ln in transcript.lines)
        assert claude.pre_calls == 0  # チャットの入口が無い起動は LLM を開かない（#3185）

    async def test_system_audio_line_gets_single_remote_prefix(self, tmp_path):
        """systap (system_audio) source must yield raw text; session prepends
        '[remote] ' exactly once. Regression guard for #307 (double prefix)."""
        claude = _FakeClaude()
        transcript = _MemTranscript()
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()
        stop = asyncio.Event()

        asyncio.create_task(_stop_when(lambda: any("remote utterance" in ln for ln in transcript.lines), stop))
        await run_listen_session(
            _rt(tmp_path, system_audio=_FakeMic(lines=["remote utterance"]), claude=claude, transcript=transcript),
            events=events,
            stop=stop,
        )

        remote_lines = [ln for ln in transcript.lines if "remote utterance" in ln]
        assert remote_lines, f"expected systap line in transcript, got {transcript.lines}"
        for ln in remote_lines:
            assert ln.count("[remote]") == 1, f"double [remote] prefix detected: {ln!r}"
            assert ln.startswith("[remote] remote utterance"), ln

    async def test_system_audio_dependency_missing_surfaces_message_not_timeout(self, tmp_path):
        """#901-AC1/AC4: systap whisper モデル未DL時、起動前 preflight 失敗の取得導線つき
        message を ``SystapUnavailable`` で可視化する。system 音声は ready ゲートではないので
        ``AudioSourceFailed`` で session を殺さず mic-only で継続する（graceful degradation）。 # [LOGIC]"""
        msg = "音声認識モデルが未ダウンロードです: X\n→ doggies deps ensure --stt-models を実行してください。"
        claude = _FakeClaude()
        transcript = _MemTranscript()
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()
        stop = asyncio.Event()

        asyncio.create_task(_stop_when(lambda: bool(transcript.lines), stop))
        await run_listen_session(
            _rt(
                tmp_path,
                mic=_FakeMic(lines=["onsite utterance"]),
                system_audio=_DepMissingSystemAudio(msg),
                claude=claude,
                transcript=transcript,
            ),
            events=events,
            stop=stop,
        )

        collected = _collect(events)
        unavailable = [e for e in collected if isinstance(e, ev.SystapUnavailable)]
        assert unavailable, f"expected SystapUnavailable, got {[type(e).__name__ for e in collected]}"
        # 取得導線つきの adapter message がそのまま可視化される（「start timeout」誤誘導でない）。
        assert unavailable[0].reason == msg
        # system 音声失敗で session を即死させない（mic 側 ready ゲートで pre-meeting まで到達する）。
        assert not any(isinstance(e, ev.AudioSourceFailed) for e in collected)
        assert any("onsite utterance" in ln for ln in transcript.lines)  # mic-only で録音が続いた

    async def test_returns_true_on_normal_completion(self, tmp_path):
        """音声が走りセッションが正常終了したら None を返す（#929: summary.status="completed" にできる）。

        #1267: 戻り値は「terminal 失敗時のエラーメッセージ（str）/ 正常終了時 None」に変更された。
        """
        claude = _FakeClaude()
        transcript = _MemTranscript()
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()
        stop = asyncio.Event()
        asyncio.create_task(_stop_when(lambda: bool(transcript.lines), stop))
        result = await run_listen_session(
            _rt(tmp_path, mic=_FakeMic(lines=["onsite utterance"]), claude=claude, transcript=transcript),
            events=events,
            stop=stop,
        )
        assert result is None

    async def test_returns_false_when_audio_never_ready(self, tmp_path, monkeypatch):
        """音源が terminal に準備不能（_start_audio_capture→(None, error)）なら
        エラーメッセージを返す（#929、#1267）。
        """

        async def _no_audio(*_a, **_k):
            return None, "No GeneralASR asset for language ja"

        monkeypatch.setattr(session_mod, "_start_audio_capture", _no_audio)
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()
        stop = asyncio.Event()
        result = await run_listen_session(
            _rt(tmp_path, mic=_FakeMic(lines=[]), claude=_FakeClaude(), transcript=_MemTranscript()),
            events=events,
            stop=stop,
        )
        assert result == "No GeneralASR asset for language ja"

    async def _run_with_delayed_sources(
        self,
        tmp_path,
        *,
        remote_line: str,
        onsite_line: str,
    ) -> tuple[_MemTranscript, list]:
        """Run a listen session where the remote source emits immediately
        and the onsite source emits after a short delay, so the echo gate
        always sees the remote first. Returns ``(transcript, events_collected)``.
        """
        claude = _FakeClaude()
        transcript = _MemTranscript()
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()
        stop = asyncio.Event()

        # 最初の行が届いた後、遅れて来る onsite 行を drainer が流れ切る猶予を置いてから stop する。
        asyncio.create_task(_stop_when(lambda: bool(transcript.lines), stop, settle=0.6))
        await run_listen_session(
            _rt(
                tmp_path,
                mic=_DelayedMic(line=onsite_line, delay=0.3),
                system_audio=_DelayedMic(line=remote_line, delay=0.0),
                claude=claude,
                transcript=transcript,
            ),
            events=events,
            stop=stop,
        )
        return transcript, _collect(events)

    async def test_onsite_echo_of_recent_remote_is_suppressed(self, tmp_path):
        """End-to-end guard for #304: when an onsite line echoes a recent
        remote line, it is dropped from transcript and an EchoSuppressed
        event is emitted."""
        phrase = "承知しました対応を進めます"
        transcript, events = await self._run_with_delayed_sources(tmp_path, remote_line=phrase, onsite_line=phrase)
        remote_lines = [ln for ln in transcript.lines if ln.startswith("[remote] ")]
        onsite_lines = [ln for ln in transcript.lines if ln.startswith("[onsite] ")]
        echo_events = [e for e in events if isinstance(e, ev.EchoSuppressed)]
        assert remote_lines == [f"[remote] {phrase}"]
        assert onsite_lines == []
        assert len(echo_events) == 1
        assert echo_events[0].suppressed == f"[onsite] {phrase}"
        assert echo_events[0].matched_remote == f"[remote] {phrase}"

    async def test_onsite_unrelated_to_remote_is_not_suppressed(self, tmp_path):
        """False-positive guard for #304: onsite lines unrelated to the
        recent remote line must still reach the transcript."""
        transcript, events = await self._run_with_delayed_sources(
            tmp_path,
            remote_line="今日の議題について話しましょう",
            onsite_line="明日は雨が降る予定です",
        )
        remote_lines = [ln for ln in transcript.lines if ln.startswith("[remote] ")]
        onsite_lines = [ln for ln in transcript.lines if ln.startswith("[onsite] ")]
        echo_events = [e for e in events if isinstance(e, ev.EchoSuppressed)]
        assert remote_lines == ["[remote] 今日の議題について話しましょう"]
        assert onsite_lines == ["[onsite] 明日は雨が降る予定です"]
        assert echo_events == []


class TestRunPreMeetingRunlog:
    """``_run_pre_meeting`` の RunLog 記録挙動（#740）。

    成功 / invalid / 例外のいずれも events.jsonl に痕跡を残し、context ロード失敗を
    事後に判定できるようにする。
    """

    async def test_records_loaded_on_success(self, tmp_path):
        import json

        from doggies.domain.shepherd.session import _run_pre_meeting
        from doggies.services.runlog import RunLog

        valid_json = (
            '{"root_question": "Q?", "day_one_hypothesis": ["H."], '
            '"recent_decisions": ["d1"], "suggested_agenda": ["A?"], '
            '"position_to_agenda": [{"position": "P", "reasons": ["r"]}]}'
        )
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()
        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
            await _run_pre_meeting(_rt(tmp_path, claude=_FakeClaude(pre_result=valid_json)), events)
            lines = runlog.events_path.read_text(encoding="utf-8").strip().splitlines()
            loaded = [json.loads(ln) for ln in lines if '"pre_meeting_loaded"' in ln]
            assert len(loaded) == 1
            assert "reason" not in loaded[0]["payload"]

    async def test_records_invalid_with_raw(self, tmp_path):
        import json

        from doggies.domain.shepherd.session import _run_pre_meeting
        from doggies.services.runlog import RunLog

        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()
        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
            await _run_pre_meeting(_rt(tmp_path, claude=_FakeClaude(pre_result="not json at all")), events)
            lines = runlog.events_path.read_text(encoding="utf-8").strip().splitlines()
            loaded = [json.loads(ln) for ln in lines if '"pre_meeting_loaded"' in ln]
            assert len(loaded) == 1
            assert loaded[0]["payload"]["reason"] == "invalid_response"
            assert loaded[0]["payload"]["raw_response"] == "not json at all"

    async def test_records_failed_on_exception(self, tmp_path):
        import json

        from doggies.domain.shepherd.session import _run_pre_meeting
        from doggies.services.runlog import RunLog

        class _BoomClaude(_FakeClaude):
            async def pre_meeting(self) -> TurnResult:
                raise RuntimeError("boom")

        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()
        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
            await _run_pre_meeting(_rt(tmp_path, claude=_BoomClaude()), events)
            lines = runlog.events_path.read_text(encoding="utf-8").strip().splitlines()
            failed = [json.loads(ln) for ln in lines if '"pre_meeting_failed"' in ln]
            assert len(failed) == 1
            assert "boom" in failed[0]["payload"]["error"]


def _patch_file_transcription(monkeypatch, transcribe) -> None:
    """保存済み音声の転写を差し替える（本文を返す偽物を、転写 1 回の結果に包む）。"""
    from doggies.services.whisper import FileRun

    async def run_file(audio_path, language="ja", *, recognizers=None, **_):
        return FileRun(await transcribe(audio_path), "whisper-cli")

    monkeypatch.setattr("doggies.services.file_transcription.run_file", run_file)


def _place_session_audio(tmp_path, name: str = "audio.wav") -> Path:
    """``_cfg`` の session_ts に対応するセッションフォルダへ録音ファイルを置く。"""
    session_dir = tmp_path / ".doggies" / "sessions" / "20260423-120000"
    session_dir.mkdir(parents=True, exist_ok=True)
    path = session_dir / name
    path.write_bytes(b"\x00fake-audio")
    return path


class TestRunPostMeetingSession:
    async def test_empty_transcript_fails_explicitly_without_llm(self, tmp_path):
        """[LOGIC] 入力ゼロ（transcript 空 + 録音も無い）は無言 return せず PostMeetingFailed を出す（#1294）。

        無言だと呼び出し側にイベントが届かず「完了したのに議事録が無い」状態になる。LLM は呼ばない。
        """
        claude = _FakeClaude()
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()
        await run_post_meeting_session(_rt(tmp_path, claude=claude), events=events)
        collected = _collect(events)
        assert claude.post_calls == 0
        assert any(isinstance(e, ev.PostMeetingFailed) and "文字起こしが空" in e.error for e in collected)
        assert not any(isinstance(e, ev.PostMeetingStarted) for e in collected)

    async def test_transcript_present_retranscribes_audio(self, tmp_path, monkeypatch):
        """[LOGIC] ライブ転写があっても録音全体から最終稿を作る（#2484）。"""
        calls: list[Path] = []

        async def _spy(audio_path):
            calls.append(audio_path)
            return "録音から起こした本文"

        _patch_file_transcription(monkeypatch, _spy)
        _place_session_audio(tmp_path)

        claude = _FakeClaude()
        transcript = _MemTranscript()
        transcript.append("[onsite] リアルタイム転写された発言")
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()
        progress: list[str] = []
        await run_post_meeting_session(
            _rt(tmp_path, claude=claude, transcript=transcript), events=events, progress=progress.append
        )

        assert len(calls) == 1
        assert progress == ["transcription", "minutes"]
        assert claude.post_calls == 1
        assert "録音から起こした本文" in claude.last_transcript

    async def test_audio_only_session_is_transcribed(self, tmp_path, monkeypatch):
        """[LOGIC] AC-3/AC-4: transcript が無く audio.* だけあるセッションはファイル転写を入力にする（#1557）。"""

        async def _fake(audio_path):
            return "録音から起こした本文"

        _patch_file_transcription(monkeypatch, _fake)
        _place_session_audio(tmp_path)

        claude = _FakeClaude()
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()
        await run_post_meeting_session(_rt(tmp_path, claude=claude), events=events)

        assert claude.post_calls == 1
        assert claude.last_transcript == "録音から起こした本文"

    async def test_audio_only_session_reports_transcription_failure(self, tmp_path, monkeypatch):
        """[LOGIC] 転写不成立なら「音声からの文字起こしを取得できませんでした」で明示的に失敗する。"""

        async def _fake(audio_path):
            return None

        _patch_file_transcription(monkeypatch, _fake)
        _place_session_audio(tmp_path)

        claude = _FakeClaude()
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()
        await run_post_meeting_session(_rt(tmp_path, claude=claude), events=events)

        collected = _collect(events)
        assert claude.post_calls == 0
        assert any(isinstance(e, ev.PostMeetingFailed) and "音声からの文字起こし" in e.error for e in collected)

    async def test_runs_when_transcript_has_content(self, tmp_path):
        claude = _FakeClaude()
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()
        transcript = _MemTranscript()
        transcript.append("[onsite] 発言")
        await run_post_meeting_session(_rt(tmp_path, claude=claude, transcript=transcript), events=events)
        collected = _collect(events)
        assert any(isinstance(e, ev.PostMeetingStarted) for e in collected)
        assert any(isinstance(e, ev.PostMeetingCompleted) for e in collected)
        assert claude.post_calls == 1

    async def test_cancellation_emits_cancelled(self, tmp_path):
        class _SlowClaude(_FakeClaude):
            async def post_meeting_minutes(self, full_transcript: str) -> TurnResult:
                await asyncio.sleep(10)
                return TurnResult(session_id="", text="")

        claude = _SlowClaude()
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()
        transcript = _MemTranscript()
        transcript.append("[onsite] 発言")
        task = asyncio.create_task(
            run_post_meeting_session(_rt(tmp_path, claude=claude, transcript=transcript), events=events)
        )
        await asyncio.sleep(0.1)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        collected = _collect(events)
        assert any(isinstance(e, ev.PostMeetingCancelled) for e in collected)

    async def test_completed_writes_minutes_to_project(self, tmp_path):
        """agent が返した議事録 markdown を Python が project 配下へ決定論的に書き、minutes_path に載せる（#805）。

        Slack へのアップロードはこの event を受けた driver（broadcast.py）が担うため、domain
        側は project 配下へ書き込んでパスを event に載せるところまでが責務。
        """
        # agent 応答 = 議事録本文 + 区切り + Slack 要約
        minutes_md = "# テスト議事録\n\n## 要点\n\n- ポイントA\n"
        resp = minutes_md + "\n<!-- MINUTES:SUMMARY -->\n- 要約ポイント"
        claude = _FakeClaude(post_result=resp)
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()
        transcript = _MemTranscript()
        transcript.append("[onsite] 発言")
        await run_post_meeting_session(_rt(tmp_path, claude=claude, transcript=transcript), events=events)
        completed = next(e for e in _collect(events) if isinstance(e, ev.PostMeetingCompleted))
        expected = (tmp_path / "1_Communication" / "Minutes" / "20260423_1200_テスト議事録.md").resolve()
        assert completed.minutes_path == expected
        # ホーム等ではなく必ず project（tmp_path）配下に書かれる
        assert expected.is_file() and expected.is_relative_to(tmp_path.resolve())
        # ファイルは議事録本文のみ（区切り以降の要約は含めない）
        assert _body_of(expected) == minutes_md
        # 要約カード用テキストは agent が区切りで併記した要約
        assert completed.text == "- 要約ポイント"

    async def test_write_failure_reports_failed_and_stops(self, tmp_path, monkeypatch):
        """[LOGIC] 議事録書き込みが I/O 失敗したら、生成失敗と同様に PostMeetingFailed で明示停止する（#805）。

        議事録ファイルが無いまま後続（slack）を続けても無意味なため、クラッシュ（未捕捉例外）に
        はせず controlled failure として停止する。PostMeetingCompleted は走らない。
        """
        import doggies.domain.shepherd.session as session_mod

        def _boom(*_args, **_kwargs):
            raise OSError("disk full")

        monkeypatch.setattr(session_mod, "_write_minutes_md", _boom)
        claude = _FakeClaude(post_result="# 会議\n\n## 要点\n\n- A\n")
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()
        transcript = _MemTranscript()
        transcript.append("[onsite] 発言")
        # クラッシュ（例外送出）しないこと
        await run_post_meeting_session(_rt(tmp_path, claude=claude, transcript=transcript), events=events)
        collected = _collect(events)
        # 明示的に失敗を通知し、完了イベントは出さない
        assert any(isinstance(e, ev.PostMeetingFailed) and "議事録の保存に失敗" in e.error for e in collected)
        assert not any(isinstance(e, ev.PostMeetingCompleted) for e in collected)

    async def test_no_valid_minutes_reports_failed_and_stops(self, tmp_path):
        """[LOGIC] agent が議事録の体裁（H1）を成さない応答を返したら PostMeetingFailed で停止する（#805）。

        「議事録が無い」結末は書き込み I/O 失敗と同じく後続（slack）を無意味にするため、
        controlled failure に統一する（PostMeetingCompleted は出さない）。
        """
        claude = _FakeClaude(post_result="議事録は生成しませんでした")  # H1 無し → 有効な議事録なし
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()
        transcript = _MemTranscript()
        transcript.append("[onsite] 発言")
        await run_post_meeting_session(_rt(tmp_path, claude=claude, transcript=transcript), events=events)
        collected = _collect(events)
        assert any(isinstance(e, ev.PostMeetingFailed) and "議事録を生成できません" in e.error for e in collected)
        assert not any(isinstance(e, ev.PostMeetingCompleted) for e in collected)

    async def test_backend_error_result_surfaces_its_own_message(self, tmp_path):
        """[LOGIC] backend がエラー応答（未ログイン等）を型付き例外で投げたら、その文言をそのまま失敗に載せる（#1883）。

        以前は ``Not logged in`` が応答本文として届き、H1 無し → 「応答に議事録が含まれていません」に
        化けていた。backend が例外にした以上、domain は「議事録なし」の文言で上書きしない。
        """
        from doggies.services.llm.backend import TurnErrorResult

        login_msg = (
            "Claude CLI にログインしていません。`claude login` を実行してください"
            "（CLI 応答: Not logged in · Please run /login）"
        )

        class _NotLoggedIn(_FakeClaude):
            async def post_meeting_minutes(self, full_transcript: str) -> TurnResult:
                raise TurnErrorResult(login_msg)

        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()
        transcript = _MemTranscript()
        transcript.append("[onsite] 発言")
        rt: Any = _rt(tmp_path, claude=_NotLoggedIn(), transcript=transcript)
        await run_post_meeting_session(rt, events=events)
        collected = _collect(events)
        failed = [e for e in collected if isinstance(e, ev.PostMeetingFailed)]
        assert [e.error for e in failed] == [login_msg]
        assert not any("応答に議事録が含まれていません" in e.error for e in failed)
        assert not any(isinstance(e, ev.PostMeetingCompleted) for e in collected)


class TestPostMeetingSelectionGate:
    """#567: steps 選択集合で各 C を gate する（未選択 C は実行されない）。

    domain は minutes のみ実行・gate する。"slack" は driver（broadcast.py）の関心なので、
    "slack" を含めて選択しても domain は PostMeetingStepStarted("slack") を出さない。
    """

    async def _run(self, tmp_path, *, claude, slack_enabled=False, steps=None):
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()
        transcript = _MemTranscript()
        transcript.append("[onsite] 発言")
        rt = _rt(tmp_path, claude=claude, transcript=transcript, slack_enabled=slack_enabled)
        await run_post_meeting_session(rt, events=events, steps=steps)
        return events

    async def test_minutes_runs_and_resolves_path(self, tmp_path):
        claude = _FakeClaude(post_result="# topic\n\n## 要点\n\n- x\n")
        events = await self._run(tmp_path, claude=claude, steps=frozenset({"minutes"}))
        assert claude.call_order == ["minutes"]
        assert claude.post_minutes_calls == 1
        expected = (tmp_path / "1_Communication" / "Minutes" / "20260423_1200_topic.md").resolve()
        completed = [e for e in _collect(events) if isinstance(e, ev.PostMeetingCompleted)]
        assert completed and completed[0].minutes_path == expected

    async def test_empty_selection_runs_nothing(self, tmp_path):
        claude = _FakeClaude()
        events = await self._run(tmp_path, claude=claude, steps=frozenset())
        assert claude.post_minutes_calls == 0
        # PostMeetingStarted は出るが成果物ステップは 1 つも始まらない
        assert not any(isinstance(e, ev.PostMeetingStepStarted) for e in _collect(events))

    async def test_slack_step_not_emitted_by_domain(self, tmp_path):
        """ "slack" を含めて選んでも domain は minutes しか step 開始を出さない。"""
        claude = _FakeClaude(post_result="# t\n\n## 要点\n\n- x\n")
        events = await self._run(
            tmp_path,
            claude=claude,
            slack_enabled=True,
            steps=frozenset({"minutes", "slack"}),
        )
        steps_started = [e.step for e in _collect(events) if isinstance(e, ev.PostMeetingStepStarted)]
        assert steps_started == ["minutes"]


def _body_of(path) -> str:
    """保存した議事録の frontmatter より後ろ（#3202）。"""
    from doggies.domain.shepherd.minutes import frontmatter_end

    text = path.read_text(encoding="utf-8")
    end = frontmatter_end(text)
    assert end, "議事録の先頭に frontmatter が無い"
    return text[end:]


class TestWriteMinutesMd:
    """議事録の決定論書き込み・slug 導出・要約分割ヘルパの単体テスト（#805）。

    配置を Python が決定論的に握ることで、agent の cwd 解釈に依存せず常に project 配下へ書き込む。
    """

    def test_writes_to_project_minutes_dir_with_h1_slug(self, tmp_path):
        from doggies.domain.shepherd.session import _write_minutes_md

        md = "# テスト議事録\n\n## 要点\n\n- ポイントA\n"
        got = _write_minutes_md(md, tmp_path, "20260423-120000")
        expected = (tmp_path / "1_Communication" / "Minutes" / "20260423_1200_テスト議事録.md").resolve()
        assert got == expected
        # 必ず project（cwd）配下に書かれる（ホーム等に振れない）
        assert got.is_relative_to(tmp_path.resolve())
        # 本文の前に共通の frontmatter が付き、本文そのものは変えない（#3202）。
        assert _body_of(expected) == md

    def test_same_session_overwrites_in_place(self, tmp_path):
        """同一 session の再実行は同じパスへ冪等に上書きする（衝突回避しないのは意図的）。"""
        from doggies.domain.shepherd.session import _write_minutes_md

        first = _write_minutes_md("# テスト議事録\n初版\n", tmp_path, "20260423-120000")
        second = _write_minutes_md("# テスト議事録\n改訂\n", tmp_path, "20260423-120000")
        assert first == second
        assert sorted(p.name for p in (tmp_path / "1_Communication" / "Minutes").glob("*.md")) == [
            "20260423_1200_テスト議事録.md"
        ]
        assert second is not None and _body_of(second) == "# テスト議事録\n改訂\n"

    def test_same_day_meetings_do_not_collide(self, tmp_path):
        """同日・同題の別会議は HHMM で分かれ、どちらも残る（#1873 の主眼）。"""
        from doggies.domain.shepherd.session import _write_minutes_md

        morning = _write_minutes_md("# 定例会議\n朝\n", tmp_path, "20260423-093000")
        evening = _write_minutes_md("# 定例会議\n夕\n", tmp_path, "20260423-160000")
        assert morning != evening
        assert sorted(p.name for p in (tmp_path / "1_Communication" / "Minutes").glob("*.md")) == [
            "20260423_0930_定例会議.md",
            "20260423_1600_定例会議.md",
        ]

    def test_falls_back_to_date_when_session_ts_is_malformed(self, tmp_path):
        """想定外の session_ts でも例外を投げず、時刻を落として書ける。"""
        from doggies.domain.shepherd.session import _write_minutes_md

        got = _write_minutes_md("# テスト議事録\n本文\n", tmp_path, "garbage")
        assert got is not None and got.is_file()
        assert got.name == "garbage_テスト議事録.md"

    def test_creates_minutes_dir_when_missing(self, tmp_path):
        from doggies.domain.shepherd.session import _write_minutes_md

        assert not (tmp_path / "1_Communication").exists()
        got = _write_minutes_md("# 会議\n本文", tmp_path, "20260423-120000")
        assert got is not None and got.exists()

    def test_returns_none_without_h1(self, tmp_path):
        from doggies.domain.shepherd.session import _write_minutes_md

        # 議事録の体裁（H1）を成さない応答 → 書き込まず None（生成失敗扱い）
        got = _write_minutes_md("議事録は生成しませんでした", tmp_path, "20260423-120000")
        assert got is None
        assert not (tmp_path / "1_Communication").exists()

    def test_slug_sanitizes_unsafe_chars(self):
        from doggies.domain.shepherd.session import _derive_minutes_slug

        # path separator / Windows 禁止文字は除去される
        assert _derive_minutes_slug("# A/B:C*D?E") == "ABCDE"
        # 強調記法・空白の畳み込み
        assert _derive_minutes_slug("# **クライアント X** 定例") == "クライアント_X_定例"

    def test_slug_falls_back_when_title_empty_after_sanitize(self):
        from doggies.domain.shepherd.session import _derive_minutes_slug

        # 不正文字だけのタイトル → 除去後に空 → "minutes" に fallback
        assert _derive_minutes_slug("# ///") == "minutes"

    def test_slug_none_without_h1(self):
        from doggies.domain.shepherd.session import _derive_minutes_slug

        assert _derive_minutes_slug("本文のみ（H1 無し）") is None

    def test_slug_truncated_to_max_len(self):
        from doggies.domain.shepherd.session import _derive_minutes_slug

        slug = _derive_minutes_slug("# " + "あ" * 200)
        # 80 字上限（_SLUG_MAX_LEN）。長い会議タイトルでもファイル名が暴れない。
        assert slug is not None and len(slug) <= 80

    def test_write_returns_none_for_blank_or_non_str(self, tmp_path):
        from doggies.domain.shepherd.session import _write_minutes_md

        assert _write_minutes_md("", tmp_path, "20260423-120000") is None
        assert _write_minutes_md("   \n  ", tmp_path, "20260423-120000") is None
        assert _write_minutes_md(None, tmp_path, "20260423-120000") is None  # type: ignore[arg-type]
        assert not (tmp_path / "1_Communication").exists()

    def test_write_strips_wrapping_code_fence(self, tmp_path):
        from doggies.domain.shepherd.session import _write_minutes_md

        # LLP がフェンス禁止指示を無視して全体を ```markdown ...``` で囲んでも、
        # ファイルはクリーンな markdown になる。
        md = "```markdown\n# 会議\n\n## 要点\n\n- A\n```"
        path = _write_minutes_md(md, tmp_path, "20260423-120000")
        assert path is not None
        content = _body_of(path)
        assert not content.startswith("```")
        assert content.startswith("# 会議")
        assert "```" not in content

    def test_split_separates_minutes_and_summary(self):
        from doggies.domain.shepherd.session import _split_minutes_and_summary

        # agent 応答 = 議事録本文 + 区切り + 要約。本文（区切り前）と要約（区切り後）に分かれる。
        resp = "# 会議\n\n## 議事詳細\n\n本文\n\n<!-- MINUTES:SUMMARY -->\n- 要点A\n- 要点B"
        minutes, summary = _split_minutes_and_summary(resp)
        assert minutes.rstrip() == "# 会議\n\n## 議事詳細\n\n本文"
        assert summary == "- 要点A\n- 要点B"

    def test_split_no_delim_returns_full_and_none(self):
        from doggies.domain.shepherd.session import _split_minutes_and_summary

        # 区切りが無ければ全体が本文、要約は None（呼び出し側が fallback）
        minutes, summary = _split_minutes_and_summary("# 会議\n本文")
        assert minutes == "# 会議\n本文"
        assert summary is None

    def test_written_file_excludes_summary_part(self, tmp_path):
        from doggies.domain.shepherd.session import _split_minutes_and_summary, _write_minutes_md

        # 区切り以降（要約）はファイルに含めない＝議事録ファイルは本文のみ
        resp = "# 会議\n\n## 要点\n\n- A\n\n<!-- MINUTES:SUMMARY -->\n- 短い要約"
        minutes, _summary = _split_minutes_and_summary(resp)
        path = _write_minutes_md(minutes, tmp_path, "20260423-120000")
        assert path is not None
        content = path.read_text(encoding="utf-8")
        assert "<!-- MINUTES:SUMMARY -->" not in content
        assert "短い要約" not in content


class TestPreMeetingRepair:
    """#906: pre_meeting が schema を満たさないときは repair turn を 1 回挟み、回収できなくても例外にしない。

    pre-meeting はバックヤードチャットの冒頭で 1 回だけ走る（#1441）。会議中の助言は #3185 で無くなったので、
    回収できなかったことは ``PreMeetingLoaded``（context=None）と RunLog に残すだけで、Slack へは告知しない。
    """

    async def test_repair_recovers_context(self, tmp_path):
        """AC-5: invalid pre_meeting → repair turn が valid JSON を返したら context を回収する。"""
        claude = _FakeClaude(pre_result="not valid json", pre_repair_result=_VALID_PRE_RESULT)
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()

        result = await _run_pre_meeting(_rt(tmp_path, claude=claude), events)

        assert claude.pre_repair_calls == 1  # repair turn が 1 回呼ばれた
        assert result is not None and result.context is not None  # repair で context 回収
        loaded = next(e for e in _collect(events) if isinstance(e, ev.PreMeetingLoaded))
        assert loaded.result.context is not None

    async def test_context_none_is_reported_without_raising(self, tmp_path):
        """AC-5: repair turn 後も context is None なら、context=None の PreMeetingLoaded を出して戻る。"""
        claude = _FakeClaude(pre_result="not valid json", pre_repair_result="still not valid")
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()

        result = await _run_pre_meeting(_rt(tmp_path, claude=claude), events)

        assert claude.pre_repair_calls == 1
        assert result is not None and result.context is None
        assert any(isinstance(e, ev.PreMeetingLoaded) and e.result.context is None for e in _collect(events))

    async def test_exception_in_pre_meeting_is_reported_without_repair(self, tmp_path):
        """pre_meeting が例外を throw した場合は repair せず、PreMeetingFailed を出して None を返す（#906）。"""

        class _BoomClaude(_FakeClaude):
            async def pre_meeting(self):
                raise RuntimeError("boom")

        claude = _BoomClaude()
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()

        assert await _run_pre_meeting(_rt(tmp_path, claude=claude), events) is None

        assert claude.pre_repair_calls == 0  # 例外時は repair しない（素材なし）
        assert any(isinstance(e, ev.PreMeetingFailed) for e in _collect(events))


class TestSpineDecoupling:
    """#910: deliverable spine（録音→議事録）は chat spine の失敗から隔離される。"""

    async def test_chat_task_crash_does_not_truncate_recording(self, tmp_path, monkeypatch):
        """AC-2/AC-4: chat 子タスクが捕捉漏れの例外で即クラッシュしても、session は stop まで継続し録音は切れない。"""

        async def _boom_chat(runtime, events, stop, chat_inbound=None):
            raise RuntimeError("chat task crashed")

        monkeypatch.setattr(session_mod, "_run_chat_only_spine", _boom_chat)

        transcript = _MemTranscript()
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()
        stop = asyncio.Event()

        # mic は chat クラッシュ後（0.2s）に発話を出す。その発話が drain された後に stop を立てる。
        asyncio.create_task(_stop_when(lambda: any("late utterance" in ln for ln in transcript.lines), stop))
        await run_listen_session(
            _rt(
                tmp_path,
                mic=_DelayedMic(line="late utterance after chat crash", delay=0.2),
                claude=_FakeClaude(),
                transcript=transcript,
            ),
            events=events,
            stop=stop,
            chat_inbound=asyncio.Queue(),
        )

        # chat 子タスクが即クラッシュしても、その後の発話が録音に残った
        # = mic_task は cancel されず録音継続・session は stop まで非終了、の確証。
        assert any("late utterance" in ln for ln in transcript.lines)

    async def test_unexpected_chat_crash_is_observable(self, tmp_path, monkeypatch):
        """#910: chat spine 内の不測の例外は握り潰さず SpineFailed / WarningEvent で痕跡を残し、raise しない。"""

        async def _boom_pre_meeting(runtime, events):
            raise RuntimeError("inner chat crash")

        monkeypatch.setattr(session_mod, "_run_pre_meeting", _boom_pre_meeting)
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()
        stop = asyncio.Event()
        stop.set()

        # raise せず正常 return すること（例外が漏れれば pytest がここで失敗する）。
        await _run_chat_only_spine(_rt(tmp_path, claude=_FakeClaude()), events, stop, chat_inbound=asyncio.Queue())

        collected = _collect(events)
        assert any(isinstance(e, ev.SpineFailed) and e.spine == "chat" for e in collected)
        assert any(isinstance(e, ev.Warning) for e in collected)

    async def test_audio_not_ready_returns_before_chat(self, tmp_path):
        """AC-6: #2 ready gate は hard。録音ソース不能なら早期 return し chat spine を起動しない。"""
        claude = _FakeClaude()
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()
        stop = asyncio.Event()  # stop は立てない: gate が効いていなければ stop.wait() で hang する

        await run_listen_session(
            _rt(tmp_path, mic=_DepMissingMic("音声ソース不能"), claude=claude),
            events=events,
            stop=stop,
            chat_inbound=asyncio.Queue(),
        )

        collected = _collect(events)
        assert any(isinstance(e, ev.AudioSourceFailed) for e in collected)
        assert claude.pre_calls == 0  # 早期 return: chat spine は起動されない


class TestModelResolvedEmission:
    """#409: turn が実際に使ったモデル名を ``ModelResolved`` で domain から流す。

    domain は「解決した」ことだけを知らせ、Slack も表示も知らない（world 非依存を維持）。
    """

    @staticmethod
    async def _drain(events: asyncio.Queue):
        out = []
        while not events.empty():
            out.append(await events.get())
        return out

    @pytest.mark.asyncio
    async def test_emits_when_turn_reports_model(self):
        from doggies.domain.shepherd.events import ModelResolved
        from doggies.domain.shepherd.session import _emit_model_resolved

        events: asyncio.Queue = asyncio.Queue()
        await _emit_model_resolved(events, TurnResult(session_id="s", text="", model="claude-sonnet-5"))
        assert await self._drain(events) == [ModelResolved(phase="pre", model="claude-sonnet-5")]

    @pytest.mark.asyncio
    async def test_silent_when_model_unobserved(self):
        from doggies.domain.shepherd.session import _emit_model_resolved

        events: asyncio.Queue = asyncio.Queue()
        await _emit_model_resolved(events, TurnResult(session_id="s", text=""))
        assert await self._drain(events) == []  # 「まだ判明していない」状態を保つ


class TestAudioActivityCallback:
    """join の ``audio_input_status``（``source=meeting``）は 1 秒窓の最大振幅で ``active`` / ``silent`` と
    ``peak`` を出し、無信号でも idle の activity は立てる（#3104）。"""

    def _collect(self, monkeypatch, pulses: list[float]) -> tuple[list, list[bool]]:
        # 最初の pulse は即報告（desktop に状態を早く出す）。以後は 1 秒経った pulse で、その pulse までの窓を報告する。
        clock = iter([10.0, 10.0, 10.0, 11.5, 11.5, 13.0])
        monkeypatch.setattr(session_mod.time, "monotonic", lambda: next(clock))
        recorded: list[dict] = []
        monkeypatch.setattr(session_mod, "_record_runlog", lambda event, **kw: recorded.append({"event": event, **kw}))
        activity = asyncio.Event()
        events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()
        on_audio = session_mod._audio_activity_callback(True, activity, events)
        flags = []
        for peak in pulses:
            activity.clear()
            on_audio(peak)
            flags.append(activity.is_set())
        return recorded, flags

    def test_window_peak_decides_state_and_silence_still_pulses(self, monkeypatch):
        # 窓 1: [0.0] → silent（全部 0）／ 窓 2: [0.0, 0.3, 0.0] → active ／ 窓 3: [0.0, 3e-05] → silent（丸めない）
        recorded, flags = self._collect(monkeypatch, [0.0, 0.0, 0.3, 0.0, 0.0, 3e-05])
        assert flags == [True] * 6  # 無信号でも activity は立つ（_idle_monitor の前提を変えない）
        assert [(r["state"], r["peak"]) for r in recorded if r["event"] == "audio_input_status"] == [
            ("silent", 0.0),
            ("active", 0.3),
            ("silent", 3e-05),
        ]
        assert all(r["source"] == "meeting" for r in recorded)

    def test_listen_mode_pulses_without_reporting(self, monkeypatch):
        recorded: list[dict] = []
        monkeypatch.setattr(session_mod, "_record_runlog", lambda event, **kw: recorded.append({"event": event, **kw}))
        activity = asyncio.Event()
        on_audio = session_mod._audio_activity_callback(False, activity, asyncio.Queue())
        on_audio(0.5)
        assert activity.is_set() and recorded == []


async def test_stop_while_join_pending(tmp_path):
    events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()
    stop = asyncio.Event()
    mic = _NeverReadyMic()
    rt = _rt(tmp_path, mic=mic, join_url="https://teams.microsoft.com/meet/1")
    task = asyncio.create_task(_start_audio_capture(rt, asyncio.Queue(), events, stop=stop))
    await asyncio.sleep(0)
    stop.set()
    assert await asyncio.wait_for(task, 1) == (None, None)
    assert mic.starts == 1
    assert not any(isinstance(e, (ev.AudioSourceRetrying, ev.AudioSourceFailed)) for e in _collect(events))
