"""``ShepherdEvent`` を ``ListenTUI`` に振り分ける dispatch テーブル。

listen 中 (TUI) の表示はこのモジュールを経由し、``Live`` を抜けた後の
post-meeting コンソールは ``post_meeting.py`` 側の別 dispatch テーブル
で処理する。

あわせて ``--json``（#1045）の JSONL wire emitter もここに置く。envelope 形状
``{ts, level, stage, event, payload}`` は husky chat（#945）と同じ契約に揃え、
desktop は同一の ``LineBuffer`` / envelope union で両犬のストリームを読める。
TUI（観測）・broadcast（Slack / Meeting Chat 配信）・wire（desktop）は同じ
event ストリームの 3 つの consumer である。
"""

from __future__ import annotations

import asyncio
import json
import os
import weakref
from datetime import datetime
from typing import TYPE_CHECKING, Callable, TextIO

from doggies.commands.jsonl_wire import write_utf8_line
from doggies.commands.shepherd.join_lifecycle import redact_meeting_url
from doggies.domain.shepherd import events as ev
from doggies.domain.shepherd.events import ShepherdEvent

if TYPE_CHECKING:
    # ``ListenTUI`` は型注釈にしか使わない（実体の生成・属性アクセスはすべて呼び出し側が担う）。
    # module 単位の import だと同居する textual App（``ListenApp``）まで textual ごと引き込む
    # ため（#2044）、実行時 import を避けて TYPE_CHECKING 専用にする。
    from doggies.commands.shepherd.broadcast import ShepherdBroadcast
    from doggies.tui.shepherd.listen import ListenTUI


# --- JSONL wire（--json、#1045） ---------------------------------------------

# JSONL envelope の wire 契約バージョン。envelope 形状・event 語彙を変える際に上げる。
# v1: #1045 で shepherd listen/join に --json を追加（listen_started / transcript_appended /
#     advice_produced / status_changed / pre_meeting_loaded / post_meeting_started /
#     minutes_written / session_ended）。
# v2: #1382 で correct の turn_completed に minutes_path / minutes_changed を追加（対象議事録が
#     実際に書き換わったかを FS 差分で載せる）。
# v3: #1553 で ingest --scan --dry-run の ingest_candidate を追加（候補提示 → UI で選択 →
#     --only で実行、の 2 相フロー用）。
# v4: #1872 で reframe（文脈メンテ）の turn_completed に基本文脈フォルダ（0_KeyContext/*.md）の変更有無の項目を追加
#     （集合が実際に書き換わったかを FS 差分で載せる。minutes_changed と同じ 3 値）。
#     reframe は #1947 で doberman（commands/doberman/event_handlers.py、v1）へ移り、shepherd の
#     wire からは消えた。語彙の削除だが desktop 側に shepherd 経由の消費者は残っていないため、
#     バージョンは据え置く。
# v5: #1976 で preflight_warning を追加（additive）。correct は commands/edit_turn.py の共有
#     ランナーが、listen は run_listen が既存の warning で、長命トークン未設定を予告する。
# v6: #2570 で audio_capture_failed（source / reason / at_startup、level=error）を追加（additive）。
#     listen の音源 1 つの取得失敗を理由つきで知らせる。セッションを終わらせる error envelope とは別。
#     #2557 / PR #2565 で版を上げずに足した audio_input_status もこの版で記録する。
# v7: #2893 で post_meeting_failed / error の payload に reason（session_busy / session_lock_unavailable）と、
#     session_lock_unavailable のときだけ cause を足した（additive。同じセッションの会議後処理が既に走っていて
#     断ったとき）。
#     #3185 で会議中の助言を外し、advice_produced と status_changed の state=standby を出さなくなった。
#     語彙の削除だが、消費者の desktop を同じ変更で直したので、v4 の reframe と同じくバージョンは据え置く。
# v8: #45 で audio_capture_target（source / mode=process|device / name）と、remote_audio_missing
#     （source / mode / name / silent_for_s、level=warning）を追加（additive）。PC 音声で録っている対象と、
#     マイクに音があるのに PC 音声が届かないときの案内。
#     #50 で会議中の文字起こしの失敗を知らせる語彙を外した（会議中は録音だけで、文字起こしの段が無い）。
#     語彙の削除だが、消費者の desktop を同じ変更で直したので、バージョンは据え置く。
# v9: #345 で audio_inputs_silent（silent_for_s、level=warning）を追加（additive）。マイクにも PC 音声にも
#     音が続けて無いときの案内。
# v10: 会議への参加段階を join_progress で示す（#439）。
# v11: 収音先の指定 audio_device_selected と、切替中の入力待ち waiting（#441）。
PROTOCOL_VERSION = 11


