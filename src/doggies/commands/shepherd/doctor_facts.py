"""``doggies doctor shepherd`` の、LLM を使わない会議後の処理の集計（#2954）。

報告者が「遅い」「重い」「落ちた」「main が古いかも」を推測でなく値で確かめられるよう、RunLog
（会議後の文字起こしの区間・段階・親）と desktop の applog と git から、決まった項目を決まった
計算で出す（憲章 4: 数えるのは機械）。LLM の診断の前に表示し、同じ文面を LLM にも渡す。
LLM の認証が切れていても、この部分は出る。

読むだけで、何も書き換えない。値が無いときは「取れなかった」と、足りないものの名前を書く。
"""

from __future__ import annotations

import json
import re
import statistics
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from doggies.paths import LOGS_DIR

#: 会議後の処理の run とみなす event（どれか 1 つでもあれば集計の対象）。
_POST_MEETING_EVENTS = frozenset(
    {
        "file_transcription_started",
        "file_transcription_interval_done",
        "file_transcription_interval_failed",
        "file_transcription_resumed",
        "file_transcription_finalized",
        "file_transcription_progress",
        "file_transcription_recognizers",
        "file_transcription_bounds",
        "file_transcription_runtime_loaded",
        "file_transcription_attempt",
        "file_transcription_unfinished",
        "file_transcription_mark_failed",
        "post_meeting_stage",
        "post_meeting_parent",
        "delayed_setting",
        "delayed_started",
        "delayed_child",
        "delayed_stopped",
        "delayed_candidate_checked",
        "file_transcription_delayed_reused",
    }
)
#: 議事録の子の run_id（RunLog の名前の形。これ以外はたどらない）。
_CHILD_RUN_ID = re.compile(r"\d{8}-\d{6}-post-meeting-minutes(-\d+)?")
#: 「始めた印」に残る run_id の形（これ以外の名前のディレクトリは読まない。#3170）。
_RUN_ID = re.compile(r"\d{8}-\d{6}-[A-Za-z0-9_-]+")
#: 段階の表示名（desktop の会議後の画面と同じ言葉）。
_STAGE_LABELS = {"recording": "録音を確定", "transcription": "録音全体を文字起こし", "minutes": "議事録を生成"}
#: main からの遅れを数えるときに「関連」とみなす場所。
_RELATED_PATHS = (
    "src/doggies/commands/shepherd",
    "src/doggies/domain/shepherd",
    "src/doggies/services",
    "desktop",
    "scripts/desktop-dev-observe.py",
    "scripts/desktop-windows.ps1",
)
REPORT_HINT = "報告するときは、この「会議後の処理の観測」の節をそのまま貼ってください。"
#: 依存パックから入れた run（``doggies deps ensure --pack``。#55・#59）の名前。project に属さない操作なので
#: ``~/.doggies/logs/shepherd/`` に残り、project の RunLog を読む診断の檻からは見えない。host がここで集計して渡す。
_SETUP_PACK_RUN_ID = re.compile(r"\d{8}-\d{6}-setup-pack(-\d+)?")


@dataclass
class RunFacts:
    run_id: str
    summary: dict[str, Any]
    events: list[dict[str, Any]] = field(default_factory=list)

    def named(self, name: str) -> list[dict[str, Any]]:
        return [e for e in self.events if e.get("event") == name]

    def last(self, name: str) -> dict[str, Any] | None:
        found = self.named(name)
        return found[-1] if found else None

    def payload(self, name: str) -> dict[str, Any]:
        event = self.last(name)
        return event.get("payload") or {} if event else {}

    def span(self) -> tuple[float | None, float | None]:
        """run の始まりと終わり（終わっていなければ最後の event）の epoch 秒。"""
        times = [_epoch(e.get("ts")) for e in self.events]
        times = [t for t in times if t is not None]
        start = _epoch(self.summary.get("started_at")) or (min(times) if times else None)
        end = _epoch(self.summary.get("ended_at")) or (max(times) if times else None)
        return start, end


def _epoch(value: object) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value).timestamp()
    except ValueError:
        return None


def _read_run(run_dir: Path) -> RunFacts:
    summary: dict[str, Any] = {}
    try:
        loaded = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
        summary = loaded if isinstance(loaded, dict) else {}
    except (OSError, ValueError):
        pass
    events: list[dict[str, Any]] = []
    try:
        with (run_dir / "events.jsonl").open(encoding="utf-8", errors="replace") as stream:
            for line in stream:
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if isinstance(record, dict):
                    events.append(record)
    except OSError:
        pass
    return RunFacts(run_dir.name, summary, events)


def collect(project: Path, *, limit: int) -> list[RunFacts]:
    """project の shepherd の RunLog から、会議後の処理を含む run を新しい順に最大 ``limit`` 件。"""
    logs = project / LOGS_DIR / "shepherd"
    if not logs.is_dir():
        return []
    found: list[RunFacts] = []
    for run_dir in sorted((p for p in logs.iterdir() if p.is_dir()), key=lambda p: p.name, reverse=True):
        run = _read_run(run_dir)
        if any(e.get("event") in _POST_MEETING_EVENTS for e in run.events):
            found.append(run)
            if len(found) >= limit:
                break
    return found


# ---------------------------------------------------------------------------
# 集計
# ---------------------------------------------------------------------------


def _num(values: list[Any]) -> list[float]:
    return [float(v) for v in values if isinstance(v, (int, float)) and not isinstance(v, bool)]


def _fmt_s(seconds: float | None) -> str:
    if seconds is None:
        return "取れなかった"
    seconds = round(seconds)
    if seconds < 60:
        return f"{seconds} 秒"
    minutes, rest = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes} 分 {rest} 秒"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} 時間 {minutes} 分"


