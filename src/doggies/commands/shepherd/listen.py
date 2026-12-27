# pylint: disable=too-many-lines
"""``shepherd listen`` / ``shepherd join`` のエントリポイントと wire-up。

Port 具体実装 (``adapters.py``) と event dispatch (``event_handlers.py``)、post-meeting
(``post_meeting.py``) を束ね、``ListenTUI`` + signal の管理を担う。

LLM は原則このプロセスでは開かない: 会議中のバックヤードチャットは confined worker（``_run_listen_broker``）、
議事録生成は confined プロセス（``post_meeting._run_post_meeting_confined``）が回し、host は
音声 → transcript.txt と egress に徹する（#1438 で listen / join の両方がこの形に揃った）。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import signal
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Awaitable, TextIO

import click
from rich.console import Console

from doggies.commands import usage
from doggies.assets import install_user_skills, resolve_project_type, sweep_project_skills
from doggies.commands.console_encoding import MARK_WARN
from doggies.commands.shepherd.adapters import (
    CliShepherdRuntime,
    _CliAgentGateway,
    _FileTranscriptStore,
    build_audio_source,
)
from doggies.commands.shepherd.browser import (
    JoinDependencyUnavailable,
    meeting_joiner_class,
    require_join_browser,
    unsupported_meeting_url_message,
)
from doggies.commands.shepherd.join_lifecycle import redact_meeting_url
from doggies.commands.shepherd.stop_log import _LEAVE_GRACE, WorkerStopLog
from doggies.commands.shepherd.broadcast import (
    ShepherdBroadcast,
    mode_value,
)
from doggies.commands.shepherd.meeting_session import meeting_session_env
from doggies.services.connector_meeting_session import MeetingSessionError
from doggies.commands.shepherd.post_meeting_abort import ChildAbortWatch, watching
from doggies.commands.shepherd.session_guard import SessionRefused, acquire_session
from doggies.commands.shepherd.sleep_inhibit import SleepInhibitor
from doggies.commands.shepherd.listen_ipc import (
    HOST_STOP_SENTINEL_FILENAME,
    CHAT_READY_FILENAME,
    LISTEN_POST_FILENAME,
    LISTEN_RECORDING_FILENAME,
    LineAppender,
    OffsetTailReader,
    chat_question_from_json_line,
    chat_question_to_json_line,
    chat_reply_from_json_line,
    chat_reply_to_json_line,
    event_from_json_line,
    event_to_json_line,
    watch_stop_sentinel,
)
from doggies.commands.shepherd.stages import SHEPHERD_POST_MEETING, SHEPHERD_PRE_MEETING
from doggies.commands.shepherd.event_handlers import (
    _consume_events_to_tui,
    _dispatch,
    emit_wire_event,
    wire_emit,
    wire_stream_started,
)
from doggies.commands.shepherd.post_meeting_child import write_minutes_run_id
from doggies.commands.shepherd.post_meeting import (
    POST_MEETING_FAILED_REASON,
    _generate_minutes_in_container,
    _run_post_meeting_confined,
    _write_minutes_failure_sidecar,
    _write_minutes_sidecar,
)
from doggies.domain.shepherd.events import (
    ChatReply,
    ChatMessage,
    ShepherdEvent,
)
from doggies.domain.shepherd.session import _run_chat_only_spine, run_listen_session
from doggies.domain.shepherd.telemetry import ShepherdTelemetry
from doggies.domain.shepherd.types import DEFAULT_LANGUAGE, SOURCE_LIVE_MEETING, ListenSessionConfig
from doggies.tui.shepherd.listen import ListenApp, ListenTUI
from doggies.commands.doctor_env import (
    SOUNDDEVICE_MISSING_NOTE,
    sounddevice_available,
)
from doggies.commands.doctor_env import snapshot as doctor_env_snapshot
from doggies.paths import SESSIONS_DIR, is_link, session_audio_path
from doggies.services import shepherd_session_manifest
from doggies.services import confinement
from doggies.services.notifications.resolve import NotificationPlan, resolve_notification_plan
from doggies.services.llm.auth import LONG_LIVED_TOKEN_KEY, long_lived_token_warning
from doggies.services.runlog import RunLog, current_runlog
from doggies.services.runlog_reader import project_runs
from doggies.services.swift_binaries import swift_binary_freshness

log = logging.getLogger(__name__)
console = Console(highlight=False)


def _resolve_system_audio(flag: bool | None) -> bool:
    if flag is not None:
        return flag
    from doggies.models.settings import Settings

    return Settings.load_user().whisper.system_audio


def _listen_capture_setting(join_url: str | None, system_audio: bool | None) -> bool:
    enabled = _resolve_system_audio(system_audio)
    if not join_url and not enabled:
        raise ValueError(
            "listen はマイクとPC音声の両方を保存します。"
            "PC音声を無効にする旧指定は使用できません。両方の保存を許可する場合は --system-audio を指定してください。"
        )
    return enabled


def _create_session_dir(abs_dir: Path, session_ts: str | None = None) -> tuple[Path, str]:
    """Create session dir and return (transcript_path, session_ts).

    ``session_ts`` を渡すと新規生成せずそれを流用する。
    """
    session_ts = session_ts or datetime.now().strftime("%Y%m%d-%H%M%S")
    session_dir = abs_dir / SESSIONS_DIR / session_ts
    session_dir.mkdir(parents=True, exist_ok=True)
    return session_dir / "transcript.txt", session_ts


def _hold_meeting_session(
    held: contextlib.ExitStack,
    abs_dir: Path,
    join_url: str | None,
    *,
    runlog: RunLog,
    wire_out: "TextIO | None",
) -> None:
    """Google Meet のログイン済みセッションを connector から受け取り、参加の間だけ一時ファイルに置く（#3506）。"""
    if join_url:
        held.enter_context(meeting_session_env(abs_dir, join_url, runlog=runlog, wire_out=wire_out))


def _preflight_join(
    join_url: str,
    runlog: RunLog,
    telemetry: ShepherdTelemetry,
    *,
    agent: str,
    backend_name: str,
    wire_out: "TextIO | None",
) -> None:
    """セッション作成前に、URL や例外の原文を含めずに失敗を返す。"""
    if meeting_joiner_class(join_url) is None:
        reason, message = "unsupported_meeting_url", unsupported_meeting_url_message()
    else:
        try:
            require_join_browser()
        except JoinDependencyUnavailable as exc:
            reason, message = exc.reason, exc.message
        else:
            return

    runlog.event_sync("listen_failed", stage="listen", level="error", reason=reason, error=message)
    telemetry.flush(agent=agent, backend=backend_name, status="failed", error=message)
    console.print(f"[yellow]{MARK_WARN} {message}[/]")
    wire_emit(wire_out, "error", {"message": message, "reason": reason}, level="error")
    wire_emit(wire_out, "session_ended", {"reason": "error"}, level="error")
    raise SystemExit(1)


