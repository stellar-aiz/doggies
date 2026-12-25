"""会議録音の区間別転写・再開・最終稿確定。ライブ転写は入力の代替に限る。

doggies の処理の中に読み込む手段（ONNX Runtime）は、落ちると doggies ごと落ちる。区間を処理する前に
「この区間を、この手段で始めた」という印を区間の結果と同じ場所に残し、試し終われば消す。次に動いたとき、
結果が無いのに印だけが残っている区間は「前回その手段が終わらなかった」（落ちたか、外から止められた）と
みなし、その区間だけ、その手段を飛ばして表の次の手段で処理する。印はその区間の結果を保存したときに消す。
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
import os
import statistics
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
import tempfile
import wave
from typing import Any

from doggies.domain.shepherd.events import audio_source_label
from doggies.models.transcription import (
    MODELS,
    QUIET_RULE,
    FileRun,
    Plan,
    Recognizer,
    frame_loudness,
    quiet_frame_samples,
    quietest_bounds,
)
from doggies.services import (
    file_transcription,
    speech_models,
    shepherd_host_metrics as metrics,
    shepherd_session_manifest,
    shepherd_transcription_candidates,
)
from doggies.services.runlog import current_runlog

#: 区間ごとの進み具合の受け口（desktop の画面・wire へ渡す）。値は ``_progress_payload`` の形。
ProgressCallback = Callable[[dict[str, Any]], None]


@dataclass(frozen=True)
class TranscriptionResult:
    text: str
    complete: bool
    incomplete_ranges: tuple[str, ...] = ()


def _event(name: str, *, level: str = "info", **data: object) -> None:
    runlog = current_runlog()
    if runlog is not None:
        runlog.event_sync(name, stage="post_meeting", level=level, **data)


def _hash_file(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def _identity(audio: Path, plan: Plan) -> str:
    """入力とモデル・実行ファイルの更新を跨いで途中結果を流用しない。

    資源は試す順の手段が要るファイル（実行ファイルとモデル）で、そろっているかを問わず実在するものだけを数える。
    ``model`` は録音 1 本を代表する行（区間の切り方と同じ行。#3217）のモデルで、OS 内蔵の認識なら ``None``。
    whisper-cli の行を外した版（#3176）とこの決め方の版（#3217）で値が変わり、更新をまたいだ途中結果は 1 回やり直しに
    なる（CTO 決定 2026-11-14）。モデルのファイルが後からそろったときも、資源が増えるので値が変わる。版は入れない。

    切る位置を静かな所に寄せる切り方（#3175）のときだけ、切り方・上限・規則の版を足す（固定の切り方の値は変えない）。
    """
    paths = [path for rec in plan.candidates for path in file_transcription.required_paths(rec)]
    resources = []
    for path in paths:
        if path is not None and path.is_file():
            stat = path.stat()
            resources.append((str(path), stat.st_size, stat.st_mtime_ns))
    spec: dict[str, Any] = {
        "schema": 1,
        "audio": _hash_file(audio),
        "language": plan.language,
        "chunk_seconds": plan.chunking.seconds,
        "model": plan.model,
        "resources": resources,
    }
    if plan.chunking.kind != "fixed":
        spec["chunking"] = {"kind": plan.chunking.kind, "seconds": plan.chunking.seconds, "rule": QUIET_RULE}
    return hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()


def _record_plan(plan: Plan) -> None:
    """試す手段と、外した手段・そろっていない手段とその理由を残す（#3169）。doctor が読む。"""
    extra = {}
    if plan.model and speech_models.custom(plan.model) and plan.chosen:
        item = speech_models.entry(plan.model)
        extra = {"revision": item["revision"], "loader": item["loader"]}
    _event(
        "file_transcription_recognizers",
        **extra,
        purpose=plan.purpose.value,
        language=plan.language,
        model=plan.model,
        chunking=plan.chunking.kind,
        chunk_seconds=plan.chunking.seconds,
        chosen=plan.chosen.id if plan.chosen else None,
        candidates=[rec.id for rec in plan.candidates],
        unready=[{"id": rec.id, "reason": u.reason, "fetchable": u.fetchable} for rec, u in plan.unready],
        dropped=[{"id": d.recognizer.id, "reason": d.reason} for d in plan.dropped],
    )


#: 音の大きさを測るときに 1 回に読む枠の数（メモリが録音の長さによらないよう、少しずつ読む）。
_LOUDNESS_READ_FRAMES = 1024


