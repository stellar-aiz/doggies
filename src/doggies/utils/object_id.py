"""Object の ID の発行と、形の検査（Issue #89）。

形は ``{型の名前}_{26 字}``。すべての Object（議事録・作業・データ・ルーチンの 1 件ずつ）が ID を持つ。
26 字は UUIDv7（RFC 9562）の 128 ビットを Crockford の base32 の小文字で書いたもの。
例: ``work_01jg3k8v5pex5vsknk084sn02q``。

- UUIDv7 は先頭 48 ビットが Unix 時刻のミリ秒、版 7、変種 ``0b10``、残りの 74 ビットが ``secrets`` の乱数。
  Python 3.12 の ``uuid`` に v7 が無いので自前で組む（依存は足さない）
- base32 は 130 ビット分の 26 字なので、先頭の 1 字は ``0``〜``7``。時刻が先頭にあるので、ミリ秒が違えば
  文字列の辞書順が発行の順になる（同じミリ秒の中の順は決めない）
- Crockford の字母は ``i`` ``l`` ``o`` ``u`` を使わない。大文字は形の違いとして拒む（検索で取り違えないため）
- 型の名前のほかに意味を読み取らない。時刻も読み出さない

発行は機械だけが行い、LLM には発行させない。ID の前の部分が知っている型かどうかは型の定義
（``domain/common/object_types.py`` の ``ObjectTypes.type_for_id``）が決める。ここは字の形しか知らない。
"""

from __future__ import annotations

import re
import secrets
import time

ALPHABET = "0123456789abcdefghjkmnpqrstvwxyz"
BODY_CHARS = 26
#: ID の前の部分（型の名前）の字の形。型の定義の型の名前（``domain/common/object_types.py``）も同じ規則で検査する。
PREFIX_PATTERN = r"[a-z]{1,20}"
_PREFIX = re.compile(PREFIX_PATTERN)
_ID = re.compile(rf"({PREFIX_PATTERN})_([0-7][{ALPHABET}]{{{BODY_CHARS - 1}}})")
_INDEX = {char: index for index, char in enumerate(ALPHABET)}


def new_id(type_name: str, *, now_ms: int | None = None) -> str:
    """型の名前を前に付けた新しい ID。``now_ms`` はテストで時刻を決めるときだけ渡す。"""
    if not _PREFIX.fullmatch(type_name):
        raise ValueError(f"型の名前は英小文字 1〜20 字: {type_name!r}")
    ms = time.time_ns() // 1_000_000 if now_ms is None else now_ms
    if not 0 <= ms < 1 << 48:
        raise ValueError("時刻が 48 ビットに収まりません")
    rand_a = secrets.randbits(12)
    rand_b = secrets.randbits(62)
    value = (ms << 80) | (7 << 76) | (rand_a << 64) | (0b10 << 62) | rand_b
    chars = []
    for _ in range(BODY_CHARS):
        value, rest = divmod(value, 32)
        chars.append(ALPHABET[rest])
    return f"{type_name}_{''.join(reversed(chars))}"


def prefix_of(text: str) -> str | None:
    """形が合えば ID の前の部分（型の名前）。字の形・版 7・変種 RFC 9562（``0b10``）のどれかが違えば ``None``。"""
    match = _ID.fullmatch(text)
    if match is None:
        return None
    value = 0
    for char in match.group(2):
        value = value * 32 + _INDEX[char]
    if (value >> 76) & 0xF != 7 or (value >> 62) & 0b11 != 0b10:
        return None
    return match.group(1)
