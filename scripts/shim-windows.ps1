[CmdletBinding()]
param()

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if (-not $IsWindows) {
    Write-Error "shim-windows: Windows専用です。"
    exit 1
}

$repoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$manifest = Join-Path $repoRoot "rust\doggies-shim\Cargo.toml"
$builtBinary = Join-Path $repoRoot "rust\doggies-shim\target\release\doggies-shim.exe"

if (-not (Test-Path -LiteralPath $manifest -PathType Leaf)) {
    Write-Error "shim-windows: Cargo manifestが見つかりません: $manifest"
    exit 1
}

Push-Location $repoRoot
try {
    & cargo build --release --manifest-path $manifest
    if ($LASTEXITCODE -ne 0) {
        throw "cargo build failed with exit code $LASTEXITCODE"
    }
} finally {
    Pop-Location
}

if (-not (Test-Path -LiteralPath $builtBinary -PathType Leaf)) {
    Write-Error "shim-windows: build後の実行ファイルが見つかりません: $builtBinary"
    exit 1
}

Write-Host "shim-windows: ready (再実行可能): $builtBinary"
