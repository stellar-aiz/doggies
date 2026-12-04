"""初投稿はコマンド実行直後に出し、入室に失敗したらそれを書き換える（#2201）の結合テスト。

#1966 は「入室確定まで初投稿を開かない」だったが、初投稿は「誰かが shepherd を起動した」という
**周知**の意味が強い（CTO 判断 2026-09-18）ため撤回した。入室の成否は初投稿の書き換えで可視化する。

domain の ``run_listen_session``（チャットの入口なし = host broker と同じ deliverable spine）が発火する
event 列を、本物の ``ShepherdBroadcast`` に consumer と同じ順で流し、fake channel への開設呼び出しを観測する。
実 Slack / 実会議は使わない。
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from doggies.commands.shepherd.broadcast import JOIN_FAILED_TEXT, ShepherdBroadcast
from doggies.domain.shepherd import events as ev
from doggies.domain.shepherd.ports import JoinFailed
from doggies.domain.shepherd.session import run_listen_session
from doggies.domain.shepherd.types import ListenSessionConfig
from doggies.services.runlog import RunLog
from doggies.services.notifications.protocol import Card

from .conftest import read_runlog_events

pytestmark = pytest.mark.asyncio

_TEAMS_URL = "https://teams.microsoft.com/l/meetup-join/x"


class _FakeChannel:
    """開設（``post_card``）と thread への投稿（``say`` / ``announce``）を記録する同期 fake。"""

    def __init__(self) -> None:
        self.cards: list[Card] = []
        self.says: list[tuple[str, Card]] = []
        self.announces: list[tuple[str, str]] = []
        self.updates: list[tuple[str, Card]] = []  # #2196: 初投稿の書き換え（mark_abandoned）

    def post_card(self, card: Card) -> str:
        self.cards.append(card)
        return "1234.5678"

    def say(self, parent: str, card: Card) -> str:
        self.says.append((parent, card))
        return "9.9"

    def announce(self, parent: str, text: str) -> None:
        self.announces.append((parent, text))

    def update_card(self, ref: str, card: Card) -> None:
        self.updates.append((ref, card))


class _ReadyMic:
    """参加確定（ready）して cancel まで生きる mic。"""

    async def stream(self, queue, ready_event=None, on_audio=None) -> None:
        if ready_event is not None:
            ready_event.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            return


class _DeclinedMic:
    """終端理由（retry しない）で入室に失敗する mic。"""

    async def stream(self, queue, ready_event=None, on_audio=None) -> None:
        raise JoinFailed("declined")


class _Runtime:
    """``run_listen_session``（チャットの入口なし）が触る最小 ``ShepherdRuntime``。"""

    def __init__(self, cfg: ListenSessionConfig, mic) -> None:
        self._cfg = cfg
        self._mic = mic

    @property
    def abs_dir(self) -> Path:
        return self._cfg.abs_dir

    @property
    def session_ts(self) -> str:
        return self._cfg.session_ts

    @property
    def is_join(self) -> bool:
        return self._cfg.join_url is not None

    @property
    def has_system_audio(self) -> bool:
        return False

    async def stream_audio(self, queue, ready_event=None, on_audio=None) -> None:
        await self._mic.stream(queue, ready_event, on_audio)

    def append_transcript(self, line: str) -> None:
        pass


def _cfg(tmp_path: Path, join_url: str | None) -> ListenSessionConfig:
    return ListenSessionConfig(
        abs_dir=tmp_path,
        session_ts="20260906-130549",
        agent="shepherd",
        backend_name="claude",
        join_url=join_url,
    )


async def _drive(
    tmp_path: Path, *, join_url: str | None, mic, on_end=None
) -> tuple[_FakeChannel, list[str], str | None, Path]:
    """session を 1 往復させ ``(channel, スレッドが開いた瞬間の event 名, 戻り値, RunLog dir)`` を返す。"""
    config = _cfg(tmp_path, join_url)
    channel = _FakeChannel()
    broadcast = ShepherdBroadcast(channel=channel, config=config)  # type: ignore[arg-type]
    events: asyncio.Queue[ev.ShepherdEvent] = asyncio.Queue()
    stop = asyncio.Event()
    opened_on: list[str] = []

    async def _consume() -> None:
        while True:
            event = await events.get()
            before = len(channel.cards)
            await broadcast.handle(event)
            if len(channel.cards) != before:
                opened_on.append(type(event).__name__)
            if isinstance(event, ev.AudioSourceReady):
                stop.set()

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as runlog:
        consumer = asyncio.create_task(_consume())
        result = await run_listen_session(
            _Runtime(config, mic),  # type: ignore[arg-type]  # deliverable spine が触る属性だけの最小 fake
            events=events,
            stop=stop,
        )
        while not events.empty():
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)  # 最後の handle（to_thread）を走り切らせる
        consumer.cancel()
        if on_end is not None:
            await on_end(broadcast, result)
        # 会議中の告知（無音での自動退出）が同じスレッドに乗ること（回帰なし）を見るため、同じ driver に流す。
        await broadcast.handle(ev.AutoExitIdle(idle_s=300.0))
        runlog_dir = runlog.dir
    return channel, opened_on, result, runlog_dir


async def test_join_failure_opens_thread_then_rewrites_it(tmp_path):
    """[AC-1] 入室に失敗した join run も起動直後にスレッドを開き、初投稿を書き換える（# [LOGIC]）。"""

    async def _mark(broadcast: ShepherdBroadcast, result: str | None) -> None:
        if result is not None:
            await broadcast.mark_join_failed("audio_never_ready", detail=result)

    channel, opened_on, result, runlog_dir = await _drive(
        tmp_path, join_url=_TEAMS_URL, mic=_DeclinedMic(), on_end=_mark
    )

    assert result is not None  # 入室失敗（audio_never_ready 相当）
    assert opened_on == ["SessionStarted"]  # 起動直後に周知が出る
    assert len(channel.updates) == 1  # 初投稿がフィードバックへ書き換わる
    rewritten = channel.updates[0][1].fallback
    assert rewritten.startswith(JOIN_FAILED_TEXT) and "拒否" in rewritten  # 理由が短く添う
    assert [text for _parent, text in channel.announces]  # スレッドにも失敗の reply が残る
    names = [(e["event"], e["payload"].get("reason")) for e in read_runlog_events(runlog_dir)]
    assert ("slack_thread_marked_join_failed", "audio_never_ready") in names
    assert any(name == "slack_thread_opened" for name, _ in names)
    assert not any(name == "slack_thread_deferred" for name, _ in names)


