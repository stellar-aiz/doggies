"""``husky chat`` の JSONL wire 契約。

``chat.py`` が envelope ``{ts, level, stage, event, payload}`` を直接 emit する。

event 語彙:

- ``stream_started`` — ストリーム先頭のメタイベント（``runlog_dir`` を運ぶ）
- ``chat_started`` — 会話の開始（``project_dir`` / ``chat_key`` / ``resume_session_id``）
- ``chat_titled`` — 会話の題名（``chat_key`` / ``turn_key`` / ``title`` / ``source``。#1963。両犬共通）。
  新規会話の最初の依頼が履歴に残った後、小型モデルの要約（失敗・中断なら表示文の冒頭）を会話記録へ保存できたときに
  1 回だけ流れる（#182）
- ``tool_activity`` — ターン実行中の tool 呼び出し（``tool`` / ``input_hint``）。
  重いターンの liveness を UI に伝える（#1036）。RunLog observer 経由で
  backend の ``tool_use`` 記録をそのまま転送する
- ``turn_retrying`` — provider が応答の途絶などで再試行に入った（``cause`` / ``attempt`` /
  ``max_attempts`` ほか。#3103）。ターンは続く。次の応答・tool 呼び出しで UI は表示を戻す
- ``turn_completed`` — ターン完了。``session_id``（次ターンの ``--resume`` に使う）と
  応答本文 ``text`` を運ぶ。成果物の提示は返答文中のパスに一本化したので、ターン前後の
  FS 差分（旧 ``artifacts``）は載せない（#1953）
- ``chat_ended`` — 終了（``reason``: ``completed`` / ``error`` / ``sleep_interrupted`` /
  ``connection_interrupted``）
- ``error`` — エラー詳細

``phase_started`` / ``phase_completed`` は 7 phase 固有のため廃止（wire 語彙の
変更なので ``PROTOCOL_VERSION`` を 2 に上げた）。
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import TextIO

from doggies import __version__
from doggies.commands.jsonl_wire import write_utf8_line

# JSONL envelope の wire 契約バージョン。envelope 形状・event 語彙を変える際に上げる。
# v2: #1003 で phase_started/phase_completed を廃止し turn_completed を追加、
#     session_started の payload を chat の文脈（project_dir / resume_session_id）に変更。
# v3: #1036 で tool_activity（ターン中の tool 呼び出し転送）を追加（additive・後方互換）。
# v4: #1188 で turn_completed に artifacts（分析成果物のターン前後 FS 差分）を追加。
# v5: #1413 で artifacts の kind 語彙に data-quality（outputs/data-quality.md）を追加。
# v6: #1953 で artifacts を廃止（フィールド削除 = breaking）。成果物の提示は返答文中の
#     プロジェクト相対パスのリンクへ一本化し、wire は推測を運ばない。
# v7: #2153 で応答中断の recovery payload を error / session_ended に追加。
#     #2228 で reason に connection_interrupted を追加（additive・後方互換）。
# v8: #3103 で turn_retrying（provider の再試行の知らせ）を追加（additive・後方互換）。
# v9: #3461 で会話の名前を session から chat に改めた（`session_*` → `chat_*`、項目 `session_key` →
#     `chat_key`。breaking）。
PROTOCOL_VERSION = 9


def codex_auth_method(reason: object) -> str:
    """Translate the existing Codex preflight reason without reading credentials."""
    if reason == "api_key_registered":
        return "api_key"
    if reason == "login_status_ok":
        return "cli_login"
    return "unknown"


def envelope(event: str, payload: dict, *, level: str = "info") -> dict:
    """wire envelope ``{ts, level, stage, event, payload}`` を組み立てる。

    ``stage`` は phase 系イベント専用のフィールドだったため、chat の語彙では
    常に ``None``。受信側（desktop）の discriminated union を壊さないよう
    フィールド自体は維持する。
    """
    return {
        "ts": datetime.now().isoformat(timespec="milliseconds"),
        "level": level,
        "stage": None,
        "event": event,
        "payload": payload,
    }


def write_jsonl_line(out: TextIO, record: dict) -> None:
    """1 レコードを JSON 1 行として書き、即 flush する（パイプ越しの逐次読取のため）。

    書き先の encoding が何であれ UTF-8 バイトで出す（#1934/#1985。正本は
    ``commands/jsonl_wire``）。ja-JP Windows（ACP=932）では ``husky chat --json`` が
    CP932 外の文字で ``UnicodeEncodeError`` を出してプロセスごと死に、CP932 内の日本語は
    cp932 バイトで出て desktop（UTF-8 前提の ``LineBuffer``）がパース不能になっていた。
    """
    write_utf8_line(out, json.dumps(record, ensure_ascii=False))


def stream_started_envelope(*, runlog_dir: str) -> dict:
    """JSONL ストリーム先頭のメタイベント。受信側のバージョン判定に使う。"""
    return envelope(
        "stream_started",
        {
            "doggies_version": __version__,
            "protocol_version": PROTOCOL_VERSION,
            "runlog_dir": runlog_dir,
        },
    )