def run_listen(
    dir: str,
    agent: str = "shepherd",
    verbose: bool = False,
    system_audio: bool | None = None,
    backend_name: str = "claude",
    join_url: str | None = None,
    headless: bool = True,
    language: str = DEFAULT_LANGUAGE,
    wire_out: "TextIO | None" = None,
    backyard_chat: bool = False,
    devices: dict[str, str] | None = None,
    audio_control: bool = False,
) -> None:
    """``shepherd listen`` / ``shepherd join`` の同期エントリポイント。

    ``wire_out`` は ``--json``（#1045）で確保した JSONL wire。設定時は Live TUI を起動せず、
    event ストリームを envelope として書き出す（desktop がこれを購読する）。
    """
    abs_dir = Path(dir).resolve()
    # ルート拒否は **アンカーとの比較**で書く（#848 / #2088）。``Path("/")`` リテラルと比べると
    # Windows で素通りする: ``resolve()`` はドライブレターを付けて ``WindowsPath('C:/')`` にするが、
    # 比較対象の ``Path("/")`` は ``WindowsPath('/')`` のままで等値にならない（2026-09-11 実測）。
    # 素通りすると listen が実際に始まり、ドライブ直下に ``.doggies/`` を作って worker を起こす。
    # ``anchor`` は POSIX で ``/``、Windows で ``C:\`` を返すので、リテラルを持たずに判定できる。
    if abs_dir == Path(abs_dir.anchor) or not abs_dir.is_dir():
        console.print(f"[red]directory not found: {abs_dir}[/]")
        wire_emit(wire_out, "error", {"message": f"directory not found: {abs_dir}"}, level="error")
        sys.exit(1)

    project_type = resolve_project_type(abs_dir)
    with RunLog(cwd=abs_dir, dog="shepherd", run_kind="listen") as runlog:
        wire_stream_started(wire_out, runlog_dir=str(runlog.dir))
        # 環境スナップショット（#1909 ④）: 事後診断が「その run の環境」を events.jsonl から
        # 復元できるようにする。snapshot() は subprocess を起こさない軽量版（数 ms）で、
        # 例外はセクション単位で畳まれるため run の開始を妨げない。
        runlog.event_sync("env_snapshot", stage="listen", snapshot=doctor_env_snapshot(language=language))
        telemetry = ShepherdTelemetry(runlog=runlog)
        runlog.event_sync(
            "listen_start",
            stage="listen",
            agent=agent,
            system_audio=bool(system_audio) if system_audio is not None else None,
            backend=backend_name,
            join_url=redact_meeting_url(join_url),
            language=language,
        )
        if join_url is not None:
            _preflight_join(join_url, runlog, telemetry, agent=agent, backend_name=backend_name, wire_out=wire_out)
        record_ignored_settings(runlog, stage="listen")
        # 長命トークン未設定の予告（#1976）。listen は数時間走り続け、その間ずっと
        # ``listen-worker`` が LLM ターンを回すため、回転レースに最も当たりやすい。
        # **セッションは止めない**（大半のターンは成功する）ので warning として 1 回だけ出す。
        # RunLog にも残すのは、TUI モード（``--json`` 無し）では wire が無く、事後診断が
        # 「予告は出ていた」に届く経路が ``events.jsonl`` しかないから。
        auth_warning = long_lived_token_warning(backend_name=backend_name)
        if auth_warning is not None:
            impact, remedy = auth_warning
            console.print(f"[yellow]{MARK_WARN} {impact}{remedy}[/]")
            wire_emit(wire_out, "warning", {"message": f"{impact}{remedy}"}, level="warning")
            runlog.event_sync("preflight_warning", stage="listen", level="warning", key=LONG_LIVED_TOKEN_KEY)
        # ローカル録音の sounddevice 未導入予告。--join はブラウザの音声を保存するため
        # sounddevice を使わず対象外。セッションは止めず、開始時に TUI / wire へ 1 回だけ知らせる
        # （`doctor env` の audio セクションと同じ語彙）。
        if join_url is None and not sounddevice_available():
            audio_msg = f"{SOUNDDEVICE_MISSING_NOTE}（再議事録化ができません）"
            console.print(f"[yellow]{MARK_WARN} {audio_msg}[/]")
            wire_emit(wire_out, "warning", {"message": audio_msg}, level="warning")
            runlog.event_sync("preflight_warning", stage="listen", level="warning", key="sounddevice")
        held = contextlib.ExitStack()
        sleep_inhibitor = SleepInhibitor(runlog)
        try:
            _hold_meeting_session(held, abs_dir, join_url, runlog=runlog, wire_out=wire_out)
            _transcript_path, session_ts = _create_session_dir(abs_dir)
            # 録音開始から会議後処理の終了までこのセッションを持つ（#2893）。取れなければ SessionRefused。
            held.enter_context(acquire_session(abs_dir, session_ts))
            # 会議の言語は録音の属性として session に残す。会議後の処理はここから読む（#3098）。
            from doggies.services import speech_models

            selected = held.enter_context(speech_models.reserve_model(language))
            shepherd_session_manifest.record_language(abs_dir / SESSIONS_DIR / session_ts, language)
            shepherd_session_manifest.update(abs_dir / SESSIONS_DIR / session_ts, speech_model=selected.key)
            # 会議の種別を session に残す（#3202。議事録には書かない、Issue #92）。
            shepherd_session_manifest.record_source_type(abs_dir / SESSIONS_DIR / session_ts, SOURCE_LIVE_MEETING)
            usage.record(abs_dir, "shepherd", "record")
            sleep_inhibitor.start()
            audio_failure = asyncio.run(
                _listen(
                    abs_dir,
                    agent,
                    verbose,
                    system_audio=system_audio,
                    project_type=project_type,
                    telemetry=telemetry,
                    backend_name=backend_name,
                    join_url=join_url,
                    headless=headless,
                    session_ts=session_ts,
                    language=language,
                    wire_out=wire_out,
                    backyard_chat=backyard_chat,
                    devices=devices,
                    audio_control=audio_control,
                    sleep_inhibitor=sleep_inhibitor,
                )
            )
            if audio_failure is None:
                telemetry.flush(agent=agent, backend=backend_name, status="completed")
                wire_emit(wire_out, "session_ended", {"reason": "completed"})
            else:
                # 音声を一度も取得できず terminal 失敗（#929）。events に audio_source_unavailable(error) 等が既出。
                # summary.status を "completed" に化けさせず "failed" にし、exit も非0 で失敗を外形化する。
                # error には参加の失敗の詳細など具体的な真因が乗り得る（#1267。events.jsonl を
                # 遡らなくても summary.json だけで真因が分かるようにする）。
                runlog.event_sync(
                    "listen_failed", stage="listen", level="error", reason="audio_never_ready", error=audio_failure
                )
                failure_message = f"音声を一度も取得できませんでした（会議参加/音源の準備に失敗）: {audio_failure}"
                telemetry.flush(
                    agent=agent,
                    backend=backend_name,
                    status="failed",
                    error=failure_message,
                )
                # TUI 破棄後にも失敗理由（worker 費用を含む、#1966）が見えるようにする。TUI 中の
                # ``audio source: …`` 表示は worker teardown 前に出るため費用を含められない。
                console.print(f"[yellow]{MARK_WARN} {failure_message}[/]")
                wire_emit(wire_out, "warning", {"message": failure_message}, level="warning")
                wire_emit(wire_out, "session_ended", {"reason": "error"}, level="error")
                raise SystemExit(1)
        except KeyboardInterrupt:
            runlog.event_sync("listen_interrupted", stage="listen", level="warn")
            telemetry.flush(agent=agent, backend=backend_name, status="interrupted")
            wire_emit(wire_out, "session_ended", {"reason": "interrupted"})
        except (SessionRefused, MeetingSessionError) as exc:
            # 同じセッションを別の処理が持っている（#2893）か、Google Meet の会議参加のセッションを受け取れなかった
            # （#3506）。録音を始めずに失敗として閉じる。
            payload = exc.payload()
            runlog.event_sync("listen_failed", stage="listen", level="error", error=str(exc), **payload)
            telemetry.flush(agent=agent, backend=backend_name, status="failed", error=str(exc))
            console.print(f"[yellow]{MARK_WARN} {exc}[/]")
            wire_emit(wire_out, "error", {"message": str(exc), **payload}, level="error")
            wire_emit(wire_out, "session_ended", {"reason": "error"}, level="error")
            raise SystemExit(1) from None
        except Exception as exc:
            # str() が空の例外（NotImplementedError() 等）でも失敗を無言にしない（#1699）。
            message = str(exc) or type(exc).__name__
            runlog.event_sync("error", stage="listen", level="error", kind=type(exc).__name__, message=message)
            telemetry.flush(agent=agent, backend=backend_name, status="failed", error=message)
            wire_emit(wire_out, "error", {"message": message}, level="error")
            wire_emit(wire_out, "session_ended", {"reason": "error"}, level="error")
            raise
        finally:
            sleep_inhibitor.close()
            # セッションの排他を返す（#2893）。取っていない run（取得前に落ちた run）では何もしない。
            held.close()


# ---------------------------------------------------------------------------
# listen / join の host broker ↔ confined worker（#913 S1e、#1438 で join も同経路へ）
# ---------------------------------------------------------------------------
# ``shepherd listen`` / ``shepherd join`` を分割: host broker が録音 → transcript.txt と、worker が書く
# worker-events.jsonl の tail → TUI / wire を握る。confined worker は project だけ mount した中で domain の
# chat spine（pre-meeting 1 回 + backyard chat）を回す（sibling を読めず #869 不可）。
# #3185 より前はこのファイルを advice.jsonl と呼び、会議中の助言も運んでいた（古い session に残る）。


def _worker_events_path(session_dir: Path) -> Path:
    """worker が観測 event を 1 行 JSON で追記し、host が tail する mount-IPC ファイル（#913 S1e / #1352）。"""
    return session_dir / "worker-events.jsonl"


def _chat_jsonl_path(session_dir: Path) -> Path:
    """host がチャット質問を追記し、worker が tail する mount-IPC ファイル（#1356）。

    chat-reply.jsonl と共にセッション終了時に丸ごと削除する（意思決定 #1 の私密性）。
    """
    return session_dir / "chat.jsonl"


def _chat_reply_jsonl_path(session_dir: Path) -> Path:
    """worker がチャット応答を追記し、host が tail する mount-IPC ファイル（#1356）。"""
    return session_dir / "chat-reply.jsonl"


def _cleanup_chat_files(session_dir: Path) -> None:
    """チャットの IPC ファイルを丸ごと削除する（#1356 意思決定 #1。best-effort）。

    transcript.txt / worker-events.jsonl は残す。クラッシュ時の残留は許容する（次回セッションは
    別 ts ディレクトリのため干渉しない）。
    """
    for path in (_chat_jsonl_path(session_dir), _chat_reply_jsonl_path(session_dir), session_dir / CHAT_READY_FILENAME):
        with contextlib.suppress(OSError):
            path.unlink(missing_ok=True)


def _container_listen_worker_argv(
    *,
    session_ts: str,
    backend_name: str,
    language: str = DEFAULT_LANGUAGE,
    agent: str = "shepherd",
) -> list[str]:
    """confined ``doggies`` へ渡す ``shepherd listen-worker`` の argv（#913 S1e）。

    ``DIR`` は位置引数（``shepherd join`` の ``--dir`` と取り違えると "No such option: --dir"）。worker は
    チャット質問と観測イベントの IPC を共有するため session ID を渡す。
    ``--chat-only`` は常に付ける（#1357 / #1441 / #3185）。worker は pre-meeting 1 回 + backyard chat だけを
    処理する（会議中の助言は無くなった。付けずに起動すると worker は断る）。

    ``agent`` / ``language`` は host の CLI オプションを worker へ伝播する（#1943）。
    """
    argv = [
        "shepherd",
        "listen-worker",
        confinement.PROJECT_PLACEHOLDER,
        "--session-ts",
        session_ts,
        "--backend",
        backend_name,
        "--agent",
        agent,
        "--lang",
        language,
        "--chat-only",
    ]
    return argv


def _sink_one_event(
    event: ShepherdEvent,
    appender: LineAppender,
    chat_reply_appender: LineAppender | None,
) -> None:
    """1 event を然るべき IPC ファイルへ振り分ける（観測 event の seam / chat-reply。対象外は捨てる）。"""
    if isinstance(event, ChatReply):
        # チャット応答は観測 event の seam に混ぜず専用ファイルへ（#1356 意思決定 #1。ChatMessage は
        # host が即時 echo する（意思決定 #2）ため IPC に載せず、ここで自然に捨てられる）。
        if chat_reply_appender is not None:
            chat_reply_appender.append_line(chat_reply_to_json_line(event.text))
        return
    line = event_to_json_line(event)
    if line is not None:
        appender.append_line(line)


async def _sink_worker_events(
    events: asyncio.Queue[ShepherdEvent],
    appender: LineAppender,
    stop: asyncio.Event,
    chat_reply_appender: LineAppender | None = None,
) -> None:
    """worker 側の出力ポンプ: seam 対象 event を worker-events.jsonl に 1 行 JSON で追記する（#913 S1e / #1352）。

    TUI / wire 観測用の ``Thinking`` / ``PreMeetingLoaded`` / spine の event を kind 付き
    1 行 JSON で書く（#1352 seam 拡張）。host tail はそれを TUI と wire にだけ流す。
    ``ChatReply`` は観測 event の seam に混ぜず chat-reply.jsonl（``chat_reply_appender``）へ書く（#1356）。
    seam 対象外（Info 等）は捨てる（host broker が自前の TUI/RunLog を持つ）。
    """
    while not stop.is_set():
        try:
            event = await asyncio.wait_for(events.get(), timeout=0.5)
        except asyncio.TimeoutError:
            continue
        _sink_one_event(event, appender, chat_reply_appender)
    # teardown 時にキューに残った event も書き切る（最終 turn の取りこぼし防止）。
    while not events.empty():
        try:
            event = events.get_nowait()
        except asyncio.QueueEmpty:
            break
        _sink_one_event(event, appender, chat_reply_appender)


