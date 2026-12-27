"""個人索引と利用実績が共有する、OS 由来の利用者名と端末名。"""

from __future__ import annotations

import os
import socket


def user_at_host() -> str:
    """環境変数で書き手の変更先を指定させない。本人認証には使用しない。"""
    if os.name == "nt":
        user = os.getlogin()
    else:
        import pwd

        user = pwd.getpwuid(os.geteuid()).pw_name
    return f"{user}@{socket.gethostname()}"
