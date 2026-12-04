"""RunLog ``tool_use.input_hint`` と、上限付きで全文を残す欄の刻み方（backend 共通、#1998 / #2479）。

``input_hint`` は「その tool 呼び出しが何を相手にしたか」を events.jsonl に 1 語で残す
唯一の欄で、claude / codex どちらの backend からも同じ形で流れる（読み手 = ``doctor`` と
jq レシピは backend を区別しない）。そのため上限値と切り詰め方は backend ごとに持たず
ここを正本にする — 以前は両 backend が ``_RECORDED_HINT_MAX = 80`` を「claude backend と
同値」というコメント付きで各々持っており、片方だけ直せば静かにズレる形だった。

観測 callback（``on_tool_use``）へ渡す値は切り詰めない（表示用の短縮は host の責務。#1445）。
"""

from __future__ import annotations

import json
from enum import Enum
from typing import Any

# RunLog ``tool_use`` / ``ToolUse.input_hint`` に刻む長さ上限。
RECORDED_HINT_MAX = 80

# 先頭を落として末尾を残したことの目印。「値が長かったので前を捨てた」を、
# events.jsonl を読む人間と doctor の両方に見せる。
ELLIPSIS = "…"


def recorded_hint(hint: str) -> str:
    """RunLog へ刻む ``input_hint``。**上限を超えたら先頭ではなく末尾を残す**。

    先頭 ``RECORDED_HINT_MAX`` 文字を残す実装では、``Edit`` の ``file_path``（SDK は
    絶対パスを要求する）がホーム配下の深いプロジェクトを指した時点で上限を使い切り、
    **ファイル名が丸ごと落ちる**。「どのファイルを編集したのか events.jsonl から特定
    できない」状態は #1998 の調査そのものを塞いだ（議事録名は ``YYYYMMDD_HHMM_``
    prefix + 日本語の会議名で 60 文字級になる）。

    パス・URL・コマンドはいずれも**末尾に近いほど固有**なので、落とすのは先頭でよい。
    """
    if len(hint) <= RECORDED_HINT_MAX:
        return hint
    return ELLIPSIS + hint[-(RECORDED_HINT_MAX - len(ELLIPSIS)) :]


# RunLog に全文を残す欄（``tool_use.input`` / ``assistant_text.text``、#2479）の 1 件あたりの上限。
# ``json.dumps(..., ensure_ascii=False)`` を UTF-8 にしたバイト数で測る（RunLog の書き方と同じ）。
# 生成スクリプトの全文や書き換えの差分を残すのが目的で、64 KiB では切れうる。
RECORDED_PAYLOAD_MAX_BYTES = 256 * 1024

# 削り直しの回数の上限。JSON の escape で膨らむ分を測り直して詰めるだけなので、数回で収まる。
_SHRINK_ATTEMPTS = 12


def capped_fields(name: str, value: Any, *, max_bytes: int = RECORDED_PAYLOAD_MAX_BYTES) -> dict[str, Any]:
    """RunLog イベントへ足す ``{name: 値}``。上限を超えたら削り、``{name}_truncated`` / ``{name}_bytes`` も付ける。

    - 値はまず JSON にできる形へ変える（pydantic のモデルは JSON 向けの dict、Enum は値、
      未知の型は文字列）。RunLog の ``event_sync`` は ``OSError`` しか捕まえないので、
      ここで変えておかないと記録の失敗が本処理へ漏れる。
    - 上限を超えたら、文字列の欄（入れ子を含む）を長さに比例した割合で、それぞれ先頭を残して
      削り、末尾に ``…[truncated N bytes]`` を付ける。削っても目印より短くしか縮まない欄
      （パスなどの短い欄）は削らない。実際に JSON にして測り、まだ超えていれば削り直す。
    - 構造（キーや配列）だけで上限を超えるときは値を残さず、欄の名前の配列だけを残す。
    - ``{name}_bytes`` は削る前の大きさ。この関数は例外を外へ出さない（記録はベストエフォート）。
    """
    try:
        data = _jsonable(value)
        size = _json_bytes(data)
        if size <= max_bytes:
            return {name: data}
        return {name: _shrink(data, size, max_bytes), f"{name}_truncated": True, f"{name}_bytes": size}
    except Exception:  # noqa: BLE001 — 記録のために本処理を止めない
        return {name: None, f"{name}_truncated": True}


def _json_bytes(data: Any) -> int:
    return len(json.dumps(data, ensure_ascii=False).encode("utf-8"))


def _jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Enum):
        return _jsonable(value.value)
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        return _jsonable(model_dump(mode="json"))
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_jsonable(v) for v in value]
    return str(value)


def _truncation_marker(removed: int) -> str:
    return f"…[truncated {removed} bytes]"


def _cut(text: str, keep_ratio: float) -> str:
    raw = text.encode("utf-8")
    keep = int(len(raw) * keep_ratio)
    removed = len(raw) - keep
    marker = _truncation_marker(removed)
    if removed <= len(marker.encode("utf-8")):
        return text  # 削っても目印の分しか縮まない
    # 文字の途中で切れた分は捨てる（先頭は文字として読める形で残す）
    return raw[:keep].decode("utf-8", "ignore") + marker


def _map_strings(data: Any, keep_ratio: float) -> Any:
    if isinstance(data, str):
        return _cut(data, keep_ratio)
    if isinstance(data, dict):
        return {k: _map_strings(v, keep_ratio) for k, v in data.items()}
    if isinstance(data, list):
        return [_map_strings(v, keep_ratio) for v in data]
    return data


def _string_bytes(data: Any) -> int:
    """文字列の欄が JSON の中で占めるバイト数の合計（escape で膨らむ分を含む）。"""
    if isinstance(data, str):
        return _json_bytes(data)
    if isinstance(data, dict):
        return sum(_string_bytes(v) for v in data.values())
    if isinstance(data, list):
        return sum(_string_bytes(v) for v in data)
    return 0


def _shrink(data: Any, size: int, max_bytes: int) -> Any:
    total = _string_bytes(data)
    cut_ratio = 0.0
    over = size - max_bytes
    for _ in range(_SHRINK_ATTEMPTS):
        if not total or cut_ratio >= 1.0:
            break
        cut_ratio = min(1.0, cut_ratio + over / total)
        candidate = _map_strings(data, 1.0 - cut_ratio)
        over = _json_bytes(candidate) - max_bytes
        if over <= 0:
            return candidate
    return _skeleton(data, max_bytes)


def _skeleton(data: Any, max_bytes: int) -> list[str]:
    """構造だけで上限を超えたときの残し方: 欄の名前の配列（収まる分だけ）。"""
    names: list[str] = []
    used = 2  # "[]"
    for key in data if isinstance(data, dict) else ():
        used += len(json.dumps(key, ensure_ascii=False).encode("utf-8")) + 2
        if used > max_bytes:
            break
        names.append(key)
    return names
