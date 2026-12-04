[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [ValidateSet("Dev", "Build")]
    [string]$Action
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if (-not $IsWindows) {
    Write-Error "desktop-windows: Windows専用scriptです。"
    exit 1
}

$repoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$desktopDir = Join-Path $repoRoot "desktop"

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

# 開発起動は外側の観測（scripts/desktop-dev-observe.py）を通す（#2880）。native・Tauri・Vite の終わり方を
# 実際に wait した結果として desktop の applog に残し、doctor が突然の終了を説明できるようにする。
function Invoke-ObservedDev {
    param([string[]]$ExtraArgs = @())

    $observer = Join-Path $repoRoot "scripts/desktop-dev-observe.py"
    Invoke-Checked "uv" (@("run", "--project", $repoRoot, "python", $observer, "launch") + $ExtraArgs)
}

Push-Location $desktopDir
try {
    Invoke-Checked "npm.cmd" @("install")
    if ($Action -eq "Build") {
        Invoke-Checked "npm.cmd" @("run", "tauri", "build")
        exit 0
    }

    $commonGitDir = (& git -C $repoRoot rev-parse --git-common-dir | Out-String).Trim()
    if ($LASTEXITCODE -ne 0) {
        throw "git worktree状態を確認できませんでした。"
    }
    if ($commonGitDir -eq ".git") {
        Invoke-ObservedDev
        exit 0
    }

    $topLevel = (& git -C $repoRoot rev-parse --show-toplevel | Out-String).Trim()
    $id = Split-Path -Leaf $topLevel
    $gitExecPath = (& git --exec-path | Out-String).Trim()
    $bash = [System.IO.Path]::GetFullPath((Join-Path $gitExecPath "..\..\..\bin\bash.exe"))
    if (-not (Test-Path -LiteralPath $bash -PathType Leaf)) {
        throw "Git Bashが見つかりません。Git for Windowsを修復してください: $bash"
    }
    $provisionJson = (& $bash "../scripts/env-provision" provision $id | Out-String).Trim()
    if ($LASTEXITCODE -ne 0) {
        throw "env-provisionに失敗しました。"
    }
    $provision = $provisionJson | ConvertFrom-Json
    $endpoint = [string]$provision.endpoints.desktop_dev
    $fixtureHome = [string]$provision.fixtures.desktop_home.path
    $port = ([uri]$endpoint).Port
    $config = @{
        build = @{
            devUrl = $endpoint
            beforeDevCommand = "npm run dev -- --port $port --strictPort"
        }
    } | ConvertTo-Json -Compress -Depth 4

    Write-Host "desktop-dev: worktree検知（id=$id）→ $endpoint（fixture HOME: $fixtureHome）"
    $previousFixtureHome = $env:VITE_DOGGIES_FIXTURE_HOME
    try {
        $env:VITE_DOGGIES_FIXTURE_HOME = $fixtureHome
        Invoke-ObservedDev @("--config", $config)
    } finally {
        $env:VITE_DOGGIES_FIXTURE_HOME = $previousFixtureHome
    }
} finally {
    Pop-Location
}
