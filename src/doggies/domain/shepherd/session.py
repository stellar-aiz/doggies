# pylint: disable=too-many-lines
"""Shepherd listen セッションの状態機械（use case 本体）。

CLI / server いずれのアダプタからも同じ引数で駆動できるように、
外部依存はすべて port として受け取る。``rich`` / ``signal`` / ``sys``
などの入出力ランタイムに依存してはならない。

対応する従来実装: `commands/shepherd.py::_listen` 周辺の一連のヘルパ。
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
import traceback
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import TypedDict

from doggies.domain.shepherd.events import (
    AudioSourceFailed,
    AudioSourceLoading,
    AudioSourceReady,
    AudioSourceRetrying,
    AudioInputState,
    AudioInputStatus,
    AutoExitIdle,
    AutoExitMaxDuration,
    ChatMessage,
    ChatReply,
    IdleExitWarning,
    EchoSuppressed,
    Info,
    ModelResolved,
    PostMeetingCancelled,
    PostMeetingCompleted,
    PostMeetingFailed,
    PostMeetingStarted,
    PostMeetingStepFailed,
    PostMeetingStepStarted,
    PreMeetingFailed,
    PreMeetingLoaded,
    SessionStarted,
    ShepherdEvent,
    SpineFailed,
    SpineStarted,
    SystapReady,
    SystapStarting,
    SystapUnavailable,
    Thinking,
    TranscriptLine,
    Warning as WarningEvent,
    input_state_of,
)
from doggies.domain.common.ports import TurnResult
from doggies.domain.shepherd.minutes import build_frontmatter, frontmatter_end
from doggies.domain.shepherd.parsers import (
    MinutesFields,
    parse_minutes_fields,
    parse_pre_meeting_context,
    structured_source,
)
from doggies.domain.shepherd.ports import (
    AudioSourceUnavailable,
    JoinFailed,
    JoinFailureReason,
    JoinPhase,
    ShepherdRuntime,
)
from doggies.domain.shepherd.types import PreMeetingResult, session_stamp
from doggies.paths import SESSIONS_DIR, session_audio_path
from doggies.services.runlog import current_runlog
from doggies.services.shepherd_host_metrics import awake_clock


async def _cancel(task: asyncio.Task | None) -> None:
    if task is None:
        return
    task.cancel()
    try:
        await task
    except (asyncio.CancelledError, Exception):
        pass


async def _emit(events: asyncio.Queue[ShepherdEvent], event: ShepherdEvent) -> None:
    await events.put(event)


# --- Cross-channel echo gate ------------------------------------------------
#
# 会議室のスピーカー出力 → マイクへの音響回り込みで、remote 発話が
# onsite チャネルにも紛れ込む（``[onsite]`` と ``[remote]`` 両方に同じ発話）。
# whisper.py / systap.py の同一チャネル内 dedup ではこれを除去できないため、
# session 段で「直近の remote と高類似な onsite 行」を抑制する。

_ONSITE_PREFIX = "[onsite] "
_REMOTE_PREFIX = "[remote] "

# 音声ソース ready 待ちのタイムアウト。
# - listen モード: ローカル STT（whisper / SpeechAnalyzer）のモデルロード待ち。1 回勝負 (#591)。
# - join モード: browser の**会議参加確定**待ち（#651 で「最初の音声フロー」から付替え）。
#   Chrome 起動・navigation・prejoin が逐次走るため不安定で、確定しなければ retry する。
#   参加確定後は無音でセッションを殺さない（idle 自動退出が別途畳む）。
_AUDIO_READY_TIMEOUT_S = 60.0
# join モードの session 層 timeout は一次的な参加確定機構**ではない**（#689 A4）。
# joiner（``join_lifecycle``）は自前の内部予算 ``JOINER_JOIN_BUDGET_S = 400s`` 内で
# marker race を回し、確定すれば ready を立てる。正常だが遅い join はこの内部予算内で
# ready を立てるため、本 net には到達しない。本 net は「joiner が予算を超えても応答しない」
# 完全ハング時にだけ発火する**安全網**で、joiner 内部予算より十分に上に置く。
# 不変則: ``_JOIN_CONFIRM_TIMEOUT_S > join_lifecycle.JOINER_JOIN_BUDGET_S``。
# domain は commands を import できないため runtime assert は置かず、両定数を import する
# テスト側で固定する（#689 A4 の回帰 fake）。
_JOIN_CONFIRM_TIMEOUT_S = 480.0
_JOIN_MAX_ATTEMPTS = 2  # 初回 + 1 回リトライ（参加確定が取れない transient 失敗のみ）

# join モードの idle 自動退出 (#651)。参加確定後、音声チャンクが一切来ない
# （= remote audio トラック不在 = 空会議/全員退出/早入り）状態がこの秒数続いたら
# graceful に会議退出する。即死ではなく通常停止と同じ経路で post-meeting へ進む。
# 「無音だが在室」は WebRTC が無音フレームを流し続けるため activity が立ち、退出しない。
_IDLE_AUTO_EXIT_S = 300.0

# join モードの無音退出予告 (#785)。無音がこの秒数続いた時点で meeting chat に「あと
# (_IDLE_AUTO_EXIT_S - _IDLE_WARN_S) 秒で退出する」と予告を投稿し、その後も無音が
# _IDLE_AUTO_EXIT_S まで続けば実際に退出する。_IDLE_WARN_S < _IDLE_AUTO_EXIT_S であること。
_IDLE_WARN_S = 180.0

# join モードの会議時間ハードキャップ (#785)。参加確定からの経過がこれを超えたら、音声の
# 有無（無音フレームで idle 退出しない会議を含む）に関わらず graceful に自動退出する。
# serve 常駐プロセス内 join で session が永続残留するのを防ぐ上限を兼ねる。
_MAX_MEETING_S = 5400.0  # 90 分

# join モードの「聞き取り開始失敗」検出窓 (#689 A3/A5)。参加確定（ready）後、WebRTC hook が
# この秒数のうちに音声チャンクを**一度も**出さなければ hook 自体の故障とみなして graceful 停止する。
# ``_IDLE_AUTO_EXIT_S``（300s）とは別事象: idle は hook が動いていた後の 300s 無音
# （空会議/早入り＝正常）、こちらは hook が一度も発火しない異常（#651 の ``audio_capture_started``
# マイルストーンの否定形）。reason 空間も ``JoinFailed`` とは分離する。
_LISTEN_START_TIMEOUT_S = 30.0

# Echo gate のチューニング値。実機検証で残存・誤検知が出たら調整する。
_ECHO_BUFFER_SIZE = 5
_ECHO_TTL_SECONDS = 8.0
_ECHO_SIMILARITY_THRESHOLD = 0.7


@dataclass(frozen=True)
class _RemoteEntry:
    timestamp: float  # monotonic seconds
    text: str  # bare text (no channel prefix)
    line: str  # original line including ``[remote] `` prefix, for diagnostics


def _echo_overlap_ratio(remote: str, onsite: str) -> float:
    """``remote`` の文字列のうち ``onsite`` にマッチした分の割合（0.0–1.0）。

    ``difflib.SequenceMatcher.get_matching_blocks()`` の合計マッチ長を
    ``len(remote)`` で割る非対称指標。``remote ⊂ onsite``（onsite が
    remote をそのまま含み追加文脈を持つ典型 echo パターン）で 1.0 になる。
    """
    if not remote:
        return 0.0
    matched = sum(b.size for b in SequenceMatcher(None, remote, onsite).get_matching_blocks())
    return matched / len(remote)


class _EchoGate:
    """Suppress ``[onsite]`` lines that echo a recent ``[remote]`` line.

    直近 ``max_size`` 件・``ttl_seconds`` 秒以内に出た remote 発話の
    ringbuffer を持ち、onsite 行の文字列が remote のいずれかと
    ``similarity_threshold`` 以上一致したらその onsite 行を抑制する。
    片方向（remote → onsite suppress）のみ。
    """

    def __init__(
        self,
        *,
        max_size: int = _ECHO_BUFFER_SIZE,
        ttl_seconds: float = _ECHO_TTL_SECONDS,
        similarity_threshold: float = _ECHO_SIMILARITY_THRESHOLD,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._buffer: deque[_RemoteEntry] = deque(maxlen=max_size)
        self._ttl = ttl_seconds
        self._threshold = similarity_threshold
        self._clock = clock

    def _purge_expired(self, now: float) -> None:
        while self._buffer and now - self._buffer[0].timestamp > self._ttl:
            self._buffer.popleft()

    def _find_echo(self, onsite_text: str) -> str | None:
        for entry in self._buffer:
            if _echo_overlap_ratio(entry.text, onsite_text) >= self._threshold:
                return entry.line
        return None

    def filter(self, line: str) -> tuple[bool, str | None]:
        """Inspect ``line`` and update the recent-remote buffer.

        Returns ``(passes, matched_remote_line)``:
        - ``passes=True`` — line should be retained
        - ``passes=False`` — onsite echo of a recent remote; drop it.
          ``matched_remote_line`` is the original ``[remote] ...`` line
          that triggered suppression (always non-None when ``passes`` is False)
        """
        now = self._clock()
        self._purge_expired(now)
        if line.startswith(_REMOTE_PREFIX):
            self._buffer.append(_RemoteEntry(now, line[len(_REMOTE_PREFIX) :], line))
            return True, None
        if line.startswith(_ONSITE_PREFIX):
            matched = self._find_echo(line[len(_ONSITE_PREFIX) :])
            if matched is not None:
                return False, matched
        return True, None


async def _stream_with_prefix(
    source,
    prefix: str,
    out_queue: asyncio.Queue[str],
    ready: asyncio.Event,
) -> None:
    """音声ソースの出力行に ``prefix`` を付けて ``out_queue`` に流す。

    dual-mic のトランスクリプトを 1 本に畳む shepherd の合成ルール。
    """
    inner: asyncio.Queue[str] = asyncio.Queue()
    inner_task = asyncio.create_task(source.stream(inner, ready))
    try:
        while not inner_task.done() or not inner.empty():
            try:
                line = await asyncio.wait_for(inner.get(), timeout=0.5)
            except asyncio.TimeoutError:
                continue
            await out_queue.put(prefix + line)
    except asyncio.CancelledError:
        inner_task.cancel()
        raise


async def _stream_audio(
    runtime: ShepherdRuntime,
    prefix: str,
    queue: asyncio.Queue[str],
    ready_event: asyncio.Event,
    on_audio: "Callable[[float], None] | None" = None,
) -> None:
    """runtime.stream_audio を prefix 付きで out_queue に流す内部ヘルパ。

    ``on_audio`` は音声チャンク到来ごとの activity pulse として下流へ渡す（idle
    自動退出タイマーのリセット源、#651）。inner_task が ``JoinFailed`` 等で終了した
    場合はループ後に ``await`` して例外を呼び元（``_start_audio_capture``）へ伝播する。
    """
    inner: asyncio.Queue[str] = asyncio.Queue()
    inner_task = asyncio.create_task(runtime.stream_audio(inner, ready_event, on_audio))
    try:
        while not inner_task.done() or not inner.empty():
            try:
                line = await asyncio.wait_for(inner.get(), timeout=0.5)
            except asyncio.TimeoutError:
                continue
            await queue.put(line if line.startswith((_ONSITE_PREFIX, _REMOTE_PREFIX)) else prefix + line)
        # inner_task が例外（JoinFailed 等）で終了していたらここで送出する。正常終了
        # （音源が尽きた）なら何も起きない。これを怠ると例外が握りつぶされ、join 失敗が
        # 「ただ無音のまま」に化けてしまう。
        await inner_task
    except asyncio.CancelledError:
        inner_task.cancel()
        # inner_task の teardown（joiner の会議退出など）を走り切らせてから抜ける。
        # await せず orphan にすると、ループ終了時に道連れキャンセルされて退出が
        # 完了しない (#556)。joiner 側は退出を shield で守っているのでここで待てる。
        with contextlib.suppress(BaseException):
            await inner_task
        raise


async def _stream_system_audio(
    runtime: ShepherdRuntime,
    prefix: str,
    queue: asyncio.Queue[str],
    ready_event: asyncio.Event,
) -> None:
    """runtime.stream_system_audio を prefix 付きで out_queue に流す内部ヘルパ。"""
    inner: asyncio.Queue[str] = asyncio.Queue()
    inner_task = asyncio.create_task(runtime.stream_system_audio(inner, ready_event))
    try:
        while not inner_task.done() or not inner.empty():
            try:
                line = await asyncio.wait_for(inner.get(), timeout=0.5)
            except asyncio.TimeoutError:
                continue
            await queue.put(prefix + line)
        # inner_task が例外（モデル未DL等の AudioSourceUnavailable, #901）で終了していたら
        # ここで送出する。これを怠ると例外が握りつぶされ（"Task exception was never retrieved"）、
        # systap 起動配線が真因を見られず「start timeout」誤誘導に化ける。_stream_audio と対称。
        await inner_task
    except asyncio.CancelledError:
        inner_task.cancel()
        with contextlib.suppress(BaseException):
            await inner_task
        raise


async def _drain_transcript(
    queue: asyncio.Queue[str],
    runtime: ShepherdRuntime,
    events: asyncio.Queue[ShepherdEvent],
    stop: asyncio.Event,
    echo_gate: _EchoGate,
) -> None:
    """音声キュー→永続化＋TranscriptLine イベント発火のバックグラウンドタスク。

    ``echo_gate`` で remote → onsite の音響回り込み echo を抑制し、抑制した
    行は ``EchoSuppressed`` 診断 event を吐いて transcript には残さない。
    """
    while not stop.is_set():
        try:
            line = await asyncio.wait_for(queue.get(), timeout=0.5)
        except asyncio.TimeoutError:
            continue
        passes, matched = echo_gate.filter(line)
        if not passes:
            await _emit(events, EchoSuppressed(suppressed=line, matched_remote=matched or ""))
            continue
        runtime.append_transcript(line)
        await _emit(events, TranscriptLine(line))


def _drain_remaining(queue: asyncio.Queue[str], runtime: ShepherdRuntime) -> None:
    while not queue.empty():
        try:
            line = queue.get_nowait()
            runtime.append_transcript(line)
        except asyncio.QueueEmpty:
            break


def _record_runlog(name: str, *, stage: str, level: str = "info", **payload: object) -> None:
    """``events.jsonl`` に副作用結果（音声 ready タイムアウト / 議事録書き込み失敗等）を記録する汎用ヘルパ。

    domain event は asyncio.Queue → TUI のみで永続化されないため、後追い検証したい
    副作用は runlog にも書き込んで jq で確認できるようにする。
    """
    runlog = current_runlog()
    if runlog is None:
        return
    runlog.event_sync(name, stage=stage, level=level, **payload)


async def _run_pre_meeting(
    runtime: ShepherdRuntime,
    events: asyncio.Queue[ShepherdEvent],
) -> PreMeetingResult | None:
    try:
        await _emit(events, SpineStarted(spine="pre_meeting"))
        pre = await runtime.pre_meeting()
        await _emit_model_resolved(events, pre)
        source = structured_source(pre)
        result = parse_pre_meeting_context(pre)
        if result.context is None:  # (A) schema 非準拠なら同一 backend で JSON 再出力を 1 回試みる (#906)
            result, repair_source = await _repair_pre_meeting(runtime, result.invalid_response or "")
            if repair_source is not None:
                source = repair_source
        # 成否を events.jsonl に残す。context ロードが invalid のまま会議に入っても
        # domain event は TUI にしか出ず、後から「pre-meeting が成功したか」を判定できない。
        # invalid のときは raw も載せ、後から応答の中身を確かめられるようにする。
        if result.context is None:
            _record_runlog(
                "pre_meeting_loaded",
                stage="pre_meeting",
                level="warn",
                reason="invalid_response",
                source=source,
                raw_response=result.invalid_response or "",
            )
        else:
            _record_runlog("pre_meeting_loaded", stage="pre_meeting", source=source)
        await _emit(events, PreMeetingLoaded(result))
        return result
    except Exception as e:
        _record_runlog("pre_meeting_failed", stage="pre_meeting", level="error", error=str(e))
        await _emit(events, PreMeetingFailed(str(e)))
        return None


async def _repair_pre_meeting(runtime: ShepherdRuntime, invalid_response: str) -> tuple[PreMeetingResult, str | None]:
    """invalid な pre-meeting 応答を同一 backend への repair turn で JSON へ回収する (#906)。

    読み込み済み文脈が backend に残るため placeholder/malformed 双方を回収しうる。回収不能 / repair turn
    例外なら root の invalid を温存して context=None を返し、呼び元の degrade に委ねる。

    結果と併せて **repair turn 側の** ``source``（#1347）を返す。記録したいのは最終的に判定へ
    使った turn の入力だから。repair turn がそもそも飛ばなかった（例外）ときだけ ``None`` を返し、
    呼び元は最初の turn の印を保つ。
    """
    try:
        repaired = await runtime.pre_meeting_repair(invalid_response)
    except Exception as e:
        _record_runlog("pre_meeting_repair_failed", stage="pre_meeting", level="warn", error=str(e))
        return PreMeetingResult(context=None, invalid_response=invalid_response), None
    result = parse_pre_meeting_context(repaired)
    source = structured_source(repaired)
    if result.context is None:
        return PreMeetingResult(context=None, invalid_response=invalid_response), source
    return result, source


async def _emit_model_resolved(
    events: asyncio.Queue[ShepherdEvent],
    result: TurnResult,
) -> None:
    """turn の実モデル名が取れていれば ``ModelResolved`` を流す（#409）。

    観測できなかった turn（assistant 応答なし / model を報告しない backend）は空文字列なので
    何も流さない。消費側は「まだ判明していない」状態を保つ。
    """
    if result.model:
        _record_runlog("model_resolved", stage="pre-meeting", model=result.model)
        await _emit(events, ModelResolved(phase="pre", model=result.model))


async def _handle_chat(
    runtime: ShepherdRuntime,
    question: str,
    events: asyncio.Queue[ShepherdEvent],
) -> None:
    """バックヤードチャット 1 問を chat 専用 session で処理する（#1353 / #1347）。

    応答は自由文（structured output を掛けない専用 backend）。``ChatMessage`` / ``ChatReply`` は
    TUI / private Desktop wire 用の観測 event で、broadcast / transcript / 議事録へは流れない（私密性は
    consumer 側の非登録で担保）。失敗しても会議は続ける（best-effort）。

    """
    question = question.strip()
    if not question:
        return
    await _emit(events, ChatMessage(text=question))
    await _emit(events, Thinking())
    try:
        result = await runtime.chat(question)
        reply = (result.result or "").strip() or "(応答が空でした)"
        await _emit(events, ChatReply(text=reply))
    except Exception as e:  # noqa: BLE001 — best-effort: チャット失敗で会議を巻き込まない
        await _emit(events, ChatReply(text=f"(チャット応答に失敗しました: {e})"))


# 議事録 markdown の H1 タイトル（``# 会議タイトル``）。ファイル名 slug の素材にする。
_MINUTES_H1_RE = re.compile(r"^#\s+(.+?)\s*$", re.MULTILINE)
# markdown インライン装飾（``*`` / `` ` `` / ``~`` / ``[`` ``]``）。slug 生成時に剥がす。
_SLUG_MARKUP_RE = re.compile(r"[*`~\[\]]+")
# ファイル名に使えない文字（path separator / Windows 禁止文字 / 制御文字）。slug 生成時に除去する。
_SLUG_UNSAFE_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')
_SLUG_MAX_LEN = 80


def _strip_code_fence(markdown: str) -> str:
    """応答全体が ``` で囲まれていたら剥がす（#805）。

    プロンプトでフェンス禁止を指示しているが、LLM が無視して全体を ```markdown ...``` で
    囲っても議事録ファイルがフェンスで汚れないよう、Python 側で
    防御的に剥がす（fault を failure にしない / 配置の決定論性を保つ）。
    """
    stripped = markdown.strip()
    if not stripped.startswith("```"):
        return markdown
    lines = stripped.splitlines()
    if len(lines) >= 2 and lines[-1].strip() == "```":
        return "\n".join(lines[1:-1])
    return markdown


def _derive_minutes_slug(markdown: str) -> str | None:
    """議事録 markdown の H1 タイトルからファイル名 slug を導出する。

    H1 が無ければ ``None``（議事録の体裁を成していない＝生成失敗扱い）。装飾・不正文字を除去し、
    空白と連続 ``_`` を 1 つの ``_`` に畳み、長さを ``_SLUG_MAX_LEN`` に制限する。除去後に空に
    なった場合は ``"minutes"`` に fallback する。
    """
    m = _MINUTES_H1_RE.search(markdown)
    if m is None:
        return None
    title = _SLUG_MARKUP_RE.sub("", m.group(1)).strip()
    slug = _SLUG_UNSAFE_RE.sub("", title)
    slug = "_".join(slug.split())  # 連続空白を 1 つの ``_`` に畳む
    slug = re.sub(r"_+", "_", slug)  # 連続 ``_`` を 1 つに畳む
    slug = slug[:_SLUG_MAX_LEN].strip("_")
    return slug or "minutes"


def _write_minutes_md(markdown: str, cwd: Path, session_ts: str, fields: MinutesFields | None = None) -> Path | None:
    """agent が応答本文として返した議事録 markdown を project 配下に決定論的に書き込む（#805）。

    配置（パス解決とファイル書き込み）を Python が握ることで、agent の cwd 解釈に依存せず常に
    ``{cwd}/1_Communication/Minutes/{YYYYMMDD}_{HHMM}_{slug}.md`` へ出力する（ホーム流出を構造的に排除）。
    ``markdown`` が空 / 非文字列 / H1 を持たない（議事録の体裁を成していない）場合は書き込まず
    ``None`` を返す。書き込み自体の I/O 失敗は呼び出し側が soft-fail で握る。

    本文の前にタグ（``minutes.build_frontmatter``）を付ける（#3202、Issue #92）。``fields`` は LLM が
    返した参加者・話題で、無ければ空の一覧。agent が本文の先頭に frontmatter らしきブロックを書いていたら
    取り除いてから付ける（二重にしない）。保存先にすでに議事録があれば、その ID を引き継ぐ。書いた Property と
    書かなかった Property の名前を RunLog に残す。
    """
    if not isinstance(markdown, str) or not markdown.strip():
        return None
    markdown = _strip_code_fence(markdown)
    candidate = markdown.lstrip()
    agent_frontmatter = frontmatter_end(candidate)
    if agent_frontmatter:
        markdown = candidate[agent_frontmatter:]
    match = _MINUTES_H1_RE.search(markdown)
    slug = _derive_minutes_slug(markdown)
    if match is None or slug is None:
        return None
    fields = fields or parse_minutes_fields(None)
    # 想定外の session_ts でも議事録は必ず書けるよう、時刻が読めなければ日付だけに落とす。
    stamp = session_stamp(session_ts) or session_ts.split("-", 1)[0]
    minutes_dir = cwd / "1_Communication" / "Minutes"
    minutes_dir.mkdir(parents=True, exist_ok=True)
    # ファイル名規約 ``YYYYMMDD_HHMM_{slug}.md`` は横断的な契約: correct / pre-meeting が
    # ``YYYYMMDD_*.md`` で glob する。変更時はそれらと揃えること。同一 session の再実行は
    # session_ts が不変なので同じパスへ冪等に上書きし、同日の別会議は HHMM で分かれる（#1873）。
    path = (minutes_dir / f"{stamp}_{slug}.md").resolve()
    try:
        existing = path.read_bytes() if path.is_file() else None
    except OSError:
        existing = b""  # 読めない既存は「ID が無い」扱い（新しい ID を発行する）
    frontmatter, report = build_frontmatter(
        match.group(1), cwd / SESSIONS_DIR / session_ts, session_ts, fields.values, existing
    )
    path.write_text(frontmatter + markdown.rstrip("\n") + "\n", encoding="utf-8")
    _record_runlog(
        "post_meeting_minutes_frontmatter",
        stage="post_meeting",
        level="info"
        if fields.block == "ok" and not fields.errors and not report["rejected"] and report["id_recorded"]
        else "warn",
        **report,
        fields_block=fields.block,
        field_errors=fields.errors,
        dropped_items=fields.dropped,
        ignored_keys=fields.ignored_keys,
        agent_frontmatter_stripped=bool(agent_frontmatter),
    )
    return path


# agent 応答内で議事録本文と Slack 要約を区切る marker。markdown 非表示の HTML コメントに
# プロジェクト固有 prefix を付け、議事録本文に偶然同じ文字列が現れて誤分割するのを避ける。
# marker は本文の「直後」に置かれる前提なので rfind（最後の出現）で割り、本文中の万一の出現に強くする。
_SUMMARY_DELIM = "<!-- MINUTES:SUMMARY -->"


def _split_minutes_and_summary(response: str) -> tuple[str, str | None]:
    """agent 応答を議事録本文と Slack 要約に分割する（#805）。

    agent 応答そのものが議事録ファイルになるため、Slack 要約は skill のセクション構造に
    依存させず（``## 要点`` 抽出をやめ）、agent に同じ応答内で ``_SUMMARY_DELIM`` 区切りで併記させる。
    marker より前＝議事録本文、後＝要約。marker が無ければ ``(応答全体, None)`` を返し、要約は
    呼び出し側が fallback する。本文に marker が混入しても末尾の本物を選ぶよう ``rfind`` で割る。
    """
    if not isinstance(response, str):
        return "", None
    idx = response.rfind(_SUMMARY_DELIM)
    if idx == -1:
        return response, None
    summary = response[idx + len(_SUMMARY_DELIM) :].strip()
    return response[:idx], (summary or None)


# 要約の後ろで、参加者・議題の 1 行 JSON を区切る marker（#3202）。
_FIELDS_DELIM = "<!-- MINUTES:FIELDS -->"


def _split_minutes_fields(response: str) -> tuple[str, str | None]:
    """agent 応答から参加者・議題のブロックを切り出し、``(残り, ブロック)`` を返す（#3202）。

    要約の解析より先に切り出す（要約の解析器はラベルの無い行を直前の欄に連結するため）。指示どおり
    最後に置かれていればそれより後ろ全体、要約より前に置かれていれば要約の区切りまでをブロックとする。
    marker が無ければ ``(応答全体, None)``。
    """
    if not isinstance(response, str):
        return "", None
    idx = response.rfind(_FIELDS_DELIM)
    if idx == -1:
        return response, None
    tail = response[idx + len(_FIELDS_DELIM) :]
    summary_at = tail.find(_SUMMARY_DELIM)
    if summary_at == -1:
        return response[:idx], tail
    return response[:idx] + tail[summary_at:], tail[:summary_at]


def _raised_at(exc: BaseException) -> str:
    """例外の発生箇所（呼び出しの深い方から 3 つ）。案件のパスを残さないよう、ファイル名と行だけにする。"""
    frames = traceback.extract_tb(exc.__traceback__, limit=-3)
    return " > ".join(f"{Path(frame.filename).name}:{frame.lineno}" for frame in frames)


async def _final_transcript(
    audio_path: Path,
    fallback: str,
    events: asyncio.Queue[ShepherdEvent],
    progress: Callable[..., None] | None = None,
) -> str:
    """ON/OFF 共通で録音全体を認識する。未完でも残った情報を議事録へ渡す。

    ``progress`` があれば、区間ごとの進み具合を ``progress("transcription", **detail)`` で渡す（#2954）。
    """
    from doggies.services.shepherd_transcription import transcribe_session_audio

    on_interval = (lambda detail: progress("transcription", **detail)) if progress is not None else None
    try:
        result = await transcribe_session_audio(audio_path, progress=on_interval)
    except Exception as exc:
        _record_runlog(
            "post_meeting_transcription_failed",
            stage="post_meeting",
            level="error",
            error_type=type(exc).__name__,
            errno=getattr(exc, "errno", None),
            where=_raised_at(exc),
        )
        result = None
    if result is not None and result.complete and result.text.strip():
        return result.text
    if result is not None and result.incomplete_ranges:
        ranges = "、".join(result.incomplete_ranges[:5])
        count = len(result.incomplete_ranges)
        await _emit(
            events,
            Info(
                f"認識が未完の区間が{count}件あります（{ranges}）。"
                "設定でモデルを確認し、録音一覧から議事録作成を再実行してください。"
            ),
        )
    remaining = result.text if result is not None and result.text.strip() else fallback
    if not remaining.strip():
        return ""
    origin = "録音の認識済み区間" if result is not None and result.text.strip() else "ライブ転写・既存稿"
    notice = f"全文認識は未完了です。{origin}を使って議事録を作成します。欠落箇所を推測で補わないでください。"
    await _emit(events, Info(notice))
    _record_runlog("post_meeting_partial_input", stage="post_meeting", level="warn", origin=origin)
    return f"【入力の制約】{notice}\n\n{remaining}"


def _project_relative(path: Path, project: Path) -> str:
    """RunLog に残す project 相対のパス（顧客のフォルダ名を残さない）。project 外なら名前だけ。"""
    try:
        return path.relative_to(project).as_posix()
    except ValueError:
        return path.name


def _with_capture_gaps(summary_text: str, session_dir: Path) -> str:
    """欠けた音源があれば要約の冒頭に明記する（#2570）。要約は Slack 通知・wire・sidecar の共通の源。"""
    from doggies.services.shepherd_transcription import capture_gap_notice

    notice = capture_gap_notice(session_dir)
    if not notice:
        return summary_text
    return f"{notice}\n\n{summary_text}" if summary_text else notice


async def _run_post_meeting(
    runtime: ShepherdRuntime,
    events: asyncio.Queue[ShepherdEvent],
    steps: "frozenset[str] | None" = None,
    prepared_transcript: str | None = None,
    progress: Callable[..., None] | None = None,
) -> None:
    full = runtime.read_transcript() if prepared_transcript is None else prepared_transcript
    audio_path = session_audio_path(runtime.abs_dir / SESSIONS_DIR / runtime.session_ts)
    if audio_path is not None and prepared_transcript is None:
        if progress is not None:
            progress("transcription")
        full = await _final_transcript(audio_path, full, events, progress=progress)

    if not full.strip():
        # 入力ゼロ。無言 return だと呼び出し側にイベントが一切届かず「完了したのに議事録が
        # 無い」状態になるため、明示的な失敗として返す（#1294）。
        _record_runlog("post_meeting_no_input", stage="post_meeting", level="error")
        msg = (
            "音声からの文字起こしを取得できませんでした（議事録を生成できません）"
            if audio_path is not None
            else "文字起こしが空のため議事録を生成できません"
        )
        await _emit(events, PostMeetingFailed(msg))
        return
    await _emit(events, PostMeetingStarted())
    if progress is not None:
        progress("minutes")

    # C1: 議事録生成。失敗したら後続 (slack) を中止する（議事録という前提が無ければ
    # Slack 投稿も意味がないため）。slack が選ばれていれば gate 側で C1 必須が
    # 保証される (#567) ので、minutes 未実行なら以降の成果物も走らせない。
    # ``steps`` が None なら全ステップ実行（legacy）、集合なら membership で gate する (#567)。
    if steps is not None and "minutes" not in steps:
        return
    await _emit(events, PostMeetingStepStarted("minutes"))
    try:
        t0 = time.perf_counter()
        result = await runtime.post_meeting_minutes(full)
        wall_ms = int((time.perf_counter() - t0) * 1000)
    except Exception as e:
        await _emit(events, PostMeetingFailed(str(e)))
        return

    # agent 応答は「議事録本文 + 区切り + Slack 要約」。本文を Python が project 配下へ決定論的に
    # 書き込む（#805）。配置を Python が握ることで agent の cwd 解釈に依存せず常に project 配下へ
    # 出力する。書き込みの I/O 失敗（権限 / ディスク full / RO mount 等）は、生成失敗（C1）と同様に
    # PostMeetingFailed で明示的に停止する: 議事録ファイルが無いまま後続（slack）を続けても
    # 無意味で、むしろ「議事録パス未解決」の劣化成果物を出してしまうため。クラッシュ（未捕捉例外）に
    # はせず CLI に失敗を投下する＝controlled failure。
    # Slack へのアップロードは consumer 側 driver（broadcast.py）が "slack" ステップで行う。
    rest, fields_block = _split_minutes_fields(result.result)
    minutes_md, agent_summary = _split_minutes_and_summary(rest)
    try:
        minutes_path = _write_minutes_md(
            minutes_md, runtime.abs_dir, runtime.session_ts, parse_minutes_fields(fields_block)
        )
    except Exception as e:  # noqa: BLE001 — 未捕捉例外でのクラッシュは避けつつ明示的失敗で停止する
        _record_runlog("post_meeting_write_minutes_failed", stage="post_meeting", level="error", error=str(e))
        await _emit(events, PostMeetingFailed(f"議事録の保存に失敗しました: {e}"))
        return
    if minutes_path is None:
        # agent が議事録の体裁（H1）を成す応答を返さなかった＝有効な議事録なし。書き込み失敗と
        # 同様、後続（slack）は議事録を前提にするので controlled failure で停止する（同じ
        # 「議事録が無い」結末を 1 つの失敗として扱い、劣化成果物を出さない）。
        _record_runlog("post_meeting_no_minutes", stage="post_meeting", level="error")
        await _emit(events, PostMeetingFailed("議事録を生成できませんでした（応答に議事録が含まれていません）"))
        return
    # 議事録の保存先（project 相対）。利用者の見る場所と合っているかを doctor が答える（#2954）。
    _record_runlog(
        "post_meeting_minutes_saved", stage="post_meeting", path=_project_relative(minutes_path, runtime.abs_dir)
    )
    # 要約カード用テキスト: agent が区切りで併記した要約を使う。無ければ空（カード側は section を
    # 置かない）。本文はフル添付されるので、ここに本文をダンプして要約欄を埋めることはしない。
    # 長さは prompt 側で「ラベル 4 行・各 100 文字以内」と指示している（超過しても Slack 投稿は soft-fail）。
    summary_text = _with_capture_gaps(agent_summary or "", runtime.abs_dir / SESSIONS_DIR / runtime.session_ts)
    for pdf_event in run_pdf_step(steps, minutes_path):
        await _emit(events, pdf_event)
    await _emit(
        events,
        PostMeetingCompleted(text=summary_text, wall_ms=wall_ms, metrics=result.metrics, minutes_path=minutes_path),
    )


def run_pdf_step(
    steps: "frozenset[str] | None", minutes_path: Path
) -> "list[PostMeetingStepStarted | PostMeetingStepFailed]":
    """ "pdf" が選ばれていれば議事録 md の隣に同名の ``.pdf`` を書き、出た event を返す (#2042)。

    変換器は provider 非依存の純粋な ``Path -> Path`` で、``services/`` の他の技術的部品
    （``whisper`` / ``speech_analyzer`` / ``file_transcription``）と同じ性格なのでそこに住む。
    呼び方は同じ ``_run_post_meeting`` が ``transcribe_session_audio`` を関数内 lazy import しているのに
    揃える（reportlab を domain の import 時に載せない）。

    **event を queue へ流さずリストで返すのは、呼び出し元が 2 つあるから**（#2042 意思決定 B）:

    - in-process 経路 — 直下の ``_run_post_meeting`` が自分の queue へ ``_emit`` する
    - confined 経路 — 議事録 LLM は檻の中で回るが、**檻から親へ返せるのは exit code と sidecar
      だけで event は返せない**。そこで PDF 化（LLM を使わない純変換）は親側
      （``commands/shepherd/post_meeting.py::_run_post_meeting_confined``）がこの関数を呼び、
      返った event を自分で描画・wire へ流す。実装はここ 1 箇所のまま、失敗が console の
      ``[!]`` 行と desktop の wire に届く

    **失敗は soft-fail**: 議事録は既に書けている後段なので、ここで止めると救えるものが無い。
    ``PostMeetingStepFailed`` を返して先へ進み、run の結末（``PostMeetingCompleted``）は反転させない。

    Slack 添付には使わない（通常運用の添付は従来どおり ``.md``。トライアル org だけが
    ``commands/shepherd/broadcast.py`` の ``_trial_minutes_pdf`` で PDF へ差し替わる契約は不変）。

    レジストリ（``_STEPS``）を参照せず ``"pdf" in steps`` の membership だけを見る理由は
    本パッケージの ``__init__.py``（成果物ステップをどこで実行するか）を参照。
    """
    if steps is None or "pdf" not in steps:
        return []
    try:
        from doggies.services.markdown_pdf import render_minutes_pdf

        pdf_path = render_minutes_pdf(minutes_path)
    except Exception as e:  # noqa: BLE001 — PDF 生成失敗で議事録・Slack 投稿を壊さない
        _record_runlog(
            "minutes_pdf_step_failed",
            stage="post_meeting",
            level="warn",
            error_kind=type(e).__name__,
            message=str(e),
        )
        return [PostMeetingStepStarted("pdf"), PostMeetingStepFailed("pdf", str(e))]
    _record_runlog("minutes_pdf_step_written", stage="post_meeting", path=str(pdf_path))
    return [PostMeetingStepStarted("pdf")]


# 終端の join 失敗理由。これらは retry しても無駄なので即終了する（admit 再請求
# ループを断ち切る）。``lobby_waiting`` / ``unknown`` は非終端で retry する (#651)。
_TERMINAL_JOIN_FAILURES: frozenset[JoinFailureReason] = frozenset(
    {"declined", "removed", "ended", "anti_bot", "meeting_not_found"}
)

_JOIN_FAILURE_MESSAGES: dict[JoinFailureReason, str] = {
    "lobby_waiting": "ホストの参加許可（Admit）が得られませんでした",
    "declined": "ホストに参加を拒否されました。主催者に参加方法を確認してください",
    "removed": "会議から退出させられました",
    "ended": "会議が終了している、またはまだ開始されていません",
    "anti_bot": "会議システムにブラウザ参加を拒否されました（anti-bot）",
    "meeting_not_found": "IDとパスコードに一致する会議が見つかりませんでした（URL・パスコードをご確認ください）",
    "join_button_disabled": (
        "Teams の参加ボタンが有効になりませんでした"
        "（prejoin 画面の検証エラー等。詳細は RunLog の join_failed をご確認ください）"
    ),
    "unknown": "ブラウザ会議への参加（参加確定）がタイムアウトしました",
}

# listen 経路（``is_join=False``）の失敗文言。join 用語彙をそのまま流用すると、即死した
# ケースまで「タイムアウト」と表示され、実測 8 秒の失敗が 60 秒待ちに見える（#552）。
# ここに無い reason（``unknown`` = 本当に timeout した場合）は既定文言に落ちる。
_LISTEN_FAILURE_MESSAGES: dict[JoinFailureReason, str] = {
    "ended": "音声ソースが準備完了前に終了しました（マイク・録音デバイスの接続と OS の録音許可をご確認ください）",
}

_LISTEN_DEFAULT_FAILURE_MESSAGE = "音声ソースの準備がタイムアウトしました"


def _capture_failure_message(reason: JoinFailureReason, *, is_join: bool) -> str:
    """ready に至らなかった理由を、経路（join / listen）ごとのユーザー向け文言へ変換する（#552）。"""
    if is_join:
        return _JOIN_FAILURE_MESSAGES[reason]
    return _LISTEN_FAILURE_MESSAGES.get(reason, _LISTEN_DEFAULT_FAILURE_MESSAGE)


def _classify_capture_failure(
    task: asyncio.Task,
    *,
    timed_out: bool,
    is_join: bool = False,
) -> tuple[JoinFailureReason, str, JoinPhase | None]:
    """ready に至らなかった mic_task を join 失敗理由 + 到達 phase に分類する (#651, #689)。

    第 3 要素 ``phase`` は失敗が join click の前後どちらかを示す。click 後の失敗は
    再 click が幽霊 Bot を生むため retry してはならない (#689 ②)。``None`` は phase 不明。

    - timeout (session net 発火): phase 不明 → ``("unknown", ..., None)``。click 後を排除できず非 retry。
    - ``JoinFailed`` 送出: 参加処理が分類した reason + phase をそのまま採用。
    - その他 bare 例外: click 通過経路 ``confirm_join`` が必ず ``JoinFailed(post_click)`` を投げる
      以上 click 前 → ``("unknown", "<type>: <msg>", None)``（retry 可）。detail の型名は診断手掛かり。
    - 例外なく終了: ready 前に音源が尽きた → ``("ended", ..., None)``（終端）。
    """
    if timed_out:
        return "unknown", "confirm timeout", None
    exc = task.exception()
    if isinstance(exc, JoinFailed):
        return exc.reason, exc.detail, exc.phase
    if exc is not None:
        # ブラウザ例外の本文には認証付き招待 URL が含まれうる。
        return "unknown", type(exc).__name__ if is_join else f"{type(exc).__name__}: {exc}", None
    return "ended", "audio source ended before ready", None


async def _start_audio_capture(
    runtime: ShepherdRuntime,
    transcript_queue: asyncio.Queue[str],
    events: asyncio.Queue[ShepherdEvent],
    on_audio: "Callable[[float], None] | None" = None,
    stop: asyncio.Event | None = None,
) -> "tuple[asyncio.Task | None, str | None]":
    """音声ソースを起動し、**生存とみなせる状態**になるまで待つ。

    liveness の判定基準 (#651):

    - listen モード: ローカル STT のモデルロード完了。1 回勝負。
    - join モード: browser の**会議参加確定**（最初の音声チャンクではない）。
      確定が取れなければ理由を分類し、終端理由（拒否/退出/終了/anti-bot）は retry せず
      即終了、非終端（lobby 待ち/不明/timeout）は ``_JOIN_MAX_ATTEMPTS`` 回まで retry。

    参加確定後に音声が来ないこと自体ではもう殺さない（早入り・無音・空会議は正常）。
    放置・空会議の畳みは ``_idle_monitor`` の責務に分離した。

    タイムアウト/失敗は ``events``（TUI 表示）だけでなく RunLog にも記録する。

    Returns:
        ``(task, error)``。ready なら ``(task, None)``、失敗なら ``(None, error)``（#1267）。
    """
    is_join = runtime.is_join
    timeout = _JOIN_CONFIRM_TIMEOUT_S if is_join else _AUDIO_READY_TIMEOUT_S
    max_attempts = _JOIN_MAX_ATTEMPTS if is_join else 1
    source = "join" if is_join else "local"

    await _emit(events, AudioSourceLoading())
    for attempt in range(1, max_attempts + 1):
        mic_ready = asyncio.Event()
        mic_task: asyncio.Task = asyncio.create_task(
            _stream_audio(runtime, _ONSITE_PREFIX, transcript_queue, mic_ready, on_audio)
        )
        ready_waiter: asyncio.Task = asyncio.create_task(mic_ready.wait())
        stopping = asyncio.create_task(stop.wait()) if is_join and stop is not None else None
        waiters = {ready_waiter, mic_task}
        if stopping:
            waiters.add(stopping)
        try:
            done, _ = await asyncio.wait(waiters, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        finally:
            await _cancel(stopping)
            await _cancel(ready_waiter)
        if stopping in done:
            await _cancel(mic_task)
            _record_runlog("join_cancelled", stage="listen", attempt=attempt)
            return None, None

        if ready_waiter in done:
            # 参加確定（join）/ モデルロード完了（listen）。mic_task はそのまま生かす。
            await _emit(events, AudioSourceReady())
            return mic_task, None

        # ready に至らなかった: mic_task が失敗で終了したか、timeout した。
        timed_out = mic_task not in done
        # 音源依存の欠落（STT バイナリ / モデル未取得）は terminal (#799, #898)。adapter が
        # 組み立てた実行可能メッセージ（原因＋取得導線）をそのまま提示して即終了する（retry しても
        # 解消しない）。domain は message を不透明に運ぶだけで、whisper 固有の導線文字列は知らない。
        # これにより「無言タイムアウト」誤誘導が、バイナリ/モデル欠落の明示エラーに変わる。
        capture_exc = None if timed_out else mic_task.exception()
        if isinstance(capture_exc, AudioSourceUnavailable):
            await _cancel(mic_task)
            _record_runlog(
                "audio_source_unavailable",
                stage="listen",
                level="error",
                source=source,
                attempt=attempt,
                detail=str(capture_exc),
            )
            await _emit(events, AudioSourceFailed(capture_exc.message))
            return None, capture_exc.message

        reason, detail, phase = _classify_capture_failure(mic_task, timed_out=timed_out, is_join=is_join)
        await _cancel(mic_task)
        _record_runlog(
            "audio_source_not_ready",
            stage="listen",
            level="warn",
            source=source,
            attempt=attempt,
            max_attempts=max_attempts,
            timeout_s=timeout,
            reason=reason,
            detail=detail,
            phase=phase,
        )

        # 非 retry 条件 (#689 ②): net 発火（phase 不明＝再 click が click 後の恐れ）/
        # 終端理由 / click 後失敗 のいずれか。これ以外（phase None の bare 例外 transient、
        # または非終端の pre_click）は click 前の transient と確証できるため retry 可。
        non_retryable = timed_out or reason in _TERMINAL_JOIN_FAILURES or phase == "post_click"

        if reason == "lobby_waiting":
            # confirm_join が lobby を検出したとき admit 待機し、ceiling 超過で post_click を送出する。
            # ここには「ceiling 超えて終端」の場合のみ到達する（#664）。
            await _emit(events, Info("ホストの参加許可（Admit）を待っています…"))

        if non_retryable or attempt >= max_attempts:
            error = _capture_failure_message(reason, is_join=is_join)
            # 真因を追記 (#1267)。
            if detail and phase == "post_click":
                error = f"{error}（詳細: {detail}）"
            await _emit(events, AudioSourceFailed(error))
            return None, error

        await _emit(events, AudioSourceRetrying(attempt=attempt))
    return None, None  # max_attempts >= 1 のため到達しない


async def _idle_monitor(
    activity: asyncio.Event,
    stop: asyncio.Event,
    events: asyncio.Queue[ShepherdEvent],
    idle_s: float = _IDLE_AUTO_EXIT_S,
    warn_s: float = _IDLE_WARN_S,
) -> None:
    """音声チャンクが ``idle_s`` 秒来なければ graceful に自動退出する。途中 ``warn_s`` で予告する (#651/#785)。

    ``activity`` はチャンク到来ごとに set される。毎周回 clear → wait_for でスライディング監視し、
    まず ``warn_s`` 待つ。満了したら ``IdleExitWarning`` を emit（driver が meeting chat へ退出予告を
    投稿）し、続けて残り ``idle_s - warn_s`` を待つ。そこも無音なら ``AutoExitIdle`` を emit して
    ``stop.set()`` で通常停止経路（joiner 退出 → post-meeting）に乗せる。即死 (``AudioSourceFailed``)
    ではない。``warn_s`` 段・退出段のどちらでも activity が来れば最初から測り直す（予告も取り消す）。

    無音だが在室の会議は WebRTC が無音フレームを流し続けて activity が立つため退出しない。チャンクが
    全く来ない＝remote audio トラック不在（空会議/全員退出/早入り）のときだけ満了する。
    """
    while not stop.is_set():
        activity.clear()
        try:
            await asyncio.wait_for(activity.wait(), timeout=warn_s)
            continue  # warn 到達前に activity → 測り直し
        except asyncio.TimeoutError:
            pass
        # warn_s 無音: 退出予告を投稿し、残り時間で実退出を待つ。
        remaining = max(idle_s - warn_s, 0.0)
        _record_runlog("idle_exit_warning", stage="listen", source="join", warn_s=warn_s, remaining_s=remaining)
        await _emit(events, IdleExitWarning(remaining_s=remaining))
        activity.clear()
        try:
            await asyncio.wait_for(activity.wait(), timeout=remaining)
            continue  # 予告後に activity 復帰 → 退出取り消し（次周で測り直し）
        except asyncio.TimeoutError:
            _record_runlog("auto_exit_idle", stage="listen", source="join", idle_s=idle_s)
            await _emit(events, AutoExitIdle(idle_s=idle_s))
            stop.set()
            return


async def _max_duration_monitor(
    stop: asyncio.Event,
    events: asyncio.Queue[ShepherdEvent],
    max_s: float = _MAX_MEETING_S,
) -> None:
    """参加確定からの経過が ``max_s`` を超えたら音声有無に関わらず graceful に自動退出する (#785)。

    無音フレームが流れ続けて ``_idle_monitor`` が満了しない会議でも上限で必ず畳むハードキャップ。
    退出経路は idle 退出と同じ（``stop.set()`` → joiner 退出 → post-meeting）。``stop`` が先に立てば
    何もせず終わる。
    """
    try:
        await asyncio.wait_for(stop.wait(), timeout=max_s)
    except asyncio.TimeoutError:
        _record_runlog("auto_exit_max_duration", stage="listen", source="join", elapsed_s=max_s)
        await _emit(events, AutoExitMaxDuration(elapsed_s=max_s))
        stop.set()


async def _listen_start_monitor(
    activity: asyncio.Event,
    stop: asyncio.Event,
    events: asyncio.Queue[ShepherdEvent],
) -> None:
    """参加確定後、WebRTC hook が短窓で一度も発火しなければ graceful に停止する (#689 A3/A5)。

    ``listen_start_failed`` は「入室確定（ready）後に hook が ``_LISTEN_START_TIMEOUT_S`` 秒
    のうち一度もチャンクを出さない」＝hook 自体の故障で、``JoinFailed`` とは**別 reason 空間**。
    退出は idle と同じく ``stop.set()`` で通常停止経路に乗せる（post-meeting は走る）ため
    即死 ``AudioSourceFailed`` には流さない。

    ``activity`` は ``_idle_monitor`` と共有する。``Event.wait()`` は一度 set されれば後で
    clear されても返るため「これまでに一度でも発火したか」を見るこの監視に共有しても安全で、
    clear の所有権は ``_idle_monitor`` 側に残す（ここでは clear しない）。
    """
    try:
        await asyncio.wait_for(activity.wait(), timeout=_LISTEN_START_TIMEOUT_S)
    except asyncio.TimeoutError:
        _record_runlog(
            "listen_start_failed",
            stage="listen",
            level="warn",
            reason="hook_silent",
            timeout_s=_LISTEN_START_TIMEOUT_S,
        )
        await _emit(events, Info("音声 hook が開始しませんでした。セッションを終了します。"))
        stop.set()


async def _next_chat_question(
    chat_inbound: asyncio.Queue[str],
    stop: asyncio.Event,
) -> str | None:
    """``chat_inbound`` の次の質問を待つ。``stop`` が先に立てば ``None`` を返す（#1357）。"""
    stop_task = asyncio.ensure_future(stop.wait())
    chat_task = asyncio.ensure_future(chat_inbound.get())
    done, pending = await asyncio.wait({stop_task, chat_task}, return_when=asyncio.FIRST_COMPLETED)
    for task in pending:
        await _cancel(task)
    if chat_task in done:
        return chat_task.result()
    return None


async def _run_chat_only_spine(
    runtime: ShepherdRuntime,
    events: asyncio.Queue[ShepherdEvent],
    stop: asyncio.Event,
    chat_inbound: asyncio.Queue[str] | None = None,
) -> None:
    """会議中の LLM の唯一の spine（#1357 / #1441 / #3185）: backyard chat だけを回す。

    spine 冒頭で pre-meeting を 1 回だけ回して会議前文脈を読み込み（ここで初めて LLM backend が開く。
    in-process では backend の lazy open を、broker では launch 済み worker 内の backend を誘発する。
    「いつ開くか」は host 層の関心で、domain は world 非依存を保つ）、以降の各質問を
    ``_handle_chat`` する。準備結果は表示専用で、チャットには注入しない。
    冒頭実行は #1441 の契約変更で、#1357 AC-1（質問ゼロなら LLM 不起動）を
    **対話サーフェスがある起動について**意図的に緩めたもの。``chat_inbound=None``（対話サーフェスが
    そもそも無い経路）は従来どおり即 return し LLM を一切触らない。

    会議中の助言は #3185 で無くなった。pre-meeting の失敗は ``PreMeetingFailed`` / ``pre_meeting_loaded``
    （invalid_response）で TUI・wire・RunLog に残すだけで、Slack や会議チャットへは出さない。死んでも
    deliverable spine（録音→議事録）を巻き込まない best-effort。
    """
    if chat_inbound is None:
        return
    try:
        await _emit(events, SpineStarted(spine="chat"))
        await _run_pre_meeting(runtime, events)
        while not stop.is_set():
            question = await _next_chat_question(chat_inbound, stop)
            if question is None:
                return
            await _handle_chat(runtime, question, events)
    except Exception as e:  # noqa: BLE001 — best-effort: chat の死で会議（録音・議事録）を終わらせない
        await _emit(events, SpineFailed(spine="chat", error=str(e)))
        await _emit(events, WarningEvent(f"chat spine が異常終了しました（録音・議事録は継続）: {e}"))


def _audio_activity_callback(
    is_join: bool, activity: asyncio.Event, events: asyncio.Queue[ShepherdEvent]
) -> Callable[[float], None]:
    """チャンク到来ごとの pulse（最大振幅つき）を受け、idle の activity を立てつつ、join では 1 秒に 1 回
    ``audio_input_status``（``source=meeting``）を出す。

    ``state`` と ``peak`` は直近 1 秒の窓で決める: 窓内のチャンクの最大振幅が ``peak``、それが閾値以上なら
    ``active``、未満なら ``silent``（#3104。「届いているが信号が無い」を、チャンクが来ない idle と区別する。
    listen の音源も同じく窓内の全チャンクを見る。#345）。
    無信号でも activity は立てる（静かだが在室の会議で退出しない、``_idle_monitor`` の前提どおり）。
    窓は到着時刻で切る。転送が溜まった分をまとめて届けた直後は、元の音声の時刻とずれる。
    """
    if not is_join:
        return lambda _peak: activity.set()  # listen は idle 退出の対象外。状態は音源が自分で出す

    last_reported = 0.0
    window_peak = 0.0

    def on_audio(peak: float) -> None:
        nonlocal last_reported, window_peak
        activity.set()
        window_peak = max(window_peak, peak)
        now = time.monotonic()
        if now - last_reported >= 1:
            last_reported = now
            state: AudioInputState = input_state_of(window_peak)
            # 有効数字 3 桁。固定小数で丸めると微小な値が 0.0 になり「全サンプルが 0」と区別できなくなる。
            reported_peak = float(f"{window_peak:.3g}")
            window_peak = 0.0
            events.put_nowait(AudioInputStatus(source="meeting", state=state, peak=reported_peak))
            _record_runlog("audio_input_status", stage="listen", source="meeting", state=state, peak=reported_peak)

    return on_audio


async def run_listen_session(
    runtime: ShepherdRuntime,
    *,
    events: asyncio.Queue[ShepherdEvent],
    stop: asyncio.Event,
    chat_inbound: asyncio.Queue[str] | None = None,
) -> str | None:
    """Shepherd listen セッションの主フェーズ（録音 + 任意の backyard chat）。

    入力はすべて port として受け取り、進捗は ``events`` キューに発火する。
    停止は ``stop.set()``（CLI なら signal handler、server なら HTTP キャンセル）。
    ``SessionEnded`` は post-meeting 完了後にアダプタが発火する。

    Post-meeting は SIGINT 後にも走らせたいため、呼び元が signal handler を貼り替えて
    ``run_post_meeting_session`` を追加で呼ぶ。配信は consumer 側 driver（``broadcast.py``）が
    event を受けて行う。戻り値は音源が terminal に準備不能な場合のエラーメッセージ
    （stderr 由来の真因を含み得る。#929/#1267）、正常終了なら ``None``。

    ``chat_inbound`` があるときだけ chat-only spine（pre-meeting 1 回 + 質問ごとの chat turn）を
    このプロセスで回す（in-process 経路。#1357）。host broker は chat を confined worker に委ねるので
    渡さず、deliverable spine（音声 → transcript.txt 等）だけを回す（#913 S1e）。
    """
    await _emit(
        events,
        SessionStarted(
            project_name=runtime.abs_dir.name,
            session_ts=runtime.session_ts,
        ),
    )

    transcript_queue: asyncio.Queue[str] = asyncio.Queue(maxsize=256)

    # 音声キャプチャ liveness ゲート（join は参加確定、listen はモデルロード、#591/#651）。
    # ``audio_activity`` は join モードの idle 自動退出タイマーのリセット源。
    audio_activity = asyncio.Event()
    mic_task, audio_failure = await _start_audio_capture(
        runtime,
        transcript_queue,
        events,
        stop=stop,
        on_audio=_audio_activity_callback(runtime.is_join, audio_activity, events),
    )
    if mic_task is None:
        if stop.is_set() and audio_failure is None:
            return None
        # 音源が terminal に準備不能（#925/#929/#1267）。真因を summary.status="failed" へ運ぶ（or は防御的既定）。
        return audio_failure or "音声ソースの準備に失敗しました"

    # 参加確定後、音声チャンクが一切来ない（空会議/放置）状態が続いたら graceful に
    # 自動退出する。stop.set() で通常停止と同じ経路（joiner 退出 → post-meeting）に乗せる。
    idle_task: asyncio.Task | None = None
    listen_start_task: asyncio.Task | None = None
    max_duration_task: asyncio.Task | None = None
    if runtime.is_join:
        idle_task = asyncio.create_task(_idle_monitor(audio_activity, stop, events))
        # 参加確定後に hook が短窓で一度も発火しない（hook 故障）を idle とは別事象として検出 (#689)。
        listen_start_task = asyncio.create_task(_listen_start_monitor(audio_activity, stop, events))
        # 無音にならない会議も会議時間上限で必ず畳む (#785)。
        max_duration_task = asyncio.create_task(_max_duration_monitor(stop, events))

    systap_task: asyncio.Task | None = None
    if runtime.has_system_audio:
        await _emit(events, SystapStarting())
        systap_ready = asyncio.Event()
        systap_task = asyncio.create_task(_stream_system_audio(runtime, "[remote] ", transcript_queue, systap_ready))
        # ready（最初のチャンク）と task 即時完了（起動前 preflight 失敗）を race する。mic 側
        # (_start_audio_capture) の asyncio.wait(FIRST_COMPLETED) と対称。system 音声は ready
        # ゲートではないので、失敗しても session は殺さず mic-only で継続する（graceful degradation）。
        ready_waiter = asyncio.create_task(systap_ready.wait())
        done, _pending = await asyncio.wait(
            {ready_waiter, systap_task},
            timeout=10.0,
            return_when=asyncio.FIRST_COMPLETED,
        )
        if systap_task in done:
            # 起動前 preflight が例外（モデル未DL等の AudioSourceUnavailable, #901）で即終了。
            # adapter が組み立てた source-neutral message をそのまま提示し、system 音声のみ畳む
            # （mic は別経路で継続）。「start timeout」誤誘導でなく取得導線つきの明示エラーになる。
            ready_waiter.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await ready_waiter
            exc = systap_task.exception()
            reason = exc.message if isinstance(exc, AudioSourceUnavailable) else "start failed"
            await _emit(events, SystapUnavailable(reason))
            systap_task = None
        elif ready_waiter in done:
            await _emit(events, SystapReady())
        else:
            # timeout: 依存はあるが ready しない真の起動遅延。従来文言のまま skip。
            await _emit(events, SystapUnavailable("start timeout"))
            ready_waiter.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await ready_waiter
            await _cancel(systap_task)
            systap_task = None

    echo_gate = _EchoGate()
    drainer = asyncio.create_task(_drain_transcript(transcript_queue, runtime, events, stop, echo_gate))

    # chat spine は best-effort 子タスク (#910)。死んでも deliverable spine（録音→議事録）を巻き込まない。
    # session 寿命は deliverable 側が立てる ``stop``（idle/max-duration/user-stop/実退出/#2 ready 不能）だけが
    # 握るため、本体は ``stop`` を await し、chat の完了/死では終わらない。
    spine_task: asyncio.Task | None = (
        asyncio.create_task(_run_chat_only_spine(runtime, events, stop, chat_inbound=chat_inbound))
        if chat_inbound is not None
        else None
    )
    try:
        await stop.wait()
    finally:
        # 全タスクを独立に cancel（順序に意味は無い）。chat の死は既にこの finally より前で
        # session を終わらせないため、ここは stop 確定後の一括 teardown でしかない。
        # 終了ボタン後の待ちの切り分け用に、停止確定からの各 task の畳みを計る（#2784）。
        # スリープを遅れと取り違えないよう、スリープを除く時計でも計る（#2986）。
        stopped = _StopMark.now()
        _record_runlog(
            "listen_teardown_started", stage="listen", awake_clock_s=round(stopped.awake, 3), clock=stopped.clock
        )
        for name, task in (
            ("spine", spine_task),
            ("idle", idle_task),
            ("listen_start", listen_start_task),
            ("max_duration", max_duration_task),
            ("mic", mic_task),
            ("systap", systap_task),
            ("drainer", drainer),
        ):
            if task is None:
                continue
            await _cancel(task)
            _record_runlog("listen_task_cancelled", stage="listen", task=name, **stopped.since())
        _drain_remaining(transcript_queue, runtime)
        _record_runlog("listen_teardown_done", stage="listen", **stopped.since())
    return None  # 音声が走りセッションが正常終了した（#929: summary.status を "completed" にできる）。


class _SinceStop(TypedDict):
    since_stop_ms: int
    awake_since_stop_ms: int | None
    slept_ms: int | None
    clock: str


@dataclass(frozen=True)
class _StopMark:
    """停止確定の時点の時計の読み（#2784 / #2986）。"""

    monotonic: float
    wall: float
    awake: float
    clock: str

    @classmethod
    def now(cls) -> "_StopMark":
        awake, clock = awake_clock()
        return cls(time.monotonic(), time.time(), awake, clock)

    def since(self) -> _SinceStop:
        """停止確定からの経過と、そのうちスリープを除いた時間・スリープしていた時間。

        スリープ時間は壁時計の差からスリープを除いた時間を引いたもの（文字起こしの区間と同じ計算）。スリープを
        除く時計が取れない（``monotonic_fallback``）か途中で替わったときは、0 にせず ``None`` を残す（憲章 5）。
        """
        awake_now, clock_now = awake_clock()
        since_stop_ms = int((time.monotonic() - self.monotonic) * 1000)
        if self.clock == "monotonic_fallback" or clock_now != self.clock:
            label = self.clock if clock_now == self.clock else f"{self.clock}->{clock_now}"
            return _SinceStop(since_stop_ms=since_stop_ms, awake_since_stop_ms=None, slept_ms=None, clock=label)
        awake_ms = int((awake_now - self.awake) * 1000)
        slept_ms = max(0, int((time.time() - self.wall) * 1000) - awake_ms)
        return _SinceStop(
            since_stop_ms=since_stop_ms, awake_since_stop_ms=awake_ms, slept_ms=slept_ms, clock=self.clock
        )


async def run_post_meeting_session(
    runtime: ShepherdRuntime,
    *,
    events: asyncio.Queue[ShepherdEvent],
    steps: "frozenset[str] | None" = None,
    prepared_transcript: str | None = None,
    progress: Callable[..., None] | None = None,
) -> None:
    """Post-meeting フェーズ。

    prepared_transcriptはhostで全文認識済みの入力。指定時は子でSTTを起動しない。

    ``steps`` は呼び出し側（gate）が選んだ成果物の集合。domain は ``minutes`` の membership しか
    見ないので、語彙が増えても（#2038 の ``pdf`` 等）ここは変わらない。
    ``None`` なら全ステップ実行（legacy）。adapter 側の gate が選択集合を渡す (#567)。
    "slack"（議事録の Slack アップロード）は ``PostMeetingCompleted`` を受けた driver が担うため
    domain は minutes のみ実行する。キャンセルは ``asyncio.CancelledError`` で伝える
    （呼び元の signal handler が 2 回目の SIGINT でこのタスクを ``cancel()`` する想定）。
    """
    try:
        await _run_post_meeting(runtime, events, steps, prepared_transcript, progress)
    except asyncio.CancelledError:
        await _emit(events, PostMeetingCancelled())
        raise
