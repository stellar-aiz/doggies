[CmdletBinding()]
param()

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if (-not $IsWindows) {
    Write-Error "desktop-prepare-windows: Windows 11 x64 のローカル開発専用です。"
    exit 1
}

$repoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$distTree = Join-Path $repoRoot "dist\doggies"
$distCore = Join-Path $distTree "doggies.exe"
$distInternal = Join-Path $distTree "_internal"
$destinationParent = Join-Path $repoRoot "desktop\src-tauri\binaries"
$destination = Join-Path $destinationParent "doggies"
$smokeScript = Join-Path $repoRoot "build\smoke_systap.py"
$buildEnvironment = Join-Path $repoRoot "build\.venv-windows"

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

function Assert-ChildPath {
    param(
        [Parameter(Mandatory)]
        [string]$Candidate,
        [Parameter(Mandatory)]
        [string]$Parent
    )

    $candidateFull = [System.IO.Path]::GetFullPath($Candidate)
    $parentFull = [System.IO.Path]::GetFullPath($Parent).TrimEnd('\') + '\'
    if (-not $candidateFull.StartsWith($parentFull, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "安全な配置範囲外です: $candidateFull (parent: $parentFull)"
    }
}

$previousProjectEnvironment = $env:UV_PROJECT_ENVIRONMENT
$env:UV_PROJECT_ENVIRONMENT = $buildEnvironment
Push-Location $repoRoot
try {
    Invoke-Checked "uv" @("sync", "--locked", "--extra", "build")
    Invoke-Checked "uv" @("run", "--no-sync", "python", "scripts/report_python_environment.py", "--extras", "build")
    Invoke-Checked "uv" @(
        "run", "--no-sync", "python", "-c",
        "import importlib.util as u; assert u.find_spec('playwright') is None; assert u.find_spec('faster_whisper') is None"
    )

    # PyInstallerは既存onedirへの上書きを拒否する。生成物に限定して消し、同じ入口を再実行可能にする。
    Assert-ChildPath $distTree (Join-Path $repoRoot "dist")
    if (Test-Path -LiteralPath $distTree) {
        Remove-Item -LiteralPath $distTree -Recurse -Force
    }
    Invoke-Checked "uv" @(
        "run", "--no-sync", "pyinstaller", "--distpath", "dist", "--workpath", "build",
        "scripts/doggies-desktop.spec"
    )

    Invoke-Checked "uv" @("run", "--no-sync", "python", "scripts/report_python_environment.py", "--extras", "build", "--sbom", "build/sbom.cdx.json")

    if (-not (Test-Path -LiteralPath $distCore -PathType Leaf)) {
        throw "PyInstaller coreが見つかりません: $distCore"
    }
    if (-not (Test-Path -LiteralPath $distInternal -PathType Container)) {
        throw "PyInstaller _internal treeが見つかりません: $distInternal"
    }

    Invoke-Checked $distCore @("--help")
    Invoke-Checked $distCore @("--version")

    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $smokeScript) | Out-Null
    Set-Content -LiteralPath $smokeScript -Encoding utf8NoBOM -Value @'
from doggies.models.whisper import systap_binary_path

path = systap_binary_path()
assert path.is_file(), f"bundled doggies-systap missing: {path}"
print("bundled doggies-systap:", path)
'@
    try {
        Invoke-Checked $distCore @("tool", "exec", "--python", $smokeScript)
    } finally {
        if (Test-Path -LiteralPath $smokeScript) {
            Remove-Item -LiteralPath $smokeScript -Force
        }
    }

    New-Item -ItemType Directory -Force -Path $destinationParent | Out-Null
    $stage = Join-Path $destinationParent (".doggies.stage-" + [guid]::NewGuid().ToString("N"))
    $backup = Join-Path $destinationParent (".doggies.backup-" + [guid]::NewGuid().ToString("N"))
    Assert-ChildPath $stage $destinationParent
    Assert-ChildPath $backup $destinationParent
    Assert-ChildPath $destination $destinationParent

    try {
        Copy-Item -LiteralPath $distTree -Destination $stage -Recurse
        if (-not (Test-Path -LiteralPath (Join-Path $stage "doggies.exe") -PathType Leaf) -or
            -not (Test-Path -LiteralPath (Join-Path $stage "_internal") -PathType Container)) {
            throw "stagingしたonedirツリーの検証に失敗しました: $stage"
        }

        $hadDestination = Test-Path -LiteralPath $destination
        try {
            if ($hadDestination) {
                Move-Item -LiteralPath $destination -Destination $backup
            }
            Move-Item -LiteralPath $stage -Destination $destination
        } catch {
            if (-not (Test-Path -LiteralPath $destination) -and (Test-Path -LiteralPath $backup)) {
                Move-Item -LiteralPath $backup -Destination $destination
            }
            throw
        }
        if (-not (Test-Path -LiteralPath (Join-Path $destination "doggies.exe") -PathType Leaf) -or
            -not (Test-Path -LiteralPath (Join-Path $destination "_internal") -PathType Container)) {
            Move-Item -LiteralPath $destination -Destination $stage
            if (Test-Path -LiteralPath $backup) {
                Move-Item -LiteralPath $backup -Destination $destination
            }
            throw "置換後のonedirツリー検証に失敗したため、旧treeへ復元しました。"
        }
        if (Test-Path -LiteralPath $backup) {
            Remove-Item -LiteralPath $backup -Recurse -Force
        }
    } finally {
        if (Test-Path -LiteralPath $stage) {
            Remove-Item -LiteralPath $stage -Recurse -Force
        }
    }
} finally {
    Pop-Location
    $env:UV_PROJECT_ENVIRONMENT = $previousProjectEnvironment
}

Write-Host "desktop-prepare-windows: ready: $destination"