async def _tail_chat_questions_into_queue(
    reader: OffsetTailReader,
    chat_inbound: "asyncio.Queue[str]",
    stop: asyncio.Event,
    *,
    poll_s: float = 0.5,
) -> None:
    """worker 側: chat.jsonl を tail し、質問を domain の chat_inbound へ流す（#1356）。

    stop 後の拾い切りはしない（セッション終了後の質問は応答先が無い）。壊れた行は skip。
    """
    while not stop.is_set():
        for line in reader.read_new_lines():
            try:
                chat_inbound.put_nowait(chat_question_from_json_line(line))
            except ValueError as exc:
                log.warning("chat.jsonl の不正行を skip しました: %s", exc)
        try:
            await asyncio.wait_for(stop.wait(), timeout=poll_s)
        except asyncio.TimeoutError:
            pass


async def _pump_chat_questions_to_worker(
    chat_inbound: "asyncio.Queue[str]",
    appender: LineAppender,
    tui: ListenTUI,
    stop: asyncio.Event,
) -> None:
    """host 側ポンプ: チャット質問を ``[CHAT] >`` で即時 echo し、chat.jsonl へ書いて worker に渡す（#1356）。

    echo は host が担う（意思決定 #2）: worker 往復を待たないため遅延ゼロで、``ChatMessage`` を
    IPC に載せない（重複表示の構造的排除）。thinking 表示は worker の ``Thinking`` が
    観測 event の seam（#1352）経由で届く。
    """
    while not stop.is_set():
        try:
            question = await asyncio.wait_for(chat_inbound.get(), timeout=0.5)
        except asyncio.TimeoutError:
            continue
        tui.add_chat_question(question)
        appender.append_line(chat_question_to_json_line(question))


def _open_desktop_chat_channel(session_dir: Path, available: bool, out: TextIO) -> None:
    """Expose the channel only after a worker exists; do not log private text."""
    if available:
        _chat_jsonl_path(session_dir).touch(exist_ok=True)
        (session_dir / CHAT_READY_FILENAME).write_text(str(os.getpid()), encoding="utf-8")
    wire_emit(
        out,
        "chat_available",
        {"available": available, "reason": "" if available else "会議チャットの起動に失敗しました"},
    )
    runlog = current_runlog()
    if runlog is not None:
        runlog.event_sync("info", stage="chat", action="channel_open" if available else "channel_unavailable")


def _emit_chat_questions(reader: OffsetTailReader, out: TextIO) -> None:
    for line in reader.read_new_lines():
        try:
            emit_wire_event(ChatMessage(text=chat_question_from_json_line(line)), out)
        except ValueError:
            log.warning("chat.jsonl の不正行を skip しました")


async def _tail_chat_questions_to_wire(reader: OffsetTailReader, out: TextIO, stop: asyncio.Event) -> None:
    """外部 CLI が追記した質問の echo。private wire にだけ送る。"""
    while True:
        _emit_chat_questions(reader, out)
        if stop.is_set():
            break
        try:
            await asyncio.wait_for(stop.wait(), timeout=0.1)
        except asyncio.TimeoutError:
            pass


async def _tail_chat_replies_to_tui(
    reader: OffsetTailReader,
    tui: ListenTUI,
    stop: asyncio.Event,
    *,
    poll_s: float = 0.5,
    wire_out: TextIO | None = None,
    question_reader: OffsetTailReader | None = None,
) -> None:
    """host 側: chat-reply.jsonl を tail し、応答を TUI と private Desktop wire に流す（#1356）。

    broadcast へは流さない（バックヤードの私密性）。``stop`` 後も末尾を一度拾い切る
    （停止直前に届いた応答の取りこぼし防止）。
    """

    def _drain_once() -> None:
        for line in reader.read_new_lines():
            try:
                reply = chat_reply_from_json_line(line)
                tui.add_chat_reply(reply)
                if question_reader is not None and wire_out is not None:
                    _emit_chat_questions(question_reader, wire_out)
                emit_wire_event(ChatReply(text=reply), wire_out)
            except ValueError as exc:
                log.warning("chat-reply.jsonl の不正行を skip しました: %s", exc)

    while not stop.is_set():
        _drain_once()
        try:
            await asyncio.wait_for(stop.wait(), timeout=poll_s)
        except asyncio.TimeoutError:
            pass
    _drain_once()


def run_listen_worker(
    project_dir: str,
    *,
    session_ts: str,
    agent: str = "shepherd",
    backend_name: str = "claude",
    language: str = DEFAULT_LANGUAGE,
) -> int:
    """confined プロセス内 ENTRYPOINT（``doggies shepherd listen-worker --chat-only``）の本体（#913 S1e、#981 S5b）。

    project だけに閉じ込められた confined プロセス内で、listen / join の **chat spine だけ** を持続実行する
    compute 入口（会議中の助言は #3185 で無くなった）。pre-meeting を 1 回回して会議前文脈を読み込み、
    ``chat.jsonl`` の質問に答えて ``chat-reply.jsonl`` へ書く。観測 event は
    ``{project}/.doggies/sessions/{ts}/worker-events.jsonl`` に 1 行 JSON で追記する
    （host が tail して TUI / wire へ）。
    音声も Slack も持たない。停止は SIGTERM（docker/bwrap/seatbelt が直接送る）または停止センチネル
    （Windows。``listen_ipc.watch_stop_sentinel`` 参照）で graceful に行われ、in-flight の turn を猶予内で
    畳んでから exit する。confined 実行の入れ子は踏まない。戻り値は exit code（質問が無くても 0）。

    ``install_user_skills`` は host（broker）が spawn 前に済ませており、**ここでの呼び出しは
    confined では no-op** になる（#1565。guard は ``assets.install_user_skills`` 側）。
    """
    abs_dir = Path(project_dir).resolve()
    slack_enabled = False  # confined worker は通知接続を解決しない
    config = ListenSessionConfig(
        abs_dir=abs_dir,
        session_ts=session_ts,
        agent=agent,
        slack_enabled=slack_enabled,
        backend_name=backend_name,
        join_url=None,
        language=language,
    )

    project_type = resolve_project_type(abs_dir)
    with RunLog(cwd=abs_dir, dog="shepherd", run_kind="listen-worker") as runlog:
        telemetry = ShepherdTelemetry(runlog=runlog)
        runlog.event_sync("listen_worker_start", stage="listen", agent=agent, session_ts=session_ts)
        # confined 実行では no-op（#1565）。この入口は host 直呼びでも走るため呼び出しは残す。
        install_user_skills(SHEPHERD_PRE_MEETING.agent_id, project_type, backend_name=backend_name)
        sweep_project_skills(abs_dir, SHEPHERD_PRE_MEETING.agent_id, project_type, backend_name=backend_name)
        try:
            asyncio.run(_listen_worker(config, abs_dir=abs_dir, telemetry=telemetry, backend_name=backend_name))
            telemetry.flush(agent=agent, backend=backend_name, status="completed")
            return 0
        except Exception as exc:
            runlog.event_sync("error", stage="listen", level="error", kind=type(exc).__name__, message=str(exc))
            telemetry.flush(agent=agent, backend=backend_name, status="failed", error=str(exc))
            raise


async def _listen_worker(
    config: ListenSessionConfig,
    *,
    abs_dir: Path,
    telemetry: "ShepherdTelemetry | None",
    backend_name: str,
) -> None:
    """worker の async 本体: chat-only spine → worker-events.jsonl / chat-reply.jsonl sink を回す。

    停止は SIGTERM（docker/bwrap/seatbelt が PID へ直接送る）で ``stop`` を立てるか、停止センチネル
    ファイル（Windows。``listen_ipc.watch_stop_sentinel`` 参照）の出現で立つ。いずれの経路でも chat spine の
    in-flight turn を猶予内で畳んでから teardown する。pre-meeting と chat は gateway が専用の backend を
    開いて閉じる（会議中 stage の backend は #3185 で無くなった）。
    """
    session_dir = abs_dir / SESSIONS_DIR / config.session_ts
    transcript_path = session_dir / "transcript.txt"
    events_appender = LineAppender(_worker_events_path(session_dir))

    stop = asyncio.Event()
    # worker は main thread（コンテナ/confined プロセス PID1 相当）で走るので signal を直接張れる。
    # docker/bwrap/seatbelt はここで stop が立つ。Windows は add_signal_handler が
    # NotImplementedError で無効化されるため、停止センチネル polling（下記 sentinel_task）に委ねる。
    loop = asyncio.get_running_loop()
    stop_received_at: list[float] = []

    def _on_stop_signal() -> None:
        stop_received_at.append(time.monotonic())
        stop.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError, ValueError):
            loop.add_signal_handler(sig, _on_stop_signal)

    events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()
    stage_log = WorkerStopLog(stop_received_at)

    gateway = _CliAgentGateway(
        abs_dir,
        verbose=config.verbose,
        telemetry=telemetry,
        backend_name=backend_name,
    )
    runtime = CliShepherdRuntime(
        config=config,
        audio_source=None,  # type: ignore[arg-type]  # worker は音声を持たない（broker が握る）
        system_audio=None,
        gateway=gateway,
        transcript=_FileTranscriptStore(transcript_path),
    )
    sink_task = asyncio.create_task(
        _sink_worker_events(
            events,
            events_appender,
            stop,
            chat_reply_appender=LineAppender(_chat_reply_jsonl_path(session_dir)),
        )
    )
    sentinel_task = asyncio.create_task(
        watch_stop_sentinel(session_dir, stop, sentinel_name=confinement.STOP_SENTINEL_FILENAME)
    )
    # host からのチャット質問を tail して domain へ流す（#1356。応答は sink 経由で chat-reply.jsonl へ）。
    chat_inbound: asyncio.Queue[str] = asyncio.Queue()
    chat_tail_task = asyncio.create_task(
        _tail_chat_questions_into_queue(OffsetTailReader(_chat_jsonl_path(session_dir)), chat_inbound, stop)
    )
    try:
        # chat-only spine（pre-meeting 1 回 + 質問到着ごとに応答）は ``stop`` が立つまで回る。
        await _run_chat_only_spine(runtime, events, stop, chat_inbound=chat_inbound)
        # spine が抜けた（stop 確定）後、tail/sink/sentinel を畳む。sink は残キューを書き切ってから終わる。
        stop.set()
        stage_log.mark("spine_exited")
        for name, task in (
            ("sink", sink_task),
            ("sentinel", sentinel_task),
            ("chat_tail", chat_tail_task),
        ):
            await stage_log.wait_aux(name, task)
    finally:
        # pre-meeting / chat の backend は gateway が開いて持つ。pre-meeting は最初の質問で閉じるが、
        # 質問が一度も無い会議では残り、Windows ではその claude の読み取りが
        # worker の終了を塞いだ（#2493 F-6）。in-process 経路と同じく、ここで必ず閉じる。
        await gateway.aclose()
        stage_log.mark("gateway_closed")