def _loudness(source: wave.Wave_read, frame: int) -> Any:
    """録音を少しずつ読み、枠ごとの音の大きさを並べる（持つのは枠ごとの値だけ）。読み終えたら先頭へ戻す。"""
    import numpy as np

    channels = source.getnchannels()
    parts = []
    try:
        while chunk := source.readframes(frame * _LOUDNESS_READ_FRAMES):
            parts.append(frame_loudness(chunk, channels, frame))
    finally:
        source.rewind()
    return np.concatenate(parts) if parts else np.zeros(0, dtype=np.int64)


def _bounds(source: wave.Wave_read, plan: Plan, identity: str) -> list[tuple[int, int]]:
    """録音を区間に切る境界を決め、``file_transcription_bounds`` に残す（#3175）。ブロックする。

    固定の切り方は、いまの式のまま。静かな所に寄せる切り方は、音の大きさを測って :func:`quietest_bounds` で決める。
    同じ録音からは必ず同じ境界が決まるので、保存せず、再開のときも決め直す。上限以下の録音は測らない。
    16 bit でない WAV と、測る途中で失敗したとき（読み込みのエラーなど）は、上限で切って続け、そのことを warn で残す。
    """
    began = time.monotonic()
    frames, rate_hz = source.getnframes(), source.getframerate()
    chunking = plan.chunking
    observed: dict[str, Any] = {}
    level = "info"
    if chunking.kind == "fixed":
        stride = rate_hz * chunking.seconds
        bounds = [(start, min(start + stride, frames)) for start in range(0, frames, stride)]
    else:
        loudness = None
        if frames <= chunking.seconds * rate_hz:
            observed["measured"] = "not_needed"  # 1 区間で収まる（切る位置が無い）
        elif source.getsampwidth() != 2:
            level = "warn"
            observed.update(measured="unsupported_sample_width", sample_width=source.getsampwidth())
        else:
            frame = quiet_frame_samples(rate_hz)
            try:
                loudness = _loudness(source, frame)
            except Exception as exc:  # noqa: BLE001 — 測れなくても、上限で切って文字起こしは続ける
                level = "warn"
                observed.update(measured="loudness_failed", error_type=type(exc).__name__, error=str(exc)[:300])
            else:
                observed.update(measured="loudness", frame_samples=frame, loudness_frames=len(loudness))
        bounds = quietest_bounds(frames, rate_hz, chunking, loudness)
    lengths = sorted((end - start) / rate_hz for start, end in bounds) if rate_hz else []
    _event(
        "file_transcription_bounds",
        level=level,
        identity=identity,
        chunking=chunking.kind,
        max_seconds=chunking.seconds,
        intervals=len(bounds),
        length_s={
            "min": round(lengths[0], 2) if lengths else None,
            "median": round(statistics.median(lengths), 2) if lengths else None,
            "max": round(lengths[-1], 2) if lengths else None,
        },
        decide_s=round(time.monotonic() - began, 3),
        **observed,
    )
    return bounds


def _atomic_text(path: Path, text: str) -> None:
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as tmp:
        temporary = Path(tmp.name)
        tmp.write(text)
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _capture_gaps(session_dir: Path) -> dict[str, dict]:
    """session の音源の状態のうち、未取得・不完全だった音源（名前 → 状態）。記録が無い・壊れていれば空。"""
    sources, legacy = shepherd_session_manifest.read_section(session_dir, "sources")
    if legacy is not None:
        _event("session_record_legacy", section="sources", file=legacy)
    return {
        name: state
        for name, state in sources.items()
        if isinstance(state, dict) and (state.get("incomplete") or state.get("started_at") is None)
    }


def _describe_gap(state: dict) -> str:
    started_at, ended_at = state.get("started_at"), state.get("ended_at")
    if started_at is None or state.get("frames") == 0:
        return "取得できず（0 秒）"
    if ended_at is None:
        return "一部欠落"
    seconds = round(ended_at - started_at)
    span = f"{datetime.fromtimestamp(started_at):%H:%M:%S}〜{datetime.fromtimestamp(ended_at):%H:%M:%S}"
    return f"一部欠落（取得できたのは {span} の {seconds} 秒）"