def _stat(values: list[float], unit: str = "") -> str:
    if not values:
        return "取れなかった"
    return f"中央値 {round(statistics.median(values), 2)}{unit}・最大 {round(max(values), 2)}{unit}"


NA = "取れなかった"


def _intervals(run: RunFacts) -> list[dict[str, Any]]:
    names = ("file_transcription_interval_done", "file_transcription_interval_failed")
    return [e.get("payload") or {} for e in run.events if e.get("event") in names]


def teardown_lines(run: RunFacts) -> list[str]:
    """停止確定のあと: 片付けと、会議後処理の最初の段階の記録までの時間を、スリープと分けて出す（#2986）。

    Windows の ``since_stop_ms`` はスリープ中も進むので、スリープを除く時計の値と並べる。停止確定の記録が
    無い run（会議後処理だけの run）では何も出さない。
    """
    started = run.last("listen_teardown_started")
    if started is None:
        return []
    done = run.payload("listen_teardown_done")
    if not done:
        cleanup = f"{NA}（`listen_teardown_done` の記録なし）"
    else:
        cleanup = _span(
            _ms_to_s(done.get("since_stop_ms")),
            _ms_to_s(done.get("awake_since_stop_ms")),
            _ms_to_s(done.get("slept_ms")),
            done.get("clock") or "古い版",
        )
    return [
        "- **停止の確定のあと**（実時間はスリープも含む）:",
        f"  - 片付け（録音を止める）: {cleanup}",
        f"  - 会議後処理の最初の段階の記録まで（worker の片付けと録音の確定を含む）: {_to_post_meeting(run, started)}",
    ]


def _to_post_meeting(run: RunFacts, started: dict[str, Any]) -> str:
    after = next(i for i, e in enumerate(run.events) if e is started) + 1
    end = next((e for e in run.events[after:] if e.get("event") == "post_meeting_stage"), None)
    if end is None:
        return f"{NA}（`post_meeting_stage` の記録なし）"
    start_at, end_at = _epoch(started.get("ts")), _epoch(end.get("ts"))
    wall = end_at - start_at if start_at is not None and end_at is not None else None
    begin, finish = started.get("payload") or {}, end.get("payload") or {}
    begin_clock, end_clock = begin.get("clock"), finish.get("clock")
    begin_awake, end_awake = _ms_to_s(begin.get("awake_clock_s"), 1), _ms_to_s(finish.get("awake_clock_s"), 1)
    if begin_clock != end_clock or begin_awake is None or end_awake is None:
        return _span(wall, None, None, f"{begin_clock or NA} / {end_clock or NA}")
    awake = end_awake - begin_awake
    return _span(wall, awake, max(0.0, wall - awake) if wall is not None else None, begin_clock)


def _span(wall: float | None, awake: float | None, slept: float | None, clock: object) -> str:
    if clock == "monotonic_fallback" or awake is None or slept is None:
        return f"実時間 {_fmt_s(wall)}。スリープは{NA}（時計 {clock or NA}）"
    return f"実時間 {_fmt_s(wall)}、スリープを除く {_fmt_s(awake)}、うちスリープ {_fmt_s(slept)}（時計 {clock}）"


def _ms_to_s(value: object, per_second: int = 1000) -> float | None:
    found = _num([value])
    return found[0] / per_second if found else None


def transcription_lines(run: RunFacts) -> list[str]:
    """進み具合・時間の内訳・負荷（H1・H2・H3）。"""
    started = run.payload("file_transcription_started")
    finalized = run.last("file_transcription_finalized")
    intervals = _intervals(run)
    unreadable = _read_audio_lines(run)
    if not started and not intervals and not finalized:
        if unreadable:  # 区間に切らずに 1 回で渡す経路（wave が開けない WAV）で失敗した（#3176）
            return ["- 文字起こし: WAV として区間に切れない音声を 1 回で渡し、本文を得られなかった", *unreadable]
        return ["- 文字起こし: この run には記録が無い（録音全体の文字起こしに入る前に終わったか、古い版）"]
    lines = _progress_lines(run, finalized)
    lines += _breakdown_lines(started, (finalized or {}).get("payload") or {}, intervals)
    lines += _load_lines(started, intervals, run.payload("session_language"))
    lines += _recognizer_lines(run.payload("file_transcription_recognizers"))
    lines += _bounds_lines(run.payload("file_transcription_bounds"))
    lines += _special_token_lines(run)
    lines += _converted_lines(run)
    lines += _recovery_lines(run)
    lines += unreadable
    failed = [i for i in intervals if not i.get("ok")]
    if failed:
        lines.append(f"- **失敗した区間**: {len(failed)} 件（次回の実行で再試行する）")
    legacy = sorted({str((e.get("payload") or {}).get("file")) for e in run.named("session_record_legacy")})
    if legacy:
        lines.append(f"- session の記録を旧ファイルから読んだ（manifest より前の録音）: {', '.join(legacy)}")
    unavailable = sorted({name for i in intervals for name in (i.get("unavailable") or [])})
    if unavailable:
        lines.append(f"- 取れなかった値: {', '.join(unavailable)}")
    return lines


