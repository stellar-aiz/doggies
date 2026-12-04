"""STT engine 死の観測性・retry 規律・フォールバックの回帰テスト (#1097, #1267, #1271)。

検証する不変則:

#1097（no changes: fallback を実装しても non-retryable 分類ロジック自体は無変更）
- AC-2: SpeechAnalyzerEngine の subprocess が死ぬと returncode + stderr 末尾が
  ``stt_engine_died`` イベントとして RunLog に記録される（即 exit する fake バイナリで再現）。
- AC-1(pipeline): AudioPipeline が engine 由来の例外を ``SttEngineDied`` に包んで送出する
  （非録音経路・録音経路の両方）。domain 側の非 retry 分類は test_session_join_discipline.py。
- AC-3: engine 死で capture の teardown（＝``bot_left`` 相当の明示退出）が 1 回だけ走る。

#1267: 真因（stderr 由来の具体的なエラー文言）が summary.json まで届くように、
``_record_death`` の要約が例外の ``stderr_summary`` 属性 → ``SttEngineDied.stderr_summary``
まで運ばれることも検証する。fake バイナリの stderr には実際の失敗文言
``"No GeneralASR asset for language ja"``（日本語音声認識アセット未導入。実機で観測された
真因そのもの）を使い、[MANUAL] AC-2（実機の日本語アセット未DL環境での確認）の代替として
機械検証する（伝播経路自体は環境非依存で、環境依存なのは Swift バイナリが吐く文言だけ）。

#1271（新規: 1 回だけの FasterWhisperEngine ホットスワップ）
- AC-1: 初回の ``SttEngineDied`` は browser/join を維持したまま FasterWhisperEngine へ
  ホットスワップし、``pipeline.stream()`` は例外を送出せず転写を継続する。
- AC-2: フォールバック発生が ``stt_engine_fallback`` イベントとして RunLog に記録され、
  ``summary.json`` からも追跡できる。
- AC-3: 2 回目の死亡（フォールバック後の engine も死ぬ）は従来通りセッションを終了する
  （無限フォールバックループが起きない）。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import struct
import sys

import pytest

from doggies.commands.shepherd.adapters import AudioPipeline
from doggies.commands.shepherd.engines import FasterWhisperEngine, SpeechAnalyzerEngine
from doggies.domain.shepherd.ports import SttEngineDied
from doggies.services.runlog import RunLog


def _chunk() -> bytes:
    """400 サンプルの Float32 48kHz チャンク（1600 bytes）。"""
    return struct.pack("400f", *([0.1] * 400))


# ---------------------------------------------------------------------------
# AC-2 (#1097): SpeechAnalyzerEngine subprocess 死亡の観測性
# ---------------------------------------------------------------------------


class TestSpeechAnalyzerDeathObservability:
    @pytest.mark.skipif(sys.platform == "win32", reason="SpeechAnalyzer は macOS 専用（fake バイナリは sh スクリプト）")
    async def test_subprocess_death_records_stt_engine_died(self, tmp_path):
        """即 nonzero exit する fake バイナリで死因（returncode + stderr）が RunLog に載る。 # [LOGIC] AC-2"""
        # stdin を読まずに少しだけ生きてから nonzero exit する fake。stdin を読まないので
        # PCM 書き込みが pipe buffer(64KB) を埋めて drain がバックプレッシャで待ち、exit した
        # 瞬間に read-end が閉じて drain が ConnectionResetError を送出する（実障害と同じ経路）。
        fake = tmp_path / "fake-doggies-speech"
        fake.write_text("#!/bin/sh\necho 'No GeneralASR asset for language ja' >&2\nsleep 0.3\nexit 3\n")
        fake.chmod(0o755)

        engine = SpeechAnalyzerEngine(locale="ja-JP")
        engine._binary = fake  # find_binary の結果を fake に差し替える

        audio: asyncio.Queue[bytes] = asyncio.Queue()
        text: asyncio.Queue[str] = asyncio.Queue()
        stop = asyncio.Event()
        # pipe buffer(64KB) を確実に超える量を先込みして drain を待たせる（EOS は入れない）。
        for _ in range(2000):
            audio.put_nowait(_chunk())

        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
            # 死ぬと transcribe は OSError 系（ConnectionResetError / BrokenPipeError）を再送出する。
            # timeout した場合は TimeoutError（非 OSError）で pytest.raises が失敗＝検知ミスを露見させる。
            with pytest.raises(OSError) as ei:
                await asyncio.wait_for(engine.transcribe(audio, text, stop), timeout=5)
            events_text = runlog.events_path.read_text()

        assert "stt_engine_died" in events_text, "死亡時に stt_engine_died が記録される"
        assert '"returncode": 3' in events_text, "returncode が載る"
        assert "No GeneralASR asset for language ja" in events_text, "stderr 末尾が載る"
        # #1267 AC-1/AC-2: 元例外（ConnectionResetError 系）に stderr 要約が動的属性で
        # 運ばれる。ここまで来れば adapter 層（_run_engine）が SttEngineDied.stderr_summary
        # へ lift でき、真因が summary.json まで届く（伝播の続きは TestPipelineEngineDeath /
        # test_session_join_discipline.py が検証）。
        assert ei.value.stderr_summary == "No GeneralASR asset for language ja", (
            "stderr 要約が元例外の属性として運ばれる（真因が summary.json まで届く前提）"
        )