async def test_join_success_opens_thread_on_session_started(tmp_path):
    """[AC-2] 入室できた join run はスレッドを起動直後に開き、書き換えは起きない。 # [LOGIC]"""
    channel, opened_on, result, runlog_dir = await _drive(tmp_path, join_url=_TEAMS_URL, mic=_ReadyMic())

    assert result is None
    assert opened_on == ["SessionStarted"]
    assert len(channel.cards) == 1
    assert channel.updates == []
    assert [parent for parent, _ in channel.announces] == ["1234.5678"]


async def test_listen_mode_still_opens_on_session_started(tmp_path):
    """[AC-3] listen モードは従来どおり SessionStarted でスレッドを開く（見送りの記録も出ない）。 # [LOGIC]"""
    channel, opened_on, result, runlog_dir = await _drive(tmp_path, join_url=None, mic=_ReadyMic())

    assert result is None
    assert opened_on == ["SessionStarted"]
    assert [parent for parent, _ in channel.announces] == ["1234.5678"]
    assert "slack_thread_deferred" not in [e["event"] for e in read_runlog_events(runlog_dir)]


async def test_join_without_channel_records_no_channel_skip(tmp_path):
    """Slack 未設定の join は従来どおり ``slack_thread_skipped reason=no_channel`` だけを残す。 # [LOGIC]"""
    config = _cfg(tmp_path, _TEAMS_URL)
    broadcast = ShepherdBroadcast(channel=None, config=config)
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as runlog:
        await broadcast.handle(ev.SessionStarted(project_name="p", session_ts=config.session_ts))
        await broadcast.handle(ev.AudioSourceFailed(error="x"))
        records = read_runlog_events(runlog.dir)
    assert [(e["event"], e["payload"].get("reason")) for e in records] == [("slack_thread_skipped", "no_channel")]


async def test_container_join_open_then_failure_still_announces(tmp_path):
    """コンテナ join の AudioSourceFailed 告知はスレッドへの reply として残る。 # [LOGIC]"""
    channel = _FakeChannel()
    broadcast = ShepherdBroadcast(channel=channel, config=_cfg(tmp_path, "https://zoom.us/j/1"))  # type: ignore[arg-type]
    await broadcast.open()
    await broadcast.handle(ev.AudioSourceFailed(error="コンテナが入室を確定しないまま終了しました"))
    assert len(channel.cards) == 1
    assert [parent for parent, _ in channel.announces] == ["1234.5678"]


async def test_initial_post_is_rewritten_only_once_per_run(tmp_path):
    """[AC-3] 入室失敗で書き換えた後に中断の書き換えが来ても、初投稿は 1 回しか書き換わらない。 # [LOGIC]"""
    channel = _FakeChannel()
    broadcast = ShepherdBroadcast(channel=channel, config=_cfg(tmp_path, _TEAMS_URL))  # type: ignore[arg-type]
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as runlog:
        await broadcast.handle(ev.SessionStarted(project_name="p", session_ts="20260906-130549"))
        await broadcast.mark_join_failed("join_not_confirmed", detail="コンテナが入室を確定しないまま終了しました")
        await broadcast.mark_abandoned("container_exit")
        records = read_runlog_events(runlog.dir)

    assert len(channel.updates) == 1
    assert channel.updates[0][1].fallback.startswith(JOIN_FAILED_TEXT)
    names = [(e["event"], e["payload"].get("reason"), e["payload"].get("requested")) for e in records]
    assert ("slack_thread_marked_join_failed", "join_not_confirmed", None) in names
    assert ("slack_thread_mark_abandoned_skipped", "already_marked", "container_exit") in names
