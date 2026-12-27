"""windows-tool-gate のためのパス包含判定プリミティブ（#1790 S1）。

Windows の既定方式は、LLM の直接ファイルツールを PreToolUse hook で検査する。
Bash と任意コード実行のファイルアクセスは、この tool 層の検査には含まれない。

**本モジュールの責務は「パスが plan の roots 配下か」の判定だけ**（confinement は enforcement /
backend 非依存であり、``bwrap`` / ``seatbelt`` / ``windows_tool_gate`` は知るが ``claude`` /
``codex`` という LLM backend の語彙は持たない）。**どの tool の・どの入力フィールドがパスか**、
**read 系か write 系か**という Claude Agent SDK 固有の tool 語彙は本モジュールに置かない —
それは SDK を import する backend 側（``services/llm/backend/claude.py``、S3）が持ち込み、
本プリミティブ ``path_within_roots`` を呼ぶ。``claude.py`` には既に同種の tool 入力フィールド表
（``_tool_use_hint`` の ``("url","query","file_path","command")``）があり、そこが唯一の置き場。

本モジュールは **pure な決定ロジックのみ**を持つ（``Path.resolve()`` と ``stat()`` 以外の I/O 副作用は無い）。

``ConfinementPlan``（``read_roots`` / ``write_roots`` を持つ）は ``services/confinement/__init__.py``
に定義されているが、本プリミティブは roots の tuple を直接受け取るので import 依存は持たない
（呼び出し側が ``plan.read_roots`` / ``plan.write_roots`` を渡す）。
"""

from __future__ import annotations

import os
import ntpath
import stat
from pathlib import Path, PurePath
from typing import Callable


def _within(
    target: PurePath,
    roots: tuple[PurePath, ...],
    *,
    normcase: Callable[[str], str] = os.path.normcase,
) -> bool:
    """``target`` が ``roots`` のいずれかの配下（または一致）かを大小文字非依存で判定する。

    ``Path.is_relative_to`` は使わない — 大小文字を区別するため、Windows（NTFS が既定で
    大小文字非依存）では誤って deny してしまう。``normcase`` を注入可能にしているのは、
    macOS の CI 上で ``ntpath.normcase`` を渡し Windows の大小文字非依存挙動をテストする
    ため（macOS 既定の ``os.path.normcase`` は no-op）。

    区切り文字は ``os.sep`` を直接使わず ``normcase(os.sep)`` で求める。``ntpath.normcase``
    は大小文字の畳み込みに加えて ``/`` を ``\\`` へ正規化するため、macOS 上（``os.sep == "/"``）
    で ``ntpath.normcase`` を注入した場合、素の ``os.sep`` のままだと
    ``t.startswith(rr + os.sep)`` が絶対に一致しない（``t``/``rr`` は既に ``\\`` 区切りに
    正規化済みだから）。``normcase`` を通した区切り文字を使うことで、注入された
    ``normcase`` の流儀に区切り文字も追従させる。

    Windows の drive / UNC の通常形式を拡張長形式に揃えて比較する。実体解決は呼び出し側で
    先に行い、未知のデバイス名前空間は drive や UNC と同一視しない。
    """
    sep = normcase(os.sep)

    def comparison_path(path: PurePath) -> str:
        value = normcase(str(path))
        if sep == "\\" and not value.startswith("\\\\?\\"):
            drive, tail = ntpath.splitdrive(value)
            if drive.startswith("\\\\") and tail.startswith("\\"):
                return "\\\\?\\unc\\" + value[2:]
            if len(drive) == 2 and drive[1] == ":" and tail.startswith("\\"):
                return "\\\\?\\" + value
        return value

    t = comparison_path(target)
    for root in roots:
        rr = comparison_path(root)
        if t == rr or t.startswith(rr + sep):
            return True
    return False


def path_within_roots(raw_path: str, cwd: str | Path, roots: tuple[Path, ...]) -> bool:
    """``raw_path`` が ``roots`` のいずれか配下かを判定する（``windows-tool-gate`` の中核）。

    ``os.getcwd()`` ではなく引数の ``cwd``（claude project dir）を基準に resolve する —
    これが ``ConfinementPlan.can_read`` / ``can_write`` の ``Path.resolve()``（プロセス CWD 基準）
    に対する本プリミティブの核心的な違い。``Path(cwd) / raw_path`` は ``raw_path`` が絶対パスなら
    ``cwd`` を自動的に捨てて ``raw_path`` そのものになり、相対パスなら結合する。``.resolve()`` は
    ``..`` の正規化・``\\\\?\\`` 拡張長パスの解決・symlink / junction の追跡を行う。

    呼び出し側（backend）が read 系なら ``plan.read_roots`` を、write 系なら ``plan.write_roots``
    を ``roots`` に渡す。大小文字非依存の包含判定は :func:`_within` に委ねる。
    """
    try:
        target = (Path(cwd) / raw_path).resolve()
    except (OSError, RuntimeError):
        return False
    if not _within(target, roots):
        return False
    try:
        # resolve だけでは別案件のファイルに張った hardlink は判別できない。
        info = target.stat()
    except FileNotFoundError:
        return True  # 許可範囲内の新規ファイル
    except OSError:
        return False
    return not (stat.S_ISREG(info.st_mode) and info.st_nlink > 1)
