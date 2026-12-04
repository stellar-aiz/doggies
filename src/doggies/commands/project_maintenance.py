"""新規案件の整理設定を初期化する。"""

import errno
import os
import secrets
import shutil
from pathlib import Path
from typing import BinaryIO

from doggies.commands.session_lock import SessionLockError, pinned_directory
from doggies.domain.doberman import maintenance as rules

#: 新しい置き場 ``.doggies/maintenance/{target}/``（#3613）。
CONFIG_RELDIR = Path(".doggies") / "maintenance"
#: 初期設定を書き揃える一時フォルダの名前の頭（project の直下。``seed``）。
SEED_STAGING_PREFIX = ".doggies-seed-"


def config_dir(target: str) -> Path:
    """``target`` の新しい置き場（project からの相対）。"""
    return CONFIG_RELDIR / target


class SeedError(RuntimeError):
    """初期設定を置けなかった。``reason`` は理由の名前（errno の名前・例外の型）で、本文やパスは含めない。"""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def is_seed_staging(name: str) -> bool:
    """``seed`` の一時フォルダの名前か（強制終了の残りを「空でない」と数えないため）。"""
    return name.startswith(SEED_STAGING_PREFIX)


def _create_template(directory: Path, dir_fd: int) -> BinaryIO:
    if os.name == "nt":
        # pinned_directory holds the directory chain against replacement on Windows.
        return (directory / rules.FILE_NAME).open("xb")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    fd = os.open(rules.FILE_NAME, flags, 0o600, dir_fd=dir_fd)
    return os.fdopen(fd, "wb")


def seed(project: Path) -> list[str]:
    """新しい空のプロジェクトに、3 対象の初期設定を ``.doggies/maintenance/{target}/`` に 1 つとして置く（#3613）。

    呼ぶのはプロジェクトを用意する側（``commands/project.py``）で、空のフォルダのときだけ。3 つを project の直下の
    一時フォルダ（``SEED_STAGING_PREFIX`` + 乱数、排他で作る）に書き揃えてから、``.doggies`` へ 1 回の rename で出す。
    途中で失敗したら自分の一時フォルダだけを消し、プロジェクトに何も残さずに ``SeedError`` を上げる
    （再実行で置き直せる）。
    ``.doggies`` が先にあれば（同時に走った別の実行が先に置いた等）出さずに一時フォルダを消し、上書きしない。
    置いたファイルの場所（project からの相対）を返す。
    """
    staging = project / f"{SEED_STAGING_PREFIX}{secrets.token_hex(4)}"
    published = project / CONFIG_RELDIR.parts[0]
    try:
        os.mkdir(staging, 0o700)  # 排他: 名前が重なれば FileExistsError で止まり、他人のフォルダは使わない
        try:
            for target, text in rules.TEMPLATES.items():
                inner = Path(staging.name, *config_dir(target).parts[1:])
                with pinned_directory(project, inner, create=True) as (directory, dir_fd):
                    with _create_template(directory, dir_fd) as stream:
                        stream.write(text.encode("utf-8"))
            try:
                os.rename(staging, published)
            except OSError:
                if not os.path.lexists(published):
                    raise
                shutil.rmtree(staging, ignore_errors=True)
                return []
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
    except OSError as exc:
        raise SeedError(errno.errorcode.get(exc.errno or 0, type(exc).__name__)) from exc
    except SessionLockError as exc:
        raise SeedError(str(exc) or type(exc).__name__) from exc
    return [(config_dir(target) / rules.FILE_NAME).as_posix() for target in rules.TEMPLATES]
