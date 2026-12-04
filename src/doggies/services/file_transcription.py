"""保存済み音声ファイルの文字起こし（#1557）。

ライブの STT（``whisper.stream`` / ``systap.stream``）が PCM ストリーム専用なのに対し、
こちらは「録音済みのファイルを 1 本まるごと転写する」経路。``shepherd ingest`` で
取り込んだ音声に加え、ライブ会議の post-meeting も録音全体を再認識する。
区間分割・再開・成果物の確定は shepherd_transcription が担当する。

どの手段をどの順で試すかは表（``models/transcription.py``）と口（``resolve``）が決める（#3169）。
いまの順位は **OS ネイティブ STT > Qwen3-ASR**（#3172。whisper-cli の行は #3176 で外した）:

1. ``doggies-speech``（Apple SpeechAnalyzer, macOS 26+）
2. ``transcribe-cpp:qwen3-asr-0.6b``（transcribe.cpp。Windows ではこれが既定。日本語も英語も扱う）

ここが受け持つのは、手段ごとの実行基盤の差し込み（``_RUNTIMES``）と、そろっているかの確認。
doggies の処理の中に読み込む実行基盤（``in_process``）は、録音 1 本の間モデルを持ち続け（:class:`Held`）、
試す間を呼び出し側の「始めた印」で囲む（``attempt``）。
どちらも無い環境では転写できないので、取り込みを受け付ける前に :func:`unavailable_reason`
で弾く（未議事録セッションが黙って積まれるのを防ぐ）。
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import logging
import time
from collections.abc import Awaitable, Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

from doggies.domain.shepherd.ports import AudioSourceUnavailable
from doggies.domain.shepherd.types import DEFAULT_LANGUAGE, SUPPORTED_LANGUAGES, to_bcp47
from doggies.models.transcription import (
    MODELS,
    FileRun,
    Plan,
    Purpose,
    Recognizer,
    Unready,
    model_path_for_key,
    resolve,
)
from doggies.services import speech_analyzer, transcribe_cpp
from doggies.services.runlog import current_runlog
from doggies.services.transcription_rules import (
    FILE_TRANSCRIBE_TIMEOUT_SEC,
    STT_MODELS_RECOVERY,
    file_body,
    file_threads,
    require_model,
    strip_special_tokens,
)

log = logging.getLogger(__name__)


def _record(event: str, *, level: str = "info", **payload: object) -> None:
    runlog = current_runlog()
    if runlog is None:
        return
    runlog.event_sync(event, stage="post_meeting", level=level, **payload)


#: 処理の中に読み込む手段を試す間を囲む口（呼び出し側が「始めた印」を書いて消す。#3170）。
Attempt = Callable[[Recognizer], AbstractContextManager[None]]
T = TypeVar("T")


class Held:
    """1 本の録音を文字起こしする間、処理の中に読み込んだまま持つもの（#3170）。

    最初の 1 回だけ読み込み、失敗も覚えて（区間ごとに読み直さない）、最後に閉じる。作るのも閉じるのも
    呼び出し側（``shepherd_transcription`` は録音 1 本につき 1 つ）。
    """

    def __init__(self) -> None:
        self._items: dict[str, Any] = {}
        self._errors: dict[str, Exception] = {}

    async def get(self, key: str, load: Callable[[], T]) -> T:
        if key in self._errors:
            # 覚えた例外の traceback を毎回捨てる（区間ごとの frame と音声を抱え込まない）。
            raise self._errors[key].with_traceback(None)
        if key not in self._items:
            try:
                self._items[key] = await asyncio.to_thread(load)
            except Exception as exc:
                self._errors[key] = exc
                raise
        return self._items[key]

    def close(self) -> None:
        items, self._items, self._errors = list(self._items.values()), {}, {}
        for item in items:
            item.close()


@dataclass(frozen=True)
class _Runtime:
    """実行基盤の差し込み 1 つ。表の ``Recognizer.runtime`` から引く。"""

    run: Callable[[Path, str, Recognizer, Held], Awaitable[FileRun]]
    unready: Callable[[str, Recognizer], Unready | None]
    binary: Callable[[], Path | None]
    """実行ファイル。処理の中に読み込む実行基盤には無いので ``None`` を返す。"""
    timings: Callable[[FileRun], tuple[dict[str, float], list[str]]] | None
    """計算時間の内訳と、拾えなかった項目の名前を読む。内訳を出さない実行基盤は ``None``。"""
    in_process: bool = False
    """doggies の処理の中に読み込むか。落ちると doggies ごと落ちるので、試す間を「始めた印」で囲む。"""
    formats: frozenset[str] = frozenset()
    """読めるモデルのファイルの形式（``Model.format``）。表の行の組み合わせが成り立つかを、表の不変則のテストが読む。"""


async def _run_speech(audio_path: Path, language: str, rec: Recognizer, held: Held) -> FileRun:
    # バイナリが無ければ transcribe_audio 自身が None を返す。
    text = await speech_analyzer.transcribe_audio(audio_path, to_bcp47(language), timeout=FILE_TRANSCRIBE_TIMEOUT_SEC)
    if text:
        _record("file_transcription_done", engine="doggies-speech", chars=len(text))
    return FileRun(text or None, "doggies-speech")


def _load_transcribe_cpp(rec: Recognizer, model_path: Path) -> transcribe_cpp.Loaded:
    """モデルを読み込み、読み込んだことを 1 回だけ残す（録音 1 本につき 1 回。doctor が読む）。"""
    loaded = transcribe_cpp.Loaded(model_path, threads=file_threads())
    _record(
        "file_transcription_runtime_loaded",
        runtime=transcribe_cpp.RUNTIME,
        recognizer=rec.id,
        model=rec.model,
        model_file=model_path.name,
        version=loaded.version,
        provider=loaded.provider,
        backends=loaded.backends,
        threads=loaded.threads,
        priority=loaded.priority,
        import_s=loaded.import_s,
        load_s=loaded.load_s,
        arch=loaded.arch,
        variant=loaded.variant,
        log_file=loaded.log_path.name if loaded.log_path else None,
    )
    return loaded


async def _transcribe_cpp_interval(
    loaded: transcribe_cpp.Loaded, pcm: Any, language: str, rec: Recognizer, interval: str, tokens: dict[str, Any]
) -> _Interval:
    """1区間の本文を返す。Qwenの反復だけ一度二分し、両側が有効なときだけ区間の本文にする（#3306）。

    小区間はメモリ内の試行に限り、保存・進捗・再開の単位にしない。時間予算も元の1区間で共有する。
    救済した区間のnative内訳は初回失敗分が欠けるため返さず、未取得として扱う。
    片側が失敗してももう片側を試し、片側だけ成功したら本文なし・``partial`` と失敗した側の理由を返す（#3507）。
    取消はもう片側を試さず上げる。
    """
    deadline = time.monotonic() + FILE_TRANSCRIBE_TIMEOUT_SEC

    async def attempt(start: int, end: int, number: int) -> tuple[str, dict[str, float]]:
        began = time.monotonic()
        fields: dict[str, Any] = {}
        try:
            remaining = deadline - began
            if remaining <= 0:
                raise TimeoutError("区間の認識時間上限に達しました")
            text, timings, _ = await transcribe_cpp.transcribe(loaded, pcm[start:end], language, timeout=remaining)
            text, removed, dropped = strip_special_tokens(text)
            tokens["removed_tokens"].extend(removed)
            tokens["dropped_chars"] += dropped
            body = file_body(text)
            if not body:
                raise ValueError("転写結果が空でした")
            fields.update(ok=True, timings_ms=timings, chars=len(body))
            return body, timings
        except BaseException as exc:
            fields.update(ok=False, error_type=type(exc).__name__)
            raise
        finally:
            _record(
                "file_transcription_attempt",
                engine=transcribe_cpp.RUNTIME,
                recognizer=rec.id,
                interval=interval,
                attempt=number,
                start_sample=start,
                end_sample=end,
                elapsed_s=round(time.monotonic() - began, 3),
                **fields,
            )

    try:
        return _Interval(*await attempt(0, len(pcm), 1))
    except loaded.repetition_error:
        middle = len(pcm) // 2
        if rec.model != "qwen3-asr-0.6b" or not 0 < middle < len(pcm):
            raise
        tokens["recovery_attempted"] = True
    left = await _settle(attempt(0, middle, 2))
    right = await _settle(attempt(middle, len(pcm), 3))
    if isinstance(left, str) and isinstance(right, str):
        tokens["recovered"] = True
        return _Interval(f"{left}\n{right}", {})
    if isinstance(left, Exception) and isinstance(right, Exception):
        raise left
    if isinstance(left, str):
        side, partial, cause = "first_half", left, right
    else:
        side, partial, cause = "second_half", str(right), left
    tokens.update(partial=side, partial_chars=len(partial))
    return _Interval(None, {}, partial=partial, cause=cause if isinstance(cause, Exception) else None)


@dataclass(frozen=True)
class _Interval:
    """1区間の認識の結果。``body`` が ``None`` なら、救済で片側だけ認識できた（#3507）。"""

    body: str | None
    timings: dict[str, float]
    partial: str | None = None
    cause: Exception | None = None
    """認識できなかった側の理由（``body`` が ``None`` のとき）。"""


