[CmdletBinding()]
param()

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if (-not $IsWindows) {
    Write-Error "desktop-sidecar-check: Windows専用scriptです。"
    exit 1
}

$repoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$tree = Join-Path $repoRoot "desktop\src-tauri\binaries\doggies"
$core = Join-Path $tree "doggies.exe"
$internal = Join-Path $tree "_internal"

if (-not (Test-Path -LiteralPath $core -PathType Leaf) -or
    -not (Test-Path -LiteralPath $internal -PathType Container)) {
    Write-Error @"
desktop-sidecar-check: 同梱doggies core（onedirツリー）が見つかりません: $tree
  対処: make desktop-prepare-windows
"@
    exit 1
}

Write-Host "desktop-sidecar-check: OK: $tree"
