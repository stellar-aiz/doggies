"""テストでリンクを作る helper（#3025）。

Windows の一般の利用者はシンボリックリンクを作れない（WinError 1314）が、フォルダへのジャンクションは
権限なしで作れる。Windows で守るべき相手もジャンクションなので、フォルダへのリンクは Windows では
ジャンクションで作る。ファイルへのリンクと指す先が無いリンクはジャンクションで代われないので、
シンボリックリンクを作れない環境でだけ skip する（OS で一律に skip しない。#2926 意思決定 17）。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

_ERROR_PRIVILEGE_NOT_HELD = 1314


def make_dir_link(link: Path, target: Path) -> None:
    """``link`` を既存のフォルダ ``target`` へのリンクにする（Windows はジャンクション）。"""
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(Path(target).absolute()), str(Path(link).absolute()))
        return
    os.symlink(target, link, target_is_directory=True)


def make_symlink(link: Path, target: Path | str, *, target_is_directory: bool = False) -> None:
    """``link`` をシンボリックリンクにする。作れない環境（開発者モードの無い Windows）では skip する。"""
    try:
        os.symlink(target, link, target_is_directory=target_is_directory)
    except OSError as e:
        if getattr(e, "winerror", None) == _ERROR_PRIVILEGE_NOT_HELD:
            pytest.skip("この環境ではシンボリックリンクを作れない（Windows で開発者モードが無効）")
        raise


def _plain(path) -> str:
    """比べるための綴り（``paths.long_path`` の拡張長の接頭辞を外す）。"""
    text = os.path.abspath(path)
    if text.startswith("\\\\?\\UNC\\"):
        return "\\\\" + text[len("\\\\?\\UNC\\") :]
    return text.removeprefix("\\\\?\\")


def fail_lstat(monkeypatch: pytest.MonkeyPatch, error: BaseException, *targets: Path) -> None:
    """``targets`` の ``lstat`` だけを ``error`` で失敗させる（リンクかどうかを調べられない状態。#3302・#3563）。"""
    real = os.lstat
    blocked = {_plain(target) for target in targets}

    def lstat(path, *args, **kwargs):
        if _plain(path) in blocked:
            raise error
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", lstat)
