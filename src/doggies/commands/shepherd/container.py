"""``shepherd join --container``: Docker コンテナで Bot 参加し、会議後の議事録は host で作る。

コンテナは **capture（会議参加・音声取得・meeting chat 投稿）専用の前段**で、LLM を持たない
（#1439。それ以前は 1 コンテナが capture と advice の LLM を兼ねていた）。会議中の助言は #3185 で
無くなったので、会議中は host も LLM を起動しない。

プロセス構成（1 会議 = 1 プロセスツリー。stdio で接続し、ポート・server を持たない）:

    shepherd join <url> --container   (host macOS)
      ├── docker run -i -e DOGGIES_MEETING_CAPTURE_ONLY=1 {image} <url> ...   ← capture 専用
      │     stdout ──→ PCM (16kHz Int16 mono)
      │     stdin  ←── 転写テキスト行（bridge のときだけ）
      │     stderr ──→ ログ（そのまま host の stderr へ流す）
      └── doggies-speech --stream     (host。bridge のときだけ)

host 側は「2 つの subprocess のパイプを繋ぐポンプ」＋「Slack スレッドの開設と入室の観測」に徹する。
Slack への egress は host が一手に握る（egress = host invariant。ADR 20260702）。
コンテナ側は ``DOGGIES_STT_BRIDGE=stdio`` を検出して ``StdioBridgeEngine`` を選び、
``SpeechAnalyzerEngine`` と同じ stdin/stdout プロトコルを docker のパイプ越しに話す。

host に doggies-speech が無い場合（macOS 26 未満・未ビルド）は bridge せず、
コンテナ内 ``FasterWhisperEngine`` (INT8) に degrade する。会議中は録音だけなので（#3185）、
いまの ``run_container_join`` は bridge を張らない（bridge の経路は会議中のエンジンと一緒に外す）。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import json
import math
import os
import signal
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, TextIO

import click

from doggies.commands.shepherd.session_guard import acquire_session
from doggies.commands.shepherd.bot_name import DISPLAY_NAME_ENV, host_display_name
from doggies.commands.shepherd.engines import CAPTURE_ONLY_ENV
from doggies.commands.shepherd.event_handlers import emit_wire_event, wire_emit, wire_stream_started
from doggies.commands.shepherd.join_lifecycle import redact_meeting_url
from doggies.commands.shepherd.meeting_session import SESSION_PATH_ENV, meeting_session_file
from doggies.commands.shepherd.runner import (
    _LEAVE_GRACE,
    _ensure_docker,
)
from doggies.domain.shepherd.types import DEFAULT_LANGUAGE, SOURCE_LIVE_MEETING, ListenSessionConfig, to_bcp47
from doggies.paths import SESSIONS_DIR
from doggies.services import shepherd_session_manifest
from doggies.services.runlog import RunLog, current_runlog

if TYPE_CHECKING:
    from doggies.commands.shepherd.broadcast import ShepherdBroadcast

log = logging.getLogger(__name__)

# meeting（join）用の重量 docker image 名（docker/Dockerfile.meeting でビルドする）。
# compute（lead 等）用の軽量イメージは #981 S5b で OS ネイティブ confinement へ完全移行し退役済み。
DEFAULT_IMAGE = "doggies-shepherd-meeting:latest"
IMAGE_ENV = "DOGGIES_CONTAINER_IMAGE"

# join 固有の共有部品（_ensure_docker / _LEAVE_GRACE）は runner.py に
# 集約し、ここから import して再利用する（#913 S1a）。コンテナは capture 専用で LLM を
# 持たないため（#1439）、LLM 認証 env・~/.codex の passthrough はしない（#1803）。
# join 側の音声 bridge（PULSE_SINK 検出・null-sink）は meeting image 固有で compute には無く、
# compute 経路は DOGGIES_IN_CONTAINER sentinel（confinement.is_confined）で in-container 判定する。

_PCM_CHUNK = 65536

# コンテナ stdin queue の上限。pipe の backpressure を queue 越しに保つための緩い蓋で、
# 通常運用（転写 1 行 / 数秒）では決して埋まらない。
_OUTBOUND_QUEUE_MAX = 256


def run_container_join(
    project_dir: str,
    *,
    join_url: str,
    backend_name: str = "claude",
    language: str = DEFAULT_LANGUAGE,
    wire_out: TextIO | None = None,
) -> None:
    """capture コンテナを起動し、Slack スレッドと会議後の議事録を host で束ねる。

    ``wire_out`` は ``--json``（#1045）で確保した JSONL wire（#2203）。desktop はこれを購読するので、
    host が受ける event を Teams host join と**同じ envelope 名**で書き出す（転写はコンテナ内にしか
    無いため流れない）。

    ``language`` (ISO 639-1) はコンテナ内の ``shepherd join``（faster-whisper
    フォールバック用）へ ``--lang`` で渡しつつ、host 側 ``doggies-speech`` へは
    ``to_bcp47`` で locale 化して ``--locale`` で渡す。
    """
    image = os.environ.get(IMAGE_ENV, DEFAULT_IMAGE)
    project = Path(project_dir).resolve()
    # host の RunLog（#2201）。初投稿・その書き換え・入室確定の観測・worker の exit を残す先で、
    # コンテナ側の ``listen`` run（同じ project に並ぶ）と区別できるよう run_kind は ``join`` にする。
    # コンテナ exit 後の会議後の処理（``_run_post_meeting_confined``）もこの run に載る（#3368）。
    with RunLog(cwd=project, dog="shepherd", run_kind="join") as runlog:
        wire_stream_started(wire_out, runlog_dir=str(runlog.dir))
        _ensure_docker(image)

        # 終端は **必ず 1 回** wire に出す（#2203）。post-meeting も try の内側に入れているのは、
        # 議事録生成が例外で落ちた run が desktop から「終わったのか走っているのか」分からなくなるため。
        ended = False
        from doggies.commands.shepherd.sleep_inhibit import SleepInhibitor

        held = contextlib.ExitStack()
        sleep_inhibitor = SleepInhibitor(runlog)
        try:
            # Google Meet のログイン済みセッションは connector から受け取り、参加の間（会議後の処理を含む）だけ
            # LLM の作業領域の外の一時ファイルに置く。コンテナへは読み取り専用で渡す（#3506。_docker_command 参照）。
            # Teams/Zoom では None。
            storage_state = held.enter_context(
                meeting_session_file(
                    project, join_url, runlog=runlog, wire_out=wire_out, host_env=os.environ.get(SESSION_PATH_ENV)
                )
            )
            # session_ts は host が先に決め、env でコンテナへ渡す。これでコンテナが書く
            # transcript.txt の場所（`.doggies/sessions/{session_ts}/`）を host が決定論的に特定でき、
            # 会議中は confined worker がそれを tail し、container exit 後の post-meeting で読み戻せる
            # (#590, #1439)。
            session_ts = datetime.now().strftime("%Y%m%d-%H%M%S")

            from doggies.commands.shepherd.listen import record_ignored_settings

            record_ignored_settings(runlog, stage="join")

            # コンテナに固有名を付けて停止時に名前で docker stop できるようにする。
            # docker run クライアントを kill してもコンテナ本体は dockerd 側で生き残るため、
            # 停止は必ず名前指定の docker stop（PID1 へ SIGTERM → 自走 exit）で行う (#556)。
            container_name = f"doggies-shepherd-{os.getpid()}"
            docker_cmd = _docker_command(
                image,
                project,
                join_url,
                backend_name=backend_name,
                bridge=False,
                name=container_name,
                session_ts=session_ts,
                language=language,
                storage_state=storage_state,
                # 参加者名は host の OS から決める（#3665）
                display_name=host_display_name(join_url, stage="join"),
            )
            # docker argv 自体（実際に subprocess へ渡す docker_cmd）は無加工のまま。log に出す
            # 文字列だけ要素ごとに redact する（招待 URL 以外の要素は従来どおり出す。#2237 AC-3）。
            log.info("container: %s", " ".join(_redact_docker_arg(part) for part in docker_cmd))
            runlog.event_sync(
                "container_join_start",
                stage="join",
                session_ts=session_ts,
                container=container_name,
                image=image,
                bridge=False,
                backend=backend_name,
                language=language,
                join_url=redact_meeting_url(join_url),
            )

            # コンテナは capture-only。会議終了後の post-meeting（議事録生成）は host で実行する。
            # コンテナ内では TTY が無く docker stop の 12 秒猶予で打ち切られるため (#590)。
            from doggies.commands.shepherd.adapters import _FileTranscriptStore
            from doggies.commands.shepherd.post_meeting import _run_post_meeting_confined

            # コンテナ参加の間と exit 後の post-meeting を通して、このセッションを host が持つ（#2893）。
            # コンテナ内の listen（post_meeting=False）は取らない。
            held.enter_context(acquire_session(project, session_ts))
            # 会議の言語を host で残す（#3098）。コンテナ内の join も同じ値を書くが、image が古いと書かない。
            shepherd_session_manifest.record_language(project / SESSIONS_DIR / session_ts, language)
            shepherd_session_manifest.record_source_type(project / SESSIONS_DIR / session_ts, SOURCE_LIVE_MEETING)
            sleep_inhibitor.start()
            rc, broadcast = asyncio.run(
                _run_join_with_broker(
                    docker_cmd,
                    # 会議中は録音だけ（#3185）。host の doggies-speech へ音声を中継しない。
                    None,
                    container_name,
                    project=project,
                    session_ts=session_ts,
                    join_url=join_url,
                    backend_name=backend_name,
                    language=language,
                    wire_out=wire_out,
                )
            )
            sleep_inhibitor.close()
            if rc != 0:
                # 退出前の異常終了 / 強制終了。desktop には listen と同じ語彙で終端を出してから落とす。
                message = f"container exited with code {rc}"
                _wire_session_failed(wire_out, message)
                ended = True
                raise click.ClickException(message)
            # 会議後の処理も、参加中に組み立てた会議の設定と送り手をそのまま使う（listen / Teams と同じく
            # 1 会議 1 送り手。#3452）。通知先は会議の始めに決めたものを使い、初投稿の書き換えも 1 run 1 回に保つ。
            asyncio.run(
                _run_post_meeting_confined(
                    broadcast.config,
                    broadcast=broadcast,
                    transcript=_FileTranscriptStore(project / SESSIONS_DIR / session_ts / "transcript.txt"),
                    backend_name=backend_name,
                    interactive=wire_out is None,
                    wire_out=wire_out,
                )
            )
        except KeyboardInterrupt:
            wire_emit(wire_out, "session_ended", {"reason": "interrupted"})
            raise
        except BaseException as exc:
            if not ended:
                _wire_session_failed(wire_out, str(exc) or type(exc).__name__)
            raise
        finally:
            sleep_inhibitor.close()
            held.close()
        wire_emit(wire_out, "session_ended", {"reason": "completed"})


def _wire_session_failed(wire_out: TextIO | None, message: str) -> None:
    """失敗した run の終端を wire へ出す（``run_listen`` と同じ語彙・同じ level。#2203）。"""
    wire_emit(wire_out, "error", {"message": message}, level="error")
    wire_emit(wire_out, "session_ended", {"reason": "error"}, level="error")


