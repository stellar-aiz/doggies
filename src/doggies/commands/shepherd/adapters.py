"""``domain/shepherd/`` の port 具体実装 (CLI 版)。

## CliShepherdRuntime: 実行コンテキストの集約
外向きの単一インターフェース。domain の session コードはこれだけを受け取る。内部の
Strategy 組み合わせ（AudioSource / LLM / Slack / Transcript）を隠蔽し accessor のみ公開。

## 音声パイプライン（build_audio_source）

4 Strategy が直交する: MeetingJoiner(--join) × AudioCapture(音源) × STTEngine(--stt)
→ AudioSource。--join なしは LocalMicSource、--join ありは AudioPipeline（macOS は
WebRTCBrowserCapture、Linux は PulseAudioCapture + joiner）。AudioPipeline は稼働中の
engine が ``SttEngineDied`` で死んでも browser/join は維持したまま ``FasterWhisperEngine``
へ 1 回だけホットスワップして継続する（``AudioPipeline._run_engine_with_fallback``、#1271）。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from doggies.commands.shepherd.browser import (
    WebRTCBrowserCapture,
    resolve_meeting_joiner,
)
from doggies.commands.shepherd.backends import (  # noqa: F401  re-export: listen.py / tests が adapters 経由で参照
    _ShepherdStageContext,
    build_chat_backend,
    build_meeting_diagram_backend,
    build_post_meeting_backend,
    build_pre_meeting_backend,
)
from doggies.commands.shepherd.bot_name import container_display_name, host_display_name
from doggies.commands.shepherd.capture import PulseAudioCapture
from doggies.commands.shepherd.pcm_capture import peak_level
from doggies.commands.shepherd.stop_log import timed_close
from doggies.services.project_memory import discovery
from doggies.commands.shepherd.prompt_context import read_charter_context, recent_minutes_titles
from doggies.domain.common.ports import TurnResult
from doggies.domain.shepherd.events import (
    AudioLiveFailed,
    AudioCaptureStarted,
    BotJoinFailed,
    BotJoined,
    BotJoining,
    ShepherdEvent,
)
from doggies.domain.shepherd.ports import (  # noqa: F401
    AudioCapture,
    AudioSource,
    MeetingJoiner,
    SttEngineDied,
    STTEngine,
)
from doggies.domain.shepherd.types import DEFAULT_LANGUAGE, ListenSessionConfig
from doggies.domain.shepherd.prompts import (
    chat_prompt,
    meeting_diagram_prompt,
    post_meeting_minutes_prompt,
    post_meeting_minutes_repair_prompt,
    pre_meeting_prompt,
    pre_meeting_repair_prompt,
)
from doggies.commands.shepherd.engines import (
    CAPTURE_ONLY_ENV,  # noqa: F401  re-export: container.py / tests が adapters 経由で参照（#2073）
    DEFAULT_FASTER_WHISPER_MODEL,  # noqa: F401  re-export: docker/Dockerfile が adapters 経由で参照
    STT_BRIDGE_ENV,  # noqa: F401  re-export: tests が adapters 経由で参照
    FasterWhisperEngine,
    _AUDIO_EOS,
    claim_stdio_bridge,  # noqa: F401  re-export: cli.py が adapters 経由で参照
    capture_only_requested,  # noqa: F401  re-export: cli.py が adapters 経由で参照（#2073）
    stdio_bridge_requested,  # noqa: F401  re-export: cli.py が adapters 経由で参照
)
from doggies.services import systap, whisper
from doggies.services.runlog import current_runlog
from doggies.commands.shepherd.audio_recording import FloatWavWriter as _WavWriter, finish_capture_metadata
from doggies.domain.common.ports import StageBackend
from doggies.services.llm import TurnTransportError

if TYPE_CHECKING:
    from doggies.domain.shepherd.telemetry import ShepherdTelemetry

log = logging.getLogger(__name__)

# one-shot stage（post-meeting）の transport 断に対する総試行回数（初回 + 再送 1 回）。#1700。
# 2 で止めるのは、これが「一過性の断を吸収する」ための retry だから。継続的な障害は回数で
# 押し切れない — model 非互換（#1746）はそもそも transport に分類されず即座に呼び元へ返り、
# CA 欠落（#1745）は transport の綴りで届くので 1 回だけ無駄に再送する（TLS 確立前なので課金は
# 発生しない）。3 回目以降を足しても、これらは同じ結果を買い直すだけである。
_ONESHOT_MAX_ATTEMPTS = 2


async def _wait_task_shielded(task: asyncio.Future) -> None:
    """自分がキャンセルされても ``task`` の完了まで待ち切る（退出等の後始末用、#556）。"""
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            if task.done():
                return


async def _drain_on_stop(completion: asyncio.Future, stop: asyncio.Event, *, recording: bool) -> None:
    """キャンセルを producer の停止要求に変え、末尾の保存まで待つ。"""
    if not recording:
        await completion
        return
    try:
        await asyncio.shield(completion)
    except asyncio.CancelledError:
        stop.set()
        await _wait_task_shielded(completion)
        completion.result()
        raise


