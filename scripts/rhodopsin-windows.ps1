[CmdletBinding()]
param()

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if (-not $IsWindows) {
    Write-Error "rhodopsin-windows: Windows専用です。"
    exit 1
}

# #2900: 同梱 rhodopsin（PPTX → PNG）の Windows ビルド。systap-windows.ps1 と同じく cargo で作り、
# CI と同じ置き場 vendor\rhodopsin\ へ写す（PyInstaller が同梱し、services/husky_office が shim で檻へ注入する）。
$repoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$manifest = Join-Path $repoRoot "rust\doggies-rhodopsin\Cargo.toml"
$builtBinary = Join-Path $repoRoot "rust\doggies-rhodopsin\target\release\rhodopsin.exe"
$vendorDir = Join-Path $repoRoot "vendor\rhodopsin"
$vendorBinary = Join-Path $vendorDir "rhodopsin.exe"

if (-not (Test-Path -LiteralPath $manifest -PathType Leaf)) {
    Write-Error "rhodopsin-windows: Cargo manifestが見つかりません: $manifest"
    exit 1
}

Push-Location $repoRoot
try {
    & cargo build --release --locked --manifest-path $manifest
    if ($LASTEXITCODE -ne 0) {
        throw "cargo build failed with exit code $LASTEXITCODE"
    }
} finally {
    Pop-Location
}

if (-not (Test-Path -LiteralPath $builtBinary -PathType Leaf)) {
    Write-Error "rhodopsin-windows: build後の実行ファイルが見つかりません: $builtBinary"
    exit 1
}

New-Item -ItemType Directory -Force -Path $vendorDir | Out-Null
Copy-Item -Force -LiteralPath $builtBinary -Destination $vendorBinary
& $vendorBinary --version
if ($LASTEXITCODE -ne 0) {
    throw "rhodopsin --version failed with exit code $LASTEXITCODE"
}

Write-Host "rhodopsin-windows: ready (再実行可能): $vendorBinary"
