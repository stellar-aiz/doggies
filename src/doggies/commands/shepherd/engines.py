"""shepherd の STTEngine 実装群 + stdio bridge ヘルパ。

``adapters.py`` の ``build_audio_source`` が ``--join`` 時に選ぶ STTEngine Strategy
（``FasterWhisperEngine`` / ``SpeechAnalyzerEngine`` / ``StdioBridgeEngine``）と、
コンテナ内で stdout を PCM 専用に確保する bridge ヘルパを収める。

依存方向は ``adapters → engines`` の一方向（本モジュールは ``adapters`` を import しない）。
音声キュー終端番兵 ``_AUDIO_EOS`` と 48k→16k decimation 比 ``_RESAMPLE_RATIO`` は
``AudioPipeline``（adapters）と各 Engine が共有するため、下位レイヤである本モジュールで定義し
``adapters`` 側へ re-export する。adapters.py から分離した経緯は #753。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import struct
import sys
import time

from doggies.services.runlog import current_runlog
from doggies.services.subprocess_stderr import StderrTap

log = logging.getLogger(__name__)

# 音声キューの終端番兵。capture 側が put し、各 Engine が検知してループを終える。
_AUDIO_EOS = b""
_RESAMPLE_RATIO = 3  # 48000 / 16000


# ---------------------------------------------------------------------------
# FasterWhisperEngine: CTranslate2 (faster-whisper) STTEngine 実装
# ---------------------------------------------------------------------------


# FasterWhisper 既定モデル。container では runtime 初回 DL を避けるため build 時に
# このモデルをイメージへ焼き込む（docker/Dockerfile から import して参照 / drift 防止 #602）。
DEFAULT_FASTER_WHISPER_MODEL = "kotoba-tech/kotoba-whisper-v2.0-faster"


class FasterWhisperEngine:
    """CTranslate2 (faster-whisper) ベースの STTEngine 実装。

    Float32 48kHz mono バイト列を受け取り、3:1 decimation で 16kHz に落として
    faster-whisper で推論する。container CPU で INT8 量子化が最速。

    macOS Metal は使えない (CTranslate2 は CPU / CUDA のみ)。
    macOS でも動作するが、Metal が使えるぶんだけ whisper-stream の方が
    macOS では速い。container では逆に FasterWhisperEngine の方が速い。
    """

    # RMS がこの閾値以下のチャンクは無音として推論をスキップする（Float32 正規化 -1..1）
    _VAD_RMS_THRESHOLD = 0.005

    def __init__(
        self,
        model: str = DEFAULT_FASTER_WHISPER_MODEL,
        *,
        language: str = "ja",
        compute_type: str = "int8",
        device: str = "cpu",
        chunk_seconds: float = 5.0,
    ) -> None:
        self._model_id = model
        self._language = language
        self._compute_type = compute_type
        self._device = device
        self._chunk_seconds = chunk_seconds
        self._chunk_samples = int(16_000 * chunk_seconds)  # 16kHz 換算
        self._model = None  # lazy load

    def _load_model(self):
        if self._model is not None:
            return self._model
        try:
            from faster_whisper import WhisperModel  # type: ignore[import-not-found]
        except ImportError as e:
            raise RuntimeError(
                "FasterWhisperEngine には faster-whisper が必要です。"
                "`uv sync --extra faster-whisper` を実行してください。"
            ) from e
        self._model = WhisperModel(
            self._model_id,
            device=self._device,
            compute_type=self._compute_type,
        )
        log.info("FasterWhisperEngine: loaded %s (%s %s)", self._model_id, self._device, self._compute_type)
        return self._model

    async def transcribe(
        self,
        audio: asyncio.Queue[bytes],
        text: asyncio.Queue[str],
        stop: asyncio.Event,
    ) -> None:
        import numpy as np  # optional dep; imported here to avoid load-time failure

        model = await asyncio.get_running_loop().run_in_executor(None, self._load_model)
        buffer = np.zeros(0, dtype=np.float32)

        while not stop.is_set():
            try:
                chunk = await asyncio.wait_for(audio.get(), timeout=0.5)
            except asyncio.TimeoutError:
                continue
            if chunk is _AUDIO_EOS or chunk == _AUDIO_EOS:
                break

            # bytes → float32 → resample 48kHz → 16kHz
            samples_48k = np.frombuffer(chunk, dtype=np.float32)
            samples_16k = samples_48k[::_RESAMPLE_RATIO]
            buffer = np.concatenate([buffer, samples_16k])

            if len(buffer) < self._chunk_samples:
                continue

            segment_buf = buffer[: self._chunk_samples]
            buffer = buffer[self._chunk_samples :]

            # ① 事前 VAD: RMS が閾値以下の無音チャンクは推論をスキップ
            rms = float(np.sqrt(np.mean(segment_buf**2)))
            if rms < self._VAD_RMS_THRESHOLD:
                continue

            # segments は遅延generator。生成だけでなく反復までworker内で完走させる。
            def recognize(buf=segment_buf) -> list[str]:
                segments, _ = model.transcribe(
                    buf,
                    language=self._language,
                    vad_filter=True,
                    condition_on_previous_text=False,
                )
                return [segment.text.strip() for segment in segments if segment.text.strip()]

            started = time.monotonic()
            lines = await asyncio.to_thread(recognize)
            _record_live_processing("faster-whisper", time.monotonic() - started, self._chunk_seconds)
            for line in lines:
                await text.put(line)


# ---------------------------------------------------------------------------
# SpeechAnalyzerEngine: Apple SpeechAnalyzer (macOS 26+) STTEngine 実装
# ---------------------------------------------------------------------------


class SpeechAnalyzerEngine:
    """Apple SpeechAnalyzer (macOS 26+) を使うリアルタイム STTEngine 実装。

    doggies-speech バイナリを ``--stream`` モードで subprocess 実行する。
    Float32 48kHz mono の音声バイト列を 16kHz にダウンサンプルして stdin に流し、
    isFinal セグメントを stdout から 1 行ずつ受け取る。

    macOS 26 未満またはバイナリ未ビルドの場合は何も転写しない（graceful degradation）。
    その場合は ``build_audio_source`` が ``FasterWhisperEngine`` を選択する。
    """

    _RESAMPLE = 3  # 48kHz → 16kHz decimation
    _FLOAT_TO_INT16 = 32767  # Float32 [-1, 1] → Int16 [-32767, 32767]
    _STDERR_TAIL_LINES = 20  # 死亡時に RunLog へ載せる stderr 末尾行数（死因診断に十分・肥大化を防ぐ）

    def __init__(self, locale: str = "ja-JP", *, bounded: bool = False) -> None:
        self._locale = locale
        self._bounded = bounded
        from doggies.services.speech_analyzer import find_binary

        self._binary = find_binary()

    @staticmethod
    def is_available() -> bool:
        from doggies.services.speech_analyzer import is_available

        return is_available()

    async def transcribe(
        self,
        audio: asyncio.Queue[bytes],
        text: asyncio.Queue[str],
        stop: asyncio.Event,
    ) -> None:
        if self._bounded:
            await FileSTTEngine(language=self._locale.split("-")[0], native=True).transcribe(audio, text, stop)
            return
        if self._binary is None:
            return
        proc = await asyncio.create_subprocess_exec(
            str(self._binary),
            "--stream",
            "--locale",
            self._locale,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        log.info("SpeechAnalyzerEngine: started (pid=%d)", proc.pid)
        runlog = current_runlog()
        assert runlog is not None  # listen は常に with RunLog(...) 内で動く
        runlog.event_sync("speech_analyzer_stream_started", stage="listen", locale=self._locale)
        # stderr を独立に drain する: 読み続けないと pipe buffer が詰まり subprocess が
        # stderr 書き込みでブロックしうる。死亡時の死因診断のため末尾行を保持する (#1097 AC-2)。
        # drain と末尾保持は共有 seam に寄せてある (#552)。
        tap = StderrTap(proc, name="doggies-speech", tail_lines=self._STDERR_TAIL_LINES)
        tap.start()
        try:
            await asyncio.gather(
                self._feed_stdin(proc, audio),
                self._read_stdout(proc, text),
            )
        except Exception as exc:
            # subprocess が PCM 送出中に死ぬと _feed_stdin の drain() が ConnectionResetError /
            # BrokenPipeError（いずれも OSError 系＝Exception）を送出する。streaming 経路は従来
            # stderr を誰も読まず死因を特定できなかった（非 streaming 側 transcribe_audio との
            # 観測性ギャップ）。死因（returncode + stderr 末尾）を RunLog に残してから再送出する
            # (#1097 AC-2)。CancelledError は Exception 非派生のためここで捕まらず、通常の
            # teardown キャンセルを誤って「死」として記録しない。
            summary = await self._record_death(tap)
            # 元例外（ConnectionResetError/BrokenPipeError）へ死因要約を動的属性で運ぶ (#1267)。
            # ports.SttEngineDied を import して自前で wrap しない — wrap は adapter 層
            # （AudioPipeline._run_engine）の責務のまま維持する（層を跨がない）。属性代入自体が
            # 失敗する例外型は無い想定だが、死因記録の失敗で本来の例外伝播を壊さないよう保護する。
            if summary is not None:
                with contextlib.suppress(Exception):
                    exc.stderr_summary = summary  # type: ignore[attr-defined]
            raise
        finally:
            await tap.aclose()
            await self._stop_proc(proc)

    async def _feed_stdin(self, proc: asyncio.subprocess.Process, audio: asyncio.Queue[bytes]) -> None:
        stdin = proc.stdin
        assert stdin is not None  # proc は stdin=PIPE で起動するため必ず存在する
        try:
            while True:
                chunk = await audio.get()
                if chunk is _AUDIO_EOS or chunk == _AUDIO_EOS:
                    break
                count = len(chunk) // 4
                if not count:
                    continue
                # 48kHz Float32 → 16kHz Int16（3:1 decimation + clamp）
                floats_16k = struct.unpack(f"{count}f", chunk)[:: self._RESAMPLE]
                ints_16k = [max(-32767, min(32767, int(s * self._FLOAT_TO_INT16))) for s in floats_16k]
                stdin.write(struct.pack(f"{len(ints_16k)}h", *ints_16k))
                await stdin.drain()
        finally:
            stdin.close()

    @staticmethod
    async def _read_stdout(proc: asyncio.subprocess.Process, text: asyncio.Queue[str]) -> None:
        assert proc.stdout is not None
        while True:
            line = await proc.stdout.readline()
            if not line:
                break
            decoded = line.decode("utf-8", errors="replace").strip()
            if decoded:
                await text.put(decoded)

    @staticmethod
    async def _record_death(tap: StderrTap) -> str | None:
        """subprocess の死因（returncode + stderr 末尾）を ``stt_engine_died`` として記録する。

        戻り値は stderr 末尾の要約（末尾の非空行 1 行。無ければ ``None``）。RunLog には
        従来通り全 tail（``_STDERR_TAIL_LINES`` 行まで）を残しつつ、呼び出し元
        （``transcribe``）がこの要約を再送出する例外へ運び、真因を summary.json まで
        届かせる (#1267)。終了待ちと drain 完走待ちは共有 seam に委譲する (#552)。
        """
        await tap.settle()
        tap.record("stt_engine_died", level="info", engine="speech_analyzer")
        return tap.summary_line()

    @staticmethod
    async def _stop_proc(proc: asyncio.subprocess.Process) -> None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        try:
            await asyncio.wait_for(proc.wait(), timeout=5.0)
        except asyncio.TimeoutError:
            pass
        log.info("SpeechAnalyzerEngine: stopped")


# ---------------------------------------------------------------------------
# StdioBridgeEngine: host SpeechAnalyzer への stdio bridge（コンテナ内用、#556）
# ---------------------------------------------------------------------------

STT_BRIDGE_ENV = "DOGGIES_STT_BRIDGE"  # =stdio で build_audio_source が StdioBridgeEngine を選ぶ
_bridge_pcm_fd: int | None = None  # claim_stdio_bridge() が退避した PCM 専用 fd（本来の stdout）


def stdio_bridge_requested() -> bool:
    """環境変数で stdio bridge が要求されているか。"""
    return os.environ.get(STT_BRIDGE_ENV) == "stdio"


# ---------------------------------------------------------------------------
# コンテナ前段（capture 専用）の目印
# ---------------------------------------------------------------------------

CAPTURE_ONLY_ENV = "DOGGIES_MEETING_CAPTURE_ONLY"  # =1 でコンテナ前段を capture 専用に純化する


def capture_only_requested() -> bool:
    """自分が meeting コンテナの capture 専用前段として起動されたか（#2073）。

    以前は ``shepherd join --no-advice`` という CLI フラグで渡していたが、コンテナ経路は
    ``_docker_command`` が無条件に付ける 1 本道で、フラグは情報を運んでいなかった（#1439 の
    設計上、コンテナ前段は**常に** capture 専用: LLM も Slack egress も持たず、
    Slack は host の broker が担う）。そのため公開フラグを畳み、host が ``-e`` で渡す本 sentinel
    へ移した。``DOGGIES_STT_BRIDGE`` / ``DOGGIES_SESSION_TS`` と同じ受け渡し形である。

    ``PULSE_SINK`` から導出しないのは意図的: あれは PulseAudio の標準環境変数であって doggies の
    所有物ではなく（PulseAudio 環境の Linux ホストでは普通に立つ）、``build_audio_source`` が既に
    「PulseAudio 系のマシンか」の意味で読んでいる。そこへ「コンテナ前段か」の判断を重ねると、
    ホスト実行が capture 専用へ誤誘導される。
    """
    return os.environ.get(CAPTURE_ONLY_ENV) == "1"


async def _open_stdin_reader() -> asyncio.StreamReader:
    """``sys.stdin`` を asyncio の StreamReader として開く（プロセスで 1 回だけ呼ぶ）。"""
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader()
    await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)
    return reader


async def _read_stdin_lines(reader: asyncio.StreamReader, text: "asyncio.Queue[str]") -> None:
    """stdin の転写行を転写 queue へ流す（bridge 経路の唯一の読み手）。"""
    while True:
        line = await reader.readline()
        if not line:
            break
        decoded = line.decode("utf-8", errors="replace").strip()
        if decoded:
            await text.put(decoded)


def claim_stdio_bridge() -> None:
    """stdout を PCM 専用チャンネルとして確保する（コンテナ内・プロセス起動直後に呼ぶ）。

    fd 1 を複製して PCM 用に退避し、fd 1 自体は stderr に付け替える。以降の print /
    logging はすべて stderr へ流れ、host 側ポンプが読む PCM ストリームを汚染しない。
    """
    global _bridge_pcm_fd
    if _bridge_pcm_fd is not None:
        return
    _bridge_pcm_fd = os.dup(1)
    os.dup2(2, 1)
    log.info("stdio bridge: claimed stdout as PCM channel (fd=%d)", _bridge_pcm_fd)


class StdioBridgeEngine:
    """STTEngine 実装: host 側 SpeechAnalyzer への stdio bridge（コンテナ内用）。

    Float32 48kHz mono を 16kHz Int16 にして PCM 専用 fd（本来の stdout）へ書き、
    host ポンプが doggies-speech --stream から中継する転写行を stdin から受け取る。
    ``SpeechAnalyzerEngine`` の stdin/stdout プロトコルを docker 越しにトンネルする (#556)。
    """

    _RESAMPLE = 3  # 48kHz → 16kHz decimation
    _FLOAT_TO_INT16 = 32767

    def __init__(self) -> None:
        if _bridge_pcm_fd is None:
            raise RuntimeError("StdioBridgeEngine requires claim_stdio_bridge() to be called first")
        self._pcm_fd = _bridge_pcm_fd

    async def transcribe(
        self,
        audio: asyncio.Queue[bytes],
        text: asyncio.Queue[str],
        stop: asyncio.Event,
    ) -> None:
        loop = asyncio.get_running_loop()
        reader = await _open_stdin_reader()
        # PCM 出力はイベントループ管理の writer にする。executor で os.write すると
        # pipe 書き込みでブロックしたスレッドが終了時の join を妨げてハングする
        # （#556 で観測）。connect_write_pipe なら flow control が backpressure になる。
        pcm_file = os.fdopen(self._pcm_fd, "wb", buffering=0)
        w_transport, w_proto = await loop.connect_write_pipe(asyncio.streams.FlowControlMixin, pcm_file)
        writer = asyncio.StreamWriter(w_transport, w_proto, None, loop)
        log.info("StdioBridgeEngine: started (pcm_fd=%d)", self._pcm_fd)
        runlog = current_runlog()
        if runlog is not None:
            runlog.event_sync("stt_bridge_started", stage="listen", transport="stdio")
        await asyncio.gather(
            self._feed_pcm(writer, audio),
            _read_stdin_lines(reader, text),
        )
        log.info("StdioBridgeEngine: stopped")

    async def _feed_pcm(self, writer: asyncio.StreamWriter, audio: asyncio.Queue[bytes]) -> None:
        try:
            while True:
                chunk = await audio.get()
                if chunk == _AUDIO_EOS:
                    break
                count = len(chunk) // 4
                if not count:
                    continue
                floats_16k = struct.unpack(f"{count}f", chunk)[:: self._RESAMPLE]  # 48k→16k decimation
                ints_16k = [max(-32767, min(32767, int(s * self._FLOAT_TO_INT16))) for s in floats_16k]
                writer.write(struct.pack(f"{len(ints_16k)}h", *ints_16k))
                await writer.drain()
        finally:
            # PCM 終端 → host ポンプが EOF を検知し doggies-speech を flush する
            with contextlib.suppress(Exception):
                writer.close()


class FileSTTEngine:
    """配布済みwhisper-cliで最新5秒を認識する。処理中の推論は取り消さない。"""

    def __init__(self, language: str = "ja", *, native: bool = False) -> None:
        self._language = language
        self._native = native

    async def transcribe(self, audio, text, stop):
        import tempfile
        from pathlib import Path
        import wave

        from doggies.models.settings import Settings
        from doggies.services import whisper

        # 聴き始めた時点のモデルで会議の終わりまで通す（途中で設定を変えても混ぜない。#2993）。
        model_key = None if self._native else Settings.load_user().whisper.resolve_model_key(self._language)
        buffer = bytearray()
        with tempfile.TemporaryDirectory(prefix="doggies-live-") as directory:
            path = Path(directory) / "live.wav"
            while not stop.is_set():
                chunk = await audio.get()
                if chunk == _AUDIO_EOS:
                    return
                buffer.extend(chunk)
                if len(buffer) < 48000 * 4 * 5:
                    continue
                # キューが追いついた時も、推論に渡す窓は最新5秒に固定する。
                floats = struct.unpack("<240000f", buffer[-48000 * 4 * 5 :])
                buffer.clear()
                samples = [max(-32768, min(32767, int(value * 32767))) for value in floats[::3]]
                with wave.open(str(path), "wb") as output:
                    output.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
                    output.writeframes(struct.pack(f"<{len(samples)}h", *samples))
                started = time.monotonic()
                if self._native:
                    from doggies.services import speech_analyzer
                    from doggies.domain.shepherd.types import to_bcp47

                    result = await speech_analyzer.transcribe_audio(path, to_bcp47(self._language))
                else:
                    result = await whisper.transcribe_file(path, language=self._language, model_key=model_key)
                _record_live_processing("native-file" if self._native else "whisper-cli", time.monotonic() - started, 5)
                if result:
                    await text.put(result)


def _record_live_processing(engine: str, processing_seconds: float, window_seconds: float) -> None:
    """推論時間と入力窓を分けて残す。収音・転送時間を含む総遅延とは混同しない。"""
    runlog = current_runlog()
    if runlog is not None:
        runlog.event_sync(
            "audio_live_processing",
            stage="listen",
            engine=engine,
            processing_seconds=processing_seconds,
            window_seconds=window_seconds,
            goal_seconds=5,
            catch_up_seconds=10,
        )
    if processing_seconds > 5:
        log.warning(
            "ライブ文字起こしが5秒目標を超過しました（推論 %.1f 秒）。原音は保存を継続します。", processing_seconds
        )
