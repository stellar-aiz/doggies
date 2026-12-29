"""Static contract tests for the Windows developer bootstrap entry points."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[2]
MAKEFILE = REPO_ROOT / "Makefile"
VITE_CONFIG = REPO_ROOT / "desktop" / "vite.config.ts"
README = REPO_ROOT / "README.md"
WINDOWS_SETUP = REPO_ROOT / "docs" / "windows_development_setup.md"
DESKTOP_APP = REPO_ROOT / "docs" / "desktop-app.md"
PREFLIGHT = REPO_ROOT / "scripts" / "windows-preflight.ps1"
SYSTAP = REPO_ROOT / "scripts" / "systap-windows.ps1"
SHIM = REPO_ROOT / "scripts" / "shim-windows.ps1"
INSTALL = REPO_ROOT / "scripts" / "install-windows.ps1"
DESKTOP_PREPARE = REPO_ROOT / "scripts" / "desktop-prepare-windows.ps1"
DESKTOP_CHECK = REPO_ROOT / "scripts" / "desktop-sidecar-check-windows.ps1"
DESKTOP_RUN = REPO_ROOT / "scripts" / "desktop-windows.ps1"


def test_vite_dev_watcher_ignores_only_cargo_target() -> None:
    text = VITE_CONFIG.read_text(encoding="utf-8")
    # Preserve quoted glob strings while removing comments from the contract source.
    text = re.sub(
        r"""("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')|//[^\n]*|/\*[\s\S]*?\*/""",
        lambda match: match.group(1) or "",
        text,
    )
    ignored = re.search(r"\bserver\s*:\s*\{\s*watch\s*:\s*\{\s*ignored\s*:\s*(\[[^\]]*\])", text)
    assert ignored is not None
    assert re.fullmatch(r"\[\s*(['\"])\*\*/src-tauri/target/\*\*\1\s*,?\s*\]", ignored.group(1))


def test_makefile_exposes_thin_windows_systap_target() -> None:
    text = MAKEFILE.read_text(encoding="utf-8")

    assert "windows-preflight:" in text
    assert "-File $(WINDOWS_PREFLIGHT_SCRIPT)" in text
    assert "systap-windows:\n\tpwsh" in text
    assert "-File $(WINDOWS_SYSTAP_SCRIPT)" in text
    assert "desktop-dev: desktop-sidecar-check systap-windows-ensure" in text
    assert "-File $(WINDOWS_SYSTAP_SCRIPT) -IfStale" in text


def test_makefile_exposes_windows_install_with_hooks() -> None:
    text = MAKEFILE.read_text(encoding="utf-8")

    install = next(line for line in text.splitlines() if line.startswith("install-windows:"))
    # #2900: 同梱 rhodopsin（PPTX → PNG）も開発 install で vendor\rhodopsin\ へ揃える。
    assert install.split() == [
        "install-windows:",
        "windows-preflight",
        "systap-windows",
        "shim-windows",
        "rhodopsin-windows",
        "install-hooks",
    ]
    assert "-File $(WINDOWS_INSTALL_SCRIPT)" in text


def test_windows_shim_build_is_developer_install_only() -> None:
    makefile = MAKEFILE.read_text(encoding="utf-8")
    script = SHIM.read_text(encoding="utf-8")

    assert "WINDOWS_SHIM_SCRIPT := scripts/shim-windows.ps1" in makefile
    assert "shim-windows:" in makefile
    assert "-File $(WINDOWS_SHIM_SCRIPT)" in makefile
    for line in makefile.splitlines():
        if (
            ":" in line
            and ":=" not in line
            and "shim-windows" in line
            and not line.startswith((".PHONY:", "shim-windows:"))
        ):
            assert line.startswith("install-windows:")
    assert "if (-not $IsWindows)" in script
    assert '"rust\\doggies-shim\\Cargo.toml"' in script
    assert '"rust\\doggies-shim\\target\\release\\doggies-shim.exe"' in script
    assert "cargo build --release --manifest-path" in script
    assert "$LASTEXITCODE -ne 0" in script
    assert "-LiteralPath" in script and "-PathType Leaf" in script
    assert all(term not in script.lower() for term in ("vendor", "copy-item", "pdftoppm.target", "winget", "choco"))