# コンテナ内のログイン済みセッションの mount 先（固定）。host の一時ファイル（connector から受け取ったもの。#3506）を
# この既知パスへ read-only mount し、コンテナ内のブラウザには GOOGLE_MEET_STORAGE_STATE_PATH で場所を伝える (#1066)。
_CONTAINER_STORAGE_STATE_PATH = "/tmp/google-meet-storage-state.json"


def _redact_docker_arg(part: str) -> str:
    """log に出す docker の引数を伏せる。招待 URL の passcode（#2237）と、参加者名に含まれる人名（#3665）。"""
    if part.startswith(f"{DISPLAY_NAME_ENV}="):
        return f"{DISPLAY_NAME_ENV}=<redacted>"
    return redact_meeting_url(part)


def _docker_command(
    image: str,
    project: Path,
    join_url: str,
    *,
    backend_name: str,
    bridge: bool,
    name: str,
    session_ts: str,
    language: str = DEFAULT_LANGUAGE,
    storage_state: Path | None = None,
    display_name: str | None = None,
) -> list[str]:
    cmd = ["docker", "run", "--rm", "-i", "--name", name, "-v", f"{project}:/work"]
    # 参加者名は host で決めて渡す（#3665）。コンテナの OS ユーザーは利用者ではないため、中では名前を探さない。
    if display_name is not None:
        cmd += ["-e", f"{DISPLAY_NAME_ENV}={display_name}"]
    # Google Meet signed-in join: storage_state を read-only mount し、in-container パスを
    # env で指す（OAuth token handoff と同型の小さな受け渡し #886/#1066）。会議は短命で
    # cookie refresh 不要なので :ro 固定（host の storage_state をコンテナから書き換えない）。
    if storage_state is not None:
        cmd += ["-v", f"{storage_state}:{_CONTAINER_STORAGE_STATE_PATH}:ro"]
        cmd += ["-e", f"{SESSION_PATH_ENV}={_CONTAINER_STORAGE_STATE_PATH}"]
    if bridge:
        cmd += ["-e", "DOGGIES_STT_BRIDGE=stdio"]
    cmd += ["-e", f"DOGGIES_SESSION_TS={session_ts}"]
    # コンテナは capture 専用の前段（#1439）: LLM も Slack egress も持たない。
    # 以前は ``--no-advice`` フラグで渡していたが、この経路は
    # 無条件に capture 専用でフラグが情報を運んでいなかったため env sentinel へ畳んだ（#2073）。
    cmd += ["-e", f"{CAPTURE_ONLY_ENV}=1"]
    cmd += [
        image,
        join_url,
        "--dir",
        "/work",
        "--backend",
        backend_name,
        "--lang",
        language,
    ]
    if not bridge:
        cmd.append("--json")
    return cmd


