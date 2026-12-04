"""プロセスの生存判定（``process_alive``）。

もとは作業スコープの排他ロック（#1955）の stale 回収に使っていた判定で、ロック機構は #2915 で
撤去した（守る対象の ``/conduct-analysis`` は #2652 で消え、今のスキルは版のフォルダを
``mkdir`` の排他で作る。ロック置き場の全件読みは OneDrive 上で 1 ターンに十数秒の待ちを生み、
別マシンの pid を引く判定は成立しなかった）。判定そのものは Shepherd の会議チャット
（``commands/shepherd/listen_ipc.py``）が使うので、場所を変えずにここへ残す。
"""

from __future__ import annotations

import os
import sys


def process_alive(pid: int) -> bool:
    """``pid`` のプロセスが生きているか。判定できないときは「生きている」に倒す。

    安全側は「生きている」である。誤って「死んでいる」と見れば生きている相手を片付けてしまうが、
    逆は「余計に待つ」で済むため。

    **POSIX と Windows で実装が違うのは必須である。** ``os.kill(pid, 0)`` は POSIX では
    「存在確認」だが、**Windows の CPython では signal 0 が ``TerminateProcess(handle, 0)``
    に落ちて対象プロセスを終了させる**（``os.kill`` が ``CTRL_*_EVENT`` 以外を全て
    TerminateProcess へ回すため）。Windows でそのまま書くと、判定のたびに無関係な
    プロセスを 1 つ殺すことになる。

    seatbelt confined（``(allow signal (target same-sandbox))`` のみ）でも POSIX 経路は
    正しく効く: 存在しない pid は MAC hook より前に ``ESRCH`` を返し、存在する pid だけが
    ``EPERM`` になるので、「``ESRCH`` = 死 / ``EPERM`` = 生存」の対応が保たれる。
    """
    if pid <= 0:
        return False
    if sys.platform == "win32":
        return _process_alive_windows(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        # PermissionError（別ユーザー / sandbox 拒否）を含め、判定できないものは生存扱い。
        return True
    return True


def _process_alive_windows(pid: int) -> bool:
    """Windows 版の生存判定（``OpenProcess`` + ``GetExitCodeProcess``）。

    ``OpenProcess`` が NULL を返す理由が ``ERROR_INVALID_PARAMETER``（存在しない pid）
    なら死、それ以外（``ERROR_ACCESS_DENIED`` 等）は生存扱い。handle が取れた場合も、
    終了済みプロセスの handle は残りうるので終了コードで確かめる。
    """
    import ctypes

    error_invalid_parameter = 87
    process_query_limited_information = 0x1000
    still_active = 259

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # pyright: ignore[reportAttributeAccessIssue]
    handle = kernel32.OpenProcess(process_query_limited_information, False, pid)
    if not handle:
        # pyright の pythonPlatform は macOS 固定なので、Windows 専用 API は都度 ignore する。
        return ctypes.get_last_error() != error_invalid_parameter  # pyright: ignore[reportAttributeAccessIssue]
    try:
        code = ctypes.c_ulong()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return True
        return code.value == still_active
    finally:
        kernel32.CloseHandle(handle)
