"""Desktop が明示的に開いた Windows の標準入力パイプからだけ収音先の指定を読む。"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
from collections.abc import Callable

from doggies.services.runlog import current_runlog

_MAX_LINE = 4096


def valid_device_id(value: object) -> bool:
    # Windows のエンドポイント ID と機器ハッシュだけを運ぶ。引数や URL をログに残さない。
    return isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9{][a-zA-Z0-9{}._-]{0,1023}", value) is not None


def _read_pipe(fd: int) -> bytes:
    """Windows の同期パイプ。既に届いた分だけ読み、終了時に stdin 待ちを残さない。"""
    if sys.platform != "win32":
        raise OSError("音源パイプは Windows 専用です")
    import ctypes
    import msvcrt

    available = ctypes.c_ulong()
    handle = ctypes.c_void_p(msvcrt.get_osfhandle(fd))
    if not ctypes.windll.kernel32.PeekNamedPipe(handle, None, 0, None, ctypes.byref(available), None):
        raise ctypes.WinError()
    return os.read(fd, min(available.value, _MAX_LINE)) if available.value else b""


def _reject(reason: str) -> None:
    if log := current_runlog():
        log.event_sync("audio_control_rejected", stage="listen", level="warning", reason=reason)


def _unique_keys(pairs: list[tuple]) -> dict:
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError
    return data


def _dispatch(line: bytes, select: Callable[[str, str | None], None]) -> None:
    try:
        data = json.loads(line.decode("utf-8"), object_pairs_hook=_unique_keys)
    except (ValueError, RecursionError):
        _reject("invalid_json")
        return
    if (
        not isinstance(data, dict)
        or data.keys() != {"source", "device_id"}
        or data["source"] not in ("onsite", "remote")
        or (data["device_id"] is not None and not valid_device_id(data["device_id"]))
    ):
        _reject("invalid_selection")
        return
    select(data["source"], data["device_id"])


async def read_audio_control(select: Callable[[str, str | None], None], stop: asyncio.Event) -> None:
    """1 行 1 指定。上限を超えた行は末尾まで破棄し、次の行から再開する。"""
    pending = b""
    skipping = False
    while not stop.is_set():
        try:
            chunk = _read_pipe(sys.stdin.fileno())
        except (OSError, ValueError) as exc:
            if getattr(exc, "winerror", None) != 109:  # ERROR_BROKEN_PIPE は親の終了
                _reject(f"pipe_error_{getattr(exc, 'winerror', None)}")
            return
        if not chunk:
            await asyncio.sleep(0.1)
            continue
        parts = chunk.split(b"\n")
        for i, part in enumerate(parts):
            pending += part
            if not skipping and len(pending) > _MAX_LINE:
                _reject("line_too_long")
                skipping = True
            if skipping:
                pending = b""
                skipping = i == len(parts) - 1
                continue
            if i == len(parts) - 1:
                break
            line, pending = pending, b""
            _dispatch(line, select)
        await asyncio.sleep(0.1)
