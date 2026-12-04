"""GIT_* 環境変数の隔離契約（#2239）。

pre-push フックは ``GIT_DIR`` 等（linked worktree からの push では common dir の
``.git/worktrees/<name>`` を指す）を子プロセスへ export する。その配下で起動される
pytest がこれを継承したまま一時 repo に ``git init`` / ``git config`` を打つと、cwd が
tmp でも ``GIT_DIR`` の指す**本物の repo** に書き込んでしまう（実際に main checkout の
``.git/config`` が ``core.bare = true`` に汚染され、直後の 2 commit の author が
``t <t@example.com>`` になった。PR #2235）。

``tests/conftest.py`` の ``isolate_git_env``（autouse fixture）がこの経路を塞ぐ。本ファイルは
その効果を、実際に汚染した環境で pytest 全体（＝新しい子プロセス）を起動して確認する。
同一プロセス内でこの fixture 自身をテストしても、fixture は既にテスト本体の実行前に適用済み
なので意味を成さない（常に「既に剥がされた後」を見るだけになる）——hook が汚染するのは
**プロセス起動時点の環境**であり、それを模すには本当に子プロセスを起動する必要がある。

AC-1（GIT_ prefix が 1 つも残らない）と AC-2（``git init`` を打つテストが本物の repo の
``.git/config`` を変えない）は、同じ 1 回の nested pytest 起動（canary 内の 2 テスト関数）で
まとめて確認する。呼び出しごとにプロセス起動コストがかかるため、確認したい性質が同じ汚染
シナリオから導けるなら 1 起動にまとめる。
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

_CANARY = """
import os
import subprocess


def test_no_git_prefixed_env_vars_leak_into_pytest():
    # [LOGIC] AC-1: GIT_DIR 等を export した状態で pytest を起動しても、テストプロセス内の
    # os.environ に GIT_ で始まるキーが 1 つも無い。
    leaked = sorted(key for key in os.environ if key.startswith("GIT_"))
    assert leaked == []


def test_git_init_in_its_own_tmp_repo_does_not_need_git_env(tmp_path):
    # [LOGIC] AC-2 の前段: GIT_DIR が汚染されていても、一時 repo への git init / config は
    # 自分の tmp_path 配下だけで完結する（GIT_ 環境が既に剥がされているので迷わない）。
    repo = tmp_path / "victim"
    repo.mkdir()
    for args in (
        ["git", "init", "-q"],
        ["git", "config", "user.email", "victim@example.com"],
        ["git", "config", "user.name", "victim"],
    ):
        subprocess.run(args, cwd=repo, check=True, capture_output=True)
"""


def test_isolate_git_env_blocks_config_contamination_end_to_end(tmp_path: Path) -> None:
    """``GIT_DIR`` が本物の repo（役）を指した汚染環境で pytest を起動しても、(1) テスト内の
    ``os.environ`` に ``GIT_`` prefix のキーが残らず、(2) ``git init`` を打つテストがその
    repo の ``.git/config`` を変えない。 # [LOGIC] AC-1 AC-2

    canary は ``tests/services/test_build_identity.py`` の ``_clear_build_cache``
    （個別 ``delenv``）を一切経由しない独立ファイルなので、この結果は
    ``tests/conftest.py`` の ``isolate_git_env`` 単独の効果を示す（個別 delenv を外した
    状態でも成立することの裏付け）。
    """
    target_repo = tmp_path / "hook-target-repo"
    target_repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=target_repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "real@example.com"], cwd=target_repo, check=True, capture_output=True
    )
    before = (target_repo / ".git" / "config").read_bytes()

    canary_dir = tmp_path / "canary"
    canary_dir.mkdir()
    canary = canary_dir / "test_git_env_canary.py"
    canary.write_text(_CANARY, encoding="utf-8")

    contaminated = dict(os.environ)
    contaminated.update(
        {
            "GIT_DIR": str(target_repo / ".git"),
            "GIT_WORK_TREE": str(target_repo),
            "GIT_INDEX_FILE": str(target_repo / ".git" / "index"),
            "GIT_COMMON_DIR": str(target_repo / ".git"),
            "GIT_OBJECT_DIRECTORY": str(target_repo / ".git" / "objects"),
        }
    )

    # ``tests/conftest.py`` を plugin として明示ロードする（``-p tests.conftest``）。canary は
    # ``tests/`` の外（``tmp_path``）に置くため、ディレクトリベースの conftest 探索では拾われ
    # ない。``-n0`` は xdist 分散を無効化し、単発 canary を速く・決定的に走らせる
    # （pyproject.toml の既定 ``-n auto`` を上書きする）。
    result = subprocess.run(
        [sys.executable, "-m", "pytest", str(canary), "-p", "tests.conftest", "-n0", "-q"],
        cwd=REPO_ROOT,
        env=contaminated,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr

    after = (target_repo / ".git" / "config").read_bytes()
    assert after == before