def _progress_lines(run: RunFacts, finalized: dict[str, Any] | None) -> list[str]:
    """進み具合は文字起こしの側が計算して残した値（``file_transcription_progress``）をそのまま読む。"""
    progress = run.payload("file_transcription_progress")
    if finalized is None:
        state = "途中（終了の記録なし）"
    else:
        state = "完了" if (finalized.get("payload") or {}).get("complete") else "未完のまま終了"
    if not progress:
        return ["- **進み具合**:", f"  - 状態: {state}。進み具合の記録なし（古い版）"]
    total, audio_total = progress.get("total"), progress.get("audio_total_s")
    rate = progress.get("seconds_per_audio_second")
    overall = ((finalized or {}).get("payload") or {}).get("seconds_per_audio_second")
    lines = [
        "- **進み具合**:",
        f"  - 状態: {state}。区間 {progress.get('done')} / {NA if total is None else total}"
        f"（うち再開で使い回し {len(run.named('file_transcription_resumed'))}）",
        f"  - 音声: {_fmt_s(progress.get('audio_position_s'))} 地点 / 全体 {_fmt_s(audio_total)}",
        "  - 速さ（音声 1 秒あたりの処理秒、スリープを除く、直近 5 区間）: "
        + (NA if rate is None else str(rate))
        + ("" if overall is None else f"（全体 {overall}）"),
    ]
    if finalized is None and progress.get("eta_s") is not None:
        lines.append(f"  - このままの速さでの残り時間の見込み: 約 {_fmt_s(progress['eta_s'])}（目安）")
    return lines


def _breakdown_lines(started: dict[str, Any], fin: dict[str, Any], intervals: list[dict[str, Any]]) -> list[str]:
    elapsed = _num([i.get("elapsed_s") for i in intervals])
    slept = _num([i.get("slept_s") for i in intervals])
    load_ms = _num([i.get("load_ms") for i in intervals])
    compute_ms = _num([_compute_ms(i) for i in intervals])
    lines = ["- **時間の内訳**:"]
    if isinstance(fin.get("elapsed_s"), (int, float)):
        outside = _fmt_s(fin["elapsed_s"] - sum(elapsed))
        lines.append(
            f"  - 文字起こし全体: {_fmt_s(fin['elapsed_s'])}"
            f"（区間の外 {outside}、うち録音の照合 {_fmt_s(started.get('identity_s'))}）"
        )
    lines.append(f"  - 区間の処理の合計: {_fmt_s(sum(elapsed)) if elapsed else NA}")
    lines.append(f"  - うちスリープしていた時間: {_fmt_s(sum(slept)) if slept else NA}（{_slept_count(slept)}）")
    compute = _fmt_s(sum(compute_ms) / 1000) if compute_ms else NA
    load = f"{_fmt_s(sum(load_ms) / 1000)}（1 区間 {_stat(load_ms, ' ms')}）" if load_ms else NA
    lines.append(
        "  - 計算（whisper-cli は total − load、transcribe.cpp は mel + encode + decode）: "
        f"{compute}、モデルの読み込み（load）: {load}"
    )
    return lines


def _compute_ms(interval: dict[str, Any]) -> float | None:
    """区間の計算時間（ms）。transcribe.cpp（#3170）は内訳の和。

    whisper-cli（#3176 より前の記録）は ``total_ms − load_ms``。
    """
    total, load = interval.get("total_ms"), interval.get("load_ms")
    if isinstance(total, (int, float)):
        return total - load if isinstance(load, (int, float)) else None
    parts = _num([interval.get(name) for name in ("mel_ms", "encode_ms", "decode_ms")])
    return sum(parts) if parts else None


_DROPPED_LABELS = {
    "language": "会議の言語を扱えない",
    # whisper-cli の行があった版（#3176 より前）の記録だけに出る。古い RunLog を読めるよう残す。
    "not_selected": "設定で選べるモデルのうち、設定と言語別の既定で選ばれていない",
}


def _recognizer_lines(plan: dict[str, Any]) -> list[str]:
    """試した手段と、外した手段・そろっていない手段とその理由（``file_transcription_recognizers``。#3169）。"""
    if not plan:
        return [f"- 文字起こしの手段: {NA}（記録なし。古い版）"]
    order = " → ".join(str(c) for c in plan.get("candidates") or []) or NA
    chosen = plan.get("chosen") or "なし（そろっている手段が無い）"
    lines = [f"- 文字起こしの手段: 先頭 {chosen}（試す順: {order}、区間 {_chunking_label(plan)}）"]
    if plan.get("requested"):  # #3176 より前の版の記録だけが持つ
        lines.append(f"  - 設定（whisper.model）の指定で先に出したモデル: {plan['requested']}")
    for item in plan.get("unready") or []:
        reason = str(item.get("reason") or "").splitlines()[0][:200]
        lines.append(f"  - そろっていない: {item.get('id')}（{reason}）")
    by_reason: dict[str, list[str]] = {}
    for item in plan.get("dropped") or []:
        by_reason.setdefault(str(item.get("reason")), []).append(str(item.get("id")))
    for reason, ids in by_reason.items():
        lines.append(f"  - 外した（{_DROPPED_LABELS.get(reason, reason)}）: {', '.join(ids)}")
    return lines


def _chunking_label(plan: dict[str, Any]) -> str:
    """区間の切り方（#3175）。``chunking`` が無い記録は #3175 より前の版で、固定の長さだけを出す。"""
    seconds = plan.get("chunk_seconds", plan.get("max_seconds", NA))
    chunking = plan.get("chunking")
    if chunking == "snap_to_silence":
        return f"いちばん静かな所で切る・上限 {seconds} 秒"
    if chunking == "fixed":
        return f"固定 {seconds} 秒"
    return f"{seconds} 秒"


_MEASURED = {
    "loudness": "音の大きさを測って決めた",
    "not_needed": "上限以下の録音なので 1 区間（測っていない）",
    "unsupported_sample_width": (
        "**16 bit でない WAV なので音の大きさを測れず、上限に基づいて切った（短い末尾は必要に応じて補正）**"
    ),
    "loudness_failed": "**音の大きさを測る途中で失敗し、上限に基づいて切った（短い末尾は必要に応じて補正）**",
}


