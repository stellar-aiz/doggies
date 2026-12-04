"""短縮UUIDライクなタスクID生成ユーティリティ。

UUID v4 を base62 エンコードし、10文字の短いIDを生成する。
62^10 ≈ 8.4×10^17 通りで、会議 todo の ID としては十分なユニーク性。
例: "v8K3MJoC3f"
"""

import uuid

_BASE62 = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"


def generate_short_id() -> str:
    """10文字の base62 短縮IDを生成する。"""
    n = uuid.uuid4().int
    chars = []
    for _ in range(10):
        n, r = divmod(n, 62)
        chars.append(_BASE62[r])
    return "".join(chars)
