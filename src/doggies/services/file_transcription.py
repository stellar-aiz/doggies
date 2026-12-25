"""保存済み音声ファイルの文字起こし（#1557）。

ライブの STT（``whisper.stream`` / ``systap.stream``）が PCM ストリーム専用なのに対し、
こちらは「録音済みのファイルを 1 本まるごと転写する」経路。``shepherd ingest`` で
取り込んだ音声に加え、ライブ会議の post-meeting も録音全体を再認識する。
区間分割・再開・成果物の確定は shepherd_transcription が担当する。

どの手段をどの順で試すかは表（``models/transcription.py``）と口（``resolve``）が決める（#3169）。
言語別の標準モデルで認識し、非無音の失敗部分だけ分割して再試行する。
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
import tempfile
import wave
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
    resolve_model_bundle,
)
from doggies.services import speech_analyzer, onnx_speech, speech_models, shepherd_session_manifest
from doggies.services.runlog import current_runlog
from doggies.services.transcription_rules import (
    FILE_TRANSCRIBE_TIMEOUT_SEC,
    STT_MODELS_RECOVERY,
    file_body,
    file_threads,
    require_model,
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
            try:
                item.close()
            except Exception as exc:
                _record(
                    "file_transcription_cleanup_failed",
                    level="warn",
                    target="model",
                    error_type=type(exc).__name__,
                    errno=getattr(exc, "errno", None),
                )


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


async def _decode(loaded: Any, pcm: Any, offset: int) -> str | None:
    if not len(pcm):
        return None
    if not pcm.any():
        return ""
    try:
        async with asyncio.timeout(FILE_TRANSCRIBE_TIMEOUT_SEC):
            text = file_body(await asyncio.to_thread(loaded.run, pcm) or "")
        reason = "ok" if text else "empty"
    except Exception as exc:
        text = None
        reason = type(exc).__name__
    _record(
        "file_transcription_decode",
        engine=onnx_speech.RUNTIME,
        start_sample=offset,
        end_sample=offset + len(pcm),
        reason=reason,
    )
    return text


async def _rescue(path: Path, language: str, pcm: Any, offset: int) -> str | None:
    """音声を project 内の一時ファイルに限定し、導入済みの同言語だけに渡す。"""
    if not speech_analyzer.is_available():
        return None
    with tempfile.TemporaryDirectory(dir=path.parent) as directory:
        part = Path(directory) / "retry.wav"
        with wave.open(str(part), "wb") as out:
            out.setparams((1, 2, 16000, 0, "NONE", ""))
            out.writeframes((pcm * 32768).clip(-32768, 32767).astype("<i2").tobytes())
        text = await speech_analyzer.transcribe_audio(part, to_bcp47(language), timeout=FILE_TRANSCRIBE_TIMEOUT_SEC)
        _record(
            "file_transcription_rescue",
            engine="doggies-speech",
            start_sample=offset,
            end_sample=offset + len(pcm),
            ok=bool(text),
        )
        return file_body(text or "")


async def _recognize_pcm(path: Path, language: str, loaded: Any, pcm: Any) -> tuple[str | None, str | None]:
    text = await _decode(loaded, pcm, 0)
    if text is not None:
        return text, None
    middle = len(pcm) // 2
    if not middle:
        return None, None
    parts = []
    failed = False
    for start, end in ((0, middle), (middle, len(pcm))):
        segment = pcm[start:end]
        part = await _decode(loaded, segment, start)
        if part is None:
            try:
                part = await _rescue(path, language, segment, start)
            except Exception as exc:
                _record("file_transcription_rescue_failed", error_type=type(exc).__name__)
        if part is None:
            failed = True
            _record(
                "file_transcription_gap",
                level="error",
                start_sample=start,
                end_sample=end,
                interval=path.stem if path.stem.replace("-", "").isdigit() else "whole",
            )
        elif part:
            parts.append(part)
    body = (" " if language == "en" else "").join(parts)
    return (None, body or None) if failed else (body, None)


async def _run_onnx_speech(audio_path: Path, language: str, rec: Recognizer, held: Held) -> FileRun:
    threads = min(4, file_threads())
    start = time.monotonic()
    cpu = time.process_time()
    phase = "read_audio"
    try:
        if rec.model is None:
            raise ValueError
        if speech_models.custom(rec.model):
            loader = speech_models.entry(rec.model)["loader"]
            path = speech_models.root(rec.model) / speech_models.source.main_file(loader)
        else:
            loader = resolve_model_bundle(rec.model).loader
            path = model_path_for_key(rec.model)
        pcm, converted = await asyncio.to_thread(onnx_speech.read_pcm, audio_path)

        def load() -> Any:
            missing = _onnx_speech_unready(language, rec)
            if missing:
                _record("file_transcription_unready", model=rec.model, reason=missing.reason)
                raise AudioSourceUnavailable(missing.reason)
            loaded = onnx_speech.Loaded(path, threads, loader=loader)
            _record(
                "file_transcription_runtime_loaded",
                runtime=rec.runtime,
                recognizer=rec.id,
                threads=threads,
                backends=["CPU"],
                load_s=time.monotonic() - start,
            )
            return loaded

        phase = "load"
        loaded = await held.get(rec.id, load)
        phase = "decode"
        text, partial = await _recognize_pcm(audio_path, language, loaded, pcm)
        if text is not None:
            _record("file_transcription_done", engine=rec.runtime, converted_from=converted, chars=len(text))
    except Exception as exc:
        _record(
            "file_transcription_failed",
            level="error",
            phase=phase,
            engine=rec.runtime,
            model=rec.model,
            error_type=type(exc).__name__,
        )
        text = partial = None
    return FileRun(
        text,
        rec.runtime,
        threads=threads,
        partial=partial,
        cpu_s=time.process_time() - cpu,
        timings_ms={"total_ms": (time.monotonic() - start) * 1000},
    )


def _speech_unready(language: str, rec: Recognizer) -> Unready | None:
    if speech_analyzer.is_available():
        return None
    return Unready("doggies-speech（OS 内蔵の認識）が見つかりません", fetchable=False)


def _onnx_speech_unready(language: str, rec: Recognizer) -> Unready | None:
    """配布物 → モデルの順に確かめる。native は読み込まない（設定画面・取り込みからも呼ばれる）。"""
    if not onnx_speech.installed():
        return Unready("ONNX Runtimeがこの環境に入っていません", fetchable=False)
    if rec.model is None:
        return Unready(f"{rec.id} にモデルの指定がありません", fetchable=False)
    try:
        if speech_models.custom(rec.model):
            if not speech_models.ready(rec.model, language):
                return Unready(speech_models.RECOVERY, fetchable=False)
            return None
        # 実行に必要なファイルは配布対象と独立に決める。
        for key in resolve_model_bundle(rec.model).files:
            require_model(
                model_path_for_key(key), MODELS[key], language=language, model_key=key, recovery=STT_MODELS_RECOVERY
            )
    except AudioSourceUnavailable as e:
        return Unready(str(e), fetchable=True)
    except Exception as e:  # noqa: BLE001 — 開始時の確認。理由を残して、実行の側の失敗の記録に任せる
        return Unready(f"{type(e).__name__}: {e}", fetchable=True)
    return None


_RUNTIMES: dict[str, _Runtime] = {
    "doggies-speech": _Runtime(_run_speech, _speech_unready, lambda: speech_analyzer.find_binary(), None),
    onnx_speech.RUNTIME: _Runtime(
        _run_onnx_speech,
        _onnx_speech_unready,
        lambda: None,
        lambda run: (dict(run.timings_ms or {}), []),
        in_process=True,
        formats=frozenset({"onnx"}),
    ),
}


def session_plan(directory: Path, language: str) -> Plan:
    key = shepherd_session_manifest.read(directory).get("speech_model")
    if key is None:
        return plan(language)
    if key and (not isinstance(key, str) or not speech_models.custom(key)):
        raise AudioSourceUnavailable(speech_models.RECOVERY)
    if key and key not in speech_models.registry()["items"]:
        # 録音終了後に削除済み。新しい識別子で先行結果を全て無効化する。
        return plan(language)
    return plan(language, key)


def plan(language: str, selected: str | None = None) -> Plan:
    """会議後の文字起こしの手段を、この PC でそろっているかから決める（#3169）。"""
    key = speech_models.selection(language) if selected is None else selected
    return resolve(
        Purpose.POST_MEETING, language, lambda rec: _RUNTIMES[rec.runtime].unready(language, rec), selected=key
    )