def _bounds_lines(bounds: dict[str, Any]) -> list[str]:
    """区間の切り方・数・長さ・切る位置を決めるのにかかった時間（``file_transcription_bounds``。#3175）。"""
    if not bounds:
        return []
    length = bounds.get("length_s") or {}
    spread = f"最小 {length.get('min', NA)}・中央値 {length.get('median', NA)}・最大 {length.get('max', NA)} 秒"
    lines = [
        f"- 区間の境界（{_chunking_label(bounds)}）: {bounds.get('intervals', NA)} 区間、長さ {spread}、"
        f"決めるのに {bounds.get('decide_s', NA)} 秒"
    ]
    measured = bounds.get("measured")
    if measured:
        detail = _MEASURED.get(str(measured), str(measured))
        if measured == "unsupported_sample_width":
            detail += f"（{bounds.get('sample_width', NA)} バイト）"
        if measured == "loudness_failed":
            detail += f"（{bounds.get('error_type', NA)}: {str(bounds.get('error') or '')[:200]}）"
        lines.append(f"  - 切る位置: {detail}")
    return lines


def _special_token_lines(run: RunFacts) -> list[str]:
    """transcribe.cpp の本文から取り除いた特殊トークンと、終わりの目印の後ろで捨てた文字数（#3172）。"""
    removed = [
        payload
        for name in ("file_transcription_done", "file_transcription_failed")
        for e in run.named(name)
        if (payload := e.get("payload") or {}).get("removed_tokens")
    ]
    if not removed:
        return []
    names = sorted({str(token) for payload in removed for token in payload.get("removed_tokens") or []})
    dropped = sum(_num([payload.get("dropped_chars") for payload in removed]))
    return [
        f"- 本文から取り除いた特殊トークン: {len(removed)} 区間（{', '.join(names)}）、"
        f"終わりの目印の後ろで捨てた文字 {int(dropped)} 字"
    ]


def _converted_lines(run: RunFacts) -> list[str]:
    """Qwen3-ASR（transcribe.cpp）に渡す前に 16 kHz・mono に直した区間の数と、元の形式・かかった時間（#3215）。"""
    converted = [
        found
        for name in ("file_transcription_done", "file_transcription_failed")
        for e in run.named(name)
        if isinstance(found := (e.get("payload") or {}).get("converted_from"), dict)
    ]
    if not converted:
        return []
    shapes = sorted({f"{item.get('rate')} Hz・{item.get('channels')} ch" for item in converted})
    seconds = sum(_num([item.get("ms") for item in converted])) / 1000
    return [
        f"- Qwen3-ASR に渡す前に 16 kHz・mono に直した: {len(converted)} 区間（元は {', '.join(shapes)}。"
        f"直すのにかかった時間 合計 {seconds:.2f} 秒）"
    ]


#: 救済で認識できた側（``file_transcription_failed`` の ``partial``。#3507）の表示名。
_HALVES = {"first_half": "前半", "second_half": "後半"}


def _recovery_state(result: dict | None) -> str:
    if not result:
        return "回収結果なし（中断等）"
    if result.get("recovered"):
        return "回収成功"
    if (side := _HALVES.get(str(result.get("partial")))) is not None:
        # 片側の本文は議事録の材料に入るが、区間は保存せず失敗として数える（#3507）。
        return f"{side}だけ回収（{result.get('partial_chars', NA)} 字を材料に入れ、区間は失敗のまま）"
    return "回収失敗"


def _recovery_lines(run: RunFacts) -> list[str]:
    """区間内の救済と各試行を表示する。最終的な区間失敗の件数には加えない（#3306）。"""
    attempts = [e.get("payload") or {} for e in run.named("file_transcription_attempt")]
    groups = {(a.get("interval"), a.get("recognizer")) for a in attempts if a.get("attempt", 0) > 1}
    results = {
        (p.get("interval"), p.get("recognizer")): p
        for name in ("file_transcription_done", "file_transcription_failed")
        for e in run.named(name)
        if (p := e.get("payload") or {}).get("recovery_attempted")
    }
    lines = []
    for interval, recognizer in sorted(groups):
        result = results.get((interval, recognizer))
        state = _recovery_state(result)
        lines.append(f"- 反復による区間内の二分救済: {interval}、{state}（元の区間数は増やさない）")
        for item in attempts:
            if item.get("interval") != interval or item.get("recognizer") != recognizer:
                continue
            outcome = f"成功（{item.get('chars', NA)} 字）" if item.get("ok") else item.get("error_type", NA)
            lines.append(
                f"  - 試行 {item.get('attempt')}: 16kHz標本 {item.get('start_sample')}〜{item.get('end_sample')}、"
                f"{outcome}、{_fmt_s(item.get('elapsed_s'))}"
            )
    return lines


def _read_audio_lines(run: RunFacts) -> list[str]:
    """Qwen3-ASR が音声を読めなかった記録（``file_transcription_failed{phase: read_audio}``）の件数と理由（#3176）。"""
    errors: dict[str, int] = {}
    for e in run.named("file_transcription_failed"):
        payload = e.get("payload") or {}
        if payload.get("phase") == "read_audio":
            text = f"{payload.get('error_type') or NA}: {str(payload.get('error') or NA).splitlines()[0][:200]}"
            errors[text] = errors.get(text, 0) + 1
    if not errors:
        return []
    reasons = "／".join(f"{text}（{count} 件）" for text, count in errors.items())
    return [f"- **音声を読めなかった**: {sum(errors.values())} 件。{reasons}"]


_PRIORITY_LABELS = {
    "below_normal": "通常以下",
    "lower_failed": "下げられなかった",
    "already_exited": "下げる前に終了",
    "default": "通常",
    "not_lowered": "下げていない（処理の中で動かすため。POSIX では戻せない）",
}