def _set_event(ev: asyncio.Event | None) -> None:
    """``ev`` が未 set なら set する（None 安全）。"""
    if ev is not None and not ev.is_set():
        ev.set()


async def _pump_audio(
    src: asyncio.Queue[bytes],
    dst: asyncio.Queue[bytes],
    on_audio: Callable[[float], None],
) -> None:
    """``src`` → ``dst`` 中継。チャンク到来ごとに最大振幅を添えて ``on_audio`` を呼ぶ（idle activity pulse
    #651。振幅は「届いているが信号が無い」の観測、#3104）。終端番兵 ``_AUDIO_EOS`` は pulse せず流して終了する。"""
    while True:
        chunk = await src.get()
        if chunk is not _AUDIO_EOS:
            on_audio(peak_level(chunk))
        await dst.put(chunk)
        if chunk is _AUDIO_EOS:
            return


# engine 死の traceback を ``detail`` へ畳むときに残すフレーム数 (#2240)。深い方から数える。
# 4 では ``subprocess.py`` の内部フレームだけで埋まり「どこから呼ばれたか」が落ちるため 6。
_TRACEBACK_TAIL_FRAMES = 6


def _format_traceback_tail(exc: BaseException) -> str | None:
    """元例外の traceback 末尾を 1 行に畳む (#2240)。

    `ValueError: bad value(s) in fds_to_keep` のように**どの ``Popen`` が投げたのかでしか
    切り分けられない** 例外があり、型名とメッセージ（#887）だけでは 2 回の実機再現でも起動元が
    分からなかった。深い方（raise 地点）から呼び出し元へ向かって ``pkg/file.py:lineno 関数名``
    を並べ、RunLog の 1 行から起動元を確定できるようにする。

    ファイル名は末尾 2 要素だけにする（``faster_whisper/vad.py`` のようにどの依存かは残しつつ、
    site-packages の絶対パスで 1 行を埋めない）。traceback を持たない例外は ``None``。
    """
    tail = traceback.extract_tb(exc.__traceback__)[-_TRACEBACK_TAIL_FRAMES:]
    if not tail:
        return None
    return " <- ".join(f"{'/'.join(Path(f.filename).parts[-2:])}:{f.lineno} {f.name}" for f in reversed(tail))


# ---------------------------------------------------------------------------
# AudioPipeline: AudioCapture × STTEngine → AudioSource
# ---------------------------------------------------------------------------