def required_paths(rec: Recognizer) -> list[Path | None]:
    """行が要るファイル（実行ファイル、モデル）の置き場。実行ファイルが見つからなければ ``None``。"""
    paths = [_RUNTIMES[rec.runtime].binary()]
    if rec.model is not None:
        if speech_models.custom(rec.model):
            try:
                return [*paths, *speech_models.files(rec.model)]
            except speech_models.Refused:
                return [*paths, None]
        paths.extend(model_path_for_key(k) for k in resolve_model_bundle(rec.model).files)
    return paths


def timings(run: FileRun) -> tuple[dict[str, float], list[str]]:
    """転写 1 回の計算時間の内訳と、拾えなかった項目の名前（#2954）。内訳を出さない実行基盤では空。"""
    runtime = _RUNTIMES.get(run.engine)
    if runtime is None or runtime.timings is None:
        return {}, []
    return runtime.timings(run)


def in_use() -> list[dict[str, str | None]]:
    """会議の言語ごとに、この PC でいま使われる手段（そろっている先頭）とそのモデルの名前（#3172）。

    desktop の設定画面が表示する。そろっている手段が無ければ ``recognizer`` は ``None``。
    モデルを持たない手段（OS 内蔵の認識）は ``model_name`` が ``None``。
    """
    found: list[dict[str, str | None]] = []
    for language in SUPPORTED_LANGUAGES:
        chosen = plan(language).chosen
        model = None
        if chosen and chosen.model:
            if speech_models.custom(chosen.model):
                row = speech_models.entry(chosen.model)
                model = f"{row['repo']} · {row['revision'][:8]}"
            else:
                model = MODELS[chosen.model].name
        found.append({"language": language, "recognizer": chosen.id if chosen else None, "model_name": model})
    return found


def unavailable_reason() -> str | None:
    """ファイル転写が実行できない理由（導線つき）。実行できるなら ``None``。

    標準モデルを必須とする。不足時は、doggies が取得を案内できる手段の
    理由（モデルの取得方法つき）を返す。案内できる理由が無ければ（ONNX Runtime が入らない PC など）、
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

    ``recognizers`` の順に試し、標準認識器内で分割再試行と補完を完結させる。呼び出し側が始めた
    時点で決めた手段（:func:`plan` の ``candidates``）を渡す（途中で設定を変えてもモデルを混ぜない。#2993）。
    ここは adapter 境界なので例外を外へ出さず、理由を RunLog に残して本文 ``None`` を返す。

    ``language``（ISO 639-1）は呼び出し側が録音を始めたときの言語を渡す。doggies-speech へは BCP 47 に
    直して渡し、ONNX Runtime へはそのまま渡す。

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
            if runtime.in_process or run.text:
                break
        return run
    finally:
        if own:
            held.close()