_LANGUAGE_REASONS = {
    "no_manifest": "session に manifest が無い（古い録音か、#3202 より前に取り込んだ音声）",
    "imported": "取り込んだ録音で、会議の言語の記録が無い",
    "unreadable": "manifest を読めない",
    "no_language": "manifest に会議の言語が無い",
}


def _language_source(resolved: dict[str, Any]) -> str:
    """会議の言語をどこから決めたか（``session_language``。#3098）。"""
    if not resolved:
        return ""
    if resolved.get("source") == "manifest":
        return "（session の manifest の記録）"
    reason = resolved.get("reason")
    return f"（既定の言語を使用。{_LANGUAGE_REASONS.get(str(reason), str(reason))}）"


def _load_lines(started: dict[str, Any], intervals: list[dict[str, Any]], resolved: dict[str, Any]) -> list[str]:
    memory = _num([i.get("memory_available_mb_end") for i in intervals])
    others = _num([i.get("other_transcribers") for i in intervals])
    threads = sorted({int(t) for t in _num([i.get("threads") for i in intervals])})
    engines = sorted({str(i.get("engine")) for i in intervals if i.get("engine")})
    priorities = sorted(
        {_PRIORITY_LABELS.get(str(i["priority"]), str(i["priority"])) for i in intervals if i.get("priority")}
    )
    physical = started.get("physical_cores")
    # 使ったモデル（#2993）。録音 1 本を代表する行のモデル（null = OS 内蔵の認識。#3217）と、それと違うモデルで
    # 処理した区間があればそのモデルを並べる（予備の手段が処理した区間）。
    interval_models = sorted({str(m) for i in intervals if (m := i.get("model"))})
    if "model" in started:
        model = started["model"] or "なし（モデルのファイルを持たない手段。OS 内蔵の認識）"
        fallback_models = [m for m in interval_models if m != started["model"]]
    else:
        model, fallback_models = "・".join(interval_models) or f"{NA}（記録なし。古い版）", []
    model_file = started.get("model_file")
    language = started.get("language") or f"{NA}（記録なし。古い版）"

    def stat(key: str, unit: str) -> str:
        return _stat(_num([i.get(key) for i in intervals]), unit)

    return [
        "- **負荷**:",
        f"  - 文字起こしのモデル: {model}"
        + (f"（{model_file}）" if model_file else "")
        + (f"。予備の手段が処理した区間のモデル: {'・'.join(fallback_models)}" if fallback_models else ""),
        f"  - 文字起こしの言語: {language}{_language_source(resolved)}",
        f"  - PC: 論理プロセッサ {started.get('logical_processors', NA)}"
        f"・物理コア {NA if physical is None else physical}"
        f"、文字起こしのスレッド数 {threads or NA}、優先度 {'・'.join(priorities) or NA}、engine {engines or NA}",
        f"  - 文字起こしが使ったコア数（CPU 時間 ÷ 処理時間）: {stat('cores_used', ' コア')}",
        f"  - 文字起こしの最大メモリ: {stat('child_peak_memory_mb', ' MB')}",
        f"  - PC 全体の CPU 使用率: {stat('system_cpu_percent', '%')}",
        f"  - PC の空きメモリ（区間の終わり）: 最小 {round(min(memory)) if memory else NA} MB",
        f"  - 区間の開始時に同じ PC で走っていたほかの文字起こし: 最大 {int(max(others)) if others else NA} 本",
    ]


def _slept_count(slept: list[float]) -> str:
    count = sum(1 for s in slept if s >= 5)
    return f"5 秒以上スリープした区間 {count} 件" if slept else "取れなかった"


# 残っていた印をこの run でどう扱ったか（``file_transcription_unfinished`` の ``decision``。無い古い記録は飛ばした）。
_UNFINISHED_DECISIONS = {
    "skipped": "この run ではその区間だけその手段を飛ばした",
    "retried": "代わりの手段がそろっていないので、飛ばさずにその手段をもう一度試した",
    "not_candidate": "いまの候補に無い手段の印なので、飛ばす判断には使わなかった",
    "result_saved": "区間の結果は保存済みなので、使い回して印を消した",
}


def runtime_lines(project: Path, run: RunFacts) -> list[str]:
    """処理の中に読み込んだ実行基盤と、前回終わらなかった手段（「始めた印」。#3170）。記録が無ければ何も出さない。"""
    lines: list[str] = []
    for event in run.named("file_transcription_runtime_loaded"):
        p = event.get("payload") or {}
        priority = _PRIORITY_LABELS.get(str(p.get("priority")), p.get("priority"))
        lines.append(
            f"- 処理の中で読み込んだ実行基盤: {p.get('runtime')} {p.get('version') or NA}"
            f"（{p.get('recognizer')}、{p.get('model_file')}、{'・'.join(p.get('backends') or []) or NA}、"
            f"スレッド {p.get('threads', NA)}、優先度 {priority}、"
            f"import {p.get('import_s', NA)} 秒・読み込み {p.get('load_s', NA)} 秒、{p.get('arch')}/{p.get('variant')}"
            f"、native のログ {p.get('log_file') or 'debug ログ'}）"
        )
    causes: dict[object, str] = {}  # 同じ run の印が区間の数だけ並ぶので、その run の記録は 1 回だけ読む
    for event in run.named("file_transcription_unfinished"):
        p = event.get("payload") or {}
        if p.get("decision") == "retry_enabled":
            lines.append(
                f"- 文字起こしの再試行: {p.get('recognizer')}（区間 {p.get('interval')}）は代替も失敗したため、"
                "飛ばした印を解除した。次の実行で通常の順位で試す（この実行内では試し直さない）"
            )
            continue
        run_id = p.get("run_id")
        if run_id not in causes:
            causes[run_id] = _unfinished_cause(project, run_id)
        recognizer = p.get("recognizer") or f"不明（印 {p.get('file') or NA} を読めなかった）"
        decision = _UNFINISHED_DECISIONS.get(str(p.get("decision")), _UNFINISHED_DECISIONS["skipped"])
        lines.append(
            f"- **前回終わらなかった手段**: {recognizer}（区間 {p.get('interval')}、{p.get('started_at') or NA} に"
            f" run {p.get('run_id') or NA} で開始）→ {decision}。"
            f"{causes[run_id]}"
        )
    failed = run.named("file_transcription_mark_failed")
    if failed:
        actions = sorted({str((e.get("payload") or {}).get("action")) for e in failed})
        lines.append(f"- 始めた印の読み書きの失敗: {len(failed)} 件（{', '.join(actions)}）")
    return lines