class AudioPipeline:
    """MeetingJoiner(optional) × AudioCapture × STTEngine → AudioSource。

    3 Strategy を合成して AudioSource protocol を満たす。joiner は参加維持のみ、
    capture が bytes を流し、engine が str に変換する。

    ``engine`` が実行中に ``SttEngineDied`` で死んだ場合、browser/join（capture/joiner）
    は維持したまま ``FasterWhisperEngine`` へ 1 回だけホットスワップして継続する
    （``_run_engine_with_fallback`` 参照、#1271）。
    """

    def __init__(
        self,
        capture: AudioCapture,
        engine: STTEngine,
        joiner: MeetingJoiner | None = None,
        record_path: Path | None = None,
        language: str = DEFAULT_LANGUAGE,
        on_live_failure: Callable[[], None] | None = None,
    ) -> None:
        self._capture = capture
        self._engine = engine
        self._joiner = joiner
        self._record_path = record_path
        self._language = language
        self._on_live_failure = on_live_failure
        self._stt_fallback_used = False  # 1 セッション 1 回までのクラッシュループ防止 (#1271)
        self._joined = False  # joiner の on_joined 到達 (#2241)
        self._ready_event: asyncio.Event | None = None  # WebRTC 経路の参加確定 (#2241)
        self.readable_recording = False
        self.committed_frames = 0

    async def post_chat(self, text: str, html: str | None = None) -> None:
        """Meeting Chat へテキストを投稿する。page を持つ Strategy に委譲する。

        - joiner あり (PULSE_SINK 経路): TeamsSession / ZoomSession の post_chat へ
        - joiner なし (WebRTC 経路): WebRTCBrowserCapture の post_chat へ
        """
        target = self._joiner if self._joiner is not None else self._capture
        post = getattr(target, "post_chat", None)
        if post is None:
            log.warning("AudioPipeline: post_chat skipped (%s does not support it)", type(target).__name__)
            return
        await post(text, html)

    async def stream(
        self,
        queue: asyncio.Queue[str],
        ready_event: asyncio.Event | None = None,
        on_audio: Callable[[float], None] | None = None,
    ) -> None:
        audio: asyncio.Queue[bytes] = asyncio.Queue(maxsize=256)
        stop = asyncio.Event()

        # liveness の ready は「会議参加確定」。joiner ありの経路（PulseAudio）は joiner の
        # on_joined で、joiner なしの経路（WebRTC）は capture が _join_page 後に set する。
        # いずれも「最初の音声チャンク」では set しない (#651)。
        # 参加確定の到達有無は engine 死の分類に要る (#2241)。_run_engine から読めるよう
        # インスタンスに置く（AudioPipeline は 1 セッション 1 インスタンス）。
        self._ready_event = ready_event

        def _mark_ready() -> None:
            self._joined = True
            _set_event(ready_event)

        capture_ready = None if self._joiner is not None else ready_event

        # on_audio（idle の activity pulse）は capture 出力を pump で中継しチャンクごとに呼ぶ。leaf capture は触らない。
        capture_out: asyncio.Queue[bytes] = asyncio.Queue(maxsize=256) if on_audio is not None else audio

        async def run_capture() -> None:
            try:
                await self._capture.stream(capture_out, stop, ready_event=capture_ready)
            finally:
                await capture_out.put(_AUDIO_EOS)

        # joiner 失敗（JoinFailed 等）は capture/consumer を解いて呼び元へ伝播させる。
        # WebRTC 経路では capture（_join_page）が直接送出するため本ラッパは不要。
        joiner_exc: list[BaseException] = []

        async def run_joiner() -> None:
            try:
                await self._joiner.join(stop, on_joined=_mark_ready)  # type: ignore[union-attr]
            except BaseException as e:  # noqa: BLE001 — reason を握って stop で解放し finally で再送出
                joiner_exc.append(e)
                stop.set()

        rec = self._record_path
        consumer = (
            self._stream_with_recording(audio, queue, stop)
            if rec
            else self._run_engine_with_fallback(audio, queue, stop)
        )
        # joiner は gather の子にしない。gather はキャンセル時に子の finally（会議退出）
        # 完了を待たず即 done になり退出が打ち切られるため (#556)。独立タスクにして
        # finally で stop を立て「正常終了」を促し、退出完了まで待ち切る。
        joiner_task = asyncio.create_task(run_joiner()) if self._joiner else None
        children = [asyncio.create_task(run_capture()), asyncio.create_task(consumer)]
        if on_audio is not None:
            children.append(asyncio.create_task(_pump_audio(capture_out, audio, on_audio)))
        completion = asyncio.gather(*children)
        try:
            await _drain_on_stop(completion, stop, recording=bool(rec))
        finally:
            stop.set()  # 正常 / キャンセルどちらでも joiner に会議退出を促す
            if joiner_task is not None:
                await _wait_task_shielded(joiner_task)  # 退出（join の finally）を完走させる
            for t in children:
                if not t.done():
                    t.cancel()
            await asyncio.gather(*children, return_exceptions=True)
            finish_capture_metadata(self._record_path, self._capture, completion)
            # join 失敗を握っていれば teardown 後に再送出し、session の liveness ゲートへ届ける。
            if joiner_exc:
                raise joiner_exc[0]

    def _join_reached(self) -> bool:
        """会議参加が確定済みか (#2241)。

        engine と capture（join の Playwright 起動を含む）は同じ ``gather`` の子として同時に
        走り出すため、engine は join click の**前**にも死ぬ。この bool を ``SttEngineDied`` に
        載せることで、domain は RunLog（``join_phase``）を読み返さずに「join 未着手の死」と
        「入室後の死」を分けて記録できる（依存方向を保つ）。

        joiner あり経路（PulseAudio）は joiner の ``on_joined`` が ``_joined`` を立て、joiner
        なし経路（WebRTC）は capture 自身が ``ready_event`` を set するため、両方を見る。
        """
        return self._joined or (self._ready_event is not None and self._ready_event.is_set())

    async def _run_engine(
        self,
        audio: asyncio.Queue[bytes],
        text: asyncio.Queue[str],
        stop: asyncio.Event,
    ) -> None:
        """``engine.transcribe`` を包み、STT 由来の失敗を ``SttEngineDied`` として印付ける (#1097)。

        STT engine の死は browser/join と独立の障害で、入室（join click）成功後にも起こる。
        capture（browser/join）例外と型で区別できないと、domain の ``_classify_capture_failure``
        が phase 不明の transient と誤認して join click を再発行する retry (#689) に載せ、
        2 匹目が入室してしまう。engine 由来の例外だけをここで ``SttEngineDied`` に包む
        （``CancelledError`` は ``Exception`` 非派生なので teardown のキャンセルはそのまま通す）。
        """
        try:
            await self._engine.transcribe(audio, text, stop)
        except Exception as e:  # noqa: BLE001 — engine 死を型で標し retry 規律へ渡す
            # engine（例: SpeechAnalyzerEngine._record_death）が stderr 要約を動的属性
            # （e.stderr_summary）で運んでいれば lift する。持たない engine / 例外型は
            # None のまま透過する (#1267)。
            raise SttEngineDied(
                e,
                stderr_summary=getattr(e, "stderr_summary", None),
                join_reached=self._join_reached(),
                traceback_tail=_format_traceback_tail(e),
            ) from e

    async def _run_engine_with_fallback(
        self,
        audio: asyncio.Queue[bytes],
        text: asyncio.Queue[str],
        stop: asyncio.Event,
    ) -> None:
        """``_run_engine`` を実行し、``SttEngineDied`` を 1 セッション 1 回だけ
        ``FasterWhisperEngine`` へのホットスワップで救済して継続する (#1271)。

        browser/join（capture/joiner）は ``stream()`` 側の独立タスクとして生き続けており、
        ここで差し替えるのは engine だけ。同じ ``audio`` キュー（録音経路では ``tee()`` が
        供給し続ける ``engine_queue``）へ新しい engine を繋ぎ直すだけなので、join の
        re-click（幽霊 Bot 二重入室）は起きない。

        フォールバックを行わない場合（teardown 中に死んだ / 既に 1 回使い切った /
        死んだ engine が既に ``FasterWhisperEngine`` 自身でこれ以上の救済先が無い）は、
        従来通り ``SttEngineDied`` をそのまま送出し、``_classify_capture_failure`` の
        non-retryable 終端（#1097）へ委ねる。#1097 の分類ロジック自体は無変更。
        """
        try:
            await self._run_engine(audio, text, stop)
        except SttEngineDied as e:
            if stop.is_set() or self._stt_fallback_used or isinstance(self._engine, FasterWhisperEngine):
                raise
            self._stt_fallback_used = True
            dead_engine = type(self._engine).__name__
            self._engine = FasterWhisperEngine(language=self._language)
            log.warning("STT engine died (%s); falling back to FasterWhisperEngine (#1271)", dead_engine)
            runlog = current_runlog()
            if runlog is not None:
                runlog.event_sync(
                    "stt_engine_fallback",
                    stage="listen",
                    level="warn",
                    from_engine=dead_engine,
                    to_engine="FasterWhisperEngine",
                    cause=str(e),
                )
                # summary.json は累積マージ (RunLog.write_summary) なので、ここで立てておけば
                # セッション終了時の telemetry.flush() 上書き後も残り続け、追跡可能になる。
                runlog.write_summary(stt_engine_fallback=True)
            await self._run_engine(audio, text, stop)

    async def _stream_with_recording(
        self,
        audio: asyncio.Queue[bytes],
        text: asyncio.Queue[str],
        stop: asyncio.Event,
    ) -> None:
        """音声保存と STT を独立に並行動作させる。チャンク到着ごとに即ディスク書き込み、
        STT は別キューで並行、どちらが失敗しても finally で WAV を確実に close する。
        """
        from doggies.commands.shepherd.live_audio import LatestAudioQueue

        engine_queue = LatestAudioQueue()
        assert self._record_path is not None
        wav_writer = (
            _WavWriter(self._record_path, readable=True) if self.readable_recording else _WavWriter(self._record_path)
        )

        async def recognize() -> None:
            try:
                await self._run_engine_with_fallback(engine_queue, text, stop)
            except Exception as exc:
                # ライブ STT の死で原音の producer / writer をキャンセルしない。
                if self._on_live_failure is not None:
                    self._on_live_failure()
                runlog = current_runlog()
                if runlog is not None:
                    runlog.event_sync(
                        "audio_live_failed",
                        stage="listen",
                        level="error",
                        error_type=type(exc).__name__,
                    )

        engine_task = asyncio.create_task(recognize())
        try:
            while True:
                chunk = await audio.get()
                if chunk == _AUDIO_EOS:
                    engine_queue.put_nowait(chunk)
                    break
                # ディスク処理で event loop を止めない。ライブ STT の空きは待たない。
                write_task = asyncio.create_task(asyncio.to_thread(wav_writer.write, chunk))
                await _wait_task_shielded(write_task)
                write_task.result()
                if self.readable_recording:
                    self.committed_frames = wav_writer.committed_frames
                engine_queue.put_nowait(chunk)
        finally:
            try:
                close_task = asyncio.create_task(asyncio.to_thread(wav_writer.close))
                await _wait_task_shielded(close_task)
                close_task.result()
            finally:
                # 原音の確定後、速報の未処理を待たずに畳む。
                engine_task.cancel()
                await asyncio.gather(engine_task, return_exceptions=True)
            runlog = current_runlog()
            if runlog is not None:
                runlog.event_sync(
                    "audio_live_skipped",
                    stage="listen",
                    skipped_seconds=engine_queue.skipped_bytes / (48_000 * 4),
                    pending_seconds=engine_queue.buffered_bytes / (48_000 * 4),
                )