# ---------------------------------------------------------------------------
# fake strategies
# ---------------------------------------------------------------------------


class _FakeCapture:
    """会議参加確定を模し、teardown（finally）で退出回数を数える fake capture。

    WebRTC 経路の ``WebRTCBrowserCapture`` を模す: ready を set（参加確定）してから
    stop まで生存し、finally で ``bot_left`` 相当の明示退出を 1 回記録する。

    ``end_after`` を指定すると、その秒数経過 or ``stop`` set のいずれか早い方で終了する
    （#1271: フォールバック後に engine 側の EOS 検知で自然終了するケースの再現用。
    省略時は従来通り ``stop`` が立つまで生存する＝#1097 の既存テストと同じ挙動）。
    """

    def __init__(self, end_after: float | None = None) -> None:
        self.leave_count = 0
        self._end_after = end_after

    async def stream(self, queue, stop, ready_event=None):
        if ready_event is not None:
            ready_event.set()  # 会議参加確定
        try:
            if self._end_after is not None:
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(stop.wait(), timeout=self._end_after)
            else:
                await stop.wait()
        finally:
            self.leave_count += 1  # 明示退出（bot_left 相当）


class _DyingEngine:
    """入室後（ready 後）に bare 例外で死ぬ STT engine の fake（SpeechAnalyzer 等を模す）。"""

    async def transcribe(self, audio, text, stop):
        await asyncio.sleep(0.02)  # 少し生きてから死ぬ
        raise ConnectionResetError("Connection lost")


class _FakeFallbackEngine:
    """フォールバック先として差し込む fake（実 FasterWhisperEngine の代わり。モデル読込を避ける）。

    ``build_audio_source`` 経路と同じシグネチャ（``language=`` キーワード）で構築される。
    """

    def __init__(self, language: str = "ja") -> None:
        self.language = language
        self.received: list[bytes] = []

    async def transcribe(self, audio, text, stop):
        from doggies.commands.shepherd.adapters import _AUDIO_EOS

        await text.put("fallback ok")
        while True:
            chunk = await audio.get()
            if chunk == _AUDIO_EOS:
                break
            self.received.append(chunk)


class _DyingFallbackEngine:
    """フォールバック先も死ぬ（2 回目の死亡）ケースを模す fake。"""

    def __init__(self, language: str = "ja") -> None:
        self.language = language

    async def transcribe(self, audio, text, stop):
        await asyncio.sleep(0.02)
        raise ConnectionResetError("fallback also died")


class _DyingEngineWithStderr(FasterWhisperEngine):
    """engines.py の ``_record_death`` が付与する動的属性 ``stderr_summary`` を持つ bare 例外で死ぬ fake。

    実際の SpeechAnalyzerEngine.transcribe は ``_record_death`` の戻り値をこの属性として
    元例外に付与してから re-raise する（engines.py）。ここでは adapter 層
    （AudioPipeline._run_engine）の lift だけを単体で検証するため、その状態を直接構築する。

    ``FasterWhisperEngine`` を継承するのは、#1271 のホットスワップ（既に
    ``FasterWhisperEngine`` 自身が死んだ場合は救済先が無い）を横取りさせず、
    ``pipeline.stream()`` が即座に ``SttEngineDied`` を送出する #1267 本来の検証を保つため
    （``__init__`` は継承元の既定値のまま＝モデル読込は ``transcribe`` を呼ぶまで発生しない）。
    """

    async def transcribe(self, audio, text, stop):
        await asyncio.sleep(0.02)
        exc = ConnectionResetError("Connection lost")
        exc.stderr_summary = "No GeneralASR asset for language ja"  # type: ignore[attr-defined]
        raise exc


