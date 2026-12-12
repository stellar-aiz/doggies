"""``domain/shepherd/`` の port 具体実装 (CLI 版)。

## CliShepherdRuntime: 実行コンテキストの集約
外向きの単一インターフェース。domain の session コードはこれだけを受け取る。内部の
Strategy 組み合わせ（AudioSource / LLM / Slack / Transcript）を隠蔽し accessor のみ公開。

## 会議中の音声（build_audio_source）

会議中は録音だけを行い、文字起こしは会議後に録音全体から行う。組み立ては 2 通り:
--join なしは ``ListenAudioSource``（マイクと PC 音声の 2 原音）、--join ありは
``AudioPipeline(WebRTCBrowserCapture)``（会議音声を ``audio.wav`` へ）。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from doggies.commands.shepherd.browser import WebRTCBrowserCapture
from doggies.commands.shepherd.backends import (  # noqa: F401  re-export: listen.py / tests が adapters 経由で参照
    _ShepherdStageContext,
    build_chat_backend,
    build_chat_minutes_backend,
    build_meeting_diagram_backend,
    build_post_meeting_backend,
    build_pre_meeting_backend,
)
from doggies.commands.shepherd.bot_name import host_display_name
from doggies.commands.shepherd.pcm_capture import peak_level
from doggies.commands.shepherd.stop_log import timed_close
from doggies.services.project_memory import discovery
from doggies.commands.shepherd.prompt_context import existing_topics, read_charter_context, recent_minutes_titles
from doggies.domain.common.ports import TurnResult
from doggies.domain.shepherd.chat_minutes import NOTHING, InvalidDraft, chat_topics, parse_draft
from doggies.domain.shepherd.events import ShepherdEvent
from doggies.domain.shepherd.ports import AudioCapture, AudioSource
from doggies.domain.shepherd.types import ListenSessionConfig
from doggies.domain.shepherd.prompts import (
    chat_minutes_prompt,
    chat_minutes_repair_prompt,
    chat_prompt,
    meeting_diagram_prompt,
    post_meeting_minutes_prompt,
    post_meeting_minutes_repair_prompt,
    pre_meeting_prompt,
    pre_meeting_repair_prompt,
)
from doggies.services.runlog import current_runlog
from doggies.commands.shepherd.audio_recording import FloatWavWriter as _WavWriter, finish_capture_metadata
from doggies.domain.common.ports import StageBackend
from doggies.services.llm import TurnTransportError

if TYPE_CHECKING:
    from doggies.commands.shepherd.broadcast import MeetingChatPoster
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


async def _drain_on_stop(completion: asyncio.Future, stop: asyncio.Event) -> None:
    """キャンセルを producer の停止要求に変え、末尾の保存（と会議からの退出）まで待つ。"""
    try:
        await asyncio.shield(completion)
    except asyncio.CancelledError:
        stop.set()
        await _wait_task_shielded(completion)
        completion.result()
        raise


# 音声キューの終端番兵。収音が終わったら put し、受け手はこれでループを終える。
_AUDIO_EOS = b""


class _CountingQueue(asyncio.Queue[bytes]):
    """入ったかたまり（終端番兵を除く）を数えるキュー。書けずに捨てた数を出すのに使う（#86）。"""

    def __init__(self, maxsize: int = 0) -> None:
        super().__init__(maxsize)
        self.received = 0

    def _put(self, item: bytes) -> None:
        if item:
            self.received += 1
        super()._put(item)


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


# ---------------------------------------------------------------------------
# AudioPipeline: AudioCapture → WAV
# ---------------------------------------------------------------------------


class AudioPipeline:
    """収音（``AudioCapture``）を ``record_path`` の WAV に書く AudioSource。

    会議中は録音だけなので、``stream`` の ``queue``（会議中のテキスト）には何も書かない。
    ``ready_event`` は収音側が立てる（join は会議参加の確定）。``on_audio`` を渡すと、
    チャンクごとに最大振幅を添えて呼ぶ（idle の activity pulse）。
    止められても（キャンセル）、収音の末尾と WAV の確定まで待ってから戻る。
    収音がエラーで終わったときは、書きかけの 1 個を書き終えて WAV を閉じ、キューに残ったかたまりは
    書かずに捨てる。捨てた数は RunLog ``audio_queue_dropped`` に残す（#86）。
    """

    def __init__(self, capture: AudioCapture, record_path: Path) -> None:
        self._capture = capture
        self._record_path = record_path
        # 先行文字起こし（``ListenAudioSource``）が、書き出し済みの範囲を読むための口。
        self.readable_recording = False
        self.committed_frames = 0
        self.chunks_written = 0

    async def stream(
        self,
        queue: asyncio.Queue[str],
        ready_event: asyncio.Event | None = None,
        on_audio: Callable[[float], None] | None = None,
    ) -> None:
        self.chunks_written = 0
        audio = _CountingQueue(maxsize=256)
        stop = asyncio.Event()
        # on_audio（idle の activity pulse）は capture 出力を pump で中継しチャンクごとに呼ぶ。leaf capture は触らない。
        capture_out = _CountingQueue(maxsize=256) if on_audio is not None else audio

        async def run_capture() -> None:
            try:
                await self._capture.stream(capture_out, stop, ready_event=ready_event)
            finally:
                await capture_out.put(_AUDIO_EOS)

        children = [asyncio.create_task(run_capture()), asyncio.create_task(self._record(audio))]
        if on_audio is not None:
            children.append(asyncio.create_task(_pump_audio(capture_out, audio, on_audio)))
        completion = asyncio.gather(*children)
        try:
            await _drain_on_stop(completion, stop)
        finally:
            stop.set()
            for t in children:
                if not t.done():
                    t.cancel()
            try:
                await asyncio.gather(*children, return_exceptions=True)
            finally:
                # 二度目の取消がこの待ちに届いても、gather は子が終わってから返る。捨てた数は必ず残す。
                self._log_dropped(capture_out.received)
            finish_capture_metadata(self._record_path, self._capture, completion)

    def _log_dropped(self, received: int) -> None:
        """受け取ったのに書けなかったかたまり（キューの残りと中継が持っていた分）の数を残す（#86）。"""
        dropped = received - self.chunks_written
        runlog = current_runlog()
        if dropped > 0 and runlog is not None:
            runlog.event_sync(
                "audio_queue_dropped",
                stage="listen",
                level="warn",
                path=str(self._record_path),
                received=received,
                written=self.chunks_written,
                dropped=dropped,
            )

    async def _record(self, audio: asyncio.Queue[bytes]) -> None:
        """チャンク到着ごとにディスクへ書き、失敗しても finally で WAV を確実に close する。"""
        wav_writer = (
            _WavWriter(self._record_path, readable=True) if self.readable_recording else _WavWriter(self._record_path)
        )
        try:
            while True:
                chunk = await audio.get()
                if chunk == _AUDIO_EOS:
                    break
                # ディスク処理で event loop を止めない。
                write_task = asyncio.create_task(asyncio.to_thread(wav_writer.write, chunk))
                await _wait_task_shielded(write_task)
                write_task.result()
                self.chunks_written += 1
                if self.readable_recording:
                    self.committed_frames = wav_writer.committed_frames
                # 書き込みを待つ間に届いた取消は _wait_task_shielded が飲み込む。書き終えたここで従う。
                # 従わないと、中継が止まって終端番兵が来ないキューを待ち続ける（#86）。
                task = asyncio.current_task()
                if task is not None and task.cancelling():
                    raise asyncio.CancelledError
        finally:
            close_task = asyncio.create_task(asyncio.to_thread(wav_writer.close))
            await _wait_task_shielded(close_task)
            close_task.result()