# ---------------------------------------------------------------------------
# 音声ファイル保存ヘルパ
# ---------------------------------------------------------------------------


async def _record_local_audio(wav_path: Path, stop: asyncio.Event) -> None:
    """sounddevice でマイクを 16kHz/mono/int16 で録音し WAV に保存する。

    listen モード（--join なし）専用。
    join モードは AudioPipeline の tee で録音するためこの関数は使わない。
    """
    try:
        import sounddevice as sd  # type: ignore[import-not-found]
    except ImportError:
        log.debug("sounddevice not available, skipping local audio recording")
        return

    from doggies.commands.shepherd.audio_recording import PCMRecorder

    recorder = PCMRecorder(wav_path)
    statuses: set[str] = set()

    def callback(indata, frames, time_info, status) -> None:
        if status:
            statuses.add(str(status))
        recorder.submit(bytes(indata))

    try:
        with sd.RawInputStream(
            samplerate=16_000,
            channels=1,
            dtype="int16",
            blocksize=1600,
            callback=callback,
        ):
            await stop.wait()
    finally:
        # RawInputStream の退出で producer を止めてから、受理済みの末尾を保存。
        # キャンセル時も worker がファイルを閉じるまで待つ。
        close_task = asyncio.create_task(asyncio.to_thread(recorder.close))
        try:
            await _wait_task_shielded(close_task)
            close_task.result()
        finally:
            runlog = current_runlog()
            if runlog is not None:
                complete = not close_task.cancelled() and close_task.exception() is None and not statuses
                runlog.event_sync(
                    "audio_wav_saved" if complete else "audio_recording_incomplete",
                    stage="listen",
                    level="info" if complete else "error",
                    path=str(wav_path),
                    duration_sec=recorder.frames_written / 16_000,
                    frames_received=recorder.frames_received,
                    frames_written=recorder.frames_written,
                    capture_statuses=sorted(statuses),
                    error_type=(type(close_task.exception()).__name__ if close_task.exception() else None),
                )


