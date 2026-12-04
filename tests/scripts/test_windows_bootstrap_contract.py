"""Static contract tests for the Windows developer bootstrap entry points."""

from __future__ import annotations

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
    assert "systap-windows:" in text
    assert "-File $(WINDOWS_PREFLIGHT_SCRIPT) -Scope Systap" in text
    assert "-File $(WINDOWS_PREFLIGHT_SCRIPT)" in text
    assert "-File $(WINDOWS_SYSTAP_SCRIPT)" in text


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

    assert '"rust\\doggies-systap\\Cargo.toml"' in text
    assert "cargo build --release --manifest-path" in text
    assert '"rust\\doggies-systap\\target\\release\\doggies-systap.exe"' in text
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

    assert '"sync", "--locked", "--extra", "browser", "--extra", "faster-whisper", "--extra", "dev"' in text
    assert '"export", "--locked", "--extra", "browser", "--extra", "faster-whisper"' in text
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
    """README が macOS / Windows の開発経路を分けて案内し、desktop の手順書が Windows の 3 段を持つ。"""
    readme = README.read_text(encoding="utf-8")
    desktop = DESKTOP_APP.read_text(encoding="utf-8")

    assert "make install            # macOS" in readme
    assert "make install-windows    # Windows" in readme
    assert "[Windows 向け環境構築手順](docs/windows_development_setup.md)" in readme
    # macOS 版の手順書（#2117）。README の OS 分岐は片側だけ在ると案内として壊れるので、
    # 両方をこの 1 つのテストが持つ。手順書の中身は test_macos_bootstrap_contract が見る。
    assert "[macOS 向け環境構築手順](docs/macos_development_setup.md)" in readme
    assert "Swift + ScreenCaptureKit" in readme
    assert "Rust + WASAPI" in readme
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
