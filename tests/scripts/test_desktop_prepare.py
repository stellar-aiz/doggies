"""macOS / Linux で desktop の同梱 core を用意する入口の挙動（#51）。

worktree で main checkout から copy する高速パスは scripts/env-provision が持つ。ここでは
script のビルド分岐と、desktop-dev が provision の後に ensure を呼ぶ順序を確かめる。

一時 git repo（main checkout と worktree）に ``scripts/desktop-prepare.sh`` を置いて実行する。
PyInstaller のビルドは PATH 先頭の偽の ``uv`` に差し替え、呼ばれたかどうかを記録する。
``desktop-sidecar-check`` の案内は本物の Makefile を一時 repo で実行して確かめる。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TREE = Path("desktop/src-tauri/binaries/doggies")

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("git") is None or shutil.which("bash") is None,
    reason="POSIX の bash と git が要る（Windows は desktop-prepare-windows.ps1）",
)

FAKE_UV = """#!/bin/sh
echo "$@" >> "$UV_LOG"
mkdir -p dist/doggies/_internal
printf '#!/bin/sh\\necho fake-core %s\\n' "$FAKE_BUILD_ID" > dist/doggies/doggies
chmod +x dist/doggies/doggies
"""


def _run(args: list[str], cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, check=False)


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "uv").write_text(FAKE_UV)
    (bin_dir / "uv").chmod(0o755)
    # conftest が HOME を隔離するので rustup の rustc は使えない。検査が読むのは host tuple だけ。
    (bin_dir / "rustc").write_text("#!/bin/sh\necho aarch64-apple-darwin\n")
    (bin_dir / "rustc").chmod(0o755)
    e = dict(os.environ)
    e.update(
        PATH=f"{bin_dir}{os.pathsep}{e['PATH']}",
        UV_LOG=str(tmp_path / "uv.log"),
        FAKE_BUILD_ID="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_AUTHOR_NAME="t",
        GIT_AUTHOR_EMAIL="t@example.invalid",
        GIT_COMMITTER_NAME="t",
        GIT_COMMITTER_EMAIL="t@example.invalid",
    )
    return e


@pytest.fixture
def main(tmp_path: Path, env: dict[str, str]) -> Path:
    work = tmp_path / "main"
    assert _run(["git", "init", "-q", "-b", "main", str(work)], tmp_path, env).returncode == 0
    (work / "scripts").mkdir()
    shutil.copy(REPO_ROOT / "scripts" / "desktop-prepare.sh", work / "scripts" / "desktop-prepare.sh")
    for args in (["git", "add", "."], ["git", "commit", "-q", "-m", "init"]):
        assert _run(args, work, env).returncode == 0
    return work


def _worktree(main: Path, env: dict[str, str]) -> Path:
    wt = main / ".worktrees" / "wt"
    assert _run(["git", "worktree", "add", "-q", str(wt), "-b", "wt"], main, env).returncode == 0
    return wt


def _prepare(cwd: Path, env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return _run(["./scripts/desktop-prepare.sh", *args], cwd, env)


def _builds(env: dict[str, str]) -> int:
    log = Path(env["UV_LOG"])
    return len(log.read_text().splitlines()) if log.exists() else 0


def test_if_missing_builds_when_absent_in_main_checkout(main: Path, env: dict[str, str]) -> None:
    r = _prepare(main, env, "--if-missing")
    assert r.returncode == 0, r.stderr
    assert (main / TREE / "doggies").is_file()
    assert (main / TREE / "_internal").is_dir()
    assert _builds(env) == 1
    # CI と同じ spec を、既存の出力を確かめずに置き換える形で呼ぶ。
    assert "pyinstaller --noconfirm --distpath dist --workpath build scripts/doggies-desktop.spec" in (
        Path(env["UV_LOG"]).read_text()
    )


def test_if_missing_is_noop_when_present(main: Path, env: dict[str, str]) -> None:
    assert _prepare(main, env, "--if-missing").returncode == 0
    r = _prepare(main, env, "--if-missing")
    assert r.returncode == 0, r.stderr
    assert "作り直さない" in r.stdout
    assert _builds(env) == 1


def test_desktop_dev_runs_provision_copy_before_ensure() -> None:
    """worktree の main からの copy は env-provision だけが持ち、ensure はその後に走る。

    順序が逆だと ensure が先にビルドしてしまい、provision の copy（約 2 秒）が使われない。
    """
    makefile = (REPO_ROOT / "Makefile").read_text(encoding="utf-8")
    posix = makefile[makefile.index("else\ndesktop-sidecar-check:") :]
    recipe = posix[posix.index("\ndesktop-dev:") : posix.index("\ndesktop-build:")]
    main_branch, worktree_branch = recipe.split("\telse \\\n", 1)
    assert "$(MAKE) desktop-core-ensure" in main_branch
    assert worktree_branch.index("./scripts/env-provision provision") < worktree_branch.index(
        "$(MAKE) desktop-core-ensure"
    )
    copy = "main checkout から copy"
    assert copy not in (REPO_ROOT / "scripts" / "desktop-prepare.sh").read_text(encoding="utf-8")


def test_if_missing_builds_in_worktree_when_main_has_none(main: Path, env: dict[str, str]) -> None:
    wt = _worktree(main, env)
    r = _prepare(wt, env, "--if-missing")
    assert r.returncode == 0, r.stderr
    assert (wt / TREE / "doggies").is_file()
    assert not (main / TREE).exists()
    assert _builds(env) == 1


def test_prepare_always_rebuilds_and_replaces_tree(main: Path, env: dict[str, str]) -> None:
    assert _prepare(main, env).returncode == 0
    stale = main / TREE / "stale-file"
    stale.write_text("old")
    env["FAKE_BUILD_ID"] = "2"
    r = _prepare(main, env)
    assert r.returncode == 0, r.stderr
    assert _builds(env) == 2
    assert not stale.exists()
    assert "fake-core 2" in (main / TREE / "doggies").read_text()


def test_prepare_rejects_unknown_argument(main: Path, env: dict[str, str]) -> None:
    r = _prepare(main, env, "--bogus")
    assert r.returncode == 2
    assert _builds(env) == 0


@pytest.mark.skipif(shutil.which("make") is None, reason="make が要る")
def test_sidecar_check_hides_copy_from_self_in_main_checkout(main: Path, env: dict[str, str]) -> None:
    r = _run(["make", "-s", "-f", str(REPO_ROOT / "Makefile"), "desktop-sidecar-check"], main, env)
    assert r.returncode != 0
    assert "make desktop-prepare" in r.stdout
    assert "main checkout からコピー" not in r.stdout


@pytest.mark.skipif(shutil.which("make") is None, reason="make が要る")
def test_sidecar_check_offers_copy_in_worktree_when_main_has_tree(main: Path, env: dict[str, str]) -> None:
    assert _prepare(main, env).returncode == 0
    wt = _worktree(main, env)
    r = _run(["make", "-s", "-f", str(REPO_ROOT / "Makefile"), "desktop-sidecar-check"], wt, env)
    assert r.returncode != 0
    assert "main checkout からコピー" in r.stdout
    assert f"cp -R {main}/{TREE}" in r.stdout