# ---------------------------------------------------------------------------
# LocalMicSource / SystapSource: モノリシック AudioSource 実装
# (whisper-stream / doggies-systap subprocess が capture + STT を内包する)
# ---------------------------------------------------------------------------


class LocalMicSource:
    """AudioSource 実装: ローカルマイク。

    stt_backend に応じて whisper-stream subprocess または doggies-systap
    (--stt=native) を起動する。subprocess が capture + STT を内包するため
    AudioPipeline を介さず AudioSource を直接実装する。
    """

    def __init__(self, stt_backend: str = "whisper", language: str = DEFAULT_LANGUAGE) -> None:
        self._stt_backend = stt_backend
        self._language = language

    async def stream(
        self,
        queue: asyncio.Queue[str],
        ready_event: asyncio.Event | None = None,
        on_audio: Callable[[float], None] | None = None,
    ) -> None:
        # listen モードは idle 自動退出の対象外なので on_audio は消費しない (#651)。
        if self._stt_backend == "native":
            await systap.stream(
                queue, ready_event=ready_event, stt_backend="native", source="mic", language=self._language
            )
        else:
            await whisper.stream(queue, ready_event=ready_event, language=self._language)


class SystapSource:
    """AudioSource 実装: doggies-systap subprocess（システム音声キャプチャ）。

    macOS ScreenCaptureKit 経由でスピーカー出力を取得する。
    stt_backend を Swift binary にそのまま pass-through する。
    """

    def __init__(self, stt_backend: str = "whisper", language: str = DEFAULT_LANGUAGE) -> None:
        self._stt_backend = stt_backend
        self._language = language

    async def stream(
        self,
        queue: asyncio.Queue[str],
        ready_event: asyncio.Event | None = None,
    ) -> None:
        await systap.stream(
            queue,
            ready_event=ready_event,
            stt_backend=self._stt_backend,
            source="system",
            language=self._language,
        )


# ---------------------------------------------------------------------------
# JoinWithSystapSource: MeetingJoiner × SystapSource の合成
# ---------------------------------------------------------------------------


class JoinWithSystapSource:
    """ブラウザBot参加 + doggies-systap によるシステム音声キャプチャ。

    --join + --stt=native/whisper 用。AudioPipeline を介さず AudioSource を直接実装する。

    macOS ScreenCaptureKit はプロセス単位で音声をキャプチャできる。
    ブラウザが会議音声をシステムに出力すると、doggies-systap が拾う。
    MeetingJoiner と SystapSource は完全に独立して並行動作する。

        TeamsSession.join(stop) ─────┐
                                     ├── stream(text)
        SystapSource.stream(text) ───┘

    events が渡されたとき発火するイベント:
        BotJoining         → ブラウザが参加を開始
        BotJoined          → 参加成功
        BotJoinFailed      → 参加失敗（エラー内容付き）
        AudioCaptureStarted → systap が最初のチャンクを受信
    """

    def __init__(
        self,
        joiner: MeetingJoiner,
        stt_backend: str,
        *,
        join_url: str = "",
        events: asyncio.Queue[ShepherdEvent] | None = None,
    ) -> None:
        self._joiner = joiner
        self._systap = SystapSource(stt_backend=stt_backend)
        self._stt_backend = stt_backend
        self._join_url = join_url
        self._events = events

    async def _emit(self, event: ShepherdEvent) -> None:
        if self._events is not None:
            await self._events.put(event)

    async def stream(
        self,
        text: asyncio.Queue[str],
        ready_event: asyncio.Event | None = None,
        on_audio: Callable[[float], None] | None = None,
    ) -> None:
        # NOTE: 本クラスは現状未使用。Protocol 準拠で on_audio を受けるが消費しない。利用
        # 復活時は AudioPipeline 同様 on_joined ゲート / idle activity を配線すること (#651)。
        stop = asyncio.Event()
        provider = "zoom" if "zoom.us" in self._join_url else "teams"

        async def run_joiner() -> None:
            await self._emit(BotJoining(url=self._join_url))
            try:
                await self._joiner.join(stop)
                await self._emit(BotJoined(provider=provider))
            except Exception as e:
                await self._emit(BotJoinFailed(error=str(e)))
                stop.set()

        async def run_systap() -> None:
            internal_ready = asyncio.Event()

            async def _on_ready() -> None:
                await internal_ready.wait()
                await self._emit(AudioCaptureStarted(source=f"systap-{self._stt_backend}"))
                if ready_event is not None:
                    ready_event.set()

            asyncio.create_task(_on_ready())
            try:
                await self._systap.stream(text, ready_event=internal_ready)
            finally:
                stop.set()
                if ready_event is not None and not ready_event.is_set():
                    ready_event.set()

        await asyncio.gather(run_joiner(), run_systap())