def envelope(event: str, payload: dict, *, level: str = "info") -> dict:
    """wire envelope ``{ts, level, stage, event, payload}`` を組み立てる（husky #945 と同形）。

    ``stage`` は husky の phase 系イベント専用フィールドだったため shepherd では常に
    ``None``。受信側（desktop）の discriminated union を壊さないようフィールド自体は維持する。
    """
    return {
        "ts": datetime.now().isoformat(timespec="milliseconds"),
        "level": level,
        "stage": None,
        "event": event,
        "payload": payload,
    }


#: 書き込みに失敗した wire。読み手（desktop）が消えたあとは書かずに処理を続ける（#2954）。
_lost_wires: "weakref.WeakSet[TextIO]" = weakref.WeakSet()


def write_jsonl_line(out: TextIO, record: dict) -> None:
    """1 レコードを JSON 1 行として書き、即 flush する（パイプ越しの逐次読取のため）。

    書き先の encoding が何であれ UTF-8 バイトで出す（#1934。正本は ``commands/jsonl_wire``）。
    ``claim_jsonl_stdout`` が確保した wire は ``encoding="utf-8"`` なので従来どおりの経路を通る。

    書き込みに失敗したら（読み手の desktop が先に消えた等。#2954）、初回だけ RunLog に
    ``wire_write_failed`` を残し、その wire には以後書かない。会議後の処理そのものは止めない。
    気づくのは次に書いたとき（文字起こし中は区間ごと）で、親を見張る処理は持たない。
    """
    if out in _lost_wires:
        return
    try:
        write_utf8_line(out, json.dumps(record, ensure_ascii=False, default=str))
    except (OSError, ValueError) as exc:
        _lost_wires.add(out)
        from doggies.services.runlog import current_runlog

        runlog = current_runlog()
        if runlog is not None:
            runlog.event_sync(
                "wire_write_failed",
                stage="wire",
                level="warn",
                wire_event=record.get("event"),
                error_type=type(exc).__name__,
                errno=getattr(exc, "errno", None),
            )


def stream_started_envelope(*, runlog_dir: str) -> dict:
    """JSONL ストリーム先頭のメタイベント。受信側のバージョン判定に使う。"""
    from doggies import __version__

    return envelope(
        "stream_started",
        {
            "doggies_version": __version__,
            "protocol_version": PROTOCOL_VERSION,
            "runlog_dir": runlog_dir,
        },
    )


def claim_jsonl_stdout() -> TextIO:
    """stdout を JSONL wire 専用チャンネルとして確保する（``--json``、プロセス起動直後に呼ぶ）。

    fd 1 を複製して wire 用に退避し、fd 1 自体は stderr に付け替える。以降の print /
    rich console / logging はすべて stderr へ流れ、desktop が読む JSONL ストリームを
    汚染しない（#1045）。
    """
    wire_fd = os.dup(1)
    os.dup2(2, 1)
    return os.fdopen(wire_fd, "w", encoding="utf-8", buffering=1)


def _transcript_payload(e: ev.TranscriptLine) -> dict:
    for source, prefix in (("onsite", "[onsite] "), ("remote", "[remote] ")):
        if e.text.startswith(prefix):
            return {"source": source, "text": e.text[len(prefix) :]}
    return {"source": "onsite", "text": e.text}


def _pre_meeting_wire(e: ev.PreMeetingLoaded) -> dict:
    ctx = e.result.context
    if ctx is None:
        return envelope("pre_meeting_loaded", {"loaded": False}, level="warning")
    return envelope(
        "pre_meeting_loaded",
        {
            "loaded": True,
            "root_question": ctx.root_question,
            "day_one_hypothesis": ctx.day_one_hypothesis,
            "recent_decisions": ctx.recent_decisions,
            "suggested_agenda": ctx.suggested_agenda,
        },
    )