def test_windows_systap_script_matches_ci_build_and_copy_contract() -> None:
    text = SYSTAP.read_text(encoding="utf-8")

    assert '"rust\\doggies-systap"' in text
    assert 'Join-Path $crateDir "Cargo.toml"' in text
    assert '"windows-preflight.ps1") -Scope Systap' in text
    assert "cargo build --release --manifest-path" in text
    assert 'Join-Path $crateDir "target\\release\\doggies-systap.exe"' in text
    assert '"vendor\\doggies-systap"' in text
    assert "Copy-Item -Force" in text
    assert "Get-FileHash -Algorithm SHA256" in text
    assert all(term not in text for term in ("swift", "AppKit", "ScreenCaptureKit"))


def test_windows_preflight_is_diagnostic_only() -> None:
    text = PREFLIGHT.read_text(encoding="utf-8")

    for command in ("git", "pwsh", "python", "uv", "cargo", "rustc", "node", "npm", "make"):
        assert f'Test-RequiredCommand "{command}"' in text
    assert "sys.version_info >= (3, 12)" in text
    assert "& node --version" in text
    assert "$nodeRuntimeVersion -lt [version]'26.13.1'" in text
    assert "RuntimeInformation]::OSArchitecture" in text
    assert "Architecture]::X64" in text
    assert "& rustc -vV" in text
    assert "x86_64-pc-windows-msvc" in text
    assert "Desktop development with C++" in text
    assert "Windows 11 SDK" in text
    assert "自動インストールは行いません" in text
    assert all(term not in text.lower() for term in ("winget ", "choco install"))


def test_windows_install_matches_existing_python_contracts() -> None:
    text = INSTALL.read_text(encoding="utf-8")

    assert '"sync", "--locked", "--extra", "browser", "--extra", "dev"' in text
    assert '"export", "--locked", "--extra", "browser"' in text
    assert '"tool", "install", ".", "-e", "--force"' in text
    assert '"--with-requirements", $lockedRequirements, "--constraints", $lockedRequirements' in text
    # #2946: husky の取得物は無くなったので、husky setup を呼ばない。
    assert '"husky", "setup"' not in text
    assert '@("run", "--no-sync", "doggies", "--version")' in text
    assert "systap_binary_path" in text
    assert "install-hooks" not in text
    assert "choco install" not in text.lower()


def test_windows_install_no_longer_installs_libreoffice() -> None:
    """#2946: 公式 PPTX スキルの経路を撤去したので、開発環境の導入で LibreOffice を探さず入れない。"""
    text = INSTALL.read_text(encoding="utf-8")
    assert 'Invoke-Checked "winget"' not in text
    assert "LibreOffice" not in text
    assert "soffice" not in text.lower()
    assert all(
        term not in text.lower()
        for term in ("--silent", "restart-computer", "-verb runas", "stop-process", "choco install")
    )


def test_windows_desktop_prepare_matches_ci_onedir_contract() -> None:
    makefile = MAKEFILE.read_text(encoding="utf-8")
    text = DESKTOP_PREPARE.read_text(encoding="utf-8")

    assert "desktop-prepare-windows: systap-windows" in makefile
    assert "$(MAKE) desktop-sidecar-check" in makefile
    assert '"build\\.venv-windows"' in text
    assert "$env:UV_PROJECT_ENVIRONMENT = $buildEnvironment" in text
    assert '@("sync", "--locked", "--extra", "build")' in text
    assert '"run", "--no-sync", "pyinstaller", "--distpath", "dist", "--workpath", "build"' in text
    assert '"dist\\doggies"' in text
    assert '"doggies.exe"' in text
    assert '"_internal"' in text
    assert '@("--help")' in text
    assert '@("--version")' in text
    assert '@("tool", "exec", "--python", $smokeScript)' in text
    assert "systap_binary_path" in text
    assert "Copy-Item -LiteralPath $distTree -Destination $stage -Recurse" in text
    assert "Move-Item -LiteralPath $stage -Destination $destination" in text
    assert "npm run tauri" not in text