def capture_gap_notice(session_dir: Path) -> str:
    """会議後の要約・通知の冒頭に置く、欠けた音源の 1 行（#2570）。欠落が無ければ空文字。

    LLM の要約に任せず決定論的に書く。読み手が欠落の範囲を知らずに議事録を読まないようにするため。
    """
    gaps = _capture_gaps(session_dir)
    if not gaps:
        return ""
    parts = [f"{audio_source_label(name)}: {_describe_gap(state)}" for name, state in gaps.items()]
    return f"【録音の制約】{' / '.join(parts)}。欠けた音源の発言は議事録に含まれていません。"


def _capture_notice(audio: Path, text: str) -> str:
    if not text:
        return text
    missing = list(_capture_gaps(audio.parent))
    if not missing:
        return text
    return (
        f"【録音の制約】{', '.join(missing)} の音声は未取得または不完全です。欠落を推測で補わないでください。\n\n{text}"
    )


def _publish(audio: Path, text: str) -> None:
    """既存稿は内容hash別に保管し、新稿の全体が揃った時だけ置き換える。"""
    final = audio.parent / "transcript.txt"
    if final.exists() and final.read_text(encoding="utf-8") != text:
        previous = final.read_bytes()
        digest = hashlib.sha256(previous).hexdigest()
        archive = audio.parent / "transcripts"
        archive.mkdir(exist_ok=True)
        saved = archive / f"{digest}.txt"
        if not saved.exists():
            saved.write_bytes(previous)
    _atomic_text(final, text)


@dataclass
class _IntervalStart:
    wall: float
    awake: float
    clock: str
    children: tuple[float, float] | None
    system: metrics.SystemSnapshot
    others: tuple[int | None, str]


def _interval_start() -> _IntervalStart:
    awake, clock = metrics.awake_clock()
    return _IntervalStart(
        wall=time.time(),
        awake=awake,
        clock=clock,
        children=metrics.children_cpu_snapshot(),
        system=metrics.system_snapshot(),
        others=metrics.running_transcribers(),
    )


def _interval_fields(start: _IntervalStart, run: FileRun | None) -> dict[str, Any]:
    """区間の前後の差から、時間・スリープ・CPU・メモリ・実行基盤の内訳を 1 つの dict にする（#2954）。"""
    awake_now, _ = metrics.awake_clock()
    system = metrics.system_snapshot()
    elapsed = time.time() - start.wall
    awake_elapsed = awake_now - start.awake
    unavailable: list[str] = sorted(set(start.system.unavailable) | set(system.unavailable))
    child: metrics.ChildUsage | None = None
    if run is not None and run.cpu_s is not None:
        # 処理の中で動かした実行基盤（#3170）。子プロセスは無いので、その転写に使ったプロセスの CPU 時間を使う。
        child = metrics.ChildUsage(run.cpu_s, None, "in_process_process_time")
    if child is None and start.children is not None:
        after = metrics.children_cpu_snapshot()
        if after is not None:
            child = metrics.ChildUsage(
                round(after[0] - start.children[0], 3), round(after[1], 1), "getrusage_children_max_rss"
            )
    if child is None or child.cpu_s is None:
        unavailable.append("child_cpu")
    fields: dict[str, Any] = {
        "elapsed_s": round(elapsed, 3),
        "awake_elapsed_s": round(awake_elapsed, 3),
        "slept_s": round(max(0.0, elapsed - awake_elapsed), 3),
        "clock": start.clock,
        "engine": run.engine if run else None,
        "threads": run.threads if run else None,
        "priority": run.priority if run else None,
        "returncode": run.returncode if run else None,
        "child_cpu_s": child.cpu_s if child else None,
        "child_peak_memory_mb": child.peak_memory_mb if child else None,
        "child_usage_source": child.source if child else None,
        "cores_used": round(child.cpu_s / awake_elapsed, 2) if child and child.cpu_s and awake_elapsed > 0 else None,
        "system_cpu_percent": metrics.system_cpu_percent(start.system, system),
        "load_avg_1m": system.load_avg_1m,
        "memory_available_mb_start": start.system.memory_available_mb,
        "memory_available_mb_end": system.memory_available_mb,
        "memory_total_mb": system.memory_total_mb,
        "other_transcribers": start.others[0],
        "other_transcribers_source": start.others[1],
    }
    if run is not None:
        timings, missing = file_transcription.timings(run)
        fields.update(timings)
        unavailable.extend(missing)
    fields["unavailable"] = unavailable
    return fields