def _info(message: str) -> dict:
    return envelope("info", {"message": message})


def _warning(message: str) -> dict:
    return envelope("warning", {"message": message}, level="warning")


def _error(message: str) -> dict:
    return envelope("error", {"message": message}, level="error")


# ShepherdEvent → wire envelope。None を返す型は wire に流さない（TUI 専用の診断等）。
# PostMeetingStarted は post_meeting.py が eager に emit するためここでは skip する
# （domain の queue は post task 完了後にまとめて drain されるので liveness にならない）。
def _bot_joining_line(event) -> str:
    """画面にも wire にも会議 URL を出さない。"""
    return f"会議に参加しています（{redact_meeting_url(event.url)}）"


_WIRE_HANDLERS: dict[type, Callable[..., dict | None]] = {
    ev.SessionStarted: lambda e: envelope(
        "listen_started",
        {
            "project_name": e.project_name,
            "session_ts": e.session_ts,
        },
    ),
    # spine 境界（#1909 ②）: 検証スクリプトが「3 spine が実際に走ったか」を wire だけで
    # assert できるようにする観測 event。post-meeting は既存 post_meeting_step_started /
    # minutes_written が同じ役割を担う。
    ev.SpineStarted: lambda e: envelope("spine_started", {"spine": e.spine}),
    ev.SpineSkipped: lambda e: envelope("spine_skipped", {"spine": e.spine, "reason": e.reason}),
    ev.SpineFailed: lambda e: envelope("spine_failed", {"spine": e.spine, "error": e.error}, level="warning"),
    ev.TranscriptLine: lambda e: envelope("transcript_appended", _transcript_payload(e)),
    ev.ChatMessage: lambda e: envelope("chat_message", {"text": e.text}),
    ev.ChatReply: lambda e: envelope("chat_reply", {"text": e.text}),
    ev.Thinking: lambda _e: envelope("status_changed", {"state": "thinking"}),
    ev.PreMeetingLoaded: _pre_meeting_wire,
    ev.PreMeetingFailed: lambda e: _warning(f"pre-meeting: {e.error}"),
    ev.AudioSourceLoading: lambda _e: _info("audio source: starting..."),
    ev.AudioSourceReady: lambda _e: _info("audio source: ready"),
    ev.AudioSourceRetrying: lambda e: _warning(f"audio source: retrying (#{e.attempt})"),
    ev.AudioSourceFailed: lambda e: _error(f"audio source: {e.error}"),
    ev.SystapStarting: lambda _e: _info("system audio: starting..."),
    ev.SystapReady: lambda _e: _info("system audio: active"),
    ev.SystapUnavailable: lambda e: _warning(f"system audio: {e.reason}"),
    ev.AudioCaptureStarted: lambda e: envelope("audio_capture_started", {"source": e.source}),
    ev.AudioDeviceSelected: lambda e: envelope("audio_device_selected", {"source": e.source, "device_id": e.device_id}),
    ev.AudioInputStatus: lambda e: envelope(
        "audio_input_status", {"source": e.source, "state": e.state, "peak": e.peak}
    ),
    ev.AudioCaptureFailed: lambda e: envelope(
        "audio_capture_failed", {"source": e.source, "reason": e.reason, "at_startup": e.at_startup}, level="error"
    ),
    ev.AudioCaptureTarget: lambda e: envelope(
        "audio_capture_target", {"source": e.source, "mode": e.mode, "name": e.name}
    ),
    ev.RemoteAudioMissing: lambda e: envelope(
        "remote_audio_missing",
        {"source": e.source, "mode": e.mode, "name": e.name, "silent_for_s": round(e.silent_for_s, 1)},
        level="warning",
    ),
    ev.AudioInputsSilent: lambda e: envelope(
        "audio_inputs_silent", {"silent_for_s": round(e.silent_for_s, 1)}, level="warning"
    ),
    ev.IdleExitWarning: lambda e: _warning(f"無音が続いています。あと {int(e.remaining_s)}s で自動退出します"),
    ev.AutoExitIdle: lambda e: _warning(f"会議に音声が {int(e.idle_s)}s 来ないため自動退出します"),
    ev.AutoExitMaxDuration: lambda e: _warning(f"会議時間が上限に達したため自動退出します ({int(e.elapsed_s)}s)"),
    ev.JoinProgress: lambda e: envelope("join_progress", {"phase": e.phase, "message": e.message}),
    ev.BotJoining: lambda e: _info(_bot_joining_line(e)),
    ev.BotJoined: lambda e: envelope("bot_joined", {"provider": e.provider}),
    ev.BotJoinFailed: lambda e: _error(f"bot: join failed — {e.error}"),
    ev.Info: lambda e: _info(e.message),
    ev.Warning: lambda e: _warning(e.message),
    ev.Error: lambda e: _error(e.message),
    ev.PostMeetingStepStarted: lambda e: envelope("post_meeting_step_started", {"step": e.step}),
    ev.PostMeetingStepFailed: lambda e: envelope(
        "post_meeting_step_failed", {"step": e.step, "error": e.error}, level="warn"
    ),
    ev.PostMeetingCompleted: lambda e: envelope(
        "minutes_written",
        {"minutes_path": str(e.minutes_path) if e.minutes_path else None, "text": e.text},
    ),
    ev.PostMeetingFailed: lambda e: envelope("post_meeting_failed", {"error": e.error}, level="error"),
    ev.PostMeetingCancelled: lambda _e: _warning("post-meeting: cancelled by user"),
}