# ---------------------------------------------------------------------------
# AC-1(pipeline) + AC-3 (#1097): AudioPipeline の engine 死ハンドリング（フォールバック不可経路）
# ---------------------------------------------------------------------------


class TestPipelineEngineDeath:
    """フォールバック先が無い（既に FasterWhisperEngine 自身が死んだ）場合は #1097 と同じ
    即時終端になることを確認する。フォールバックが効くケースは TestPipelineSttFallback。
    """

    async def test_dying_fasterwhisper_has_no_further_fallback(self, tmp_path, monkeypatch):
        """死んだ engine が既に FasterWhisperEngine なら救済先が無く、即 SttEngineDied を送出する。 # [LOGIC] AC-1"""

        class _DyingFW:
            async def transcribe(self, audio, text, stop):
                await asyncio.sleep(0.02)
                raise ConnectionResetError("Connection lost")

        monkeypatch.setattr("doggies.commands.shepherd.adapters.FasterWhisperEngine", _DyingFW)
        capture = _FakeCapture()
        pipeline = AudioPipeline(capture, _DyingFW())  # record_path=None
        q: asyncio.Queue[str] = asyncio.Queue()
        ready = asyncio.Event()

        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
            with pytest.raises(SttEngineDied) as ei:
                await asyncio.wait_for(pipeline.stream(q, ready_event=ready), timeout=5)

        assert isinstance(ei.value.cause, ConnectionResetError), "元例外を cause に保持する"
        # #1267 AC-3: stderr を持たない例外からの wrap は stderr_summary=None のまま（非退行）。
        assert ei.value.stderr_summary is None, "stderr 情報が無い場合は None のまま"

    async def test_engine_death_lifts_stderr_summary_into_stt_engine_died(self, tmp_path):
        """元例外の ``stderr_summary`` 動的属性が ``SttEngineDied`` へ lift される。 # [LOGIC] AC-1/AC-2"""
        capture = _FakeCapture()
        pipeline = AudioPipeline(capture, _DyingEngineWithStderr())
        q: asyncio.Queue[str] = asyncio.Queue()
        ready = asyncio.Event()

        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
            with pytest.raises(SttEngineDied) as ei:
                await asyncio.wait_for(pipeline.stream(q, ready_event=ready), timeout=5)

        assert ei.value.stderr_summary == "No GeneralASR asset for language ja"
        # message にも含まれる（_classify_capture_failure が str(exc) を detail にするため、
        # domain 層を無改造のまま真因が伝播する前提）。
        assert "No GeneralASR asset for language ja" in str(ei.value)

    async def test_dying_fasterwhisper_leaves_meeting_exactly_once(self, tmp_path, monkeypatch):
        """救済先が無い engine 死でも capture teardown（bot_left 相当）は 1 回だけ走る。 # [LOGIC] AC-3"""

        class _DyingFW:
            async def transcribe(self, audio, text, stop):
                await asyncio.sleep(0.02)
                raise ConnectionResetError("Connection lost")

        monkeypatch.setattr("doggies.commands.shepherd.adapters.FasterWhisperEngine", _DyingFW)
        capture = _FakeCapture()
        pipeline = AudioPipeline(capture, _DyingFW())
        q: asyncio.Queue[str] = asyncio.Queue()
        ready = asyncio.Event()

        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
            with pytest.raises(SttEngineDied):
                await asyncio.wait_for(pipeline.stream(q, ready_event=ready), timeout=5)

        assert capture.leave_count == 1, "明示退出は 1 回だけ（#688 の退出保証・非退行）"

    async def test_recording_survives_terminal_engine_death(self, tmp_path, monkeypatch):
        """ライブ STT が全滅しても capture を会議終了まで継続する（#2484）。"""
        died = asyncio.Event()
        captured_after_death = asyncio.Event()

        class _DyingFW:
            async def transcribe(self, audio, text, stop):
                died.set()
                raise ConnectionResetError("Connection lost")

        class _Capture(_FakeCapture):
            async def stream(self, queue, stop, ready_event=None):
                await died.wait()
                await queue.put(bytes(4800 * 4))
                captured_after_death.set()
                await super().stream(queue, stop, ready_event)
                # 停止後の最後のサンプルも保存される。
                await queue.put(bytes(4800 * 4))

        monkeypatch.setattr("doggies.commands.shepherd.adapters.FasterWhisperEngine", _DyingFW)
        capture = _Capture()
        wav = tmp_path / "audio.wav"
        pipeline = AudioPipeline(capture, _DyingFW(), record_path=wav)
        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
            task = asyncio.create_task(pipeline.stream(asyncio.Queue()))
            await asyncio.wait_for(captured_after_death.wait(), timeout=2)
            assert not task.done()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=2)
        import wave

        with wave.open(str(wav)) as recording:
            assert recording.getnframes() == 3200
        assert capture.leave_count == 1