def _unfinished_cause(project: Path, run_id: object) -> str:
    """印を残した run の結末から、終わらなかった理由の見当を書く（決め付けない）。"""
    if not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id):
        return "どの run で始めたか分からない"
    run_dir = project / LOGS_DIR / "shepherd" / run_id
    if not (run_dir / "events.jsonl").is_file():
        return "始めた run の記録が無い"
    if _read_run(run_dir).named("post_meeting_aborted"):
        return "始めた run は利用者の中断で終わった（その手段で固まっていた可能性）"
    return "始めた run に中断の記録は無い（落ちたか、外から止められた可能性。その run の debug ログの末尾を見る）"


def outcome_lines(run: RunFacts, child: RunFacts | None = None) -> list[str]:
    """結末: 最後に通った段階・止まった理由・議事録の保存先（H4）。``child`` は議事録の子の run。"""
    stages = [(e.get("payload") or {}).get("step") for e in run.named("post_meeting_stage")]
    last = stages[-1] if stages else None
    status = run.summary.get("status") or "終了の記録なし（実行中か、記録できずに終わった）"
    reasons = run.summary.get("failed_reasons") or []
    lines = [
        "- **結末**:",
        f"  - run の状態: {status}",
        f"  - 最後に通った段階: {_STAGE_LABELS.get(last, last) if last else '記録なし'}",
    ]
    if reasons:
        lines.append(
            "  - 失敗の理由: "
            + " / ".join(str(r.get("error") or r.get("reason"))[:200] for r in reasons if isinstance(r, dict))
        )
    for name, label in (
        ("post_meeting_aborted", "利用者が中断した"),
        ("post_meeting_refused", "同じ録音の会議後の処理が既に走っていたので断った"),
        ("post_meeting_no_input", "文字起こしが空で議事録を作れなかった"),
        ("post_meeting_partial_input", "文字起こしが未完のまま、認識できた区間で議事録へ進んだ"),
        ("post_meeting_transcription_failed", "文字起こしの途中で例外が起きた"),
    ):
        if run.named(name):
            lines.append(f"  - {label}（`{name}`）")
    lines.append(f"  - 議事録の保存先: {_saved_minutes(run, child)}")
    return lines


def _saved_minutes(run: RunFacts, child: RunFacts | None) -> str:
    """保存先は自分の run（in-process で書いた）を先に見て、無ければ議事録の子の run を見る（#2985）。"""
    saved = run.payload("post_meeting_minutes_saved").get("path")
    if saved:
        return saved
    link = run.last("post_meeting_minutes_child")
    if link is None:
        return "保存の記録なし"
    payload = link.get("payload") or {}
    child_run_id = payload.get("child_run_id")
    if not child_run_id:
        return (
            f"取れなかった（議事録の子の run_id が返らなかった: {payload.get('reason')}"
            f"、子の終了コード {payload.get('exit_code')}）"
        )
    if child is None:
        return f"子の記録を読めなかった（{child_run_id}）"
    saved = child.payload("post_meeting_minutes_saved").get("path")
    return f"{saved}（子 {child_run_id} の記録）" if saved else f"保存の記録なし（子 {child_run_id}）"


def minutes_child(project: Path, run: RunFacts) -> RunFacts | None:
    """``post_meeting_minutes_child`` が指す議事録の子の run。名前の形が違う・``events.jsonl`` が無ければ ``None``。"""
    child_run_id = run.payload("post_meeting_minutes_child").get("child_run_id")
    if not isinstance(child_run_id, str) or not _CHILD_RUN_ID.fullmatch(child_run_id):
        return None
    run_dir = project / LOGS_DIR / "shepherd" / child_run_id
    return _read_run(run_dir) if (run_dir / "events.jsonl").is_file() else None


def parent_lines(run: RunFacts, applog: dict[str, Any] | None) -> list[str]:
    """親（desktop）との関係: 書き込みの失敗・desktop の起動と終了（H5）。"""
    parent = run.payload("post_meeting_parent")
    lost = run.last("wire_write_failed")
    lines = ["- **desktop**:"]
    if parent:
        lines.append(
            f"  - 起動元: desktop の child_id {parent.get('desktop_child_id') or '取れなかった'}"
            f"・instance {parent.get('desktop_instance') or '取れなかった'}・親 pid {parent.get('parent_pid')}"
        )
    else:
        lines.append("  - 起動元: 記録なし")
    if lost:
        payload = lost.get("payload") or {}
        lines.append(
            f"  - desktop への書き込みに失敗: {lost.get('ts')}（{payload.get('error_type')}）。"
            "この時刻より前に desktop が消えていた。以後の記録が続いていれば、処理は desktop が消えた後も続いていた"
        )
    else:
        lines.append("  - desktop への書き込みの失敗: なし")
    lines.extend(_applog_lines(run, applog, parent.get("desktop_child_id")))
    return lines


