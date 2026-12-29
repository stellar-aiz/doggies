[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [ValidateSet("Dev", "Build", "BuildFat")]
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

    # fat: 本体と依存パック（文字起こしのモデル）を 1 つのインストーラに固めた、配布者が顧客ごとに配る配布物。
    # 起動時に利用の許諾（activation key file）を求める。SBOM・同梱 core・画面が同じ申告（DOGGIES_BUILD_KIND）で
    # 揃うよう、同梱 core もここで作り直す。
    if ($Action -eq "BuildFat") {
        $previousBuildKind = $env:DOGGIES_BUILD_KIND
        try {
            $env:DOGGIES_BUILD_KIND = "fat"
            # 利用の許諾を確かめる公開鍵は、配布者が env で渡す（ソースには置かない）。無ければ、同梱 core を作る
            # ところ（scripts/gen_build_info.py）で落ちる。先に確かめて、長いビルドの前に止める。
            if (-not $env:DOGGIES_ACTIVATION_PUBLIC_KEY) {
                throw "fat のビルドには DOGGIES_ACTIVATION_PUBLIC_KEY（P-256 の公開鍵の PEM）が要ります。"
            }
            Invoke-Checked "make" @("-C", $repoRoot, "desktop-prepare-windows")
            # 既存パックの再利用時も配布前に全モデルの版・内容と余分なファイルを検査する。
            $pack = Join-Path $desktopDir "src-tauri\binaries\deps-pack"
            if (-not (Test-Path -LiteralPath (Join-Path $pack "models") -PathType Container)) {
                Invoke-Checked "uv" @("run", "--project", $repoRoot, "python", (Join-Path $repoRoot "scripts/build_deps_pack.py"), "--out", $pack)
            }
            Invoke-Checked "uv" @("run", "--project", $repoRoot, "python", (Join-Path $repoRoot "scripts/build_deps_pack.py"), "--out", $pack, "--verify")
            Invoke-Checked "npm.cmd" @("run", "tauri", "build", "--", "--config", "src-tauri/tauri.fat.conf.json")
        } finally {
            $env:DOGGIES_BUILD_KIND = $previousBuildKind
        }
        exit 0
    }

    # 開発起動のビルド出力先は、ワークツリーの外の短い場所に置き、全ワークツリーで共有する（Issue #580）。
    # 深いワークツリーでは link.exe が 260 文字を超えるパスを開けず LNK1104 で止まる。共有するので、新しい
    # ワークツリーでも依存のビルドをやり直さない。設定済みの CARGO_TARGET_DIR は変えない。release は既定のまま。
    if (-not $env:CARGO_TARGET_DIR) {
        $env:CARGO_TARGET_DIR = Join-Path $env:LOCALAPPDATA "doggies-dev\target"
    }
    Write-Host "desktop-dev: ビルド出力先: $env:CARGO_TARGET_DIR"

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
