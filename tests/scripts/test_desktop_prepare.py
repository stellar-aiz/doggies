"""macOS / Linux で desktop の同梱 core を扱う入口の挙動（#51）。

開発の起動（``make desktop-dev``）は同梱 core を前提にしない。開発専用の設定
``tauri.local-dev.conf.json`` が tauri の ``bundle.resources`` を外し、release の設定は
要求したままにする。この対応と、``make desktop-prepare`` が常に作り直すことを確かめる。

一時 git repo（main checkout と worktree）に ``scripts/desktop-prepare.sh`` を置いて実行する。
PyInstaller のビルドは PATH 先頭の偽の ``uv`` に差し替え、呼ばれたかどうかを記録する。
``desktop-sidecar-check`` の案内は本物の Makefile を一時 repo で実行して確かめる。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TREE = Path("desktop/src-tauri/binaries/doggies")
TAURI_DIR = REPO_ROOT / "desktop" / "src-tauri"

FAKE_UV = """#!/bin/sh
echo "$@" >> "$UV_LOG"
mkdir -p dist/doggies/_internal
printf '#!/bin/sh\\necho fake-core %s\\n' "$FAKE_BUILD_ID" > dist/doggies/doggies
chmod +x dist/doggies/doggies
"""

needs_posix = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("git") is None or shutil.which("bash") is None,
    reason="POSIX の bash と git が要る（Windows は desktop-prepare-windows.ps1）",
)
needs_make = pytest.mark.skipif(shutil.which("make") is None, reason="make が要る")


def _posix_makefile() -> str:
    makefile = (REPO_ROOT / "Makefile").read_text(encoding="utf-8")
    return makefile[makefile.index("else\ndesktop-sidecar-check:") :]


def test_local_dev_config_drops_the_bundled_core_and_release_keeps_it() -> None:
    """開発専用の設定だけが resources を外す。null は tauri が JSON Merge Patch でキーの削除として扱う。"""
    local = json.loads((TAURI_DIR / "tauri.local-dev.conf.json").read_text(encoding="utf-8"))
    assert "resources" in local["bundle"]
    assert local["bundle"]["resources"] is None
    release = (TAURI_DIR / "tauri.conf.json5").read_text(encoding="utf-8")
    assert '"binaries/doggies": "doggies-core"' in release


def test_desktop_dev_passes_the_local_dev_config_and_skips_the_bundled_core() -> None:
    """desktop-dev は開発専用の設定を渡す起動だけを通り、同梱 core の検査も用意も呼ばない。"""
    posix = _posix_makefile()
    recipe = posix[posix.index("\ndesktop-dev:") : posix.index("\n# release と同じ中身")]
    assert recipe.startswith("\ndesktop-dev:\n")
    assert recipe.count("desktop-dev-observe.py launch") == 2
    for name in ("desktop-sidecar-check", "desktop-prepare", "binaries"):
        assert name not in recipe
    observe = (REPO_ROOT / "scripts" / "desktop-dev-observe.py").read_text(encoding="utf-8")
    assert '"src-tauri/tauri.local-dev.conf.json"' in observe


def test_desktop_build_rebuilds_the_bundled_core_without_the_local_dev_config() -> None:
    """release と同じ中身にするため、desktop-build は毎回作り直し、開発専用の設定を渡さない。"""
    posix = _posix_makefile()
    recipe = posix[posix.index("\ndesktop-build:") : posix.index("\nendif")]
    assert recipe.startswith("\ndesktop-build: desktop-prepare\n")
    assert "npm run tauri build" in recipe
    assert "local-dev" not in recipe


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
    return len(log.read_text(encoding="utf-8").splitlines()) if log.exists() else 0


@needs_posix
def test_prepare_builds_when_absent(main: Path, env: dict[str, str]) -> None:
    r = _prepare(main, env)
    assert r.returncode == 0, r.stderr
    assert (main / TREE / "doggies").is_file()
    assert (main / TREE / "_internal").is_dir()
    assert _builds(env) == 1
    # CI と同じ spec を、既存の出力を確かめずに置き換える形で呼ぶ。
    assert "pyinstaller --noconfirm --distpath dist --workpath build scripts/doggies-desktop.spec" in (
        Path(env["UV_LOG"]).read_text(encoding="utf-8")
    )


@needs_posix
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


@needs_posix
@pytest.mark.parametrize("argument", ["--if-missing", "--bogus"])
def test_prepare_takes_no_argument(main: Path, env: dict[str, str], argument: str) -> None:
    r = _prepare(main, env, argument)
    assert r.returncode == 2
    assert _builds(env) == 0
    assert not (main / TREE).exists()


@needs_posix
@needs_make
def test_sidecar_check_hides_copy_from_self_in_main_checkout(main: Path, env: dict[str, str]) -> None:
    r = _run(["make", "-s", "-f", str(REPO_ROOT / "Makefile"), "desktop-sidecar-check"], main, env)
    assert r.returncode != 0
    assert "make desktop-prepare" in r.stdout
    assert "main checkout からコピー" not in r.stdout


@needs_posix
@needs_make
def test_sidecar_check_offers_copy_in_worktree_when_main_has_tree(main: Path, env: dict[str, str]) -> None:
    assert _prepare(main, env).returncode == 0
    wt = _worktree(main, env)
    r = _run(["make", "-s", "-f", str(REPO_ROOT / "Makefile"), "desktop-sidecar-check"], wt, env)
    assert r.returncode != 0
    assert "main checkout からコピー" in r.stdout
    assert f"cp -R {main}/{TREE}" in r.stdout