def run_post_meeting_minutes(
    project_dir: str,
    *,
    session_ts: str,
    agent: str = "shepherd",
    backend_name: str = "claude",
    prepared_input: bool = False,
) -> int:
    """container 内 ENTRYPOINT（``doggies shepherd post-meeting-minutes``）の本体（#913 S1d）。

    in-process（host から直接呼ばれた）でも container 内でも動く compute 入口。``/work`` 配下の transcript を
    読み、議事録生成 turn（``SHEPHERD_POST_MEETING``）を回し、domain が議事録 ``.md`` を project 配下へ
    決定論的に書く。生成された議事録パス（project 相対）と Slack 要約を sidecar に書いて host へ返す（host が
    読んで egress する＝egress = host invariant。container は Slack へ post しない）。
    戻り値は exit code（transcript 空 / 議事録生成失敗でも 0。host 側は sidecar 欠損で「議事録なし」を
    broadcast する）。confined 実行の入れ子（nested docker run）は踏まない。

    ``install_user_skills`` は host（``generate_minutes_confined``）が spawn 前に済ませており、
    **この入口が confined 子として走るときは no-op** になる（#1565。guard は
    ``assets.install_user_skills`` 側）。呼び出しを残しているのは、上記のとおりこの関数が host
    直呼び（in-process）でも走る両世界の入口だからである。
    """
    abs_dir = Path(project_dir).resolve()
    session_dir = abs_dir / SESSIONS_DIR / session_ts
    transcript_path = session_dir / "transcript.txt"
    transcript_store = _FileTranscriptStore(transcript_path)
    if not transcript_store.read_all().strip() and session_audio_path(session_dir) is None:
        return 0  # 会議音声なし: 何もしない（sidecar も書かない＝host は「議事録なし」を broadcast）

    slack_enabled = False  # confined worker は通知接続を解決しない
    config = ListenSessionConfig(
        abs_dir=abs_dir,
        session_ts=session_ts,
        agent=agent,
        slack_enabled=slack_enabled,
        backend_name=backend_name,
        join_url=None,
    )

    project_type = resolve_project_type(abs_dir)
    with (
        RunLog(cwd=abs_dir, dog="shepherd", run_kind="post-meeting-minutes") as runlog,
        ChildAbortWatch(runlog, session_dir, role="minutes") as abort_watch,
    ):
        telemetry = ShepherdTelemetry(runlog=runlog)
        runlog.event_sync("post_meeting_minutes_start", stage="post-meeting", agent=agent, session_ts=session_ts)
        # 保存先などはこの run に残るので、親がこの run を辿れるよう run_id を返す（#2985）。
        write_minutes_run_id(session_dir, runlog.run_id)
        # confined 実行では no-op（#1565）。この入口は host 直呼びでも走るため呼び出しは残す。
        install_user_skills(SHEPHERD_POST_MEETING.agent_id, project_type, backend_name=backend_name)
        sweep_project_skills(abs_dir, SHEPHERD_POST_MEETING.agent_id, project_type, backend_name=backend_name)
        try:
            result = asyncio.run(
                watching(
                    abort_watch,
                    _generate_minutes_in_container(
                        config,
                        abs_dir=abs_dir,
                        verbose=False,
                        # None（未設定）は backend に model=None で渡り SDK 既定モデルになる。
                        # 空文字に畳むと model="" が CLI に渡り既定選択にならないため None を保つ。
                        transcript=transcript_store,
                        prepared_transcript=(session_dir / ".post-meeting-input.txt").read_text(encoding="utf-8")
                        if prepared_input
                        else None,
                        telemetry=telemetry,
                        backend_name=backend_name,
                    ),
                )
            )
            if result.minutes_path is not None:
                # 議事録パスは project 相対で sidecar に刻む（host は dir mount 元、container は /work mount で
                # 絶対パスが食い違うため）。host が読み戻して broadcast.on_minutes へ渡す。
                _write_minutes_sidecar(
                    session_dir,
                    minutes_path=result.minutes_path,
                    abs_dir=abs_dir,
                    summary_text=result.summary_text,
                )
                try:
                    minutes_rel = result.minutes_path.resolve().relative_to(abs_dir).as_posix()
                except ValueError:
                    minutes_rel = str(result.minutes_path)
                runlog.event_sync("post_meeting_minutes_end", stage="post-meeting", file=minutes_rel)
            elif result.failed:
                # 議事録生成が失敗した run を成功として名乗らない（#1700）。失敗理由を sidecar で
                # 親へ渡し（confined 境界を越える唯一の経路）、RunLog を failed に確定させ、
                # exit code も非 0 にする。従来はここが warning 1 行 + exit 0 で、親は rc=0 を
                # 成功と解釈して ``PostMeetingCompleted(minutes_path=None)`` を捏造していた。
                _write_minutes_failure_sidecar(session_dir, error_message=result.error_message)
                runlog.event_sync(
                    POST_MEETING_FAILED_REASON, stage="post-meeting", level="error", error=result.error_message
                )
                runlog.mark_failed(POST_MEETING_FAILED_REASON, error=result.error_message)
                telemetry.flush(agent=agent, backend=backend_name, status="failed", error=result.error_message)
                return 1
            else:
                runlog.event_sync("post_meeting_no_minutes", stage="post-meeting", level="warn")
            telemetry.flush(agent=agent, backend=backend_name, status="completed")
            return 0
        except Exception as exc:
            # 失敗理由を sidecar にも刻む（#2078）。``result.failed`` 分岐だけが sidecar を書いて
            # いたため、**domain が ``PostMeetingFailed`` へ変換できなかった例外**は confined 境界を
            # 越える経路を一切持たず、親には exit code だけが届いていた（親は
            # ``confined_failure_message`` の「exit N」fallback に落ちる）。子の RunLog には下の
            # ``error`` event が残るが、親と子で別ディレクトリなので親の run を読むだけでは辿れない。
            message = f"{type(exc).__name__}: {exc}"
            # sidecar の書き込み失敗で元の例外を覆い隠さない（真因は下の event と re-raise が運ぶ）。
            with contextlib.suppress(OSError):
                _write_minutes_failure_sidecar(session_dir, error_message=message)
            runlog.event_sync("error", stage="post-meeting", level="error", kind=type(exc).__name__, message=str(exc))
            telemetry.flush(agent=agent, backend=backend_name, status="failed", error=str(exc))
            raise


def _use_broker() -> bool:
    """会議中の LLM（バックヤードチャット）を confined worker（broker 経路）へ出すか。

    **listen / join を区別せず broker に乗せる**（#1438）。join だけ in-process に
    残していた特例は #869 クラスの漏洩経路そのものだった（会議中の LLM turn が Read/Glob/Bash を
    持ったまま host FS 全権で走り、``03_Project/`` の兄弟クライアントを読めた）。``--json``（desktop、
    #1045）も区別しない。残る in-process 経路は既に confined の中（``DOGGIES_IN_CONTAINER``: 万一の
    nested 起動）だけで、confined 実行の入れ子を踏まないための安全弁として維持する。
    """
    return not confinement.is_confined()


def _build_listen_ports(
    config: ListenSessionConfig,
    transcript_path: Path,
    tui: ListenTUI,
    events: asyncio.Queue | None = None,
    headless: bool = True,
    devices: dict[str, str] | None = None,
) -> tuple:
    """listen 用の port 具体実装と付随ヘルパをまとめて生成する。

    戻り値は ``(mic, system_src, transcript_store, post_chat)``。

    --join あり:  AudioPipeline(WebRTCBrowserCapture) を mic として渡す。
                  system_audio は None（ブラウザが全音声を一本化）。
                  post_chat は会議チャットへの投稿（ブラウザの収音から直接受け取る）。
    --join なし:  ListenAudioSource（マイクと PC 音声の 2 原音を保存）を mic として渡す。post_chat は None。
    """
    # セッションディレクトリに録音を常に保存する（join は audio.wav、listen は 2 原音と統合版）。
    mic, post_chat = build_audio_source(
        config.join_url,
        events=events,
        headless=headless,
        record_path=transcript_path.parent / "audio.wav",
        devices=devices,
    )
    if config.join_url:
        system_src = None
        tui.append_status("会議用ブラウザで参加します")
        tui.set_audio_sources(("meeting",))
    else:
        system_src = None  # 2原音は ListenAudioSource が一緒に開始・確定する。
        # 両音源の開始が揃う瞬間は無い（片方だけ遅れて失敗しうる）。ここでは予告に留め、
        # 実際に録れているかは Transcript ヘッダが音源ごとに示す（#2569 / #2570）。
        tui.set_audio_sources(("onsite", "remote"))
        tui.append_status("audio: マイク + PC音声 の録音を開始します")
    transcript_store = _FileTranscriptStore(transcript_path)
    return mic, system_src, transcript_store, post_chat


def _swift_binaries_in_use(config: ListenSessionConfig) -> tuple[str, ...]:
    """今回の録音経路で起動する Swift バイナリ（#1751）。

    ``--join`` はブラウザ音源なので使わない。会議中は録音だけなので、使うのは systap だけ（#3185）。
    """
    if config.join_url or sys.platform != "darwin":
        return ()
    return ("doggies-systap",)


