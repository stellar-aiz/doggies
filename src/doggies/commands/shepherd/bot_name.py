"""Shepherd が会議の参加者一覧に出す名前を決める（#3665）。

誰が入れた Shepherd かを会議の参加者が画面で分かるよう、起動した人の名前を ``Shepherd for {名前}`` として
添える。名前は利用者に設定させず、host の OS から次の順に取る。

1. PC に登録されたフルネーム（macOS / Linux は ``pw_gecos``、Windows は ``GetUserNameExW`` の表示名）
2. ログイン ID（``getpass.getuser()``）
3. どちらも使えなければ既定名（``Shepherd - Stellar AIz``。#3665 より前と同じ）

会議ごとの名前の規則は参加処理のクラス（``browser.py`` の ``*Session.name_part``）が持つ。たとえば Teams は
参加者名に英数字と一部の記号しか許さない（#1965）ので、名前の部分だけを先にその規則で削り、何も残らなければ
次の候補へ進む（``Shepherd for`` だけの名前にしない）。Google Meet はログインしたアカウントの名前が出て
変えられない（``name_part`` が無い）ので、名前を探さない（#1066）。

コンテナ（Zoom の既定経路）の中は利用者を知らない（OS ユーザーは利用者ではない）ので OS を見ず、host が決めた
名前を ``DISPLAY_NAME_ENV`` で受け取るだけにする。

どの名前を使ったかは RunLog の ``bot_display_name`` に残す。名前そのものは個人情報なのでこの行には値を出さず、
出どころと分岐（加工したか・飛ばした候補と理由）だけを出す。ただし Teams の参加ボタンが押せないときの診断
（``join_failed`` の ``detail`` に入る ``display_name_value``）と prejoin 失敗時の画面・DOM には、
従来どおり名前欄の中身が写る（名前欄の検証で落ちたかを見分けるため）。
"""

from __future__ import annotations

import getpass
import logging
import os
import sys
from collections.abc import Callable

from doggies.commands.shepherd.browser import _DEFAULT_DISPLAY_NAME, meeting_joiner_class
from doggies.services.runlog import current_runlog

log = logging.getLogger(__name__)

# host が決めた参加者名をコンテナへ渡す環境変数（container.py の ``_docker_command``）。
DISPLAY_NAME_ENV = "DOGGIES_SHEPHERD_DISPLAY_NAME"
_PREFIX = "Shepherd for "


def _os_full_name() -> str:
    """OS に登録されたフルネーム。取れなければ空文字（例外は呼び元が候補ごとに受ける）。"""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        name_display = 3  # EXTENDED_NAME_FORMAT.NameDisplay
        secur32 = ctypes.WinDLL("secur32", use_last_error=True)  # pyright: ignore[reportAttributeAccessIssue]
        get_user_name_ex = secur32.GetUserNameExW
        get_user_name_ex.argtypes = [ctypes.c_int, wintypes.LPWSTR, ctypes.POINTER(wintypes.ULONG)]
        get_user_name_ex.restype = wintypes.BOOLEAN
        size = wintypes.ULONG(0)
        get_user_name_ex(name_display, None, ctypes.byref(size))
        if size.value == 0:
            # ローカルアカウント・個人の Microsoft アカウントでは表示名が無く失敗する。ログイン ID へ進む。
            return ""
        buf = ctypes.create_unicode_buffer(size.value)
        if not get_user_name_ex(name_display, buf, ctypes.byref(size)):
            return ""
        return buf.value
    import pwd

    # GECOS は "フルネーム,部屋,電話,..." のカンマ区切り（Linux）。先頭だけを名前とみなす。
    return pwd.getpwuid(os.getuid()).pw_gecos.split(",", 1)[0]


def _login_name() -> str:
    return getpass.getuser()


def _record(stage: str, *, platform: str, source: str, sanitized: bool, skipped: dict[str, str]) -> None:
    runlog = current_runlog()
    if runlog is not None:
        runlog.event_sync(
            "bot_display_name", stage=stage, platform=platform, source=source, sanitized=sanitized, skipped=skipped
        )


def host_display_name(url: str, *, stage: str) -> str:
    """host で、``url`` の会議に出す参加者名を決めて返す（RunLog に出どころを残す）。"""
    joiner = meeting_joiner_class(url)
    platform = joiner.PLATFORM if joiner is not None else "other"
    # 人名をどう直すか（使えないか）は参加処理のクラスが持つ規則に従う。対応外の URL はそのまま使う
    # （参加処理を作る所で弾かれる）。
    name_part: Callable[[str], str] | None = joiner.name_part if joiner is not None else str
    if name_part is None:
        _record(stage, platform=platform, source="google_profile", sanitized=False, skipped={})
        return _DEFAULT_DISPLAY_NAME
    lookups: tuple[tuple[str, Callable[[], str]], ...] = (("full_name", _os_full_name), ("login", _login_name))
    skipped: dict[str, str] = {}
    for source, lookup in lookups:
        try:
            raw = " ".join(lookup().split())
        except Exception as e:  # noqa: BLE001 — 名前が取れないことで参加を止めない。次の候補へ進む
            log.warning("shepherd: %s lookup failed: %s", source, e)
            skipped[source] = f"error:{type(e).__name__}"
            continue
        if not raw:
            skipped[source] = "empty"
            continue
        name = name_part(raw)
        if not name:
            skipped[source] = "no_allowed_chars"
            continue
        _record(stage, platform=platform, source=source, sanitized=name != raw, skipped=skipped)
        return _PREFIX + name
    _record(stage, platform=platform, source="default", sanitized=False, skipped=skipped)
    return _DEFAULT_DISPLAY_NAME


def container_display_name(*, stage: str) -> str:
    """コンテナ内で、host が渡した参加者名を返す。渡されていなければ既定名。OS は見ない。"""
    name = os.environ.get(DISPLAY_NAME_ENV, "").strip()
    _record(stage, platform="container", source="host" if name else "default", sanitized=False, skipped={})
    return name or _DEFAULT_DISPLAY_NAME


__all__ = ["DISPLAY_NAME_ENV", "container_display_name", "host_display_name"]
