[CmdletBinding()]
param([switch]$IfStale)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if (-not $IsWindows) {
    Write-Error "systap-windows: Windows専用です。"
    exit 1
}

$repoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$crateDir = Join-Path $repoRoot "rust\doggies-systap"
$manifest = Join-Path $crateDir "Cargo.toml"
$builtBinary = Join-Path $crateDir "target\release\doggies-systap.exe"
$vendorDir = Join-Path $repoRoot "vendor\doggies-systap"
$vendorBinary = Join-Path $vendorDir "doggies-systap.exe"
$stamp = Join-Path $vendorDir "build-inputs.txt"

if (-not (Test-Path -LiteralPath $manifest -PathType Leaf)) {
    Write-Error "systap-windows: Cargo manifestが見つかりません: $manifest"
    exit 1
}

function Get-BuildInputs {
    $inputs = Get-Item -LiteralPath $PSCommandPath, $manifest, (Join-Path $crateDir "Cargo.lock")
    $inputs += Get-ChildItem -LiteralPath (Join-Path $crateDir "src") -File -Recurse
    foreach ($dir in @($repoRoot, (Split-Path -Parent $crateDir), $crateDir)) {
        $inputs += Get-Item -LiteralPath @(
            (Join-Path $dir ".cargo\config"),
            (Join-Path $dir ".cargo\config.toml"),
            (Join-Path $dir "rust-toolchain"),
            (Join-Path $dir "rust-toolchain.toml")
        ) -ErrorAction SilentlyContinue
    }
    $entries = foreach ($file in ($inputs | Sort-Object FullName)) {
        $relativePath = [System.IO.Path]::GetRelativePath($repoRoot, $file.FullName)
        "$relativePath $((Get-FileHash -Algorithm SHA256 -LiteralPath $file.FullName).Hash)"
    }
    return $entries -join "`n"
}

$buildInputs = Get-BuildInputs
# 内容で照合し、ブランチ切り替えや exe の入れ替えも検出する。
$isCurrent = $false
if ((Test-Path -LiteralPath $stamp -PathType Leaf) -and
    (Test-Path -LiteralPath $vendorBinary -PathType Leaf)) {
    $installedHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $vendorBinary).Hash
    $isCurrent = [System.IO.File]::ReadAllText($stamp) -ceq "$installedHash`n$buildInputs"
}
if ($IfStale -and $isCurrent) {
    Write-Host "systap-windows: up to date: $vendorBinary"
    exit 0
}

& (Join-Path $PSScriptRoot "windows-preflight.ps1") -Scope Systap
if (-not $?) {
    throw "systap-windows: Windows preflight failed."
}

Push-Location $repoRoot
try {
    if (-not $isCurrent -and (Test-Path -LiteralPath $builtBinary -PathType Leaf)) {
        # Cargo はタイムスタンプに基づき成果物を再利用する。内容で古いと判定した場合はこの crate だけ作り直す。
        & cargo clean --release --manifest-path $manifest --package doggies-systap
        if ($LASTEXITCODE -ne 0) {
            throw "cargo clean failed with exit code $LASTEXITCODE"
        }
    }
    & cargo build --release --manifest-path $manifest
    if ($LASTEXITCODE -ne 0) {
        throw "cargo build failed with exit code $LASTEXITCODE"
    }
} finally {
    Pop-Location
}

if (-not (Test-Path -LiteralPath $builtBinary -PathType Leaf)) {
    Write-Error "systap-windows: build後の実行ファイルが見つかりません: $builtBinary"
    exit 1
}

New-Item -ItemType Directory -Force -Path $vendorDir | Out-Null
Copy-Item -Force -LiteralPath $builtBinary -Destination $vendorBinary

if (-not (Test-Path -LiteralPath $vendorBinary -PathType Leaf)) {
    Write-Error "systap-windows: vendor配置に失敗しました: $vendorBinary"
    exit 1
}

$builtHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $builtBinary).Hash
$vendorHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $vendorBinary).Hash
if ($builtHash -ne $vendorHash) {
    Write-Error "systap-windows: vendor配置後のSHA-256がbuild出力と一致しません。"
    exit 1
}

[System.IO.File]::WriteAllText($stamp, "$vendorHash`n$buildInputs")
Write-Host "systap-windows: ready: $vendorBinary"