def _warn_stale_swift_binaries(config: ListenSessionConfig, tui: ListenTUI, wire_out: TextIO | None) -> None:
    """使う Swift バイナリがソースより古ければ、作り直しの手順つきで 1 回知らせる（#1751）。

    鮮度は時刻比較で互換性までは分からない（整形だけの commit でも古いと出る）ので、録音は
    止めない。本当に食い違っていれば収音失敗として会議中に表示される（#2570）。判定不能・対象外は
    警告せず、RunLog にだけ状態を残す。
    """
    names = _swift_binaries_in_use(config)
    if not names:
        return
    runlog = current_runlog()
    for freshness in swift_binary_freshness(names):
        if runlog is not None:
            runlog.event_sync(
                "swift_binary_freshness",
                stage="listen",
                name=freshness.name,
                state=freshness.state,
                reason=freshness.reason,
            )
        if freshness.state != "stale":
            continue
        message = (
            f"{freshness.name} がソースより古いままです。"
            f"`{freshness.rebuild_cmd}` で作り直してください（録音は続けます）"
        )
        # Meta ペインは幅が狭いので、固定行は手順が切れない短い形にする（全文は wire と RunLog）。
        tui.pin_warning(freshness.name, f"{freshness.name} が古い → `{freshness.rebuild_cmd}`（録音は継続）")
        wire_emit(wire_out, "warning", {"message": message}, level="warning")
        if runlog is not None:
            runlog.event_sync(
                "preflight_warning",
                stage="listen",
                level="warning",
                key="stale_swift_binary",
                name=freshness.name,
                binary_path=str(freshness.binary_path),
                binary_mtime=freshness.binary_mtime,
                source_commit_ts=freshness.source_commit_ts,
                rebuild_cmd=freshness.rebuild_cmd,
            )


def _resolve_chat_channel(*, headless: bool) -> tuple[asyncio.Queue[str] | None, str | None]:
    """バックヤードチャット（#1353）の inbound queue を決める。

    チャットは「interactive な TUI（App）が存在する」経路で有効。``headless``（``--json``
    = App 非起動）では producer が存在しないため queue を作らない（orphan queue
    は無駄な wait task を張らせる）。broker（plain listen）は #1356 の
    chat.jsonl / chat-reply.jsonl チャネルで worker へ届く。チャットがある起動では、起動時に
    backend / worker を立ち上げ pre-meeting context を読み込む（#1357 / #1441）。
    第 2 要素（案内文言）は現状常に None（chat 無効経路は App 自体が無い headless のみ）。
    """
    if headless:
        return None, None  # App が無い = 入力サーフェス自体が無い
    return asyncio.Queue(), None


@contextlib.asynccontextmanager
async def _run_tui_app(app: ListenApp | None):
    """textual App をセッションと並走させる（#1353。旧 Rich ``Live`` の後継）。

    ``app=None``（``--json``）は何もしない。セッション終了後は
    ``app.exit()`` で画面を畳み、端末復元を待ってから post-meeting のコンソール出力へ進む。
    """
    if app is None:
        yield
        return
    task = asyncio.create_task(app.run_async())
    try:
        yield
    finally:
        with contextlib.suppress(Exception):
            app.exit()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await asyncio.wait_for(task, timeout=5.0)
        if not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task


def _install_stop_signal_handlers(stop: asyncio.Event) -> None:
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        # Windows は add_signal_handler 自体が NotImplementedError（listen_ipc.watch_stop_sentinel
        # の docstring 参照）。停止は host 停止センチネル（``doggies shepherd stop``）に委ねる（#1699）。
        with contextlib.suppress(NotImplementedError, ValueError):
            loop.add_signal_handler(sig, stop.set)


def _restore_stop_signal_handlers(signals: list[signal.Signals], stop: asyncio.Event) -> None:
    """一時的に上書きした SIGINT/SIGTERM handler を host の ``stop.set`` へ**貼り直す**（#1728）。

    ``remove_signal_handler`` で「消す」と SIG_DFL に戻る＝以降の SIGTERM が host を即死させる。
    listen は停止要求のあと post-meeting（議事録生成、実測 90〜185 秒）まで走ってから自然終了する
    設計なので、その区間に外から SIGTERM が着弾すると議事録の Slack 投稿・``summary.json`` の
    確定・confined 一時領域の掃除がまとめて失われる。``add_signal_handler`` は上書きなので remove は不要。
    ``stop`` は ``_listen`` が ``_install_stop_signal_handlers`` に渡したものと同じ Event。
    """
    loop = asyncio.get_running_loop()
    for sig in signals:
        with contextlib.suppress(NotImplementedError, ValueError, RuntimeError):
            loop.add_signal_handler(sig, stop.set)


async def _stop_tui_consumer(consumer_done: asyncio.Event, consumer_task: asyncio.Task) -> None:
    if consumer_done.is_set():
        return
    consumer_done.set()
    try:
        await asyncio.wait_for(consumer_task, timeout=2.0)
    except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
        consumer_task.cancel()


async def _tail_worker_events(
    reader: OffsetTailReader,
    stop: asyncio.Event,
    *,
    poll_s: float = 0.5,
    wire_out: TextIO | None = None,
    tui: ListenTUI | None = None,
) -> None:
    """worker-events.jsonl を offset tail し、各完全行を event に復元して TUI / wire を駆動する。

    worker（confined プロセス）が 1 行 JSON で追記した観測 event を host が読み戻す。合流先は 2 つ:

    - **TUI**: 全 event（``_dispatch`` が未登録の型を無視する）
    - **wire（``--json``、#1045）**: 全 event（``_WIRE_HANDLERS`` が未登録の型を無視する）。broker 経路の
      event は events queue を通らずここが唯一の合流点なので、ここで emit しないと desktop の
      live status（``status_changed`` / ``pre_meeting_loaded``）と失敗通知が死ぬ（#1438）

    Slack / 会議チャット（broadcast）へは何も流さない。会議中の助言は #3185 で無くなり、worker の event は
    すべて本人向けの観測だから（例えば ``PreMeetingLoaded`` を broadcast へ渡すと Slack に pre-meeting が出る）。

    offset で完全行だけを 1 回ずつ消費するので二重表示は起きない。壊れた行は skip して残りを
    継続する。``stop`` 後も末尾に残った行を一度拾い切ってから抜ける（最終 turn の取りこぼし防止）。
    """

    def _drain_once() -> None:
        for line in reader.read_new_lines():
            try:
                event = event_from_json_line(line)
            except ValueError as exc:
                log.warning("worker-events.jsonl の不正行を skip しました: %s", exc)
                continue
            emit_wire_event(event, wire_out)
            if tui is not None:
                _dispatch(event, tui)

    while not stop.is_set():
        _drain_once()
        try:
            await asyncio.wait_for(stop.wait(), timeout=poll_s)
        except asyncio.TimeoutError:
            pass
    _drain_once()


def _record_worker_exit(
    container_name: str, exit_code: int | None, *, astop_ms: int | None = None, wait_ms: int | None = None
) -> None:
    """confined worker の exit を親の RunLog へ記録する（#1565）。

    ``exit_code`` が ``None`` なのは ``wait()`` 自体が失敗して観測できなかった場合。
    ``astop_ms`` / ``wait_ms`` は停止送出と終了待ちの所要（#2784）。
    """
    runlog = current_runlog()
    if runlog is None:
        return
    failed = exit_code not in (0, None)
    level = "error" if failed else ("info" if exit_code == 0 else "warn")
    timing = {} if astop_ms is None else {"astop_ms": astop_ms, "wait_ms": wait_ms}
    runlog.event_sync(
        "worker_exited", stage="listen", level=level, container=container_name, exit_code=exit_code, **timing
    )
    if failed:
        runlog.write_summary(worker_exit_code=exit_code)


@dataclass(frozen=True)
class WorkerCost:
    """confined worker の RunLog にある判明分の LLM 費用と費用不明 turn 数。"""

    run_id: str
    cost_usd: float | None
    turn_count: int
    unreported_turns: int = 0


