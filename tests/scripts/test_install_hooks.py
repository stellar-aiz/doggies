"""``make install-hooks`` の挙動（#3046）。

一時 git repo に ``scripts/install-hooks.sh`` と偽の ``scripts/pre-*.sh`` を置き、本物の
Makefile の ``install-hooks`` を実行する。worktree からの push は実際の ``git push`` で hook を
起動させて確かめる（転送スクリプトを直接実行すると、git が hook に渡す環境を再現できない）。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
MARKER = "doggies hook forwarder (make install-hooks, #3046)"

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("make") is None or shutil.which("git") is None,
    reason="POSIX の make と git が要る（Windows 実機の確認は別 Issue）",
)


def _env(log: Path) -> dict[str, str]:
    env = dict(os.environ)
    # 利用者の global config（core.hooksPath 等）を拾うと本物の hooks に書き込みうる。
    env.update(
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_AUTHOR_NAME="t",
        GIT_AUTHOR_EMAIL="t@example.invalid",
        GIT_COMMITTER_NAME="t",
        GIT_COMMITTER_EMAIL="t@example.invalid",
        HOOK_LOG=str(log),
    )
    return env


def _run(args: list[str], cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, check=False)


def _fake_hook(label: str, *, code: int = 0) -> str:
    return f'#!/bin/sh\necho {label} >> "$HOOK_LOG"\nexit {code}\n'


@pytest.fixture
def repo(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    env = _env(tmp_path / "hook.log")
    remote = tmp_path / "remote.git"
    work = tmp_path / "repo"
    assert _run(["git", "init", "-q", "--bare", str(remote)], tmp_path, env).returncode == 0
    assert _run(["git", "init", "-q", "-b", "main", str(work)], tmp_path, env).returncode == 0
    scripts = work / "scripts"
    scripts.mkdir()
    shutil.copy(REPO_ROOT / "scripts" / "install-hooks.sh", scripts / "install-hooks.sh")
    for name in ("pre-commit", "pre-push"):
        (scripts / f"{name}.sh").write_text(_fake_hook(f"main-{name}"))
        (scripts / f"{name}.sh").chmod(0o755)
    for args in (
        ["git", "add", "."],
        ["git", "commit", "-q", "-m", "init"],
        ["git", "remote", "add", "origin", str(remote)],
    ):
        assert _run(args, work, env).returncode == 0
    return work, env


def _install(work: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return _run(["make", "-s", "-f", str(REPO_ROOT / "Makefile"), "install-hooks"], work, env)


def _hook(work: Path, name: str) -> Path:
    return work / ".git" / "hooks" / name


@pytest.mark.parametrize("kind", ["fresh", "symlink", "copy"])
def test_writes_forwarders_replacing_old_symlink_or_copy(repo, kind: str) -> None:
    """symlink でもコピーでもない転送スクリプトができる。旧方式の symlink と、Windows で
    ln -s がコピーになったものは置き換え、scripts/ 側は触らない。再実行しても成功する。 # [LOGIC] AC-2"""
    work, env = repo
    original = (work / "scripts" / "pre-push.sh").read_text()
    if kind == "symlink":
        _hook(work, "pre-push").symlink_to("../../scripts/pre-push.sh")
    elif kind == "copy":
        _hook(work, "pre-push").write_text(original)

    for _ in range(2):
        result = _install(work, env)
        assert result.returncode == 0, result.stderr

    for name in ("pre-commit", "pre-push"):
        hook = _hook(work, name)
        text = hook.read_text()
        assert not hook.is_symlink()
        assert MARKER in text and f"scripts/{name}.sh" in text
        assert os.access(hook, os.X_OK)
    assert (work / "scripts" / "pre-push.sh").read_text() == original


def test_refuses_to_overwrite_a_users_own_hook(repo) -> None:
    """目印の無い自作 hook は書き換えず、パスを示して exit 1。 # [LOGIC] AC-6"""
    work, env = repo
    hook = _hook(work, "pre-push")
    hook.write_text("#!/bin/sh\necho mine\n")

    result = _install(work, env)

    assert result.returncode != 0
    assert "pre-push" in result.stderr
    assert hook.read_text() == "#!/bin/sh\necho mine\n"
    assert not _hook(work, "pre-commit").exists()


def test_push_from_worktree_runs_that_worktrees_script(repo, tmp_path: Path) -> None:
    """worktree で書き換えた scripts/pre-push.sh が、実際の git push で走る。 # [LOGIC] AC-3"""
    work, env = repo
    assert _install(work, env).returncode == 0
    tree = tmp_path / "tree"
    assert _run(["git", "worktree", "add", "-q", "-b", "topic", str(tree)], work, env).returncode == 0
    (tree / "scripts" / "pre-push.sh").write_text(_fake_hook("worktree-pre-push"))
    assert _run(["git", "commit", "-q", "-am", "change hook"], tree, env).returncode == 0

    result = _run(["git", "push", "-q", "origin", "topic"], tree, env)

    assert result.returncode == 0, result.stderr
    log = (tmp_path / "hook.log").read_text().split()
    assert log[-1] == "worktree-pre-push"
    assert "main-pre-push" not in log


def test_failing_pre_push_script_stops_the_push(repo) -> None:
    """scripts/pre-push.sh が失敗すると push が止まる（転送スクリプトが終了コードを返す）。"""
    work, env = repo
    (work / "scripts" / "pre-push.sh").write_text(_fake_hook("main-pre-push", code=1))
    assert _install(work, env).returncode == 0

    result = _run(["git", "push", "-q", "origin", "main"], work, env)

    assert result.returncode != 0
    remote_heads = _run(["git", "ls-remote", "--heads", "origin"], work, env)
    assert remote_heads.stdout.strip() == ""


def test_refuses_a_hooks_path_outside_the_repo(repo, tmp_path: Path) -> None:
    """core.hooksPath が repo の外（共有の置き場）なら入れない。別 repo で scripts/ が走るのを防ぐ。"""
    work, env = repo
    shared = tmp_path / "shared-hooks"
    assert _run(["git", "config", "core.hooksPath", str(shared)], work, env).returncode == 0

    result = _install(work, env)

    assert result.returncode != 0
    assert "core.hooksPath" in result.stderr
    assert not (shared / "pre-push").exists()