def emit_wire_event(event: ShepherdEvent, out: TextIO | None) -> None:
    """1 つの ``ShepherdEvent`` を wire envelope にして書き出す（対応の無い型・``out=None`` は無視）。"""
    if out is None:
        return
    handler = _WIRE_HANDLERS.get(type(event))
    if handler is None:
        return
    record = handler(event)
    if record is not None:
        write_jsonl_line(out, record)


def wire_emit(out: TextIO | None, event: str, payload: dict, *, level: str = "info") -> None:
    """wire が確保されていれば envelope を 1 行書く（``out=None`` なら no-op）。呼び出し側の分岐を消す糖衣。"""
    if out is not None:
        write_jsonl_line(out, envelope(event, payload, level=level))


def wire_stream_started(out: TextIO | None, *, runlog_dir: str) -> None:
    """wire が確保されていればストリーム先頭のメタイベントを書く（``out=None`` なら no-op）。"""
    if out is not None:
        write_jsonl_line(out, stream_started_envelope(runlog_dir=runlog_dir))


# --- TUI dispatch ------------------------------------------------------------


def _on_session_started(e: ev.SessionStarted, tui: ListenTUI) -> None:
    tui.set_started()


def _on_post_meeting_completed(e: ev.PostMeetingCompleted, tui: ListenTUI) -> None:
    tui.append_status(f"post-meeting: 完了 ({e.wall_ms} ms)")
    tui.set_raw(e.text, label="議事録")