@dataclass
class _Tally:
    """会議後の文字起こし全体の集計（``file_transcription_finalized`` と進み具合に使う）。"""

    audio_total_s: float
    intervals: int
    reused: int = 0
    recognized: int = 0
    failed: int = 0
    slept_s: float = 0.0
    audio_done_s: float = 0.0
    #: 認識した（無音でない）区間の ``(音声の秒, スリープを除く処理秒)``。
    spoken: list[tuple[float, float]] = field(default_factory=list)

    @property
    def done(self) -> int:
        return self.reused + self.recognized + self.failed

    def rate(self, last: int | None = None) -> float | None:
        """音声 1 秒あたりの処理秒（スリープを除く）。``last`` があれば直近その区間数だけで出す。"""
        window = self.spoken[-last:] if last else self.spoken
        audio = sum(a for a, _ in window)
        return round(sum(s for _, s in window) / audio, 3) if audio > 0 else None


def _progress_payload(tally: _Tally) -> dict[str, Any]:
    rate = tally.rate(last=5)
    remaining = max(0.0, tally.audio_total_s - tally.audio_done_s)
    return {
        "done": tally.done,
        "total": tally.intervals,
        "audio_position_s": round(tally.audio_done_s, 1),
        "audio_total_s": round(tally.audio_total_s, 1),
        "seconds_per_audio_second": rate,
        "eta_s": round(remaining * rate) if rate is not None else None,
    }


_MARK_SUFFIX = ".started"


def _mark_path(work: Path, interval: str, rec: Recognizer) -> Path:
    # 手段ごとに分ける（上書きで記録が消えない）。``:`` は Windows のファイル名に使えない。
    return work / f"{interval}.{rec.id.replace(':', '_')}{_MARK_SUFFIX}"


def _mark_failed(action: str, path: Path, exc: Exception) -> None:
    """印の読み書きに失敗しても処理は止めない。失敗したことだけを残す。"""
    _event(
        "file_transcription_mark_failed",
        level="warn",
        action=action,
        file=path.name,
        error_type=type(exc).__name__,
        error=str(exc)[:300],
    )


def _attempt(work: Path, interval: str) -> file_transcription.Attempt:
    """処理の中に読み込む手段を試す間だけ、その区間に「始めた印」を置く口（``file_transcription.run_file`` が使う）。

    試し終われば（成功・失敗・止める合図のどれでも）消す。消えずに残るのは、doggies ごと終わったときだけ。
    """

    @contextmanager
    def attempt(rec: Recognizer) -> Iterator[None]:
        path = _mark_path(work, interval, rec)
        runlog = current_runlog()
        record = {
            "recognizer": rec.id,
            "runtime": rec.runtime,
            "run_id": runlog.run_id if runlog is not None else None,
            "pid": os.getpid(),
            "started_at": datetime.now().isoformat(timespec="seconds"),
        }
        try:
            _atomic_text(path, json.dumps(record, ensure_ascii=False))
        except OSError as exc:
            _mark_failed("write", path, exc)
        try:
            yield
        finally:
            _unlink_mark(path)

    return attempt


def _unfinished(work: Path, identity: str, plan: Plan) -> dict[str, set[str]]:
    """前回までに残った印（区間 → その区間で飛ばす手段の id）。印のある区間は、飛ばす手段が無くても入る。

    飛ばす手段は印のファイル名で決める（候補ごとに印の名前を作って照合する）。候補に無い手段の印は判断に
    使わない。印の中身は記録（前回の run_id・pid・開始時刻）にだけ使う。1 件ずつ残す。

    飛ばすのは、印のある手段を除いた候補に、そろっている手段（``Plan.unready`` に無いもの）が残る区間だけ。
    残らなければ、印のある手段をもう一度試す（代わりが無く、その区間で必ず落ちるなら、実行のたびに落ちる）。
    """
    marks: dict[str, list[Path]] = {}
    for path in sorted(work.glob(f"*{_MARK_SUFFIX}")):
        marks.setdefault(path.name.split(".", 1)[0], []).append(path)
    missing = {rec for rec, _ in plan.unready}
    found: dict[str, set[str]] = {}
    for interval, paths in marks.items():
        by_name = {_mark_path(work, interval, rec).name: rec for rec in plan.candidates}
        marked = {by_name[path.name] for path in paths if path.name in by_name}
        alternative = any(rec not in marked and rec not in missing for rec in plan.candidates)
        found[interval] = {rec.id for rec in marked} if alternative else set()
        saved = (work / f"{interval}.txt").exists()
        for path in paths:
            rec = by_name.get(path.name)
            _record_unfinished(path, identity, interval, rec, _decision(rec, saved=saved, alternative=alternative))
    return found


