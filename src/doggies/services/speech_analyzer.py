"""Apple SpeechAnalyzer (macOS 26+) を使った音声文字起こしサービス。

doggies-speech バイナリ（swift/doggies-speech/.build/release/doggies-speech）を
subprocess として実行し、stdout からテキストを受け取る。

macOS 26 未満・バイナリ未ビルドの場合は None を返す（graceful degradation）。
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

from doggies import paths
from doggies.services.runlog import current_runlog

log = logging.getLogger(__name__)

# 配布ビルドの同梱物（CI が vendor/ へ置き、PyInstaller が sys._MEIPASS 直下へ展開する）。
_VENDORED_APP_BIN_REL = Path("vendor/doggies-speech/doggies-speech.app/Contents/MacOS/doggies-speech")
# 開発チェックアウトの ``make speech`` 成果物。
_APP_BIN_REL = Path("swift/doggies-speech/.build/release/doggies-speech.app/Contents/MacOS/doggies-speech")
_BIN_REL = Path("swift/doggies-speech/.build/release/doggies-speech")


def find_binary() -> Path | None:
    """``doggies-speech`` 実行ファイルを探す。「配布同梱物 → 開発ビルド」の順。

    ルート解決を :func:`doggies.paths.resolve_repo_root` に委ねることで、通常実行でも
    PyInstaller の onefile（``sys._MEIPASS``）でも同じ関数で引ける（#1557。従来は
    ``__file__`` 起点の決め打ちで frozen 非対応だった）。

    ``.app`` バンドル内のバイナリを優先する（SpeechAnalyzer は音声アセットの取得に
    ``Info.plist`` を持つ ``.app`` バンドルを要求するため）。素の実行ファイルは
    ``swift build`` 直後だけ存在する開発時の最終候補で、通常は ``.app`` 側が先に当たる。
    実行ビットも見るのは、展開が途中で切れた・実行ビットの落ちたコピーを「見つかった」と
    返して spawn 時に生の PermissionError にしないため（``find_whisper_binary`` と同じ規準。#1549）。
    """
    repo = paths.resolve_repo_root()
    for rel in (_VENDORED_APP_BIN_REL, _APP_BIN_REL, _BIN_REL):
        candidate = repo / rel
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    return None


def is_available() -> bool:
    return find_binary() is not None


async def transcribe_audio(wav_path: Path, locale: str = "ja-JP", *, timeout: float = 600) -> str | None:
    """audio.wav を doggies-speech バイナリで転写して返す。

    ``timeout`` はファイル 1 本の転写に許す上限（秒）。既定の 600 では長時間録音で
    打ち切られ、呼び出し側が whisper で丸ごと再転写する二重コストになるため、
    ファイル転写経路は ``transcription_rules.FILE_TRANSCRIBE_TIMEOUT_SEC`` を渡して揃える。

    Returns:
        転写テキスト。バイナリ未ビルド・macOS 26 未満・エラー時は None。
    """
    binary = find_binary()
    if binary is None:
        log.debug("doggies-speech binary not found, skipping SpeechAnalyzer transcription")
        return None

    if not wav_path.exists():
        log.debug("audio.wav not found at %s", wav_path)
        return None

    log.info("SpeechAnalyzer: transcribing %s (locale=%s)", wav_path.name, locale)
    runlog = current_runlog()
    if runlog is not None:
        runlog.event_sync(
            "speech_analyzer_started",
            stage="post_meeting",
            path=str(wav_path),
            locale=locale,
        )
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            str(binary),
            str(wav_path),
            "--locale",
            locale,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        if proc.returncode != 0:
            log.warning(
                "doggies-speech exited %d: %s",
                proc.returncode,
                stderr.decode(errors="replace").strip(),
            )
            return None
        transcript = stdout.decode("utf-8", errors="replace").strip()
        log.info("SpeechAnalyzer: done (%d chars)", len(transcript))
        return transcript or None
    except asyncio.TimeoutError:
        log.error("doggies-speech timed out after %ss", timeout)
        return None
    except Exception as e:
        log.error("doggies-speech failed: %s", e)
        return None
    finally:
        if proc is not None and proc.returncode is None:
            proc.kill()
            await proc.wait()