def test_windows_install_checks_both_runtime_origins() -> None:
    text = INSTALL.read_text(encoding="utf-8")

    for term in (
        "pypdfium2",
        "sys.executable",
        "doggies.__file__",
        "resolve_repo_root",
        "shim_launcher_path",
        "& uv tool dir --bin",
        '"doggies.exe"',
        '"tool", "exec", "--python"',
        "utf8",
        "finally",
        "Remove-Item -LiteralPath",
        "sys.prefix",
        "$toolPrefix",
        "$projectPrefix",
    ):
        assert term in text
    assert '"exec", "--python", "-c"' not in text
    assert "ensure_office_shims" not in text
    assert "vendor\\doggies-shim" not in text


def test_windows_desktop_targets_use_powershell_without_changing_posix_branch() -> None:
    makefile = MAKEFILE.read_text(encoding="utf-8")
    check = DESKTOP_CHECK.read_text(encoding="utf-8")
    run = DESKTOP_RUN.read_text(encoding="utf-8")

    assert "ifeq ($(OS),Windows_NT)" in makefile
    assert "-File $(WINDOWS_DESKTOP_CHECK_SCRIPT)" in makefile
    assert "-File $(WINDOWS_DESKTOP_SCRIPT) -Action Dev" in makefile
    assert "-File $(WINDOWS_DESKTOP_SCRIPT) -Action Build" in makefile
    assert "else\ndesktop-sidecar-check:" in makefile
    assert '"doggies.exe"' in check
    assert '"_internal"' in check
    # 開発起動は外側の観測を通す（#2880）。main checkout も worktree も同じ口で、worktree だけ --config を足す。
    assert '"scripts/desktop-dev-observe.py"' in run
    assert '@("run", "--project", $repoRoot, "python", $observer, "launch")' in run
    assert "        Invoke-ObservedDev\n" in run
    assert 'Invoke-ObservedDev @("--config", $config)' in run
    assert 'Invoke-Checked "npm.cmd" @("run", "tauri", "build")' in run


def test_readme_documents_platform_specific_developer_paths() -> None:
    """README が macOS / Windows の開発経路を分けて案内し、desktop の手順書が Windows の 3 段を持つ。

    README は入口だけを持つ。技術の説明（Swift + ScreenCaptureKit / Rust + WASAPI）は各手順書が持ち、
    README はそこへのリンクと install の 2 行だけを持つ。
    """
    readme = README.read_text(encoding="utf-8")
    desktop = DESKTOP_APP.read_text(encoding="utf-8")

    assert "make install            # macOS" in readme
    assert "make install-windows    # Windows" in readme
    # README の OS 分岐は片側だけ在ると案内として壊れるので、両方の手順書へのリンクを
    # この 1 つのテストが持つ（#2117）。手順書の中身は test_macos_bootstrap_contract などが見る。
    assert "(docs/windows_development_setup.md)" in readme
    assert "(docs/macos_development_setup.md)" in readme
    assert "make install-windows\nmake desktop-prepare-windows\nmake desktop-dev" in desktop
    assert "配布利用者は開発用の `make` target を実行する必要はない" in desktop