# ---------------------------------------------------------------------------
# #1271: FasterWhisperEngine への 1 回だけのホットスワップ
# ---------------------------------------------------------------------------


class TestPipelineSttFallback:
    async def test_first_death_falls_back_and_continues(self, tmp_path, monkeypatch):
        """初回の SttEngineDied は browser/join を維持したまま FasterWhisperEngine へ
        スワップし、``stream()`` は例外を送出せず転写を継続する。 # [LOGIC] AC-1
        """
        monkeypatch.setattr("doggies.commands.shepherd.adapters.FasterWhisperEngine", _FakeFallbackEngine)
        capture = _FakeCapture(end_after=0.15)  # フォールバック後の自然終了を再現
        pipeline = AudioPipeline(capture, _DyingEngine())
        q: asyncio.Queue[str] = asyncio.Queue()
        ready = asyncio.Event()

        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
            await asyncio.wait_for(pipeline.stream(q, ready_event=ready), timeout=5)
            events_text = runlog.events_path.read_text()
            summary = json.loads(runlog.summary_path.read_text())

        assert capture.leave_count == 1, "join の re-click は起きず、明示退出は 1 回だけ"
        assert isinstance(pipeline._engine, _FakeFallbackEngine), "engine が FasterWhisperEngine 相当へ差し替わる"
        assert "stt_engine_fallback" in events_text, "フォールバック発生が RunLog イベントに残る"
        assert '"from_engine": "_DyingEngine"' in events_text
        assert '"to_engine": "FasterWhisperEngine"' in events_text
        assert summary.get("stt_engine_fallback") is True, "summary.json からも追跡できる"
        # フォールバック後の engine が実際に転写を継続したこと（救済が名目だけでない）を確認する。
        results = []
        while not q.empty():
            results.append(q.get_nowait())
        assert "fallback ok" in results

    async def test_second_death_after_fallback_still_terminates(self, tmp_path, monkeypatch):
        """フォールバック後の engine も死ねば、従来通りセッションを終了する
        （無限フォールバックループの防止）。 # [LOGIC] AC-3
        """
        monkeypatch.setattr("doggies.commands.shepherd.adapters.FasterWhisperEngine", _DyingFallbackEngine)
        capture = _FakeCapture()
        pipeline = AudioPipeline(capture, _DyingEngine())
        q: asyncio.Queue[str] = asyncio.Queue()
        ready = asyncio.Event()

        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
            with pytest.raises(SttEngineDied) as ei:
                await asyncio.wait_for(pipeline.stream(q, ready_event=ready), timeout=5)
            events_text = runlog.events_path.read_text()

        assert isinstance(ei.value.cause, ConnectionResetError)
        assert str(ei.value.cause) == "fallback also died", "2 回目（フォールバック先）の死因が最終例外になる"
        assert capture.leave_count == 1, "2 回死んでも join の re-click は起きず明示退出は 1 回だけ"
        assert events_text.count("stt_engine_fallback") == 1, "フォールバックは 1 回だけ（クラッシュループ防止）"

    async def test_recording_path_also_falls_back_and_continues(self, tmp_path, monkeypatch):
        """録音経路（tee + WavWriter）でもフォールバックが機能し、WAV writer は再生成されず継続する。 # [LOGIC] AC-1"""
        monkeypatch.setattr("doggies.commands.shepherd.adapters.FasterWhisperEngine", _FakeFallbackEngine)
        capture = _FakeCapture(end_after=0.15)
        wav = tmp_path / "audio.wav"
        pipeline = AudioPipeline(capture, _DyingEngine(), record_path=wav)
        q: asyncio.Queue[str] = asyncio.Queue()
        ready = asyncio.Event()

        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
            await asyncio.wait_for(pipeline.stream(q, ready_event=ready), timeout=5)

        assert capture.leave_count == 1
        assert isinstance(pipeline._engine, _FakeFallbackEngine)

    async def test_teardown_in_progress_death_skips_fallback(self, tmp_path):
        """``stop`` が既に set 済み（teardown 中）の死亡はフォールバックを試みず即座に送出する。 # [LOGIC]"""
        pipeline = AudioPipeline(_FakeCapture(), _DyingEngine())
        audio: asyncio.Queue[bytes] = asyncio.Queue()
        text: asyncio.Queue[str] = asyncio.Queue()
        stop = asyncio.Event()
        stop.set()  # teardown 開始済みを模す

        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
            with pytest.raises(SttEngineDied):
                await asyncio.wait_for(pipeline._run_engine_with_fallback(audio, text, stop), timeout=2)

        assert pipeline._stt_fallback_used is False, "teardown 中の死亡ではフォールバックを使い切らない"


