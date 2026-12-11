"""ビルド時に git 版数情報を ``build_info.json`` へ書き出す（③ 版数表示）。

PyInstaller の frozen バイナリには git リポジトリが含まれないため、``doggies --version``
が実行時に sha を引けない。ビルド時（repo root・git あり）にこのスクリプトで sha /
commit 日時を JSON に書き、``scripts/doggies-desktop.spec`` がそれを ``datas`` で frozen
バンドル（``resolve_repo_root()`` = ``sys._MEIPASS`` 直下）へ同梱する。``doggies.build_info()``
が frozen 実行時にそれを読む（同梱・解決は ``core/`` 等と同じ仕組み）。

editable dev では本スクリプトを呼ばず、``build_info()`` が実行時 git に fallback する。
git の引き方は ``doggies.services.build_identity.git_sha_and_date`` を共有する
（sha / 日時のフラグも ``GIT_DIR`` 除去・timeout も、そこ 1 か所に持つ。#2238）。
"""

from __future__ import annotations

import json
from pathlib import Path

from doggies.services.build_identity import git_sha_and_date


def write_build_info(dest_dir: Path, repo_root: Path) -> Path:
    """``dest_dir/build_info.json`` を git 情報で書き、そのパスを返す。"""
    sha, commit_date = git_sha_and_date(repo_root)
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / "build_info.json"
    target.write_text(
        json.dumps({"git_sha": sha or "unknown", "commit_date": commit_date}, ensure_ascii=False),
        encoding="utf-8",
    )
    return target


def write_activation_public_key(dest_dir: Path) -> Path | None:
    """fat のビルドで、利用の許諾を確かめる公開鍵を ``dest_dir`` に書き、そのパスを返す。fat でなければ ``None``。

    鍵は env（``doggies.services.activation.PUBLIC_KEY_ENV``）で渡す。fat なのに鍵が無い・形が違うときは、
    誰も起動できない配布物ができる前にここで落とす。slim には鍵を入れない（渡されていても使わない）。
    """
    import os

    from doggies.services import activation

    if os.environ.get("DOGGIES_BUILD_KIND") != "fat":
        return None
    pem = os.environ.get(activation.PUBLIC_KEY_ENV, "").strip()
    if not activation.is_public_key(pem):
        raise SystemExit(f"fat のビルドには {activation.PUBLIC_KEY_ENV}（P-256 の公開鍵の PEM）が要ります")
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / activation.PUBLIC_KEY_FILENAME
    target.write_text(pem + "\n", encoding="ascii")
    return target


def main() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    path = write_build_info(repo_root / "build", repo_root)
    print(f"wrote {path}")


if __name__ == "__main__":
    main()
