"""``shepherd join`` が使う会議 URL の清掃（#871）。

起動経路は **CLI（``doggies shepherd join <url>``）** と **desktop（``--json``。CLI を
subprocess spawn する）** の 2 つで、どちらも ``cli.py`` の ``join`` コマンドから
``run_listen`` へ入る。かつて存在した第 3 の経路（Slack mention 経由の join。#785/#825/#826）は
常駐デーモンの廃止（#1217、ADR ``20260713_serve-daemon-abolition.md``）で呼び出し元を失い、
#1440 で dispatch 入口・専用フラグ・停止 API・同時 join レジストリ・``leave.py`` ごと削除した。
"""

from __future__ import annotations

import re

# 貼り付け時に URL 末尾へ紛れ込む端末エスケープシーケンス / 改行 / 空白を除くための制御文字検出（#871）。
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")


def sanitize_meeting_url(url: str) -> str:
    """会議 URL から前後空白と、最初の制御文字以降の混入物を取り除く（#871）。

    URL を端末に貼り付ける際、末尾に改行や端末のエスケープシーケンス（例: Shift+Enter =
    ``ESC[27;2;13~``）が紛れ込むと ``?p=`` の passcode が壊れ、Teams が「この ID とパスコードに
    一致する会議が見つかりませんでした」と弾く。ESC 自体は制御文字だが後続の ``[27;2;13~`` は
    印字可能なため、制御文字を「除去」するだけでは passcode が壊れたまま残る。よって最初の
    制御文字以降をゴミとみなして切り捨てる（正規 URL は生の制御文字を含まず %エンコードされる）。
    """
    # 最初の制御文字で分割し、その手前だけを返す（制御文字が無ければ全体がそのまま残る）。
    return _CONTROL_CHAR_RE.split(url.strip(), maxsplit=1)[0]


__all__ = ["sanitize_meeting_url"]