def _decision(rec: Recognizer | None, *, saved: bool, alternative: bool) -> str:
    """残っていた印をこの run でどう扱うか（``file_transcription_unfinished`` の ``decision``）。"""
    if saved:
        return "result_saved"
    if rec is None:
        return "not_candidate"
    return "skipped" if alternative else "retried"


def _record_unfinished(path: Path, identity: str, interval: str, rec: Recognizer | None, decision: str) -> None:
    record: dict[str, Any] = {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        record = loaded if isinstance(loaded, dict) else {}
    except (OSError, ValueError) as exc:
        _mark_failed("read", path, exc)
    _event(
        "file_transcription_unfinished",
        level="warn",
        identity=identity,
        interval=interval,
        file=path.name,
        recognizer=rec.id if rec is not None else record.get("recognizer"),
        decision=decision,
        run_id=record.get("run_id"),
        pid=record.get("pid"),
        started_at=record.get("started_at"),
    )


def _remaining(plan: Plan, skip: set[str]) -> tuple[Plan, list[str]]:
    """その区間で試す手段（飛ばす手段を除いた Plan）と、飛ばした手段の id。"""
    if not skip:
        return plan, []
    candidates = tuple(rec for rec in plan.candidates if rec.id not in skip)
    return dataclasses.replace(plan, candidates=candidates), sorted(skip)


def _unlink_mark(path: Path) -> bool:
    try:
        path.unlink(missing_ok=True)
        return True
    except OSError as exc:
        _mark_failed("clear", path, exc)
        return False


def _clear_marks(work: Path, interval: str, unfinished: dict[str, set[str]]) -> None:
    """区間の結果があるので、残っていた印を消す（保存した直後でも、使い回すときでも）。"""
    if interval not in unfinished:
        return
    for path in work.glob(f"{interval}.*{_MARK_SUFFIX}"):
        _unlink_mark(path)


def _release_skipped_marks(work: Path, interval: str, plan: Plan, skipped: list[str], identity: str) -> None:
    """代替も失敗した区間だけ、飛ばした印を解除して次回の通常順位での再試行を許す。"""
    for rec in plan.candidates:
        if rec.id not in skipped:
            continue
        path = _mark_path(work, interval, rec)
        if _unlink_mark(path):
            _event(
                "file_transcription_unfinished",
                level="warn",
                identity=identity,
                interval=interval,
                file=path.name,
                recognizer=rec.id,
                decision="retry_enabled",
            )


async def _recognize_interval(
    chunk: Path,
    plan: Plan,
    *,
    silent: bool,
    tally: _Tally,
    fields: dict[str, Any],
    held: file_transcription.Held,
    attempt: file_transcription.Attempt,
) -> tuple[str, bool]:
    """1 区間を認識し、観測値を RunLog に残して集計に足す（#2954）。

    ``(議事録の材料にする本文, 区間全体を認識できたか)`` を返す。認識できなかった区間の本文は、救済で片側だけ
    認識できたときのその本文（#3507。保存はせず、その回の材料にだけ使う）で、それも無ければ空。
    """
    # 区間の開始の観測は ps 等の子プロセスを含むので、event loop を止めないよう別 thread で取る。
    started = await asyncio.to_thread(_interval_start)
    run: FileRun | None = None
    try:
        run = None if silent else await _recognize(chunk, plan, held=held, attempt=attempt)
        part = "" if run is None else run.text
    except Exception as exc:
        _event("file_transcription_failed", level="error", error_type=type(exc).__name__)
        part = None
    finally:
        chunk.unlink(missing_ok=True)
    # model はその区間を処理した手段のモデル（予備の手段が処理した区間なら、そのモデル。#3217）。
    model = run.model if run is not None else None
    observed: dict[str, Any] = {**_interval_fields(started, run), **fields, "model": model, "silent": silent}
    tally.slept_s += observed["slept_s"]
    if part is None:
        partial = (run and run.partial) or ""
        tally.failed += 1
        _event("file_transcription_interval_failed", level="error", ok=False, partial_chars=len(partial), **observed)
        return partial, False
    tally.recognized += 1
    if not silent:
        tally.spoken.append((fields["audio_s"], observed["awake_elapsed_s"]))
    _event("file_transcription_interval_done", ok=True, chars=len(part), **observed)
    return part, True


async def _promote_candidate(candidates, checkpoint, start, end, pcm) -> bool:
    """既存の確定途中結果を優先し、照合済みの候補だけを同じ保存経路へ移す。"""
    if checkpoint.exists():
        return False
    part = await asyncio.to_thread(candidates.match, start, end, pcm)
    if part is None:
        return False
    _atomic_text(checkpoint, part)
    return True


def _report_progress(tally: _Tally, session: str, progress: ProgressCallback | None) -> None:
    """進み具合を 1 回だけ計算し、RunLog（doctor が読む）と ``progress``（desktop の画面）の両方へ渡す。"""
    payload = _progress_payload(tally)
    _event("file_transcription_progress", session=session, **payload)
    if progress is not None:
        progress({**payload, "failed": tally.failed})


async def transcribe_session_audio(audio: Path, *, progress: ProgressCallback | None = None) -> TranscriptionResult:
    """正常に完了した区間を保持。失敗区間は次回再試行し、未完を最終稿にしない。

    認識に要るものは session（``audio`` の親フォルダ）から読む。会議の言語は manifest の記録で、
    無ければ既定の言語に倒し、どちらから決めたかを ``session_language`` に残す（#3098）。

    区間ごとに、かかった時間・スリープ・CPU とメモリ・実行基盤の時間の内訳を RunLog に残し
    （#2954）、``progress`` があれば進み具合を渡す。どちらも観測だけで、認識の仕方は変えない。
    """
    began = time.time()
    language, fallback_reason = shepherd_session_manifest.session_language(audio.parent)
    if fallback_reason is None:
        _event("session_language", language=language, source="manifest")
    else:
        level = "info" if fallback_reason in ("no_manifest", "imported") else "warn"
        _event("session_language", level=level, language=language, source="default", reason=fallback_reason)
    # 1 つの録音は始めた時点の手段とモデルで最後まで文字起こしする（途中で設定を変えても混ぜない。#2993）。
    plan = await asyncio.to_thread(file_transcription.session_plan, audio.parent, language)
    with speech_models.lease(plan.model or ""):
        return await _transcribe_plan(audio, progress, plan, began)


async def _transcribe_plan(
    audio: Path, progress: ProgressCallback | None, plan: Plan, began: float
) -> TranscriptionResult:
    language = plan.language
    _record_plan(plan)
    model = plan.model
    identity = await asyncio.to_thread(_identity, audio, plan)
    identity_s = round(time.time() - began, 3)
    work = audio.parent / "transcription" / identity
    work.mkdir(parents=True, exist_ok=True)
    # 処理の中に読み込んだもの（ONNX のモデル）は、録音 1 本の間だけ持ち、最後に閉じる（#3170）。
    held = file_transcription.Held()
    candidates = shepherd_transcription_candidates.Candidates(audio.parent, plan)
    unfinished = _unfinished(work, identity, plan)
    try:
        try:
            source = wave.open(str(audio), "rb")
        except (wave.Error, EOFError):
            # 外部取り込みの圧縮音声は既存providerへそのまま渡す。
            return await _transcribe_whole(audio, work, plan, held, unfinished)
        incomplete_ranges: list[str] = []
        parts: list[str] = []
        complete = True
        session = audio.parent.name
        with source:
            frames = source.getnframes()
            rate_hz = source.getframerate()
            bounds = await asyncio.to_thread(_bounds, source, plan, identity)
            tally = _Tally(audio_total_s=frames / rate_hz if rate_hz else 0.0, intervals=len(bounds))
            _event(
                "file_transcription_started",
                session=session,
                identity=identity,
                identity_s=identity_s,
                language=language,
                model=model,
                model_file=MODELS[model].file if model in MODELS else model,
                intervals=len(bounds),
                already_done=sum(1 for start, end in bounds if (work / f"{start}-{end}.txt").exists()),
                audio_s=round(tally.audio_total_s, 1),
                clock=metrics.awake_clock()[1],
                **metrics.cpu_counts(),
            )
            _report_progress(tally, session, progress)
            for start, end in bounds:
                checkpoint = work / f"{start}-{end}.txt"
                pcm = source.readframes(end - start)
                audio_s = (end - start) / rate_hz if rate_hz else 0.0
                position: dict[str, Any] = {
                    "session": session,
                    "start_frame": start,
                    "end_frame": end,
                    "audio_s": round(audio_s, 3),
                }
                interval = f"{start}-{end}"
                promoted = await _promote_candidate(candidates, checkpoint, start, end, pcm)
                whole = True
                if checkpoint.exists():
                    part = checkpoint.read_text(encoding="utf-8")
                    tally.reused += 1
                    _event(
                        "file_transcription_delayed_reused" if promoted else "file_transcription_resumed",
                        identity=identity,
                        **position,
                    )
                    # 結果を保存した直後、印を消す前に止められた区間の印も、結果があるのでここで消す。
                    _clear_marks(work, interval, unfinished)
                else:
                    chunk = work / f"{start}-{end}.wav"
                    with wave.open(str(chunk), "wb") as output:
                        output.setparams(source.getparams())
                        output.writeframes(pcm)
                    # デジタル無音は認識失敗と区別して空の成功区間として保持する。
                    silent = source.getsampwidth() == 2 and not any(pcm)
                    remaining, skipped = _remaining(plan, unfinished.get(interval, set()))
                    part, whole = await _recognize_interval(
                        chunk,
                        remaining,
                        silent=silent,
                        tally=tally,
                        fields={**position, "identity": identity, "skipped": skipped},
                        held=held,
                        attempt=_attempt(work, interval),
                    )
                    if whole:
                        _atomic_text(checkpoint, part)
                        _clear_marks(work, interval, unfinished)
                    else:
                        _release_skipped_marks(work, interval, plan, skipped, identity)
                tally.audio_done_s += audio_s
                _report_progress(tally, session, progress)
                if not whole:
                    # 片側だけ認識できた本文は、保存せずこの回の材料にだけ入れる（録音全体は未完のまま。#3507）。
                    complete = False
                    incomplete_ranges.append(f"{start / rate_hz:.2f}〜{end / rate_hz:.2f}秒")
                if part.strip():
                    parts.append(part.strip())
        text = _capture_notice(audio, "\n".join(parts))
        _atomic_text(work / "partial.txt", text)
        if complete and text:
            _publish(audio, text)
        _event(
            "file_transcription_finalized",
            complete=complete,
            frames=frames,
            identity=identity,
            language=language,
            model=model,
            model_file=MODELS[model].file if model in MODELS else model,
            chars=len(text),
            session=session,
            elapsed_s=round(time.time() - began, 3),
            identity_s=identity_s,
            audio_s=round(tally.audio_total_s, 1),
            intervals=tally.intervals,
            reused=tally.reused,
            delayed_reused_s=round(candidates.reused_seconds, 3),
            recognized=tally.recognized,
            failed=tally.failed,
            slept_s=round(tally.slept_s, 3),
            seconds_per_audio_second=tally.rate(),
            **metrics.cpu_counts(),
        )
        return TranscriptionResult(text, complete, tuple(incomplete_ranges))
    finally:
        held.close()


async def _transcribe_whole(
    audio: Path, work: Path, plan: Plan, held: file_transcription.Held, unfinished: dict[str, set[str]]
) -> TranscriptionResult:
    checkpoint = work / "whole.txt"
    if checkpoint.exists():
        text = checkpoint.read_text(encoding="utf-8")
    else:
        remaining, _ = _remaining(plan, unfinished.get("whole", set()))
        run = await _recognize(audio, remaining, held=held, attempt=_attempt(work, "whole"))
        text = run.text
    if text:
        _atomic_text(checkpoint, text)
        _clear_marks(work, "whole", unfinished)  # 結果を使い回した場合も、残っていた印を消す
        text = _capture_notice(audio, text)
        _publish(audio, text)
    return TranscriptionResult(text or "", text is not None)


async def _recognize(
    audio: Path,
    plan: Plan,
    *,
    held: file_transcription.Held,
    attempt: file_transcription.Attempt,
) -> FileRun:
    """決めた手段の順で認識する（録音 1 本の間持ち続けるものと、「始めた印」の口を渡す。#3170）。"""
    return await file_transcription.run_file(
        audio, language=plan.language, recognizers=plan.candidates, held=held, attempt=attempt
    )
