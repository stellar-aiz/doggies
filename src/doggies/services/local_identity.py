"""OS 由来の表示名と、端末・OS 利用者ごとに固定する書き手の ID。"""

from __future__ import annotations

import os
import re
import socket
from pathlib import Path
from uuid import uuid4

from doggies.paths import user_config_dir
from doggies.services.confinement import is_confined

_CLIENT_ID_FILE = "client-id"


def user_at_host() -> str:
    """環境変数で書き手の変更先を指定させない。本人認証には使用しない。"""
    if os.name == "nt":
        user = os.getlogin()
    else:
        import pwd

        user = pwd.getpwuid(os.geteuid()).pw_name
    return f"{user}@{socket.gethostname()}"


def is_client_id(value: str) -> bool:
    """個人設定を開かず、受け取った端末 ID の形式だけを確かめる。"""
    return re.fullmatch(r"[0-9a-f]{32}", value) is not None


def client_id(*, home: Path | None = None) -> str:
    """この端末・OS ユーザーの ID（Issue #383）。無ければ作る。host だけが呼ぶ。

    一時ファイルに書き切ってから、既に有れば失敗する形（hard link）で公開する。同時に初めて起動しても、負けた側は
    勝った側の値を読むので 1 つに収束する。中身が壊れていれば作り直さず ``ValueError``（別の端末になるのを避ける）。
    作れない・読めないときは ``OSError``。
    """
    if is_confined():
        raise PermissionError("隔離された子は端末 ID を取得できません")
    config_dir = user_config_dir(home)
    path = config_dir / _CLIENT_ID_FILE
    if not path.exists():
        config_dir.mkdir(parents=True, exist_ok=True)
        temporary = config_dir / f".{_CLIENT_ID_FILE}.{uuid4().hex[:8]}"
        temporary.write_text(uuid4().hex, encoding="ascii")
        try:
            os.link(temporary, path)
        except FileExistsError:
            pass
        finally:
            temporary.unlink(missing_ok=True)
    value = path.read_text(encoding="ascii", errors="replace").strip()
    if not is_client_id(value):
        raise ValueError("client_id_invalid")
    return value