# ---------------------------------------------------------------------------
# #2241 AC-2: 「死んだ時点で会議参加が確定していたか」を engine 死に載せて運ぶ
# ---------------------------------------------------------------------------


class _NeverJoiningCapture:
    """参加確定に到達しない capture の fake（ready_event を set しないまま stop まで生きる）。

    実障害（#2240 の 2 run）では engine が browser 起動の 1〜2 秒後に死んでおり、
    join click どころかブラウザすら立っていない。その窓を再現する。
    """

    def __init__(self) -> None:
        self.leave_count = 0

    async def stream(self, queue, stop, ready_event=None):
        try:
            await stop.wait()
        finally:
            self.leave_count += 1


class TestSttDeathCarriesJoinReached:
    """``AudioPipeline`` が参加確定の到達有無を ``SttEngineDied`` に載せる (#2241 AC-2)。

    domain は RunLog（``join_phase``）を読み返さず、この bool を運ぶだけで
    「join 未着手の死」と「入室後の死」を分けて記録できる（憲章 2）。
    """

    async def test_death_before_join_marks_join_reached_false(self, tmp_path, monkeypatch):
        """参加確定前に死んだ engine の例外は ``join_reached=False``。 # [LOGIC] AC-2"""

        class _DyingFW:
            async def transcribe(self, audio, text, stop):
                await asyncio.sleep(0.02)
                raise ValueError("bad value(s) in fds_to_keep")

        monkeypatch.setattr("doggies.commands.shepherd.adapters.FasterWhisperEngine", _DyingFW)
        pipeline = AudioPipeline(_NeverJoiningCapture(), _DyingFW())
        q: asyncio.Queue[str] = asyncio.Queue()
        ready = asyncio.Event()

        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
            with pytest.raises(SttEngineDied) as ei:
                await asyncio.wait_for(pipeline.stream(q, ready_event=ready), timeout=5)

        assert ei.value.join_reached is False
        assert not ready.is_set(), "参加確定に到達していないことが前提"

    async def test_death_after_join_marks_join_reached_true(self, tmp_path, monkeypatch):
        """参加確定後に死んだ engine の例外は ``join_reached=True``。 # [LOGIC] AC-2"""

        class _DyingFW:
            async def transcribe(self, audio, text, stop):
                await asyncio.sleep(0.02)
                raise ConnectionResetError("Connection lost")

        monkeypatch.setattr("doggies.commands.shepherd.adapters.FasterWhisperEngine", _DyingFW)
        pipeline = AudioPipeline(_FakeCapture(), _DyingFW())  # ready を即 set（参加確定）
        q: asyncio.Queue[str] = asyncio.Queue()
        ready = asyncio.Event()

        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
            with pytest.raises(SttEngineDied) as ei:
                await asyncio.wait_for(pipeline.stream(q, ready_event=ready), timeout=5)

        assert ei.value.join_reached is True