def _applog_lines(run: RunFacts, applog: dict[str, Any] | None, child_id: str | None) -> list[str]:
    if applog is None:
        return ["  - desktop の applog: 読まなかった"]
    if not applog.get("checked"):
        return [f"  - desktop の applog: 取れなかった（{applog.get('note') or applog.get('error')}）"]
    start, end = run.span()
    if start is None:
        return ["  - desktop の applog: run の時刻が分からず突き合わせられなかった"]
    window_end = (end or start) + 60
    lines: list[str] = []
    for instance in applog.get("instances", []):
        events = [e for e in instance.get("events", []) if start - 60 <= e["time_ms"] / 1000 <= window_end]
        if not events:
            continue
        names = [e["event"] for e in events if e.get("event") in ("boot", "started", "exit", "panic", "process_exit")]
        mine = [e for e in events if child_id and e.get("child_id") == child_id]
        lines.append(
            f"  - desktop instance {instance.get('instance')}: 終わり方 {instance.get('status')}"
            f"、期間中の記録 {', '.join(dict.fromkeys(names)) or 'なし'}"
            + (f"、この処理の子の記録 {', '.join(e['event'] for e in mine)}" if mine else "")
        )
    restarts = [e for e in applog.get("watcher_restarts", []) if start <= e["time_ms"] / 1000 <= window_end]
    if restarts:
        lines.append(f"  - 開発起動の再ビルド（watcher_restart）: {len(restarts)} 回")
    return lines or ["  - desktop の applog: この期間の記録なし"]


def concurrency_lines(run: RunFacts, others: list[RunFacts]) -> list[str]:
    """同じ project で同じ時間帯に文字起こしをしていたほかの run（H2e）。"""
    start, end = run.span()
    if start is None:
        return []
    overlapping = []
    for other in others:
        if other.run_id == run.run_id or not other.named("file_transcription_started"):
            continue
        o_start, o_end = other.span()
        if o_start is not None and o_start <= (end or start) and (o_end or o_start) >= start:
            overlapping.append(other.run_id)
    return [f"- **同じ時間帯の文字起こし（この project）**: {', '.join(overlapping) if overlapping else 'なし'}"]


# ---------------------------------------------------------------------------
# 版
# ---------------------------------------------------------------------------


def build_lines(run: RunFacts, repo: Path | None) -> list[str]:
    """動いていた版と、手元の main からの遅れ（H6）。fetch はしない。"""
    raw_build = run.summary.get("build")
    build: dict[str, Any] = raw_build if isinstance(raw_build, dict) else {}
    raw_git = build.get("git")
    git: dict[str, Any] = raw_git if isinstance(raw_git, dict) else {}
    commit, dirty = git.get("commit"), git.get("dirty")
    changes = "あり" if dirty else "なし" if dirty is False else NA
    lines = [
        "- **版**:",
        f"  - doggies {build.get('doggies') or NA}、editable {build.get('editable')}"
        f"、commit {commit or NA}、未コミットの変更 {changes}",
    ]
    if not commit:
        lines.append(
            "  - main からの遅れ: 取れなかった（配布版は手元に比べる main が無い。版番号を最新リリースと見比べる）"
        )
        return lines
    lag = main_lag(repo, commit) if repo is not None else None
    if lag is None:
        lines.append(
            "  - main からの遅れ: 取れなかった（doggies の git checkout が見つからない、または commit が手元に無い）"
        )
        return lines
    lines.append(
        f"  - 手元の origin/main（取得 {lag['fetched_at'] or '時刻不明'}）より {lag['behind']} commit 遅れている"
    )
    if lag["related"]:
        lines.append(f"  - その間に入った関連の変更（shepherd・desktop・services）: {', '.join(lag['related'])}")
    return lines


def doggies_repo() -> Path | None:
    import doggies

    root = Path(doggies.__file__).resolve().parents[2]
    return root if (root / ".git").exists() else None


def main_lag(repo: Path, commit: str) -> dict[str, Any] | None:
    from doggies.services.build_identity import _run_git

    if _run_git(repo, "rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}", timeout=5) is None:
        return None
    behind = _run_git(repo, "rev-list", "--count", f"{commit}..origin/main", timeout=10)
    if behind is None:
        return None
    common = _run_git(repo, "rev-parse", "--git-common-dir", timeout=5)
    fetched_at = None
    if common:
        fetch_head = (repo / common if not Path(common).is_absolute() else Path(common)) / "FETCH_HEAD"
        if fetch_head.is_file():
            fetched_at = datetime.fromtimestamp(fetch_head.stat().st_mtime).isoformat(timespec="minutes")
    log = _run_git(
        repo, "log", "--first-parent", "--format=%s", f"{commit}..origin/main", "--", *_RELATED_PATHS, timeout=10
    )
    related = list(dict.fromkeys(re.findall(r"#\d+", log or "")))[:30]
    return {"behind": int(behind), "fetched_at": fetched_at, "related": related}


# ---------------------------------------------------------------------------
# 表示
# ---------------------------------------------------------------------------


