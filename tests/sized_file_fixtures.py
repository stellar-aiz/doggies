"""テストで「大きさだけがモデルと同じ」ダミーファイルを作る helper（#3226）。

取得済みの判定は存在とサイズの一致なので、モデルのダミーも実サイズ（数百 MB〜1.6GB）を持つ必要がある。
Linux・macOS は ``truncate`` で伸ばした分が sparse になる。Windows（NTFS）の ``truncate`` は CRT の
``_chsize`` 経由で、伸ばした分をゼロで書いて実体を確保する（sparse 属性を付けても同じ）。そのため Windows では
sparse 属性を付けてから末尾の 1 バイトだけを書く。属性を付けられないファイルシステムでは、実体を黙って
作らず skip する。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_FSCTL_SET_SPARSE = 0x000900C4


def _set_sparse(handle: int) -> int:
    """ファイルに sparse 属性を付ける。成功なら 0、失敗なら Win32 のエラー番号を返す。"""
    assert sys.platform == "win32"
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.DeviceIoControl.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.LPVOID,
    ]
    returned = wintypes.DWORD()
    ok = kernel32.DeviceIoControl(handle, _FSCTL_SET_SPARSE, None, 0, None, 0, ctypes.byref(returned), None)
    return 0 if ok else ctypes.get_last_error()


def allocated_size(path: Path) -> int:
    """ディスク上に確保されているバイト数（Windows。sparse の穴は数えない）。"""
    assert sys.platform == "win32"
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCompressedFileSizeW.restype = wintypes.DWORD
    kernel32.GetCompressedFileSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
    high = wintypes.DWORD(0)
    low = kernel32.GetCompressedFileSizeW(str(path), ctypes.byref(high))
    if low == 0xFFFFFFFF and ctypes.get_last_error() != 0:
        raise ctypes.WinError(ctypes.get_last_error())
    return (high.value << 32) | low


def make_sized_file(path: Path, size: int) -> Path:
    """``path`` を論理サイズ ``size`` バイトの新しいファイルにする（実ディスクはほぼ使わない）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as f:
        if sys.platform != "win32":
            f.truncate(size)
            return path
        import msvcrt

        error = _set_sparse(msvcrt.get_osfhandle(f.fileno()))
        if error:
            f.close()
            path.unlink(missing_ok=True)
            pytest.skip(f"sparse file にできないファイルシステムなので、ダミーを作らない（WinError {error}）")
        if size:
            f.seek(size - 1)
            f.write(b"\0")
    return path