async def _run_join_with_broker(
    docker_cmd: list[str],
    speech_bin: Path | None,
    container_name: str,
    *,
    project: Path,
    session_ts: str,
    join_url: str,
    backend_name: str,
    language: str,
    wire_out: TextIO | None = None,
) -> tuple[int, ShepherdBroadcast]:
    """capture コンテナ（+ doggies-speech）と host の broker を並走させる（#1439）。

    停止シグナル（Ctrl-C 等）では docker run クライアントを kill しない（それでは
    コンテナ本体が dockerd 側に残る）。代わりに名前指定で ``docker stop --time`` を
    発行し、コンテナ PID1 へ SIGTERM → 猶予内で会議退出 → 自走 exit させる。host は
    その exit を見届けてから終了する（"退出を確認してから終わらせる"）。
    2 回目のシグナルでのみ ``docker kill`` で強制終了する escape hatch を持つ。

    ``speech_bin=None``（会議中は録音だけ。#3185）では stdin に何も流れない。``language`` は ISO 639-1 で、
    ``doggies-speech`` へは ``to_bcp47`` で locale 化して渡す。戻り値は
    ``(コンテナ exit code, 参加中の送り手)``。会議後の処理も同じ送り手と、その会議の設定を使う（#3452）。
    """
    container = await asyncio.create_subprocess_exec(
        *docker_cmd,
        stdin=asyncio.subprocess.PIPE,
        # 録音経路では JSONL、旧 bridge 経路では PCM。通常ログは stderr に分離する。
        stdout=asyncio.subprocess.PIPE,
        # stderr は inherit: コンテナ内のログ・進捗がそのまま見える
    )
    speech = (
        await asyncio.create_subprocess_exec(
            str(speech_bin),
            "--stream",
            "--locale",
            to_bcp47(language),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        if speech_bin is not None
        else None
    )
    from doggies.services.subprocess_stderr import StderrTap

    speech_tap = StderrTap(speech, name="doggies-speech-bridge") if speech is not None else None
    log.info(
        "container=%s pid=%d, doggies-speech pid=%s",
        container_name,
        container.pid,
        speech.pid if speech is not None else "-（degraded）",
    )

    loop = asyncio.get_running_loop()
    sig_state = {"count": 0}

    def _on_signal() -> None:
        sig_state["count"] += 1
        if sig_state["count"] == 1:
            log.warning("停止要求を受信。Bot が会議から退出するのを待っています…（もう一度 Ctrl-C で強制終了）")
            # コンテナ PID1 へ SIGTERM（猶予 _LEAVE_GRACE 秒）。fire-and-forget。
            subprocess.Popen(  # noqa: S603
                ["docker", "stop", "--time", str(_LEAVE_GRACE), container_name],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        else:
            log.warning("強制終了します。")
            subprocess.Popen(  # noqa: S603
                ["docker", "kill", container_name],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

    installed = []
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError, ValueError):
            loop.add_signal_handler(sig, _on_signal)
            installed.append(sig)

    # コンテナ stdin へ書く行はすべてこの queue を通して直列化する（writer を 1 つに絞って
    # 行の混線を構造的に防ぐ）。maxsize で
    # pipe の backpressure を queue 越しに保つ（コンテナが読まなくなったら生産側が待つ）。
    outbound: "asyncio.Queue[str | None]" = asyncio.Queue(maxsize=_OUTBOUND_QUEUE_MAX)
    pumps = [asyncio.create_task(_pump_container_stdin(container, outbound))]
    if speech is not None:
        assert speech_tap is not None
        speech_tap.start()
        pumps.append(asyncio.create_task(_pump_pcm(container, speech, wire_out=wire_out)))
        pumps.append(asyncio.create_task(_pump_text(speech, outbound)))
    else:
        pumps.append(asyncio.create_task(_pump_audio_status(container, wire_out=wire_out)))

    broker = _HostJoinNotifier(
        project=project,
        session_ts=session_ts,
        join_url=join_url,
        backend_name=backend_name,
        language=language,
        wire_out=wire_out,
    )
    # 初投稿を「途中中断」に書き換える理由（#2201）。例外で抜けたときだけ finally で立つ。
    abandon_reason = ""
    try:
        await broker.start()
        rc = await container.wait()
    except BaseException as exc:
        from doggies.commands.shepherd.listen import abandon_reason_for

        abandon_reason = abandon_reason_for(exc)
        raise
    finally:
        for sig in installed:
            with contextlib.suppress(Exception):
                loop.remove_signal_handler(sig)
        # 会議終端。入室の観測を畳んでからポンプを終端する。
        await broker.stop()
        await _close_pumps(speech, outbound, pumps)
        if speech_tap is not None:
            await speech_tap.settle()
            await speech_tap.aclose()
        if abandon_reason:
            await broker.mark_abandoned(abandon_reason)
    _record_container_exit(container_name, rc)
    if rc != 0:
        # 1 回目の Ctrl-C（docker stop）で退出し切れば rc == 0 で、正常終了として post-meeting へ進む。
        # 非 0 は退出前の異常終了か 2 回目の Ctrl-C（docker kill）。どちらも議事録へ進まない（#2201）。
        await broker.mark_abandoned("container_exit")
    return rc, broker.broadcast


async def _close_pumps(
    speech: asyncio.subprocess.Process | None,
    outbound: "asyncio.Queue[str | None]",
    pumps: list[asyncio.Task],
) -> None:
    """会議終端でポンプを畳む（コンテナ exit 後）。"""
    # コンテナは既に exit 済みなので、転写行にはもう届け先が無い。doggies-speech を先に
    # 落としてから畳む（_pump_text が readline で猶予いっぱい待つのを避ける）。
    if speech is not None:
        with contextlib.suppress(ProcessLookupError):
            speech.kill()
        await speech.wait()
    # stdin writer の終端番兵。writer が既に落ちている（BrokenPipe）と誰も drain しないため、
    # 満杯の queue へ await すると下の猶予待ちに到達できない。落とせなければ cancel に委ねる。
    with contextlib.suppress(asyncio.QueueFull):
        outbound.put_nowait(None)
    # 猶予は 3 つのポンプで共有する（直列に張ると最悪 3 倍待たされ、post-meeting の開始が遅れる）。
    _done, pending = await asyncio.wait(pumps, timeout=_LEAVE_GRACE)
    for task in pending:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task


def _record_container_exit(container_name: str, exit_code: int) -> None:
    """capture コンテナの exit code を host の RunLog へ残す（#2201）。RunLog が無ければ no-op。"""
    runlog = current_runlog()
    if runlog is not None:
        runlog.event_sync(
            "container_exited",
            stage="join",
            level="info" if exit_code == 0 else "error",
            container=container_name,
            exit_code=exit_code,
        )


async def _pump_container_stdin(container: asyncio.subprocess.Process, outbound: "asyncio.Queue[str | None]") -> None:
    """queue の行を container stdin へ直列に書く唯一の writer（#1439）。``None`` が終端番兵。"""
    assert container.stdin is not None
    try:
        while True:
            line = await outbound.get()
            if line is None:
                break
            container.stdin.write(line.encode("utf-8"))
            await container.stdin.drain()
    except (BrokenPipeError, ConnectionResetError):
        log.warning("bridge: container stdin closed")
    finally:
        with contextlib.suppress(Exception):
            container.stdin.close()


async def _pump_audio_status(container: asyncio.subprocess.Process, *, wire_out: TextIO | None = None) -> None:
    """録音側の音声状態だけを host に渡す。終端・入室などのイベントは host が所有する。"""
    assert container.stdout is not None
    while line := await container.stdout.readline():
        try:
            record = json.loads(line)
        except (ValueError, UnicodeError):
            log.warning("container: JSONL でない行を破棄しました")
            continue
        if not isinstance(record, dict) or record.get("event") != "audio_input_status":
            continue
        payload = record.get("payload")
        if (
            not isinstance(payload, dict)
            or payload.get("source") != "meeting"
            or payload.get("state") not in ("active", "silent", "failed")
        ):
            log.warning("container: 不正な audio_input_status を破棄しました")
            continue
        # 他の payload フィールドは転送しない。peak は古い image では無くてもよい。
        status = {"source": "meeting", "state": payload["state"]}
        peak = payload.get("peak")
        if isinstance(peak, (int, float)) and not isinstance(peak, bool) and math.isfinite(peak) and peak >= 0:
            status["peak"] = peak
        wire_emit(wire_out, "audio_input_status", status)
        if (runlog := current_runlog()) is not None:
            runlog.event_sync("audio_input_status", stage="join", **status)


async def _pump_pcm(
    container: asyncio.subprocess.Process, speech: asyncio.subprocess.Process, *, wire_out: TextIO | None = None
) -> None:
    """container stdout (PCM) → doggies-speech stdin。EOF で speech を flush させる。"""
    assert container.stdout is not None and speech.stdin is not None
    last_status_at = 0.0
    try:
        while True:
            chunk = await container.stdout.read(_PCM_CHUNK)
            if not chunk:
                break
            now = time.monotonic()
            if now - last_status_at >= 1:
                samples = memoryview(chunk[: len(chunk) & ~1]).cast("h")
                state = "active" if any(abs(value) >= 65 for value in samples[::16]) else "silent"
                wire_emit(wire_out, "audio_input_status", {"source": "meeting", "state": state})
                runlog = current_runlog()
                if runlog is not None:
                    runlog.event_sync("audio_input_status", stage="join", source="meeting", state=state)
                last_status_at = now
            speech.stdin.write(chunk)
            await speech.stdin.drain()
    except (BrokenPipeError, ConnectionResetError):
        log.warning("bridge: doggies-speech pipe closed")
    finally:
        with contextlib.suppress(Exception):
            speech.stdin.close()


async def _pump_text(speech: asyncio.subprocess.Process, outbound: "asyncio.Queue[str | None]") -> None:
    """doggies-speech stdout (転写行) → container stdin の queue。プレフィックスを付けない（後方互換）。"""
    assert speech.stdout is not None
    while True:
        line = await speech.stdout.readline()
        if not line:
            break
        await outbound.put(line.decode("utf-8", errors="replace"))


def _observe_join_confirmed(session_dir: Path) -> str | None:
    """host が入室確定を観測したら、その根拠（``"sentinel"`` / ``"transcript"``）を返す（#2201）。

    コンテナが置く入室確定ファイル（``listen_ipc.JOIN_CONFIRMED_FILENAME``）が正本。``transcript.txt`` が
    非空であることも根拠に数えるのは、入室確定ファイルを書かない古い meeting image で動かしたときに
    Slack スレッドが会議中ずっと開かない事故を避けるため（文字起こしは入室後にしか生まれない）。
    まだ観測できなければ ``None``。
    """
    from doggies.commands.shepherd.listen_ipc import JOIN_CONFIRMED_FILENAME

    if (session_dir / JOIN_CONFIRMED_FILENAME).exists():
        return "sentinel"
    try:
        return "transcript" if (session_dir / "transcript.txt").stat().st_size > 0 else None
    except OSError:
        return None


class _HostJoinNotifier:
    """capture コンテナに並走する host 側の broker（#1439）。

    責務は 2 つだけ:

    1. **Slack スレッドの開設**（host が唯一の egress 主体。コンテナは Slack を持たない）。初投稿は
       listen / Teams と同じく **コマンド実行直後**に出す（「誰かが起動した」の周知。#2201）。入室の成否は
       コンテナが session ディレクトリに置くファイル（``_observe_join_confirmed``）で観測し、入れないまま
       終わったら初投稿を「会議に入れませんでした」へ書き換える
    2. **送り手の受け渡し**（``broadcast``。会議後の処理が同じ送り手と会議の設定で、参加中に開いたスレッドへ
       投稿する。1 会議 1 送り手。#3452）

    会議中の助言は #3185 で無くなったので、LLM の worker は起動しない（コンテナ参加はバックヤード
    チャットにも対応していない。``cli.join`` が ``chat_available{false}`` を出す）。会議チャットへの投稿
    （入室の同意・無音退出の予告）はコンテナ内のブラウザが自分で行うので、ここは関わらない。
    """

    def __init__(
        self,
        *,
        project: Path,
        session_ts: str,
        join_url: str,
        backend_name: str,
        language: str,
        wire_out: TextIO | None = None,
    ) -> None:
        self._project = project
        self._session_ts = session_ts
        self._join_url = join_url
        self._backend_name = backend_name
        self._language = language
        self._wire_out = wire_out
        self._broadcast: ShepherdBroadcast | None = None
        self._stop = asyncio.Event()
        self._join_watch_task: asyncio.Task | None = None
        self._join_confirmed = False

    @property
    def broadcast(self) -> ShepherdBroadcast:
        """``start()`` で組み立てた送り手。会議後の処理もこれを使う（#3452）。

        通知先は会議の始めに決めたものを会議後まで使い、初投稿の書き換えを 1 回に限る印も共有する。
        送り手と通知先はイベントループに結びついた状態を持たないので、会議後の別の ``asyncio.run`` でも使える。
        """
        assert self._broadcast is not None, "start() の前に読まれた"
        return self._broadcast

    async def start(self) -> None:
        from doggies.commands.shepherd import listen as L
        from doggies.commands.shepherd.broadcast import ShepherdBroadcast
        from doggies.domain.shepherd.events import SessionStarted

        plan = L.resolve_notification_plan(self._project)
        for notice in plan.notices:  # 旧設定を引き継ぐ connector が無い等（#2495）
            log.warning("%s", notice)
        channel = plan.notifications
        config = ListenSessionConfig(
            abs_dir=self._project,
            session_ts=self._session_ts,
            agent="shepherd",
            slack_enabled=channel is not None,
            backend_name=self._backend_name,
            join_url=self._join_url,
            language=self._language,
        )
        # 会議チャットへの投稿口は持たない（post_chat=None）。投稿はコンテナ内のブラウザが行う。
        self._broadcast = ShepherdBroadcast(channel=channel, config=config)
        # 初投稿はコマンド実行直後に出す（「誰かが shepherd を起動した」の周知。#2201）。入室したかどうかは
        # 下の watcher が観測し、入れないまま終わったら stop() が初投稿をフィードバックへ書き換える。
        await self._emit(
            SessionStarted(
                project_name=self._project.name,
                session_ts=self._session_ts,
            )
        )
        session_dir = self._project / SESSIONS_DIR / self._session_ts
        self._join_watch_task = asyncio.create_task(self._watch_join_confirmed(session_dir))

    async def _watch_join_confirmed(self, session_dir: Path, *, poll_s: float = 0.5) -> None:
        """コンテナの入室確定を polling して観測する（#2201）。

        観測は開設のゲートではない（初投稿は起動直後に出る）。**入室できたかどうか**を host が知る唯一の
        手段で、入れないまま終わった run の初投稿を「会議に入れませんでした」へ書き換える判断と、RunLog の
        ``container_join_confirmed`` に使う。``stop`` 後にもう 1 度だけ見るのは、入室直後にコンテナが
        終わった run を取りこぼさないため。
        """
        while True:
            stopping = self._stop.is_set()
            signal_name = _observe_join_confirmed(session_dir)
            if signal_name is not None:
                await self._on_join_confirmed(signal_name)
                return
            if stopping:
                return
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=poll_s)

    async def _emit(self, event) -> None:
        """host が受けた event を broadcast（Slack / meeting chat）と wire（desktop）の両方へ流す（#2203）。

        wire へ流すのは **host が実際に受ける event だけ**（転写はコンテナ内にしか無い）。envelope 名は
        Teams host join と共有する（``event_handlers._WIRE_HANDLERS``）ので、desktop 側に経路ごとの分岐は要らない。
        """
        assert self._broadcast is not None
        emit_wire_event(event, self._wire_out)
        await self._broadcast.handle(event)

    async def _on_join_confirmed(self, signal_name: str) -> None:
        from doggies.commands.shepherd.broadcast import meeting_platform
        from doggies.domain.shepherd.events import BotJoined

        assert self._broadcast is not None
        self._join_confirmed = True
        runlog = current_runlog()
        if runlog is not None:
            runlog.event_sync("container_join_confirmed", stage="join", signal=signal_name)
        # 入室確定は desktop の表示にだけ出す（Slack 側の見え方は変えない。#2203 意思決定 3）。
        emit_wire_event(BotJoined(provider=meeting_platform(self._join_url)), self._wire_out)

    async def stop(self) -> None:
        """入室の監視を畳む。入室確定を観測しないまま終わった run は、初投稿を「会議に入れませんでした」へ
        書き換え、スレッドにも理由を残す（#2201）。
        """
        from doggies.commands.shepherd import listen as L
        from doggies.domain.shepherd.events import AudioSourceFailed

        self._stop.set()
        if self._join_watch_task is not None:
            await self._join_watch_task
        if self._broadcast is None:
            return
        if not self._join_confirmed:
            failure = "コンテナが入室を確定しないまま終了しました"
            log.warning("会議に入室できないまま終了しました: %s", failure)
            emit_wire_event(AudioSourceFailed(error=failure), self._wire_out)
            await self._broadcast.on_audio_source_failed(failure)
            await L.bounded_rewrite(self._broadcast.mark_join_failed("join_not_confirmed", detail=failure))
        if summary := self._broadcast.failure_summary():
            log.warning("通知先への投稿に失敗した項目があります:\n%s", summary)

    async def mark_abandoned(self, reason: str) -> None:
        """途中で終わった run の初投稿を書き換える（#2201）。listen と同じ 10 秒上限で、失敗しても例外を出さない。

        入室できずに終わった run は ``stop()`` が先に「会議に入れませんでした」へ書き換えているので、
        ここは ``already_marked`` の skip として RunLog に残るだけになる（書き換えは 1 run 1 回）。
        """
        from doggies.commands.shepherd import listen as L

        if self._broadcast is not None:
            await L._mark_abandoned_bounded(self._broadcast, reason)