async def _settle(trial: Awaitable[tuple[str, dict[str, float]]]) -> str | Exception:
    """片側の試行の本文か、失敗した理由。もう片側を試してから決めるため、ここでは上げない（取消は上げる）。"""
    try:
        return (await trial)[0]
    except Exception as exc:  # noqa: BLE001 — 理由は試行の記録に残っている
        return exc


async def _run_transcribe_cpp(audio_path: Path, language: str, rec: Recognizer, held: Held) -> FileRun:
    """transcribe.cpp で 1 区間を転写する。読み込みは録音 1 本につき 1 回（``held``）。

    例外は外へ出さず、どこで（``phase``）何が起きたかを残して本文 ``None`` を返す（表の次の手段へ進む）。
    止める合図（``CancelledError``）だけは上げる。
    """
    phase = "read_audio"
    loaded: transcribe_cpp.Loaded | None = None
    # 本文から取り除いた特殊トークンの名前と、終わりの目印の後ろで捨てた文字数（#3172。中身は残さない）。
    tokens: dict[str, Any] = {"removed_tokens": [], "dropped_chars": 0}
    # 16 kHz・mono に直して渡したときの元の形式と、直すのにかかった時間（#3215。直していなければ None）。
    converted: dict[str, Any] | None = None
    cpu_started: float | None = None
    partial: str | None = None
    try:
        pcm, converted = await asyncio.to_thread(transcribe_cpp.read_pcm, audio_path)
        phase = "load"
        if rec.model is None:
            raise ValueError(f"{rec.id} にモデルの指定がありません")
        model_path = model_path_for_key(rec.model)
        loaded = await held.get(f"{rec.runtime}:{model_path}", lambda: _load_transcribe_cpp(rec, model_path))
        phase = "run"
        cpu_started = time.process_time()
        result = await _transcribe_cpp_interval(loaded, pcm, language, rec, audio_path.stem, tokens)
        if result.body is None:
            # 片側だけ認識できた。区間は失敗として、認識できなかった側の理由を残す（#3507）。
            partial = result.partial
            raise result.cause or RuntimeError("救済で片側だけ認識できました")
        body, timings = result.body, result.timings
    except Exception as e:  # noqa: BLE001 — adapter 境界。post-meeting をクラッシュさせない
        _record(
            "file_transcription_failed",
            level="error",
            engine=transcribe_cpp.RUNTIME,
            recognizer=rec.id,
            phase=phase,
            error_type=type(e).__name__,
            error=str(e)[:500],
            converted_from=converted,
            interval=audio_path.stem,
            **tokens,
        )
        return FileRun(
            None,
            transcribe_cpp.RUNTIME,
            threads=loaded.threads if loaded else None,
            priority=loaded.priority if loaded else "default",
            cpu_s=round(time.process_time() - cpu_started, 3) if cpu_started is not None else None,
            partial=partial,
        )
    _record(
        "file_transcription_done",
        engine=transcribe_cpp.RUNTIME,
        interval=audio_path.stem,
        recognizer=rec.id,
        chars=len(body),
        converted_from=converted,
        **tokens,
    )
    return FileRun(
        body,
        transcribe_cpp.RUNTIME,
        threads=loaded.threads,
        priority=loaded.priority,
        timings_ms=timings,
        cpu_s=round(time.process_time() - cpu_started, 3),
    )


