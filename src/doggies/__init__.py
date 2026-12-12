"""Doggies - AI multi-agent consulting framework."""

from __future__ import annotations

__version__ = "0.24.0"

#: frozen バンドルへ同梱する版数ファイル名。``scripts/gen_build_info.py`` がビルド時に生成し、
#: ``scripts/doggies-desktop.spec`` が ``datas`` で ``resolve_repo_root()``（= ``sys._MEIPASS``）
#: 直下へ同梱する（``core/`` 等と同じ同梱・解決の仕組みに乗せる）。
BUILD_INFO_FILENAME = "build_info.json"


def build_info() -> tuple[str, str | None]:
    """``(git sha, commit 日時)`` を返す（③ 版数表示）。

    frozen 配布では同梱された ``build_info.json``（``scripts/gen_build_info.py`` がビルド時に
    生成、``datas`` で同梱）を ``resolve_repo_root()``（= ``sys._MEIPASS``）直下から読む
    ── ``core/`` 等と同じ同梱・解決の仕組みに乗せる。editable dev では未同梱なので実行時に
    git を引く。どちらも引けなければ ``("unknown", None)``。

    ``--version`` 表示とサポート時のビルド識別に使う（dev ビルドは ``__version__`` が全て同一で
    判別できないため sha を添える）。``__version__`` は semantic version として別に保つ。

    git の引き方は ``services/build_identity.git_sha_and_date()`` が正本（#2238）。doggies の
    git 呼び出しはすべて同 module の ``_run_git`` を通り、``GIT_DIR`` / ``GIT_WORK_TREE`` の
    除去と timeout がそこ 1 箇所に存在する。import は関数内に置く —— package root の
    ``doggies/__init__.py`` から services を先読みすると、``import doggies`` するだけの
    経路にまで probe module の読み込みコストを負わせるため。
    """
    import sys

    if getattr(sys, "frozen", False):
        try:
            import json

            from doggies.paths import resolve_repo_root

            data = json.loads((resolve_repo_root() / BUILD_INFO_FILENAME).read_text(encoding="utf-8"))
            return data.get("git_sha") or "unknown", data.get("commit_date")
        except Exception:
            return "unknown", None

    from pathlib import Path

    from doggies.services.build_identity import git_sha_and_date

    sha, commit_date = git_sha_and_date(Path(__file__).resolve().parent)
    if not sha:
        return "unknown", None
    return sha, commit_date