def delayed_lines(run: RunFacts) -> list[str]:
    """先行処理の親子をIDで結び、停止確認と再利用を本文なしで説明する。"""
    lines = []
    for name in ("delayed_setting", "delayed_started", "delayed_child", "delayed_plan", "delayed_stopped"):
        payload = run.payload(name)
        if payload:
            fields = {
                k: payload[k]
                for k in (
                    "minutes",
                    "reason",
                    "child_run_id",
                    "parent_run_id",
                    "pid",
                    "file_threads_rule",
                    "logical_cpus",
                    "chunking",
                    "chunk_seconds",
                    "reaped",
                    "normal",
                    "forced",
                    "elapsed_s",
                    "skipped_notifications",
                )
                if k in payload
            }
            lines.append(f"- 先行文字起こし {name}: {json.dumps(fields, ensure_ascii=False)}")
    for event in run.named("delayed_failed"):
        payload = event.get("payload") or {}
        lines.append(f"- 先行処理の失敗: {payload.get('phase')} / {payload.get('error_type')}")
    for event in run.named("delayed_cleanup_failed"):
        payload = event.get("payload") or {}
        lines.append(f"- 先行処理の一時音声を削除できませんでした: {payload.get('error_type')}")
    done = [e.get("payload") or {} for e in run.named("delayed_interval_done")]
    if done:
        prefix = 0
        for row in sorted(done, key=lambda row: row.get("start_frame", -1)):
            if row.get("start_frame") != prefix:
                break
            prefix = row.get("end_frame", prefix)
        lines.append(f"- 先行処理の成功: {len(done)} 区間、先頭から連続 {prefix / 16000:.1f} 秒")
        latest = done[-1]
        fields = {k: latest[k] for k in ("engine", "model", "threads", "priority", "lag_s") if k in latest}
        lines.append(f"- 先行処理の直近の実行条件: {json.dumps(fields, ensure_ascii=False)}")
    checked = [e.get("payload") or {} for e in run.named("delayed_candidate_checked")]
    if checked:
        reasons: dict[str, int] = {}
        for row in checked:
            reason = row.get("reason", "記録なし")
            reasons[reason] = reasons.get(reason, 0) + 1
        labels = {
            "matched": "採用",
            "no_matching_interval": "同じ境界の候補なし",
            "waveform_changed": "波形不一致",
            "sources_changed": "音源不一致",
            "recognition_changed": "認識条件不一致",
            "invalid_record": "完了記録不正",
            "invalid_text": "本文不正",
            "unconfirmed_reap": "回収の確認なし",
            "source_dropped": "途中で欠測した音源あり",
            "unknown_source": "未知の音源あり",
            "sources_unsettled": "音源の構成の欠け",
        }
        lines.append("- 会議後の先行結果照合: " + "、".join(f"{labels.get(k, k)} {v}区間" for k, v in reasons.items()))
    return lines


def render(project: Path, *, limit: int, applog: dict[str, Any] | None, repo: Path | None) -> str:
    """会議後の処理の観測（markdown）。対象の run が無ければ空文字。"""
    runs = collect(project, limit=limit)
    if not runs:
        return ""
    lines = ["## 会議後の処理の観測（LLM を使わない集計）", ""]
    for run in runs:
        lines.append(f"### {run.run_id}")
        lines.extend(delayed_lines(run))
        lines.extend(teardown_lines(run))
        lines.extend(transcription_lines(run))
        lines.extend(runtime_lines(project, run))
        lines.extend(outcome_lines(run, minutes_child(project, run)))
        lines.extend(concurrency_lines(run, runs))
        lines.extend(parent_lines(run, applog))
        lines.extend(build_lines(run, repo))
        lines.append("")
    lines.append(REPORT_HINT)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 依存パックから入れた run（#55・#59）
# ---------------------------------------------------------------------------


def setup_pack_runs(home: Path, *, limit: int) -> list[RunFacts]:
    """``home`` の下の setup-pack の RunLog を新しい順に最大 ``limit`` 件。"""
    logs = home / LOGS_DIR / "shepherd"
    if not logs.is_dir():
        return []
    dirs = sorted(
        (p for p in logs.iterdir() if p.is_dir() and _SETUP_PACK_RUN_ID.fullmatch(p.name)),
        key=lambda p: p.name,
        reverse=True,
    )
    return [_read_run(d) for d in dirs[:limit]]


def setup_pack_lines(run: RunFacts) -> list[str]:
    """1 run の、選んだフォルダ・成否・失敗の理由・plugin ごとの結果。"""
    started = run.payload("setup_pack_started")
    pack = started.get("pack") or run.summary.get("pack") or NA
    lines = [f"- フォルダ: {pack}（{'あった' if started.get('pack_exists') else 'なかった'}）"]
    for item in started.get("files") or []:
        if isinstance(item, dict) and not item.get("exists"):
            lines.append(f"- モデルのファイルが無い: {item.get('path')}")
    succeeded = run.summary.get("succeeded_assets")
    failed = run.summary.get("failed_assets")
    if succeeded is None and failed is None:
        lines.append(f"- 結果: {NA}（`summary.json` に `succeeded_assets` が無い。途中で終わった可能性）")
    else:
        lines.append(f"- 成功: {', '.join(succeeded or []) or 'なし'} / 失敗: {', '.join(failed or []) or 'なし'}")
    for event in run.named("setup_pack_asset_download_failed"):
        payload = event.get("payload") or {}
        lines.append(f"- 失敗の理由: {payload.get('asset')}: {payload.get('error')}")
    for event in run.named("setup_pack_plugin_installed"):
        payload = event.get("payload") or {}
        previous = (
            f"（前の版 {payload.get('previous_version') or '-'}）" if payload.get("outcome") == "replaced" else ""
        )
        lines.append(
            f"- plugin {payload.get('name')} {payload.get('version') or '-'}: {payload.get('outcome')}{previous}"
        )
    for event in run.named("setup_pack_plugin_refused"):
        payload = event.get("payload") or {}
        lines.append(
            f"- plugin {payload.get('name')} を入れなかった: `{payload.get('detail_code')}` {payload.get('message')}"
        )
    return lines


def render_setup_pack(home: Path, *, limit: int) -> str:
    """依存パックから入れた run の集計（markdown）。run が無ければ空文字。"""
    runs = setup_pack_runs(home, limit=limit)
    if not runs:
        return ""
    lines = [f"## ファイルから入れた依存パック（LLM を使わない集計。`{home / LOGS_DIR / 'shepherd'}`）", ""]
    for run in runs:
        lines.append(f"### {run.run_id}")
        lines.extend(setup_pack_lines(run))
        lines.append("")
    return "\n".join(lines).rstrip("\n")