# ---------------------------------------------------------------------------
# build_audio_source: 公開ファクトリ
# ---------------------------------------------------------------------------


def build_audio_source(
    join_url: str | None,
    stt_backend: str | None,
    *,
    language: str = DEFAULT_LANGUAGE,
    events: asyncio.Queue[ShepherdEvent] | None = None,
    headless: bool = True,
    record_path: Path | None = None,
) -> AudioSource:
    """CLI フラグから AudioSource を組み立てて返す。

    会議中は録音だけを行い、文字起こしのエンジンを起動しない（#3185。文字起こしは会議後に録音全体から行う）。

    --join なし（``record_path`` あり）:
        ListenAudioSource — マイクと PC 音声の 2 原音を保存する
    --join なし（``record_path`` なし）:
        LocalMicSource(stt_backend)

    --join あり:
        AudioPipeline(WebRTCBrowserCapture, RecordingOnlyEngine)
        — WebRTC hook (CDP) で音声取得し、``record_path`` へ保存する
        — --use-null-audio-device により host の Audio interface を使わない
        — Linux (PULSE_SINK あり) は PulseAudioCapture を使う
    """
    from doggies.commands.shepherd.listen_audio import ListenAudioSource, RecordingOnlyEngine

    if not join_url and record_path is not None:
        return ListenAudioSource(record_path.parent, language=language, events=events)
    if not join_url:
        return LocalMicSource(stt_backend or "whisper", language=language)

    engine = RecordingOnlyEngine()
    on_live_failure = (lambda: events.put_nowait(AudioLiveFailed("meeting"))) if events else None
    if os.environ.get("PULSE_SINK"):
        # コンテナの中は利用者を知らないので、host が渡した参加者名だけを使う（#3665）。
        joiner = resolve_meeting_joiner(
            join_url, headless=headless, display_name=container_display_name(stage="listen")
        )
        return AudioPipeline(
            PulseAudioCapture(),
            engine,
            joiner=joiner,
            record_path=record_path,
            language=language,
            on_live_failure=on_live_failure,
        )
    return AudioPipeline(
        WebRTCBrowserCapture(join_url, headless=headless, display_name=host_display_name(join_url, stage="listen")),
        engine,
        record_path=record_path,
        language=language,
        on_live_failure=on_live_failure,
    )


