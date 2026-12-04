"""TLS の検証に使う root CA を **ファイルで** 子プロセスへ渡す（#1745、#2581）。

doggies が起動する子のうち、OS の trust store を自分で読めないもの（confined な codex、配布物の同梱 Python で
動く connector）は、host が ``SSL_CERT_FILE`` を設定していなければ、同梱の certifi の ``cacert.pem`` を指す。

- confined codex（Rust 製）は macOS の trust store を Seatbelt の profile 越しに読めず、全 turn が
  ``no native root CA certificates found`` で落ちた（#1745）。
- 配布物（PyInstaller）の同梱 Python は既定の証明書の置き場を持たず、connector の HTTPS が
  ``SSLCertVerificationError`` で落ちた（#2581。v0.17.0 の Draft で実測）。

**host が ``SSL_CERT_FILE`` を設定済みなら何もしない** — 社内の MITM proxy の追加 CA を指す唯一の手段で、
上書きすると企業環境の TLS 検証を壊す。実在しない bundle も指さない（存在しないパスを名指しして症状を
分かりにくくしないため）。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import NamedTuple


def ca_bundle_env() -> dict[str, str]:
    """子の env に足す ``SSL_CERT_FILE``。host が設定済みか、bundle が無ければ空。"""
    if "SSL_CERT_FILE" in os.environ:
        return {}
    # certifi は cold ~13ms / warm ~5.5ms。使う経路でだけ払う（module 直下に置かない）。
    import certifi

    bundle = Path(certifi.where())
    return {"SSL_CERT_FILE": str(bundle)} if bundle.is_file() else {}


class CaBundle(NamedTuple):
    name: str  # host / certifi / none / runtime（記録の語彙）
    env: dict[str, str]  # 子の env に足す値


def exec_python_ca_bundle() -> CaBundle:
    """``tool exec --python`` の子が使う証明書の束の名前と、子の env に足す値（#2602）。

    同梱 Python へ入る唯一の入口（``tool exec --python``）が env へ入れ、plugin の host 道具が RunLog に名前を
    残す。子は同じバイナリで親の env を受け継ぐので、両者がこの 1 関数を呼べば記録と実際が一致する。

    - ``host``: host が ``SSL_CERT_FILE`` を設定済み（社内 proxy の CA など）。何も足さない
    - ``certifi``: frozen（配布物）で、同梱の certifi の bundle が実在する。``SSL_CERT_FILE`` を足す
    - ``none``: frozen なのに bundle が無い。足せる物が無い（HTTPS は証明書エラーになりうる）
    - ``runtime``: frozen でない（dev）。venv の Python が既定の置き場を持つので触らない
    """
    if "SSL_CERT_FILE" in os.environ:
        return CaBundle("host", {})
    if not getattr(sys, "frozen", False):
        return CaBundle("runtime", {})
    env = ca_bundle_env()
    return CaBundle("certifi" if env else "none", env)