# ---------------------------------------------------------------------------
# build_audio_source: 公開ファクトリ
# ---------------------------------------------------------------------------


def build_audio_source(
    join_url: str | None,
    *,
    record_path: Path,
    events: asyncio.Queue[ShepherdEvent] | None = None,
    headless: bool = True,
) -> tuple[AudioSource, MeetingChatPoster | None]:
    """会議中の音声の組み立てと、会議チャットへの投稿の口を返す。

    会議中は録音だけを行い、文字起こしのエンジンを起動しない（文字起こしは会議後に録音全体から行う）。

    --join なし: ``ListenAudioSource`` — ``record_path`` と同じフォルダへマイクと PC 音声の 2 原音を保存する。
        会議チャットは無い（``None``）。
    --join あり: ``AudioPipeline(WebRTCBrowserCapture)`` — WebRTC hook (CDP) で会議音声を取り、
        ``record_path`` へ保存する。会議チャットはブラウザの収音（参加処理を持つ）から直接受け取る。
    """
    from doggies.commands.shepherd.listen_audio import ListenAudioSource

    if not join_url:
        return ListenAudioSource(record_path.parent, events=events), None
    capture = WebRTCBrowserCapture(
        join_url, headless=headless, display_name=host_display_name(join_url, stage="listen")
    )
    return AudioPipeline(capture, record_path), capture.post_chat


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


def _chat_minutes_repair_prompt_for(result: TurnResult) -> str | None:
    """議事録にできない応答なら、理由を添えて出し直させる（#161）。"""
    try:
        parse_draft(result.text)
    except InvalidDraft as exc:
        runlog = current_runlog()
        if runlog is not None:
            runlog.event_sync("chat_minutes_invalid_response", stage="chat-minutes", level="warn", reason=exc.reason)
        return chat_minutes_repair_prompt(exc.reason, NOTHING)
    return None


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
        topics, topics_report = existing_topics(self._cwd)
        runlog = current_runlog()
        if runlog is not None:
            # 依頼に入れた既存の話題の件数と、目次ごとの読めたか（値は残さない。Issue #92）。
            runlog.event_sync("post_meeting_existing_topics", stage="post_meeting", **topics_report)
        prompt = post_meeting_minutes_prompt(
            full_transcript,
            read_charter_context(self._cwd),
            recent_minutes_titles(self._cwd),
            topics,
        )
        result = await self._run_oneshot_stage(
            lambda: build_post_meeting_backend(self._cwd, backend_name=self._backend_name),
            prompt,
            repair_prompt_for=_minutes_repair_prompt_for,
        )
        if self._telemetry is not None:
            self._telemetry.record_turn("post_meeting_minutes", result.metrics, new_session=True)
        return result

    async def chat_minutes(self, date: str, conversation: str) -> TurnResult:
        """チャットの 1 日分の会話から議事録の本文を書く 1 turn（#161）。"""
        indexed, topics_report = existing_topics(self._cwd)
        from_chat = chat_topics(self._cwd)
        topics = list(dict.fromkeys([*from_chat, *indexed]))
        runlog = current_runlog()
        if runlog is not None:
            runlog.event_sync(
                "chat_minutes_existing_topics",
                stage="chat-minutes",
                date=date,
                from_chat=len(from_chat),
                **topics_report,
            )
        result = await self._run_oneshot_stage(
            lambda: build_chat_minutes_backend(self._cwd, backend_name=self._backend_name),
            chat_minutes_prompt(date, conversation, read_charter_context(self._cwd, memory=False), topics),
            repair_prompt_for=_chat_minutes_repair_prompt_for,
        )
        if self._telemetry is not None:
            self._telemetry.record_turn("chat_minutes", result.metrics, new_session=True)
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