def _read_worker_cost(abs_dir: Path, session_ts: str, *, not_before: str = "") -> WorkerCost | None:
    """``session_ts`` を担当した ``listen-worker`` の RunLog を探し、``turn_metrics`` の費用を合算する（#1966）。

    worker は端末内の案件別ログ領域に自分の RunLog を持つ（host とは別 run dir）。どの run dir かは
    ``listen_worker_start`` の ``session_ts`` で同定する。``summary.json`` ではなく ``events.jsonl`` を
    読むのは、kill 昇格で worker が flush 前に死んでも per-turn の ``cost_usd``（delta）は残るため。
    ``not_before`` は host run の開始 stamp で、それより古い run dir は読まない（worker は host より後に起動する）。
    """
    workers = (
        p for p in project_runs(abs_dir, "shepherd") if re.fullmatch(r"\d{8}-\d{6}-listen-worker(?:-\d+)?", p.name)
    )
    for run_dir in sorted(workers, reverse=True):
        if run_dir.name < not_before:
            break
        if is_link(run_dir / "events.jsonl"):
            continue
        try:
            records = [json.loads(line) for line in (run_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()]
        except (OSError, ValueError):
            continue
        if not any(
            r.get("event") == "listen_worker_start" and (r.get("payload") or {}).get("session_ts") == session_ts
            for r in records
        ):
            continue
        turns = [r.get("payload") or {} for r in records if r.get("event") == "turn_metrics"]
        known_costs = [
            t["cost_usd"]
            for t in turns
            if isinstance(t.get("cost_usd"), (int, float)) and not isinstance(t["cost_usd"], bool)
        ]
        return WorkerCost(
            run_id=run_dir.name,
            cost_usd=round(sum(known_costs), 4) if known_costs or not turns else None,
            turn_count=len(turns),
            unreported_turns=len(turns) - len(known_costs),
        )
    return None


async def _record_worker_cost(abs_dir: Path, session_ts: str) -> WorkerCost | None:
    """worker の費用を host の RunLog（``summary.json`` の ``worker_*``）へ集計する（#1966）。

    host の ``total_cost_usd`` は host 自身の turn だけを数えるので変えない。worker の run dir が
    見つからなければ「見つからなかった」ことを残す（費用 0 と区別する）。
    """
    runlog = current_runlog()
    not_before = runlog.run_id[: len("YYYYmmdd-HHMMSS")] if runlog is not None else ""
    cost = await asyncio.to_thread(_read_worker_cost, abs_dir, session_ts, not_before=not_before)
    if runlog is None:
        return cost
    if cost is None:
        runlog.event_sync(
            "worker_cost_unavailable",
            stage="listen",
            level="warn",
            reason="worker_runlog_not_found",
            session_ts=session_ts,
        )
        return None
    cost_fields: dict[str, Any] = {"cost_usd": cost.cost_usd} if cost.cost_usd is not None else {}
    unknown_fields: dict[str, Any] = (
        {"worker_cost_unreported_turns": cost.unreported_turns} if cost.unreported_turns else {}
    )
    runlog.event_sync(
        "worker_cost_collected",
        stage="listen",
        worker_run_id=cost.run_id,
        turn_count=cost.turn_count,
        **cost_fields,
        **unknown_fields,
    )
    runlog.write_summary(
        worker_turn_count=cost.turn_count,
        worker_run_id=cost.run_id,
        **({"worker_cost_usd": cost.cost_usd} if cost.cost_usd is not None else {}),
        **unknown_fields,
    )
    return cost


def with_worker_cost_note(message: str, cost: "WorkerCost | None") -> str:
    """入室 / 音源の準備に失敗した run の文言へ、発生済みの worker LLM 費用を添える（#1966 / #2202）。

    入室に失敗しても pre-meeting の turn は走っているので、費用は 0 とは限らない。worker run が無いか
    turn が 0 件なら元の文言を返す。
    """
    if cost is None or not cost.turn_count:
        return message
    if cost.cost_usd is None:
        return f"{message}（worker の LLM 費用不明 / {cost.turn_count} turn）"
    if cost.unreported_turns:
        return (
            f"{message}（worker の LLM 費用 判明分 ${cost.cost_usd:.2f} / {cost.turn_count} turn が発生済み、"
            f"{cost.unreported_turns} turn は費用不明）"
        )
    return f"{message}（worker の LLM 費用 ${cost.cost_usd:.2f} / {cost.turn_count} turn が発生済み）"


async def _teardown_confined_worker(
    container: "confinement.ConfinedWorker", tasks: tuple[asyncio.Task, ...], stop: asyncio.Event
) -> None:
    """worker を graceful に畳み（``astop`` → ``wait``、2 回目シグナルで ``kill`` 昇格）、tail タスクの末尾を
    拾い切ってから畳む（#913 S1e / #1356 / #1357）。呼び元が ``stop.set()`` 済みであることを前提とする。

    worker の exit code は親の RunLog に ``worker_exited`` として残す（#1565）。これが無かった頃は
    worker が起動 1 秒で死んでも親は ``completed`` を名乗り、「成功したのに成果物が無い」という最も
    検知しにくい失敗になっていた。イベント名を ``listen_worker_exited`` にしないのは、この関数が
    listen broker（listen / chat worker）から呼ばれ、種別を知らないため — 種別は ``container.name`` に
    載っている。

    非 0 でも ``status`` は failed にしない: 2 回目シグナルの ``kill`` 昇格（ユーザーが Ctrl+C を
    2 回押した正常系）でも負の exit code になるため。代わりに summary へ ``worker_exit_code`` を
    立て、``completed`` だけを名乗る状態を解消する。
    """
    kill_waiter = asyncio.create_task(_kill_worker_on_second_signal(container, stop))
    started = time.monotonic()
    runlog = current_runlog()
    if runlog is not None:
        runlog.event_sync("worker_teardown_started", stage="listen", container=container.name)
    await container.astop()
    astop_ms = int((time.monotonic() - started) * 1000)
    exit_code: int | None = None
    with contextlib.suppress(Exception):
        exit_code = await container.wait()
    _record_worker_exit(
        container.name, exit_code, astop_ms=astop_ms, wait_ms=int((time.monotonic() - started) * 1000) - astop_ms
    )
    kill_waiter.cancel()
    with contextlib.suppress(asyncio.CancelledError, Exception):
        await kill_waiter
    # worker exit 後、worker-events.jsonl / chat-reply.jsonl の末尾を拾い切ってから各 tail を畳む。
    await _drain_tail_tasks(tasks)


async def _drain_tail_tasks(tasks: tuple[asyncio.Task, ...]) -> None:
    """IPC tail タスクを末尾まで拾い切ってから畳む（猶予を過ぎたら cancel）。

    worker に依存しない後始末なので、worker を畳んだあと（``_teardown_confined_worker``）と
    **worker が起動できなかった degrade 経路**（#1453）の双方から呼ぶ。
    """
    for task in tasks:
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await asyncio.wait_for(task, timeout=_LEAVE_GRACE)
        if not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task


async def _launch_listen_worker(
    argv: list[str],
    *,
    abs_dir: Path,
    session_dir: Path,
    backend_name: str,
    tui: ListenTUI,
    wire_out: TextIO | None,
) -> "confinement.ConfinedWorker | None":
    """confined worker を起動する。**失敗しても例外を投げず ``None`` を返す**（#1453）。

    enforcement は明示指定しない。#980 で既定が OS ネイティブへ切り替わり、#981 で
    bwrap/seatbelt が launch（persistent worker）を実装したため、``launch_confined`` は
    ``active_enforcement_name()``（sys.platform 既定）が解決する enforcement へ自然に dispatch する。

    「録音 = deliverable、chat = nicety」の優先に従い、ここでの失敗は degrade に留める
    （#1453）。かつては観測してから re-raise していたため、docker daemon 不調・image 不在・
    launch 未実装のいずれでも**会議の録音と議事録ごと**セッションが消えていた。nicety の不調で
    deliverable を失わないのは ``domain/shepherd/session.py`` の chat spine
    （``SpineFailed`` を出して録音を巻き込まない best-effort）と同じ扱いである。

    捕捉は ``Exception`` まで広げる: launch 未実装は ``ClickException`` だが、docker daemon 不調や
    バイナリ不在は任意の例外で来る。

    degrade は 3 層に残す（新語彙を足さず既存形式を使う）:

    - **wire**: ``spine_failed``（``stage=worker_launch`` / enforcement / error / ``degraded``）と、
      走らなくなった spine の ``spine_skipped``（``reason=worker_launch_failed``）。後者があることで
      「静かに何も起きない」と「壊れて何も起きない」を機械判定できる（#1909 ②）
    - **RunLog**: ``listen_worker_launch_failed`` イベントと summary の ``worker_launch_degraded``。
      summary に立てるのは、degrade したランが ``completed`` だけを名乗る状態を作らないため
      （``_record_worker_exit`` の ``worker_exit_code`` と同じ理由）
    - **TUI**: 録音と議事録が継続する事実まで書く（利用者が続行を判断できるように）
    """
    spine = "chat"
    try:
        return await confinement.launch_confined(
            argv,
            project_dir=abs_dir,
            name=f"doggies-shepherd-chat-{os.getpid()}",
            session_dir=session_dir,
            backend_name=backend_name,
            hydrate_globs=("0_KeyContext/**/*.md", "1_Communication/Minutes/**/*.md"),
        )
    except Exception as exc:  # noqa: BLE001 — deliverable spine を巻き込まない degrade（#1453）
        message = exc.message if isinstance(exc, click.ClickException) else str(exc)
        detail = {
            "spine": spine,
            "stage": "worker_launch",
            "enforcement": confinement.active_enforcement_name(),
            "error": message,
            "degraded": True,
            "tracking": "#1909 G1",
        }
        wire_emit(wire_out, "spine_failed", detail, level="error")
        for lost in (spine, "pre_meeting"):
            wire_emit(wire_out, "spine_skipped", {"spine": lost, "reason": "worker_launch_failed"})
        runlog = current_runlog()
        if runlog is not None:
            # ``stage`` は RunLog が run の工程名に予約している名前で、payload の ``stage``
            # （= ``worker_launch``）と衝突する。素通しすると event_sync が TypeError を投げ、
            # **観測しようとして落ちる**（#1909 ③ の実装はこれで RunLog 経路が死んでいた）。
            # どの段で落ちたかはイベント名 ``listen_worker_launch_failed`` が持っている。
            payload = {k: v for k, v in detail.items() if k != "stage"}
            runlog.event_sync("listen_worker_launch_failed", stage="listen", level="error", **payload)
            runlog.write_summary(worker_launch_degraded=True)
        tui.append_status(f"{spine}: worker を起動できませんでした。録音と議事録は継続します: {message}")
        tui.append_status("chat: worker が無いため質問への応答は返りません")
        return None


async def _run_listen_broker(
    config: ListenSessionConfig,
    *,
    abs_dir: Path,
    tui: ListenTUI,
    mic,
    system_src,
    transcript_store: "_FileTranscriptStore",
    events: asyncio.Queue[ShepherdEvent],
    stop: asyncio.Event,
    backend_name: str,
    project_type: str,
    wire_out: TextIO | None = None,
    chat_inbound: asyncio.Queue[str] | None = None,
) -> str | None:
    """listen / join の host broker（#913 S1e、#981 S5b、#1357、#1441、#1438 で join も同経路へ）。

    host は音声 → transcript.txt（deliverable spine）と、worker が書く worker-events.jsonl の tail → TUI / wire
    だけを担い、LLM backend は開かない。LLM turn は project に閉じ込めた persistent worker
    （``confinement.launch_confined`` が OS ネイティブ enforcement へ dispatch。sibling を読めず #869 不可）が
    回す。停止は ``astop``→``wait``（2 回目 SIGINT で ``kill`` escape hatch）。

    worker を起動するかはチャットの入口（``chat_inbound``）だけで決まる（#3185 で会議中の助言が無くなった）:

    - 入口あり（TUI / ``--json --backyard-chat``）: ``--chat-only`` worker を起動する。pre-meeting 1 回と
      backyard chat だけを回す（#1441。質問を打たなくても Context ペインが埋まる）。
    - 入口なし（``--json`` だけ、#992）: worker を起動せず LLM も一切開かない。

    worker の起動に失敗しても**この関数は例外を投げない**（#1453）。chat は nicety、録音と議事録が
    deliverable なので、失敗は TUI ステータス行・wire・RunLog への degrade に留め deliverable spine を
    走り切る。degrade の観測内容は ``_launch_listen_worker`` の docstring が正本。
    """
    session_dir = abs_dir / SESSIONS_DIR / config.session_ts

    # host は LLM を持たない。gateway は呼ばれないが、Protocol 充足のため None backend で作る。
    gateway = _CliAgentGateway(
        abs_dir,
        verbose=config.verbose,
        telemetry=None,
        backend_name=backend_name,
    )
    runtime = CliShepherdRuntime(
        config=config,
        audio_source=mic,
        system_audio=system_src,
        gateway=gateway,
        transcript=transcript_store,
    )

    if chat_inbound is None:
        tui.append_status("chat: 入口が無いためスキップ（録音 + 停止時 post-meeting のみ）")
        # 「静かに何も起きない」を wire 上で「壊れて何も起きない」と区別する（#1909 ②）。
        # reason は旧 ``--quiet`` 由来の内部理由コードで、過去ランのログを doctor が読み続けられるよう
        # 語彙を動かさない。対応は doctor.md が持つ。
        wire_emit(wire_out, "spine_skipped", {"spine": "pre_meeting", "reason": "quiet"})
        return await run_listen_session(runtime, events=events, stop=stop)

    worker_reader = OffsetTailReader(_worker_events_path(session_dir))
    # confined worker を spawn する直前に host が user scope skills を install する（#1565）。
    # worker 側の install は confined では no-op（assets.install_user_skills の guard）なので、
    # ここを通さないと「誰も install しない」経路になる。
    # **これは worker に skill を見せるものではない**（worker は config home が session_tmp へ
    # 逃げており host の user scope を読まない = #1518）。担保するのは host 側 user scope が
    # 正しく保たれること（prune / hash refresh）で、#1518 の per-run 配送が入ったときの配送元になる。
    tui.append_status("chat: skills を install しています…")
    install_user_skills(SHEPHERD_PRE_MEETING.agent_id, project_type, backend_name=backend_name)
    tui.append_status("chat: container worker を起動中…")
    argv = _container_listen_worker_argv(
        session_ts=config.session_ts,
        backend_name=backend_name,
        language=config.language,
        agent=config.agent,
    )
    # 起動失敗は degrade（``None``）で返る。deliverable spine（録音 → transcript.txt → post-meeting）を
    # 巻き込まないための境界で、判断と観測は _launch_listen_worker の docstring が正本（#1453）。
    container = await _launch_listen_worker(
        argv,
        abs_dir=abs_dir,
        session_dir=session_dir,
        backend_name=backend_name,
        tui=tui,
        wire_out=wire_out,
    )
    if container is not None:
        tui.append_status(f"chat: worker container={container.name}")
        runlog = current_runlog()
        if runlog is not None:
            runlog.event_sync("chat_worker_launched", stage="listen", container=container.name)

    # worker が起動できなかった（``container is None``）場合も、以下の IPC 配管はそのまま張る。
    # tail 先には誰も書かないので何も流れないが、チャット質問の即時 echo（``_pump_chat_questions_to_worker``）は
    # host 側の仕事なので、止めると打った質問が TUI から消えてしまう（#1453 意思決定 #2）。
    # worker が worker-events.jsonl に書く観測 event（PreMeetingLoaded 等）は TUI と wire（--json、#1438）にだけ
    # 合流し、Slack / meeting chat へは出ない。
    question_reader = OffsetTailReader(_chat_jsonl_path(session_dir))
    tasks = [
        asyncio.create_task(_tail_worker_events(worker_reader, stop, wire_out=wire_out, tui=tui)),
        # バックヤードチャット（#1356）: 質問を chat.jsonl へポンプし（即時 echo 込み）、
        # 応答を chat-reply.jsonl から TUI / private wire に流す。
        asyncio.create_task(
            _pump_chat_questions_to_worker(chat_inbound, LineAppender(_chat_jsonl_path(session_dir)), tui, stop)
        ),
        asyncio.create_task(
            _tail_chat_replies_to_tui(
                OffsetTailReader(_chat_reply_jsonl_path(session_dir)),
                tui,
                stop,
                wire_out=wire_out,
                question_reader=question_reader,
            )
        ),
    ]
    if wire_out is not None:
        _open_desktop_chat_channel(session_dir, container is not None, wire_out)
        tasks.append(asyncio.create_task(_tail_chat_questions_to_wire(question_reader, wire_out, stop)))
    try:
        # 音声 → transcript.txt（deliverable spine）。chat spine は worker 側なので host は回さない。
        audio_failure = await run_listen_session(runtime, events=events, stop=stop)
    finally:
        # stop 確定。worker を graceful に畳み（astop → 猶予内で worker exit → tail 末尾拾い切り）。
        # ``stop`` のあとに 2 回目シグナルが来たら kill_waiter が kill へ昇格する。
        # degrade 経路（``container is None``、#1453）は畳む worker が無いので tail だけ拾い切る。
        stop.set()
        (session_dir / CHAT_READY_FILENAME).unlink(missing_ok=True)
        if container is not None:
            await _teardown_confined_worker(container, tuple(tasks), stop)
        else:
            await _drain_tail_tasks(tuple(tasks))
        # チャットの IPC ファイルはセッション終了時に丸ごと削除する（#1356 意思決定 #1）。
        _cleanup_chat_files(session_dir)
    # worker の費用は worker 側の RunLog にしか無い。teardown 後（worker exit 済み）に host へ集計する（#1966）。
    worker_cost = await _record_worker_cost(abs_dir, config.session_ts) if container is not None else None
    if audio_failure is not None:
        audio_failure = with_worker_cost_note(audio_failure, worker_cost)
    return audio_failure  # 音源が terminal 失敗ならエラーメッセージ、正常なら None（#929/#1267）。


async def _kill_worker_on_second_signal(container: "confinement.ConfinedWorker", stop: asyncio.Event) -> None:
    """``stop`` 後に 2 回目の停止要求が来たら worker を ``kill`` する escape hatch（#913 S1e）。

    broker teardown（``astop`` → ``wait`` の猶予待ち）だけ生きる短命タスク。worker が猶予内で graceful
    exit すれば呼び元が cancel するので kill は走らない。

    handler は host の ``stop.set`` を一時的に**上書き**するので、抜けるときは必ず貼り直す
    （``_restore_stop_signal_handlers``）。teardown 直後は post-meeting 区間であり、ここを
    SIG_DFL のまま抜けると外から来た SIGTERM が議事録生成中の host を即死させる（#1728）。
    """
    fired = asyncio.Event()
    loop = asyncio.get_running_loop()
    installed: list[signal.Signals] = []
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError, ValueError):
            loop.add_signal_handler(sig, fired.set)
            installed.append(sig)
    try:
        await fired.wait()
        log.warning("2 回目の停止要求。worker を強制終了します。")
        await container.kill()
    finally:
        _restore_stop_signal_handlers(installed, stop)