def test_windows_setup_documents_prerequisites_and_user_driven_installation() -> None:
    text = WINDOWS_SETUP.read_text(encoding="utf-8")

    for command in (
        "git --version",
        "pwsh --version",
        "python --version",
        "uv --version",
        "cargo --version",
        "rustc --version",
        "node --version",
        "npm --version",
        "make --version",
    ):
        assert command in text

    for package_id in (
        "Git.Git",
        "Microsoft.PowerShell",
        "Python.Python.3.12",
        "astral-sh.uv",
        "OpenJS.NodeJS.LTS",
        "Microsoft.VisualStudio.BuildTools",
        "Rustlang.Rustup",
        "MSYS2.MSYS2",
    ):
        assert package_id in text

    assert "Microsoft.VisualStudio.Workload.VCTools" in text
    assert "x86_64-pc-windows-msvc" in text
    assert "Test-Path 'C:\\msys64\\usr\\bin\\make.exe'" in text
    assert '$shimDir = "$env:USERPROFILE\\.local\\bin"' in text
    assert '"C:\\msys64\\usr\\bin\\make.exe" %*' in text
    assert "Get-Command link -ErrorAction SilentlyContinue" in text
    assert "$makeBin = 'C:\\msys64\\usr\\bin'" not in text
    assert "preflight自身はwingetやinstallerを実行しない" in text
    assert "make windows-preflight" in text


def test_existing_macos_make_contracts_remain_present() -> None:
    text = MAKEFILE.read_text(encoding="utf-8")

    assert "install: systap speech rhodopsin doggies install-hooks" in text
    assert "systap:\n\tcd $(SYSTAP_DIR) && swift build -c release" in text
    assert 'speech:\n\t@if [ "$$(sw_vers -productVersion' in text


@pytest.mark.skipif(shutil.which("pwsh") is None, reason="pwsh is unavailable")
@pytest.mark.parametrize(
    "script",
    [PREFLIGHT, SYSTAP, SHIM, INSTALL, DESKTOP_PREPARE, DESKTOP_CHECK, DESKTOP_RUN],
)
def test_windows_powershell_scripts_parse(script: Path) -> None:
    command = (
        "$errors=$null; "
        f"[System.Management.Automation.Language.Parser]::ParseFile('{script}', "
        "[ref]$null, [ref]$errors) | Out-Null; "
        "if ($errors.Count -gt 0) { $errors | ForEach-Object { Write-Error $_ }; exit 1 }"
    )
    subprocess.run(
        ["pwsh", "-NoProfile", "-NonInteractive", "-Command", command],
        check=True,
        cwd=REPO_ROOT,
    )


@pytest.mark.skipif(shutil.which("pwsh") is None, reason="pwsh is unavailable")
@pytest.mark.parametrize(
    ("action", "preset", "expected"),
    [
        ("Dev", "", "LOCAL/doggies-dev/target"),  # Issue #580 AC-1・AC-2: 短い共有の出力先
        ("Dev", "D:/mine", "D:/mine"),  # AC-4: 設定済みの出力先は変えない
        ("Build", "", ""),  # AC-3: release は既定の出力先のまま
    ],
)
def test_windows_desktop_dev_builds_outside_the_worktree(
    tmp_path: Path, action: str, preset: str, expected: str
) -> None:
    """Issue #580: 開発起動だけが、ビルド出力先をワークツリーの外の短い場所にし、その場所を表示する。"""
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copyfile(DESKTOP_RUN, scripts / DESKTOP_RUN.name)
    (tmp_path / "desktop").mkdir()
    # 本物のスクリプトを、偽の npm・git・uv で動かす。main checkout の経路（git が .git を返す）を通す。
    launch = rf"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Set-Variable -Name IsWindows -Value $true -Scope Local -Force
