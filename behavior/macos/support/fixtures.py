"""macOS の前提を用意する部品（#3449）。日本語の台本を ``say`` で WAV に合成する。

``say -o`` はファイルに書き出すだけで音を鳴らさない。同じ台本と声からは毎回同じ音ができ、リポジトリに
音声ファイルを置かずに済む（Windows の SAPI での合成と同じ考え方）。
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

#: 合成の制限時間。超えたら ``subprocess.TimeoutExpired`` になり、scenario は ``error`` になる
SAY_TIMEOUT_S = 120
#: 先に試す声（日本語の声のうち標準の 1 つ）。無ければ一覧の最初の日本語の声を使う
PREFERRED_VOICE = "Kyoko"
_JA_VOICE_RE = re.compile(r"^(\S.*?)\s+ja_JP\s+#", re.MULTILINE)


class SynthesisError(Exception):
    """音声を合成できなかった。"""


def japanese_voice() -> tuple[str | None, str | None]:
    """使える日本語の声と、使えないときの理由。``(声, None)`` か ``(None, 理由)`` を返す。"""
    if sys.platform != "darwin":
        return None, f"macOS 以外（{sys.platform}）では say を使えない"
    try:
        proc = subprocess.run(  # noqa: S603
            ["say", "-v", "?"],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"say の声の一覧を読めない: {type(exc).__name__}: {exc}"
    # 1 行は「名前 ja_JP # 見本の文」。名前に「 (Japanese (Japan))」が付く版もあるので、括弧の前だけを使う
    voices = [m.group(1).split(" (")[0] for m in _JA_VOICE_RE.finditer(proc.stdout)]
    if not voices:
        return None, "日本語（ja_JP）の声が入っていない"
    return (PREFERRED_VOICE if PREFERRED_VOICE in voices else voices[0]), None


def synthesize(text: str, wav: Path, voice: str) -> None:
    """``text`` を 16 kHz・mono・16 bit PCM の WAV に合成する。失敗したら :class:`SynthesisError`。"""
    proc = subprocess.run(  # noqa: S603
        ["say", "-v", voice, "-o", str(wav), "--data-format=LEI16@16000", text],  # noqa: S607
        capture_output=True,
        text=True,
        timeout=SAY_TIMEOUT_S,
        check=False,
    )
    if proc.returncode != 0 or not wav.is_file():
        raise SynthesisError(f"say が失敗した（returncode={proc.returncode}）: {(proc.stderr or '').strip()[:400]}")
