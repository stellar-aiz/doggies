[CmdletBinding()]
param()

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if (-not $IsWindows) {
    Write-Error "systap-windows: Windows専用です。"
    exit 1
}

$repoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$manifest = Join-Path $repoRoot "rust\doggies-systap\Cargo.toml"
$builtBinary = Join-Path $repoRoot "rust\doggies-systap\target\release\doggies-systap.exe"
$vendorDir = Join-Path $repoRoot "vendor\doggies-systap"
$vendorBinary = Join-Path $vendorDir "doggies-systap.exe"

if (-not (Test-Path -LiteralPath $manifest -PathType Leaf)) {
    Write-Error "systap-windows: Cargo manifestが見つかりません: $manifest"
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

Write-Host "systap-windows: ready: $vendorBinary"