# ---------------------------------------------------------------------------
# #2240 AC-1: engine 死の traceback 末尾が detail から読める
# ---------------------------------------------------------------------------


class TestSttDeathCarriesTracebackTail:
    """``SttEngineDied`` の detail に起動元のファイル名と行番号が残る (#2240 AC-1)。

    実障害 `ValueError: bad value(s) in fds_to_keep` は **どの ``Popen`` 呼び出しが投げたか**
    でしか切り分けられないが、型名 + メッセージ（#887）だけでは 2 回の実機再現とも起動元が
    分からなかった。ここで固定するのは観測点だけで、`fds_to_keep` 自体の修正は別。
    """

    def test_tail_lists_frames_from_raise_site_back_to_caller(self):
        """深い方（raise 地点）から呼び出し元へ ``pkg/file.py:lineno 関数名`` が並ぶ。 # [LOGIC] AC-1"""
        from doggies.commands.shepherd.adapters import _format_traceback_tail

        def _raiser():
            raise ValueError("bad value(s) in fds_to_keep")

        def _caller():
            _raiser()

        try:
            _caller()
        except ValueError as e:
            tail = _format_traceback_tail(e)

        assert tail is not None
        frames = tail.split(" <- ")
        assert frames[0].endswith("_raiser"), f"先頭は raise 地点: {tail}"
        assert any(f.endswith("_caller") for f in frames), f"起動元も残る: {tail}"
        # ファイル名と行番号（診断の本体）が各フレームに付いている。
        assert all(":" in f for f in frames), tail
        assert "test_shepherd_stt_death.py:" in tail, "末尾 2 要素までのパスで「どの依存か」が残る"

    def test_tail_is_none_without_traceback(self):
        """まだ raise されていない例外（traceback なし）は ``None``。 # [LOGIC] AC-1"""
        from doggies.commands.shepherd.adapters import _format_traceback_tail

        assert _format_traceback_tail(ValueError("never raised")) is None

    async def test_pipeline_detail_keeps_type_and_message_and_adds_traceback(self, tmp_path, monkeypatch):
        """detail は「型名 + メッセージ」を保ったまま traceback 末尾を足す。 # [LOGIC] AC-1"""

        class _DyingFW:
            async def transcribe(self, audio, text, stop):
                await asyncio.sleep(0.02)
                raise ValueError("bad value(s) in fds_to_keep")

        monkeypatch.setattr("doggies.commands.shepherd.adapters.FasterWhisperEngine", _DyingFW)
        pipeline = AudioPipeline(_FakeCapture(), _DyingFW())
        q: asyncio.Queue[str] = asyncio.Queue()
        ready = asyncio.Event()

        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
            with pytest.raises(SttEngineDied) as ei:
                await asyncio.wait_for(pipeline.stream(q, ready_event=ready), timeout=5)

        # _classify_capture_failure は str(exc) を detail にするので、domain 無改造のまま
        # audio_source_not_ready.detail まで届く。
        detail = str(ei.value)
        assert detail.startswith("STT engine died: ValueError: bad value(s) in fds_to_keep"), (
            "既存の型名 + メッセージの表示は保たれる（#887 非退行）"
        )
        assert "traceback: " in detail
        assert "test_shepherd_stt_death.py:" in detail, "投げた行のファイル名と行番号が読める"
        assert ei.value.traceback_tail is not None and ei.value.traceback_tail in detail

    async def test_stderr_summary_and_traceback_coexist(self, tmp_path):
        """stderr 由来の真因（#1267）と traceback（#2240）は両立する。 # [LOGIC] AC-1"""
        pipeline = AudioPipeline(_FakeCapture(), _DyingEngineWithStderr())
        q: asyncio.Queue[str] = asyncio.Queue()
        ready = asyncio.Event()

        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
            with pytest.raises(SttEngineDied) as ei:
                await asyncio.wait_for(pipeline.stream(q, ready_event=ready), timeout=5)

        detail = str(ei.value)
        assert "(stderr: No GeneralASR asset for language ja)" in detail
        assert "(traceback: " in detail
