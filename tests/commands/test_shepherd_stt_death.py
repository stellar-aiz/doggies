"""STT engine 死の観測性・retry 規律の回帰テスト (#1097, #1267, #47)。

検証する不変則:

#1097（non-retryable 分類ロジック）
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

#47: engine の死で別の engine へ差し替えない（死は ``SttEngineDied`` のまま送出し、録音は閉じる）。
- AC-14: 録音しない経路は ``SttEngineDied`` を送出し、engine は差し替わらない。録音する経路は
  ``audio_live_failed(error_type="SttEngineDied")`` を残して原音の WAV を閉じ、engine は差し替わらない。
"""

from __future__ import annotations

import asyncio
import json
import struct
import sys

import pytest

from doggies.commands.shepherd.adapters import AudioPipeline
from doggies.commands.shepherd.engines import SpeechAnalyzerEngine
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
    """

    def __init__(self) -> None:
        self.leave_count = 0

    async def stream(self, queue, stop, ready_event=None):
        if ready_event is not None:
            ready_event.set()  # 会議参加確定
        try:
            await stop.wait()
        finally:
            self.leave_count += 1  # 明示退出（bot_left 相当）


class _DyingEngine:
    """入室後（ready 後）に bare 例外で死ぬ STT engine の fake（SpeechAnalyzer 等を模す）。"""

    async def transcribe(self, audio, text, stop):
        await asyncio.sleep(0.02)  # 少し生きてから死ぬ
        raise ConnectionResetError("Connection lost")


class _DyingEngineWithStderr:
    """engines.py の ``_record_death`` が付与する動的属性 ``stderr_summary`` を持つ bare 例外で死ぬ fake。

    実際の SpeechAnalyzerEngine.transcribe は ``_record_death`` の戻り値をこの属性として
    元例外に付与してから re-raise する（engines.py）。ここでは adapter 層
    （AudioPipeline._run_engine）の lift だけを単体で検証するため、その状態を直接構築する。
    """

    async def transcribe(self, audio, text, stop):
        await asyncio.sleep(0.02)
        exc = ConnectionResetError("Connection lost")
        exc.stderr_summary = "No GeneralASR asset for language ja"  # type: ignore[attr-defined]
        raise exc


# ---------------------------------------------------------------------------
# AC-1(pipeline) + AC-3 (#1097): AudioPipeline の engine 死ハンドリング
# ---------------------------------------------------------------------------


class TestPipelineEngineDeath:
    """engine が死ぬと ``SttEngineDied`` を即時送出する（#1097）。"""

    async def test_engine_death_raises_stt_engine_died(self, tmp_path):
        """engine が死ぬと即 SttEngineDied を送出する。 # [LOGIC] AC-1"""

        class _DeadEngine:
            async def transcribe(self, audio, text, stop):
                await asyncio.sleep(0.02)
                raise ConnectionResetError("Connection lost")

        capture = _FakeCapture()
        pipeline = AudioPipeline(capture, _DeadEngine())  # record_path=None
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

    async def test_engine_death_leaves_meeting_exactly_once(self, tmp_path):
        """engine 死でも capture teardown（bot_left 相当）は 1 回だけ走る。 # [LOGIC] AC-3"""

        class _DeadEngine:
            async def transcribe(self, audio, text, stop):
                await asyncio.sleep(0.02)
                raise ConnectionResetError("Connection lost")

        capture = _FakeCapture()
        pipeline = AudioPipeline(capture, _DeadEngine())
        q: asyncio.Queue[str] = asyncio.Queue()
        ready = asyncio.Event()

        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
            with pytest.raises(SttEngineDied):
                await asyncio.wait_for(pipeline.stream(q, ready_event=ready), timeout=5)

        assert capture.leave_count == 1, "明示退出は 1 回だけ（#688 の退出保証・非退行）"

    async def test_recording_survives_terminal_engine_death(self, tmp_path):
        """ライブ STT が全滅しても capture を会議終了まで継続する（#2484）。"""
        died = asyncio.Event()
        captured_after_death = asyncio.Event()

        class _DeadEngine:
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

        capture = _Capture()
        wav = tmp_path / "audio.wav"
        pipeline = AudioPipeline(capture, _DeadEngine(), record_path=wav)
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
# #47 AC-14: engine の死で別の engine へ差し替えない
# ---------------------------------------------------------------------------


