"""Google Meet に入るときのログイン済みセッションを connector から受け取る（#3506）。

セッションは connector（能力 ``meeting_session``）が持ち、参加のたびに services の窓口
（``services/connector_meeting_session``）から受け取る。このモジュールは connector の部品を直接は知らない。
受け取った値は、LLM の作業領域（案件フォルダと会話の session tmp）の外の一時ファイルに本人だけが読める権限で
書き、参加が終わったら（異常終了でも）消す。値は記録・表示しない。

- host で入る参加（``shepherd join``）は、一時ファイルの場所を同じプロセスの ``GOOGLE_MEET_STORAGE_STATE_PATH``
  に入れて ``GoogleMeetSession`` に伝える（:func:`meeting_session_env`）。
- コンテナで入る参加は、一時ファイルをコンテナの固定パスへ読み取り専用で渡す（:func:`meeting_session_file` を
  ``container.py`` が使う）。

候補が 0 件なら何も渡さない（``GoogleMeetSession`` の前提の検査が、導入と setup を案内して止める）。2 件以上・
connector の失敗は :class:`MeetingSessionError` で止める。Teams と Zoom では connector を呼ばない。

以前の仕組み（``doggies login google``・設定 ``env.GOOGLE_MEET_STORAGE_STATE_PATH``・host の環境変数・案件フォルダの
既定のファイル）は撤去した。残っていれば参加のたびに警告し、削除を案内する（読まないし、消さない）。
"""

from __future__ import annotations

import contextlib
import os
import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, TextIO

from doggies.commands.shepherd.event_handlers import wire_emit
from doggies.services.connector_meeting_session import SETUP_HINT, fetch_meeting_session

if TYPE_CHECKING:
    from doggies.services.runlog import RunLog

#: 本体の中で一時ファイルの場所を ``GoogleMeetSession`` に伝える環境変数（``browser.py`` が読む）。
SESSION_PATH_ENV = "GOOGLE_MEET_STORAGE_STATE_PATH"

#: 撤去した設定（``models/settings._IGNORED_PATHS``）の dotted 表記。
LEGACY_SETTING = "env.GOOGLE_MEET_STORAGE_STATE_PATH"

#: 撤去した ``doggies login google`` の既定の保存先（案件フォルダ相対）。
LEGACY_DEFAULT_FILE = Path(".doggies") / "google-meet-storage-state.json"


def _is_google_meet(join_url: str) -> bool:
    from doggies.commands.shepherd.browser import GoogleMeetSession

    return GoogleMeetSession.matches(join_url)


def legacy_leftovers(project: Path, *, host_env: str | None) -> list[str]:
    """撤去した仕組みの残り（名前だけ。値は返さない）。

    ``setting``（設定に値がある）・``env``（host の環境変数がある）・``default_file``（案件フォルダの既定のファイルが
    ある）。``host_env`` は、本体が自分で入れる前の環境変数の値。
    """
    from doggies.services.config import find_org_settings

    found: list[str] = []
    settings = find_org_settings(project)
    if settings is not None and LEGACY_SETTING in settings.ignored_settings:
        found.append("setting")
    if host_env:
        found.append("env")
    if (project / LEGACY_DEFAULT_FILE).exists():
        found.append("default_file")
    return found


def _legacy_message(found: list[str]) -> str:
    parts = []
    if "setting" in found:
        parts.append(f"設定 `{LEGACY_SETTING}`")
    if "env" in found:
        parts.append(f"環境変数 `{SESSION_PATH_ENV}`")
    if "default_file" in found:
        parts.append(f"案件フォルダの `{LEGACY_DEFAULT_FILE.as_posix()}`")
    return (
        f"以前の Google Meet のセッションの置き場が残っています（{'、'.join(parts)}）。今は使いません。"
        "設定や環境変数が指すファイルと案件フォルダのファイルはログイン済みの cookie なので、削除してください"
        "（設定や環境変数が無いまま別の場所に保存したファイルは、doggies からは見つけられません）。"
        f"{SETUP_HINT}"
    )


def warn_legacy(project: Path, *, host_env: str | None, runlog: RunLog, wire_out: TextIO | None) -> None:
    """撤去した仕組みが残っていれば、RunLog と画面・wire に 1 回知らせる。"""
    found = legacy_leftovers(project, host_env=host_env)
    if not found:
        return
    from rich.console import Console

    from doggies.commands.console_encoding import MARK_WARN

    message = _legacy_message(found)
    runlog.event_sync("meeting_session_legacy", stage="join", level="warn", found=found)
    Console(stderr=True, highlight=False).print(f"[yellow]{MARK_WARN} {message}[/]", markup=True)
    wire_emit(wire_out, "warning", {"message": message}, level="warning")


@contextlib.contextmanager
def meeting_session_file(
    project: Path, join_url: str, *, runlog: RunLog, wire_out: TextIO | None, host_env: str | None = None
) -> Iterator[Path | None]:
    """Google Meet なら connector からセッションを受け取り、一時ファイルの場所を返す。それ以外・0 件は ``None``。

    一時ファイルは OS の一時ディレクトリの下に、本人だけが入れるディレクトリを作って置く（案件フォルダと会話の
    session tmp の外）。抜けるとき（例外でも）ディレクトリごと消す。
    """
    if not _is_google_meet(join_url):
        yield None
        return
    warn_legacy(project, host_env=host_env, runlog=runlog, wire_out=wire_out)
    session = fetch_meeting_session(project, dog="shepherd")
    if session is None:
        yield None
        return
    holder = Path(tempfile.mkdtemp(prefix="doggies-meeting-session-"))
    try:
        holder.chmod(0o700)
        # mkstemp は本人だけが読み書きできる権限（0600）で、既存を上書きせずに作る。
        fd, name = tempfile.mkstemp(prefix="storage-state-", suffix=".json", dir=holder)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(session)
        yield Path(name)
    finally:
        shutil.rmtree(holder, ignore_errors=True)
        runlog.event_sync("meeting_session_removed", stage="join", removed=not holder.exists())


@contextlib.contextmanager
def meeting_session_env(
    project: Path, join_url: str, *, runlog: RunLog, wire_out: TextIO | None
) -> Iterator[Path | None]:
    """host で入る参加用。一時ファイルの場所を同じプロセスの :data:`SESSION_PATH_ENV` に入れ、抜けるとき元に戻す。

    利用者が自分で入れていた環境変数は使わない（撤去した仕組み）。残っていれば警告する。
    """
    host_env = os.environ.pop(SESSION_PATH_ENV, None)
    try:
        with meeting_session_file(project, join_url, runlog=runlog, wire_out=wire_out, host_env=host_env) as path:
            if path is not None:
                os.environ[SESSION_PATH_ENV] = str(path)
            yield path
    finally:
        os.environ.pop(SESSION_PATH_ENV, None)
        if host_env is not None:
            os.environ[SESSION_PATH_ENV] = host_env