async def _run_listen_inprocess(
    config: ListenSessionConfig,
    *,
    abs_dir: Path,
    verbose: bool,
    backend_name: str,
    telemetry: "ShepherdTelemetry | None",
    mic,
    system_src,
    transcript_store: "_FileTranscriptStore",
    events: asyncio.Queue[ShepherdEvent],
    stop: asyncio.Event,
    chat_inbound: asyncio.Queue[str] | None,
) -> str | None:
    """in-process listen の経路（#913 / #1357）。

    join host は #1438 で broker（confined worker）へ移ったため、ここへ来るのは
    ``_use_broker`` が False を返す既に confined の中の nested 起動だけになった。

    - チャットの入口あり（#1357 / #1441）: chat-only spine を回す。spine 冒頭の pre-meeting で
      backend が開くので、質問を打たなくても Context ペインが埋まる。
    - 入口なし: backend を開かず deliverable spine のみ（#992 = LLM 不起動）。
    """
    gateway = _CliAgentGateway(abs_dir, verbose=verbose, telemetry=telemetry, backend_name=backend_name)
    runtime = CliShepherdRuntime(
        config=config, audio_source=mic, system_audio=system_src, gateway=gateway, transcript=transcript_store
    )
    try:
        return await run_listen_session(runtime, events=events, stop=stop, chat_inbound=chat_inbound)
    finally:
        await gateway.aclose()


#: 異常終了時の初投稿書き換えに待つ上限（秒）。Slack が応答しなくても終了処理を人質に取らない（#2196）。
_ABANDON_TIMEOUT_S = 10.0


async def _report_listen_end(broadcast: ShepherdBroadcast, audio_failure: str | None, *, join: bool = False) -> None:
    """TUI 破棄後、post-meeting の前に listen フェーズの終わり方を利用者と Slack に出す。"""
    # listen セッション中に蓄積された Slack soft-fail（スレッド開設・告知の投稿等）を、
    # TUI 破棄後にまとめて 1 ブロックで報告する（#1365）。失敗ゼロなら None で何も出ない。
    if failure_summary := broadcast.failure_summary():
        console.print(f"\n{failure_summary}")
    if audio_failure is None:
        return
    # 音声が一度も取れなかった run。後段の post-meeting は transcript 空で
    # 「no_transcript_and_no_audio」として先に書き換えてしまうので、真因をここで先に刻む（#2196）。
    # join は「会議に入れなかった」ことが読者にとっての情報なので、中断とは別の文言にする（#2201）。
    if join:
        await broadcast.mark_join_failed("audio_never_ready", detail=audio_failure)
    else:
        await broadcast.mark_abandoned("audio_never_ready")


def abandon_reason_for(exc: BaseException) -> str:
    """例外で抜けた run の初投稿書き換え理由（例外は ``error``、KeyboardInterrupt / キャンセルは ``interrupted``）。"""
    return "error" if isinstance(exc, Exception) else "interrupted"


async def bounded_rewrite(rewrite: "Awaitable[None]") -> None:
    """初投稿の書き換えを上限付きで待つ（#2196 / #2201）。Slack が応答しなくても終了処理を人質に取らない。"""
    with contextlib.suppress(Exception):
        await asyncio.wait_for(rewrite, timeout=_ABANDON_TIMEOUT_S)


async def _mark_abandoned_bounded(broadcast: ShepherdBroadcast, reason: str) -> None:
    """例外で抜ける途中に初投稿を書き換える。失敗しても元の例外を覆い隠さない（#2196）。"""
    await bounded_rewrite(broadcast.mark_abandoned(reason))


def _show_notification_status(tui: ListenTUI, plan: NotificationPlan) -> None:
    """TUI の状態欄に通知の状態と、旧設定を引き継ぐ connector が無い等の案内を出す（#2495）。"""
    tui.append_status(f"通知: {'ON' if plan.notifications is not None else 'OFF'}")
    for notice in plan.notices:
        tui.append_status(notice)


def _release_sleep_inhibitor(inhibitor: SleepInhibitor | None) -> None:
    if inhibitor is not None:
        inhibitor.close()


def record_ignored_settings(runlog: RunLog, *, stage: str) -> None:
    """撤去した設定に値が残っていれば、無視したことを名前だけ RunLog に 1 回残す（#3185）。

    会議中の文字起こし（``whisper.realtime_transcription``）は無くなった。値は読み捨てて効かせず、
    設定ファイルも書き換えない。``listen`` と ``join`` の開始時に、それぞれの run で 1 回呼ぶ。
    """
    from doggies.models.settings import Settings

    ignored = Settings.load_user().ignored_settings
    if ignored:
        runlog.event_sync("settings_ignored", stage=stage, keys=ignored)