def _speech_unready(language: str, rec: Recognizer) -> Unready | None:
    if speech_analyzer.is_available():
        return None
    return Unready("doggies-speech（OS 内蔵の認識）が見つかりません", fetchable=False)


def _transcribe_cpp_unready(language: str, rec: Recognizer) -> Unready | None:
    """配布物 → モデルの順に確かめる。native は読み込まない（設定画面・取り込みからも呼ばれる）。"""
    if not transcribe_cpp.installed():
        return Unready("transcribe.cpp（transcribe-cpp）がこの環境に入っていません", fetchable=False)
    if rec.model is None:
        return Unready(f"{rec.id} にモデルの指定がありません", fetchable=False)
    try:
        # 取得方法の案内は固定の文（#3191）。既定の取得（deps ensure --stt-models）で入るモデルなので、
        # 設定の書き方は案内しない。
        require_model(
            model_path_for_key(rec.model),
            MODELS[rec.model],
            language=language,
            model_key=rec.model,
            recovery=STT_MODELS_RECOVERY,
        )
    except AudioSourceUnavailable as e:
        return Unready(str(e), fetchable=True)
    except Exception as e:  # noqa: BLE001 — 開始時の確認。理由を残して、実行の側の失敗の記録に任せる
        return Unready(f"{type(e).__name__}: {e}", fetchable=True)
    return None