function npm.cmd {{ Write-Output "npm $($args -join ' ') target=[$env:CARGO_TARGET_DIR]"; $global:LASTEXITCODE = 0 }}
function git {{ Write-Output ".git"; $global:LASTEXITCODE = 0 }}
function uv {{ Write-Output "uv target=[$env:CARGO_TARGET_DIR]"; $global:LASTEXITCODE = 0 }}
& ./scripts/desktop-windows.ps1 -Action {action} 6>&1
exit $LASTEXITCODE
"""
    done = subprocess.run(
        ["pwsh", "-NoProfile", "-NonInteractive", "-Command", launch],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=tmp_path,
        env={**os.environ, "LOCALAPPDATA": "LOCAL", "CARGO_TARGET_DIR": preset},
    )
    out = done.stdout.replace("\\", "/")
    last = "uv" if action == "Dev" else "npm run tauri build"
    assert f"{last} target=[{expected}]" in out
    assert (f"desktop-dev: ビルド出力先: {expected}" in out) == (action == "Dev")  # AC-5


@pytest.mark.skipif(shutil.which("pwsh") is None, reason="pwsh is unavailable")
def test_windows_systap_refreshes_only_when_needed(tmp_path: Path) -> None:
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copyfile(SYSTAP, scripts / SYSTAP.name)
    (scripts / PREFLIGHT.name).write_text('param($Scope)\nWrite-Output "test preflight"\n')
    crate = tmp_path / "rust" / "doggies-systap"
    (crate / "src").mkdir(parents=True)
    for name in ("Cargo.toml", "Cargo.lock"):
        (crate / name).touch()
    source = crate / "src" / "main.rs"
    source.write_text("first", encoding="utf-8")
    exe = tmp_path / "vendor" / "doggies-systap" / "doggies-systap.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"old build")

    # Exercise the production script with a fake compiler and preflight. On macOS
    # and Linux, override only the platform guard in the test process.
    launch = r"""
Set-Variable -Name IsWindows -Value $true -Scope Local -Force
function cargo {
    $crate = Join-Path $PWD "rust/doggies-systap"
    $out = Join-Path $crate "target/release"
    $built = Join-Path $out "doggies-systap.exe"
    if ($args[0] -eq "clean") {
        Write-Output "test cargo clean"
        Remove-Item -LiteralPath $built
        $global:LASTEXITCODE = 0
        return
    }
    Write-Output "test cargo build"
    if ($env:SYSTAP_TEST_FAIL -eq "yes") {
        $global:LASTEXITCODE = 1
        return
    }
    New-Item -ItemType Directory -Force -Path $out | Out-Null
    if (-not (Test-Path -LiteralPath $built)) {
        Copy-Item -LiteralPath (Join-Path $crate "src/main.rs") -Destination $built
    }
    $global:LASTEXITCODE = 0
}
& ./scripts/systap-windows.ps1 -IfStale
exit $LASTEXITCODE
"""

    def run_helper(*, fail: bool = False) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["pwsh", "-NoProfile", "-NonInteractive", "-Command", launch],
            check=not fail,
            capture_output=True,
            text=True,
            cwd=tmp_path,
            env={**os.environ, "SYSTAP_TEST_FAIL": "yes" if fail else "no"},
        )

    assert "test cargo build" in run_helper().stdout
    assert exe.read_bytes() == b"first"
    installed_at = exe.stat().st_mtime_ns
    rerun = run_helper()
    assert "up to date" in rerun.stdout
    assert "test preflight" not in rerun.stdout
    assert "test cargo build" not in rerun.stdout
    assert exe.stat().st_mtime_ns == installed_at

    source_times = source.stat()
    source.write_text("other branch", encoding="utf-8")
    os.utime(source, ns=(source_times.st_atime_ns, source_times.st_mtime_ns))
    failure = run_helper(fail=True)
    assert failure.returncode != 0
    assert "test cargo clean" in failure.stdout
    assert "cargo build failed" in failure.stderr
    assert exe.read_bytes() == b"first"
    assert "test cargo build" in run_helper().stdout
    assert exe.read_bytes() == b"other branch"

    exe.unlink()
    assert "test cargo build" in run_helper().stdout
    assert exe.read_bytes() == b"other branch"