class _FileTranscriptStore:
    """``TranscriptStore`` 実装: ``.doggies/sessions/YYYYMMDD-HHMMSS/transcript.txt``。"""

    def __init__(self, path: Path) -> None:
        self._path = path

    def append(self, line: str) -> None:
        with open(self._path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
        if self._path.name == "transcript.txt":
            with self._path.with_name("transcript.live.txt").open("a", encoding="utf-8") as live:
                live.write(line + "\n")

    def read_all(self) -> str:
        if not self._path.exists():
            return ""
        return self._path.read_text(encoding="utf-8")


def _minutes_repair_prompt_for(result: TurnResult) -> str | None:
    """minutes 応答が空（出力なし）なら repair prompt を返す（#1218）。空でなければ ``None``。

    判定は「応答が存在するか」の存在チェックに限定し、体裁・品質の検分はしない（品質は見ない
    方針。#1218 の実障害は thinking のみで応答本文ゼロ）。空なら書くものが無く議事録ファイルは
    確実に生まれないため、session を閉じる前にやり直させる。空でない応答は無検分で返し、書ける
    かどうかは従来どおり domain の ``_write_minutes_md``（#805）に委ねる。
    """
    if result.text.strip():
        return None
    runlog = current_runlog()
    if runlog is not None:
        runlog.event_sync("post_meeting_minutes_empty_response", stage="post_meeting", level="warn")
    return post_meeting_minutes_repair_prompt()


# ---------------------------------------------------------------------------
# Port 実装
# ---------------------------------------------------------------------------


class _CliAgentGateway:
    """``AgentGateway`` 実装。

    Listen flow (Live 内): ``pre_meeting`` / ``chat`` はそれぞれ専用の backend を自分で開き、
    ``aclose`` で閉じる（会議中 stage の persistent backend は #3185 で無くなった）。

    Post-meeting flow (Live 抜けた後): ``post_meeting_minutes`` / ``meeting_diagram`` は
    one-shot の backend を ``async with`` で開閉する（``SHEPHERD_POST_MEETING`` など）。
    """

    def __init__(
        self,
        cwd: Path,
        *,
        verbose: bool,
        telemetry: "ShepherdTelemetry | None" = None,
        backend_name: str = "claude",
    ) -> None:
        # 案 Y: agent_id は spec から自然に取れるので、constructor では受け取らない。
        self._cwd = cwd
        self._verbose = verbose
        self._telemetry = telemetry
        self._backend_name = backend_name
        self._pre_backend: StageBackend | None = None
        self._pre_backend_stack = contextlib.AsyncExitStack()
        # backyard chat 専用 backend（#1347）。最初の質問が来るまで開かない（質問ゼロなら
        # コストゼロ）。開いた後は run の終わりまで使い回し、chat 同士の会話は続く。
        self._chat_backend: StageBackend | None = None
        self._chat_backend_stack = contextlib.AsyncExitStack()

    async def _ensure_pre_backend(self) -> StageBackend:
        if self._pre_backend is None:
            self._pre_backend = await self._pre_backend_stack.enter_async_context(
                build_pre_meeting_backend(self._cwd, backend_name=self._backend_name)
            )
        return self._pre_backend

    async def _close_pre_backend(self) -> None:
        await self._pre_backend_stack.aclose()
        self._pre_backend = None

    async def _ensure_chat_backend(self) -> StageBackend:
        if self._chat_backend is None:
            self._chat_backend = await self._chat_backend_stack.enter_async_context(
                build_chat_backend(self._cwd, backend_name=self._backend_name)
            )
        return self._chat_backend

    async def aclose(self) -> None:
        """自分で開いた pre-meeting / chat の backend を閉じる。未 open なら no-op。"""
        await timed_close("pre_meeting", self._close_pre_backend())
        await timed_close("chat", self._chat_backend_stack.aclose())
        self._chat_backend = None

    async def pre_meeting(self) -> TurnResult:
        memory = discovery(self._cwd)
        backend = await self._ensure_pre_backend()
        result = await backend.turn("\n\n".join(filter(None, (memory, pre_meeting_prompt()))))
        if self._telemetry is not None:
            self._telemetry.record_turn("pre_meeting", result.metrics, new_session=True)
        return result

    async def pre_meeting_repair(self, invalid_response: str) -> TurnResult:
        # pre_meeting で読み込んだ文脈が同一セッションに残るため、別 backend を立てず repair を相乗りさせる（#906）。
        backend = await self._ensure_pre_backend()
        return await backend.turn(pre_meeting_repair_prompt(invalid_response))

    async def chat(self, question: str) -> TurnResult:
        # バックヤードチャット（#1353）: chat 専用の session で自由文で答える（#1347）。
        # pre-meeting backend をここで閉じるのは、chat が最初の「会議が始まった」合図だから。
        # ここで閉じないと重い pre backend が会議の間ずっと開いたままになる。
        await self._close_pre_backend()
        memory = discovery(self._cwd)
        backend = await self._ensure_chat_backend()
        result = await backend.turn("\n\n".join(filter(None, (memory, chat_prompt(question)))))
        if self._telemetry is not None:
            self._telemetry.record_turn("chat", result.metrics)
        return result

    async def _run_oneshot_stage(
        self,
        build_backend: "Callable[[], StageBackend]",
        prompt: str,
        repair_prompt_for: "Callable[[TurnResult], str | None] | None" = None,
    ) -> TurnResult:
        """post-meeting 系の one-shot stage を ``backend=None`` から独立に開閉して 1 turn 回す。

        backend の構築（``build_backend``。stage と schema の組は ``build_*_backend`` が持つ）→
        ``async with`` → ``turn`` という開閉手順をここに集約する (#604)。

        ``repair_prompt_for`` を渡すと、session を**閉じる前**に応答を検分し、repair prompt が
        返れば同一 session へ 1 turn だけ追加投入する（#1218）。transcript も skill 文脈も
        session に残っているため再送不要（新規 session でやり直すより速く・安い）。repair 後の
        再検分はしない（それでも無効なら呼び元 domain の controlled failure に委ねる）。

        transport 断（``TurnTransportError``）だけは **新しい backend session で full prompt を
        1 回だけ再送**する（#1700）。線が切れた session は repair turn を足しても死んだままなので、
        #1218 の同一 session repair とは別物として扱う。合計 2 attempt で打ち切り、それでも
        失敗したら最後の例外を送出する（呼び元 domain の controlled failure に載せる）。
        2026-08-10 の実事故は 1 回の transport 断で 1 時間の会議の議事録が丸ごと消えており、
        一過性の断はここで吸収する価値がある。
        """
        for attempt in range(1, _ONESHOT_MAX_ATTEMPTS + 1):
            try:
                return await self._run_oneshot_attempt(build_backend, prompt, repair_prompt_for)
            except TurnTransportError as exc:
                runlog = current_runlog()
                if runlog is not None:
                    runlog.event_sync(
                        "post_meeting_turn_transport_error",
                        stage="post_meeting",
                        level="warn",
                        attempt=attempt,
                        max_attempts=_ONESHOT_MAX_ATTEMPTS,
                        error=str(exc),
                    )
                if attempt == _ONESHOT_MAX_ATTEMPTS:
                    raise
        raise AssertionError("unreachable")  # ループは必ず return するか送出する

    async def _run_oneshot_attempt(
        self,
        build_backend: "Callable[[], StageBackend]",
        prompt: str,
        repair_prompt_for: "Callable[[TurnResult], str | None] | None",
    ) -> TurnResult:
        """one-shot stage の 1 attempt（backend の構築 → 開閉 → turn）。"""
        async with build_backend() as be:
            result = await be.turn(prompt)
            if repair_prompt_for is None:
                return result
            repair_prompt = repair_prompt_for(result)
            if repair_prompt is None:
                return result
            return await be.turn(repair_prompt)

    async def post_meeting_minutes(self, full_transcript: str) -> TurnResult:
        """議事録 Markdown を生成する 1 turn。

        応答本文が空の場合は、同一 session 内の repair turn で 1 回だけ回収を試みる（#1218。
        pre-meeting の #906 と同じ「出力のみ強制」だが、one-shot stage なので session を閉じる
        前に ``_run_oneshot_stage`` 内で行う）。metrics は backend session 累積のため、repair
        込みの総コストが 1 stage 分として記録される。
        """
        prompt = post_meeting_minutes_prompt(
            full_transcript,
            read_charter_context(self._cwd),
            recent_minutes_titles(self._cwd),
        )
        result = await self._run_oneshot_stage(
            lambda: build_post_meeting_backend(self._cwd, backend_name=self._backend_name),
            prompt,
            repair_prompt_for=_minutes_repair_prompt_for,
        )
        if self._telemetry is not None:
            self._telemetry.record_turn("post_meeting_minutes", result.metrics, new_session=True)
        return result

    async def meeting_diagram(self, minutes: str, minutes_name: str) -> TurnResult:
        """書き終えた議事録から会議の図解 HTML を作る 1 turn（#2540）。

        議事録と違い repair turn は持たない。応答の良し悪しは host の検査
        （``meeting_diagram.check_meeting_diagram``）が決め、外れたら図解だけを soft-fail にする。
        """
        result = await self._run_oneshot_stage(
            lambda: build_meeting_diagram_backend(self._cwd, backend_name=self._backend_name),
            meeting_diagram_prompt(minutes, minutes_name),
        )
        if self._telemetry is not None:
            self._telemetry.record_turn("meeting_diagram", result.metrics, new_session=True)
        return result


# ---------------------------------------------------------------------------
# CliShepherdRuntime: ShepherdRuntime Protocol の CLI 実装
# ---------------------------------------------------------------------------


class CliShepherdRuntime:
    """shepherd の実行コンテキスト（CLI 版）。

    全 Strategy（AudioSource / AgentGateway / TranscriptStore）を束ねて
    ShepherdRuntime Protocol を満たす。domain の session コードはこのクラスだけを受け取り、
    内部の Strategy 組み合わせを一切知らない。Slack / Meeting Chat への配信は runtime には
    含めず、consumer 側 driver（``broadcast.py``）が ``Channel`` 経由で担う（#624 設計哲学）。
    """

    def __init__(
        self,
        *,
        config: ListenSessionConfig,
        audio_source: AudioSource,
        system_audio: AudioSource | None,
        gateway: _CliAgentGateway,
        transcript: _FileTranscriptStore,
    ) -> None:
        self._config = config
        self._audio_source = audio_source
        self._system_audio = system_audio
        self._gateway = gateway
        self._transcript = transcript

    # --- セッション情報 ---
    @property
    def project_name(self) -> str:
        return self._config.abs_dir.name

    @property
    def session_ts(self) -> str:
        return self._config.session_ts

    @property
    def verbose(self) -> bool:
        return self._config.verbose

    @property
    def slack_enabled(self) -> bool:
        return self._config.slack_enabled

    @property
    def dual_mode(self) -> bool:
        return self._config.dual_mode

    @property
    def is_join(self) -> bool:
        return bool(self._config.join_url)

    @property
    def agent(self) -> str:
        return self._config.agent

    @property
    def backend_name(self) -> str:
        return self._config.backend_name

    @property
    def language(self) -> str:
        return self._config.language

    @property
    def abs_dir(self) -> Path:
        return self._config.abs_dir

    # --- 音声 ---
    async def stream_audio(
        self,
        queue: asyncio.Queue[str],
        ready_event: asyncio.Event | None = None,
        on_audio: Callable[[float], None] | None = None,
    ) -> None:
        await self._audio_source.stream(queue, ready_event, on_audio)

    @property
    def has_system_audio(self) -> bool:
        return self._system_audio is not None

    async def stream_system_audio(self, queue: asyncio.Queue[str], ready_event: asyncio.Event | None = None) -> None:
        if self._system_audio is not None:
            await self._system_audio.stream(queue, ready_event)

    # --- LLM ---
    async def pre_meeting(self) -> TurnResult:
        return await self._gateway.pre_meeting()

    async def pre_meeting_repair(self, invalid_response: str) -> TurnResult:
        return await self._gateway.pre_meeting_repair(invalid_response)

    async def chat(self, question: str) -> TurnResult:
        return await self._gateway.chat(question)

    async def post_meeting_minutes(self, full_transcript: str) -> TurnResult:
        return await self._gateway.post_meeting_minutes(full_transcript)

    # --- Transcript ---
    def append_transcript(self, line: str) -> None:
        self._transcript.append(line)

    def read_transcript(self) -> str:
        return self._transcript.read_all()