class TestEngineDeathKeepsTheSameEngine:
    """engine が死んでも ``AudioPipeline`` は engine を差し替えない（#47 AC-14）。

    死の記録は既存のまま: 録音しない経路は ``SttEngineDied`` を送出し、domain が ``stt_engine_died`` に分類する
    （``test_session_join_discipline.py``）。録音する経路は ``audio_live_failed(error_type="SttEngineDied")`` を
    残して原音の WAV を閉じる。
    """

    async def test_without_recording_raises_and_keeps_the_engine(self, tmp_path):
        """録音しない経路: SttEngineDied を送出し、engine は死んだものと同じオブジェクトのまま。 # [LOGIC] AC-14"""
        engine = _DyingEngine()
        pipeline = AudioPipeline(_FakeCapture(), engine)

        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
            with pytest.raises(SttEngineDied):
                await asyncio.wait_for(pipeline.stream(asyncio.Queue(), ready_event=asyncio.Event()), timeout=5)
            # pipeline 自身は何も記録しない（死の記録は domain が SttEngineDied から作る）。
            recorded_nothing = not runlog.events_path.exists()

        assert pipeline._engine is engine
        assert recorded_nothing

    async def test_with_recording_closes_the_wav_and_keeps_the_engine(self, tmp_path):
        """録音する経路: audio_live_failed を残し、WAV を閉じ、engine は差し替わらない。 # [LOGIC] AC-14"""
        import wave

        died = asyncio.Event()

        class _Engine:
            async def transcribe(self, audio, text, stop):
                died.set()
                raise ConnectionResetError("Connection lost")

        class _Capture(_FakeCapture):
            async def stream(self, queue, stop, ready_event=None):
                await died.wait()
                await queue.put(bytes(4800 * 4))

        engine = _Engine()
        wav = tmp_path / "audio.wav"
        pipeline = AudioPipeline(_Capture(), engine, record_path=wav)
        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
            await asyncio.wait_for(pipeline.stream(asyncio.Queue()), timeout=5)
            records = [json.loads(line) for line in runlog.events_path.read_text().splitlines() if line]

        assert pipeline._engine is engine
        assert [r["event"] for r in records] == [
            "audio_live_failed",
            "audio_wav_saved",
            "audio_live_skipped",
            "audio_capture_finished",
        ]
        assert records[0]["payload"]["error_type"] == "SttEngineDied"
        with wave.open(str(wav)) as recording:
            assert recording.getnframes() == 1600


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

        class _DeadEngine:
            async def transcribe(self, audio, text, stop):
                await asyncio.sleep(0.02)
                raise ValueError("bad value(s) in fds_to_keep")

        pipeline = AudioPipeline(_NeverJoiningCapture(), _DeadEngine())
        q: asyncio.Queue[str] = asyncio.Queue()
        ready = asyncio.Event()

        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
            with pytest.raises(SttEngineDied) as ei:
                await asyncio.wait_for(pipeline.stream(q, ready_event=ready), timeout=5)

        assert ei.value.join_reached is False
        assert not ready.is_set(), "参加確定に到達していないことが前提"

    async def test_death_after_join_marks_join_reached_true(self, tmp_path, monkeypatch):
        """参加確定後に死んだ engine の例外は ``join_reached=True``。 # [LOGIC] AC-2"""

        class _DeadEngine:
            async def transcribe(self, audio, text, stop):
                await asyncio.sleep(0.02)
                raise ConnectionResetError("Connection lost")

        pipeline = AudioPipeline(_FakeCapture(), _DeadEngine())  # ready を即 set（参加確定）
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

        class _DeadEngine:
            async def transcribe(self, audio, text, stop):
                await asyncio.sleep(0.02)
                raise ValueError("bad value(s) in fds_to_keep")

        pipeline = AudioPipeline(_FakeCapture(), _DeadEngine())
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