_RUNTIMES: dict[str, _Runtime] = {
    "doggies-speech": _Runtime(_run_speech, _speech_unready, lambda: speech_analyzer.find_binary(), None),
    transcribe_cpp.RUNTIME: _Runtime(
        _run_transcribe_cpp,
        _transcribe_cpp_unready,
        lambda: None,
        lambda run: (
            dict(run.timings_ms or {}),
            [name for name in ("mel_ms", "encode_ms", "decode_ms") if name not in (run.timings_ms or {})],
        ),
        in_process=True,
        formats=frozenset({"ggml", "gguf"}),
    ),
}


def plan(language: str) -> Plan:
    """会議後の文字起こしの手段を、この PC でそろっているかから決める（#3169）。"""
    return resolve(Purpose.POST_MEETING, language, lambda rec: _RUNTIMES[rec.runtime].unready(language, rec))


def required_paths(rec: Recognizer) -> list[Path | None]:
    """行が要るファイル（実行ファイル、モデル）の置き場。実行ファイルが見つからなければ ``None``。"""
    paths = [_RUNTIMES[rec.runtime].binary()]
    if rec.model is not None:
        paths.append(model_path_for_key(rec.model))
    return paths


def timings(run: FileRun) -> tuple[dict[str, float], list[str]]:
    """転写 1 回の計算時間の内訳と、拾えなかった項目の名前（#2954）。内訳を出さない実行基盤では空。"""
    runtime = _RUNTIMES.get(run.engine)
    if runtime is None or runtime.timings is None:
        return {}, []
    return runtime.timings(run)


def in_use() -> list[dict[str, str | None]]:
    """会議の言語ごとに、この PC でいま使われる手段（そろっている先頭）とそのモデルの名前（#3172）。

    desktop の設定画面が表示する（選択はさせない）。そろっている手段が無ければ ``recognizer`` は ``None``。
    モデルを持たない手段（OS 内蔵の認識）は ``model_name`` が ``None``。
    """
    found: list[dict[str, str | None]] = []
    for language in SUPPORTED_LANGUAGES:
        chosen = plan(language).chosen
        model = MODELS[chosen.model].name if chosen is not None and chosen.model is not None else None
        found.append({"language": language, "recognizer": chosen.id if chosen else None, "model_name": model})
    return found


def unavailable_reason() -> str | None:
    """ファイル転写が実行できない理由（導線つき）。実行できるなら ``None``。

    そろっている手段が 1 つでもあれば足りる。1 つも無ければ、doggies が取得を案内できる手段の
    理由（モデルの取得方法つき）を返す。案内できる理由が無ければ（transcribe.cpp が入らない PC など）、
    すべての理由を返す（空の文面で取り込みを断らない）。
    """
    found = plan(DEFAULT_LANGUAGE)
    if found.chosen is not None:
        return None
    fetchable = [unready.reason for _, unready in found.unready if unready.fetchable]
    return "\n".join(fetchable or [unready.reason for _, unready in found.unready])


async def run_file(
    audio_path: Path,
    language: str = DEFAULT_LANGUAGE,
    *,
    recognizers: Sequence[Recognizer],
    held: Held | None = None,
    attempt: Attempt | None = None,
) -> FileRun:
    """音声ファイルを転写し、本文と観測値（どの engine で、何に時間を使ったか）を返す。

    本文は転写できなければ ``None``。

    ``recognizers`` の順に試し、本文が得られたところで止める（空 / 失敗なら次の手段へ。ライブ経路が
    ``SpeechAnalyzerEngine.is_available()`` を優先しつつ fallback するのと同じ形）。呼び出し側が始めた
    時点で決めた手段（:func:`plan` の ``candidates``）を渡す（途中で設定を変えてもモデルを混ぜない。#2993）。
    ここは adapter 境界なので例外を外へ出さず、理由を RunLog に残して本文 ``None`` を返す。

    ``language``（ISO 639-1）は呼び出し側が録音を始めたときの言語を渡す。doggies-speech へは BCP 47 に
    直して渡し、transcribe.cpp へはそのまま渡す。

    ``held`` は録音 1 本の間、処理の中に読み込んだものを持ち続ける入れ物（省くとこの呼び出しの間だけ）。
    ``attempt`` は処理の中に読み込む手段を試す間を囲む口で、呼び出し側が「始めた印」を書いて消す（#3170）。
    """
    if not audio_path.is_file():
        log.debug("audio file not found: %s", audio_path)
        return FileRun(None, "none")
    own = held is None
    held = held or Held()
    try:
        run = FileRun(None, "none")
        for rec in recognizers:
            runtime = _RUNTIMES[rec.runtime]
            with attempt(rec) if attempt is not None and runtime.in_process else contextlib.nullcontext():
                run = dataclasses.replace(await runtime.run(audio_path, language, rec, held), model=rec.model)
            if run.text:
                break
        return run
    finally:
        if own:
            held.close()
