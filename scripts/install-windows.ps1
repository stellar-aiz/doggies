[CmdletBinding()]
param()

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if (-not $IsWindows) {
    Write-Error "install-windows: Windows 11 x64 のローカル開発専用です。"
    exit 1
}

$repoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$vendorSystap = Join-Path $repoRoot "vendor\doggies-systap\doggies-systap.exe"
$smokeScript = $null
$lockedRequirements = $null

function Invoke-Checked {
    param(
        [Parameter(Mandatory)]
        [string]$FilePath,
        [Parameter(Mandatory)]
        [string[]]$ArgumentList
    )

    Write-Host "> $FilePath $($ArgumentList -join ' ')"
    & $FilePath @ArgumentList
    if ($LASTEXITCODE -ne 0) {
        throw "$FilePath failed with exit code $LASTEXITCODE"
    }
}

Push-Location $repoRoot
try {
    Invoke-Checked "uv" @("sync", "--locked", "--extra", "browser", "--extra", "faster-whisper", "--extra", "dev")
    Invoke-Checked "uv" @("run", "--no-sync", "python", "scripts/report_python_environment.py", "--extras", "dev,browser,faster-whisper")

    $lockedRequirements = [System.IO.Path]::GetTempFileName()
    Invoke-Checked "uv" @(
        "export", "--locked", "--extra", "browser", "--extra", "faster-whisper",
        "--no-emit-project", "--no-hashes", "--output-file", $lockedRequirements
    )
    Invoke-Checked "uv" @(
        "tool", "install", ".", "-e", "--force",
        "--with-requirements", $lockedRequirements, "--constraints", $lockedRequirements
    )

    # uv run は直前に同期したproject環境のCLIを使うため、shell再起動やPATH更新を要求しない。
    Invoke-Checked "uv" @("run", "--no-sync", "doggies", "--version")

    if (-not (Test-Path -LiteralPath $vendorSystap -PathType Leaf)) {
        throw "Windows systap sidecarが見つかりません: $vendorSystap"
    }

    $resolvedSystap = (& uv run --no-sync python -c "from doggies.models.whisper import systap_binary_path; p=systap_binary_path(); assert p.is_file(), p; print(p.resolve())" | Out-String).Trim()
    if ($LASTEXITCODE -ne 0) {
        throw "runtimeのsystap_binary_path() smokeに失敗しました。"
    }
    if ([System.IO.Path]::GetFullPath($resolvedSystap) -ne [System.IO.Path]::GetFullPath($vendorSystap)) {
        throw "runtimeがvendor sidecarを解決しませんでした。resolved=$resolvedSystap expected=$vendorSystap"
    }

    # 一時scriptは既存 tool exec --python のscript契約で両runtimeから実行する。
    $smokeScript = Join-Path ([System.IO.Path]::GetTempPath()) "doggies-bootstrap-$([guid]::NewGuid()).py"
    $smokeSource = @'
import importlib.metadata
import json
import sys
from pathlib import Path

import doggies
import pypdfium2
from doggies.paths import resolve_repo_root
from doggies.services.husky_office import shim_launcher_path

repo = Path(sys.argv[1]).resolve()
expected_prefix = Path(sys.argv[2]).resolve()
label = sys.argv[3]
origin = Path(doggies.__file__).resolve()
root = resolve_repo_root().resolve()
launcher = shim_launcher_path()
expected_launcher = repo / "rust/doggies-shim/target/release/doggies-shim.exe"
if root != repo or origin != repo / "src/doggies/__init__.py":
    raise RuntimeError(f"{label}: wrong clone: root={root}, origin={origin}, expected={repo}")
if Path(sys.prefix).resolve() != expected_prefix:
    raise RuntimeError(f"{label}: wrong runtime: prefix={sys.prefix}, expected={expected_prefix}")
if launcher is None or not launcher.is_file() or launcher.resolve() != expected_launcher:
    raise RuntimeError(f"{label}: wrong launcher: {launcher}, expected={expected_launcher}")
print(json.dumps({
    "runtime": label, "sys.executable": sys.executable, "sys.prefix": sys.prefix,
    "doggies_origin": str(origin), "repo_root": str(root), "launcher": str(launcher),
    "pypdfium2_version": importlib.metadata.version("pypdfium2"),
    "pypdfium2_origin": pypdfium2.__file__,
}, ensure_ascii=False))
'@
    Set-Content -LiteralPath $smokeScript -Value $smokeSource -Encoding utf8

    $projectPrefix = (& uv run --no-sync python -c "import sys; print(sys.prefix)" | Out-String).Trim()
    if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($projectPrefix)) {
        throw "project runtimeの環境pathを取得できませんでした。"
    }
    Invoke-Checked "uv" @("run", "--no-sync", "doggies", "tool", "exec", "--python", $smokeScript, $repoRoot, $projectPrefix, "project")

    $toolBinDir = (& uv tool dir --bin | Out-String).Trim()
    if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($toolBinDir)) {
        throw "uv tool bin directoryを取得できませんでした。"
    }
    $toolDoggies = [System.IO.Path]::GetFullPath((Join-Path $toolBinDir "doggies.exe"))
    if (-not (Test-Path -LiteralPath $toolDoggies -PathType Leaf)) {
        throw "tool-installed doggies entrypointが見つかりません: $toolDoggies"
    }
    $toolDir = (& uv tool dir | Out-String).Trim()
    if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($toolDir)) {
        throw "uv tool environment directoryを取得できませんでした。"
    }
    $toolPrefix = Join-Path $toolDir "doggies"
    if ([System.IO.Path]::GetFullPath($toolPrefix) -eq [System.IO.Path]::GetFullPath($projectPrefix)) {
        throw "project runtimeとuv tool runtimeが同じ環境を指しています: $toolPrefix"
    }
    Invoke-Checked (Join-Path $toolPrefix "Scripts\python.exe") @("scripts/report_python_environment.py", "--extras", "browser,faster-whisper", "--requirements", $lockedRequirements)
    Invoke-Checked $toolDoggies @("tool", "exec", "--python", $smokeScript, $repoRoot, $toolPrefix, "tool")
} finally {
    try {
        if ($null -ne $lockedRequirements) {
            Remove-Item -LiteralPath $lockedRequirements -Force -ErrorAction SilentlyContinue
        }
        if ($null -ne $smokeScript -and (Test-Path -LiteralPath $smokeScript -PathType Leaf)) {
            Remove-Item -LiteralPath $smokeScript -Force
        }
    } finally {
        Pop-Location
    }
}

Write-Host "install-windows: ready (再実行可能)"