_HANDLERS: dict = {
    ev.SessionStarted: _on_session_started,
    ev.SpineStarted: lambda e, tui: tui.append_status(f"spine: {e.spine} 開始"),
    ev.SpineSkipped: lambda e, tui: tui.append_status(f"spine: {e.spine} スキップ ({e.reason})"),
    ev.SpineFailed: lambda e, tui: tui.append_status(f"spine: {e.spine} 異常終了 — {e.error}", style="red"),
    ev.AudioSourceLoading: lambda _e, tui: tui.append_status("audio source: starting..."),
    ev.AudioSourceReady: lambda _e, tui: tui.append_status("audio source: ready"),
    ev.AudioSourceRetrying: lambda e, tui: tui.append_status(f"audio source: retrying (#{e.attempt})", style="yellow"),
    ev.AudioSourceFailed: lambda e, tui: tui.append_status(f"audio source: {e.error}", style="red"),
    ev.AutoExitIdle: lambda e, tui: tui.append_status(
        f"会議に音声が {int(e.idle_s)}s 来ないため自動退出します", style="yellow"
    ),
    ev.SystapStarting: lambda _e, tui: tui.append_status("system audio: starting..."),
    ev.SystapReady: lambda _e, tui: tui.append_status("system audio: active"),
    ev.SystapUnavailable: lambda e, tui: tui.append_status(f"system audio: {e.reason}", style="red"),
    ev.TranscriptLine: lambda e, tui: tui.add_transcript(e.text),
    ev.PreMeetingLoaded: lambda e, tui: tui.set_pre_meeting(e.result),
    ev.PreMeetingFailed: lambda e, tui: tui.set_pre_meeting_error(e.error),
    ev.Thinking: lambda _e, tui: tui.set_thinking(),
    # バックヤードチャット（#1353）: TUI 専用。wire / broadcast へは登録しない（私密性）。
    ev.ChatMessage: lambda e, tui: tui.add_chat_question(e.text),
    ev.ChatReply: lambda e, tui: tui.add_chat_reply(e.text),
    ev.Info: lambda e, tui: tui.append_status(e.message),
    ev.Warning: lambda e, tui: tui.append_status(e.message, style="yellow"),
    ev.Error: lambda e, tui: tui.set_error(e.message),
    ev.PostMeetingStarted: lambda _e, tui: tui.append_status("post-meeting: 議事録を生成中..."),
    ev.PostMeetingCompleted: _on_post_meeting_completed,
    ev.PostMeetingFailed: lambda e, tui: tui.set_error(f"post-meeting: {e.error}"),
    ev.PostMeetingCancelled: lambda _e, tui: tui.append_status("post-meeting: cancelled by user", style="yellow"),
    ev.JoinProgress: lambda e, tui: tui.append_status(e.message),
    ev.BotJoining: lambda e, tui: tui.append_status(_bot_joining_line(e)),
    ev.BotJoined: lambda e, tui: tui.append_status(f"bot: joined ({e.provider})", style="green"),
    ev.BotJoinFailed: lambda e, tui: tui.append_status(f"bot: join failed — {e.error}", style="red"),
    ev.AudioCaptureStarted: lambda e, tui: tui.append_status(f"audio capture: active ({e.source})"),
    # 音源ごとの入力状態は Transcript ヘッダに常設する（#2569）。
    ev.AudioDeviceSelected: lambda e, tui: tui.set_audio_selection(e.source, e.device_id),
    ev.AudioInputStatus: lambda e, tui: tui.set_audio_input(e.source, e.state, e.peak),
    ev.AudioCaptureFailed: lambda e, tui: tui.set_audio_failure(e.source, e.reason),
    ev.AudioCaptureTarget: lambda e, tui: tui.set_audio_target(
        e.source, (e.name or "既定の入力先") if e.source == "onsite" else ev.audio_capture_target_label(e.mode, e.name)
    ),
    ev.RemoteAudioMissing: lambda e, tui: tui.set_audio_missing(
        e.source, ev.remote_audio_missing_message(e.mode, e.name)
    ),
    ev.AudioInputsSilent: lambda _e, tui: tui.set_audio_inputs_silent(ev.AUDIO_INPUTS_SILENT_MESSAGE),
}


def _dispatch(event: ShepherdEvent, tui: ListenTUI) -> None:
    handler = _HANDLERS.get(type(event))
    if handler is not None:
        handler(event, tui)


async def _consume_events_to_tui(
    events: asyncio.Queue[ShepherdEvent],
    tui: ListenTUI,
    done: asyncio.Event,
    broadcast: "ShepherdBroadcast | None" = None,
    wire_out: TextIO | None = None,
) -> None:
    """``events`` を TUI に振り分けつつ、``broadcast`` driver にも同じ event を渡す。

    TUI（観測）と Slack / Meeting Chat 配信（broadcast）と JSONL wire（desktop、``--json``）
    は同じ event ストリームの consumer。配信は provider 中立な driver に閉じ、ここでは
    「TUI に出す」「wire に書く」「driver に渡す」の 3 系統に流すだけ。
    """
    while not done.is_set() or not events.empty():
        try:
            event = await asyncio.wait_for(events.get(), timeout=0.2)
        except asyncio.TimeoutError:
            continue
        _dispatch(event, tui)
        emit_wire_event(event, wire_out)
        if broadcast is not None:
            await broadcast.handle(event)