def _audio_controls(
    app: ListenApp | None, mic: Any, stop: asyncio.Event, *, enabled: bool
) -> asyncio.Task[None] | None:
    """端末と Desktop の排他的な操作口。join の音源には接続しない。"""
    if sys.platform != "win32" or (app is None and not enabled):
        return None
    mic.enable_device_selection()
    if app is not None:
        from doggies.commands.shepherd.audio_devices import inspect_audio

        app.enable_audio_selection(inspect_audio, mic.select_device)
        return None
    from doggies.commands.shepherd.audio_control import read_audio_control

    return asyncio.create_task(read_audio_control(mic.select_device, stop))


async def _listen(
    abs_dir: Path,
    agent: str = "shepherd",
    verbose: bool = False,
    system_audio: bool | None = None,
    *,
    project_type: str,
    telemetry: "ShepherdTelemetry | None" = None,
    backend_name: str = "claude",
    join_url: str | None = None,
    headless: bool = True,
    session_ts: str | None = None,
    language: str = DEFAULT_LANGUAGE,
    wire_out: TextIO | None = None,
    backyard_chat: bool = False,
    devices: dict[str, str] | None = None,
    audio_control: bool = False,
    sleep_inhibitor: SleepInhibitor | None = None,
) -> str | None:
    dual_mode = _listen_capture_setting(join_url, system_audio)
    plan = resolve_notification_plan(abs_dir)
    channel = plan.notifications
    slack_enabled = channel is not None
    transcript_path, session_ts = _create_session_dir(abs_dir, session_ts)
    config = ListenSessionConfig(
        abs_dir=abs_dir,
        session_ts=session_ts,
        agent=agent,
        verbose=verbose,
        dual_mode=dual_mode,
        slack_enabled=slack_enabled,
        backend_name=backend_name,
        join_url=join_url,
        language=language,
    )

    # user scope への install は broker 経路の _run_listen_broker が confined worker の spawn 直前に行う
    # （#1565。in-process 経路は既に confined の中なので install は no-op）。ここでは project scope に残った旧 inject 物
    # （OneDrive 残骸含む）を sweep する (#757)。
    sweep_project_skills(abs_dir, SHEPHERD_PRE_MEETING.agent_id, project_type, backend_name=backend_name)
    stop = asyncio.Event()
    _install_stop_signal_handlers(stop)
    # signal が使えない Windows の停止経路（#1699）: `doggies shepherd stop` が書く host 停止
    # センチネルを polling して同じ ``stop`` へ合流させる（POSIX では SIGTERM と等価な別入口）。
    host_sentinel_task = asyncio.create_task(
        watch_stop_sentinel(abs_dir / SESSIONS_DIR / session_ts, stop, sentinel_name=HOST_STOP_SENTINEL_FILENAME)
    )
    # 録音中の目印（Issue #306）。画面を失った desktop が `shepherd active` で録音を見つけ直すのに使う。
    recording_marker = abs_dir / SESSIONS_DIR / session_ts / LISTEN_RECORDING_FILENAME
    post_marker = recording_marker.with_name(LISTEN_POST_FILENAME)
    # 書けなくても録音は止めない（録り直せないため）。desktop が見つけ直せなくなることだけを RunLog に残す。
    try:
        recording_marker.write_text(str(os.getpid()), encoding="utf-8")
    except OSError as exc:
        runlog = current_runlog()
        if runlog is not None:
            runlog.event_sync(
                "recording_marker_unwritable", stage="listen", level="warning", error_type=type(exc).__name__
            )

    tui = ListenTUI(project_name=abs_dir.name, session_ts=session_ts)
    # 実行メタデータを左下 meta ペインへ常設表示する（#1352 AC-2。pre-meeting 到着で消えない）。
    # mode / models は Slack 初投稿と同じヘルパから引き、両者の表記が drift しないようにする（#409）。
    # cwd は TUI のみ（Slack にはフォルダ名だけ出す）、system_audio は逆に TUI のみ（ローカル録音の診断値）。
    tui.set_meta(
        {
            "cwd": str(abs_dir),
            "mode": mode_value(config),
            "backend": backend_name,
            "models": " ".join(
                f"{phase}={model}"
                for phase, model in (
                    ("pre-meeting", getattr(SHEPHERD_PRE_MEETING.models, backend_name)),
                    ("post-meeting", getattr(SHEPHERD_POST_MEETING.models, backend_name)),
                )
            ),
            "system_audio": "on" if dual_mode else "off",
            "lang": language,
        }
    )
    _show_notification_status(tui, plan)
    events: asyncio.Queue[ShepherdEvent] = asyncio.Queue()
    mic, system_src, transcript_store, post_chat = _build_listen_ports(
        config, transcript_path, tui, events, headless=headless, devices=devices
    )
    _warn_stale_swift_binaries(config, tui, wire_out)
    # Slack / Meeting Chat 配信（初投稿・無音退出の予告・議事録など）は driver に閉じる（#624 設計哲学）。
    # join モード時だけブラウザの収音が会議チャットの口を持つ（listen モードは None → Meeting Chat なし）。
    broadcast = ShepherdBroadcast(channel=channel, config=config, post_chat=post_chat)
    consumer_done = asyncio.Event()
    consumer_task = asyncio.create_task(
        _consume_events_to_tui(
            events,
            tui,
            consumer_done,
            broadcast,
            wire_out,
        )
    )

    # 会議中の LLM（バックヤードチャット）は confined worker に委ね、host はこのプロセスで
    # 音声 → transcript.txt と egress に徹する（#913 S1e / #1438 で join も同経路へ）。
    use_broker = _use_broker()

    # --json（wire_out, #1045）は表示を desktop 側が担うため、画面を奪う textual App を
    # 起動しない。event consumer は変わらず broadcast を駆動するので Slack / meeting chat
    # 配信は維持される。capture 専用はチャットの入力サーフェスも持たない（#1439）。
    headless = wire_out is not None
    chat_inbound, chat_disabled_hint = _resolve_chat_channel(headless=headless and not backyard_chat)
    app = None if headless else ListenApp(tui, chat_inbound=chat_inbound, chat_disabled_hint=chat_disabled_hint)
    control_task = None if config.join_url else _audio_controls(app, mic, stop, enabled=audio_control)
    chat_input_task = None
    if backyard_chat and wire_out is not None and not use_broker and chat_inbound is not None:
        _open_desktop_chat_channel(transcript_path.parent, True, wire_out)
        chat_input_task = asyncio.create_task(
            _tail_chat_questions_into_queue(
                OffsetTailReader(_chat_jsonl_path(transcript_path.parent)), chat_inbound, stop
            )
        )

    # 音源が terminal に準備不能なら具体的なエラーメッセージのまま（#929/#1267: summary.status を
    # "failed" にする材料と、その真因を残す）。下の分岐は必ずどちらかを通るため実質到達しない
    # フォールバックだが、型と意図を明示するため汎用メッセージを既定にしておく。
    audio_failure: str | None = "音声を一度も取得できませんでした（会議参加/音源の準備に失敗）"
    try:
        async with _run_tui_app(app):
            if use_broker:
                audio_failure = await _run_listen_broker(
                    config,
                    abs_dir=abs_dir,
                    tui=tui,
                    mic=mic,
                    system_src=system_src,
                    transcript_store=transcript_store,
                    events=events,
                    stop=stop,
                    backend_name=backend_name,
                    project_type=project_type,
                    wire_out=wire_out,
                    chat_inbound=chat_inbound,
                )
            else:
                # in-process 経路（既に confined の中）。チャットの入口があれば chat-only spine、
                # 無ければ deliverable のみ（#913 / #1357）。
                audio_failure = await _run_listen_inprocess(
                    config,
                    abs_dir=abs_dir,
                    verbose=verbose,
                    backend_name=backend_name,
                    telemetry=telemetry,
                    mic=mic,
                    system_src=system_src,
                    transcript_store=transcript_store,
                    events=events,
                    stop=stop,
                    chat_inbound=chat_inbound,
                )
        (transcript_path.parent / CHAT_READY_FILENAME).unlink(missing_ok=True)
        # 録音はここで終わり。会議後処理を録音中と取り違えさせない（Issue #306）。
        # 消せなくても会議後処理へ進む（目印は見つけ直しの補助。残っても書いた pid が死ねば録音中に数えない）。
        try:
            recording_marker.replace(post_marker)
        except OSError as exc:
            runlog = current_runlog()
            if runlog is not None:
                runlog.event_sync(
                    "recording_marker_unremovable", stage="listen", level="warning", error_type=type(exc).__name__
                )
        # Live を抜けた後、TUI consumer を止めて post-meeting は通常コンソール
        # に出す（``screen=True`` で alt screen を使っているため、Live の中で
        # 議事録を出しても終了時に消えてしまう）。
        await _stop_tui_consumer(consumer_done, consumer_task)
        await _report_listen_end(broadcast, audio_failure, join=config.join_url is not None)
        _release_sleep_inhibitor(sleep_inhibitor)
        # 議事録生成の LLM も confined プロセスへ出す（#1438）。host は生成結果を読んで
        # Slack へ egress するだけ（egress = host invariant）。
        # 檻を起動できなければ、OS を問わずエラーで止める（#3352。檻の外で生成し直さない）。
        await _run_post_meeting_confined(
            config,
            broadcast=broadcast,
            transcript=transcript_store,
            backend_name=config.backend_name,
            interactive=wire_out is None,
            wire_out=wire_out,
            post_marker=post_marker,
        )
    except BaseException as exc:
        # 中断・異常終了で初投稿を「起動した」表示のまま残さない（#2196）。例外はそのまま上へ返す。
        await _mark_abandoned_bounded(broadcast, abandon_reason_for(exc))
        raise
    finally:
        await _stop_tui_consumer(consumer_done, consumer_task)
        for task in (control_task, chat_input_task, host_sentinel_task):
            if task is not None and not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
        _cleanup_chat_files(transcript_path.parent)
        with contextlib.suppress(OSError):
            post_marker.unlink(missing_ok=True)
        with contextlib.suppress(OSError):
            recording_marker.unlink(missing_ok=True)
        # loop close 直前に 1 tick 回し、subprocess transport の connection_lost（call_soon 経由）を
        # 消化する。残したまま閉じると GC 時に "Event loop is closed" が stderr へ出る（#1939）。
        with contextlib.suppress(Exception):
            await asyncio.sleep(0.1)

    console.print("\n終了しました。")
    return audio_failure
