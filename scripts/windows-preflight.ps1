[CmdletBinding()]
param(
    [ValidateSet("Full", "Systap")]
    [string]$Scope = "Full"
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if (-not $IsWindows) {
    Write-Error "windows-preflight: Windows 11 x64 のローカル開発専用です。"
    exit 1
}

$failures = [System.Collections.Generic.List[string]]::new()

function Add-Failure {
    param(
        [Parameter(Mandatory)]
        [string]$Message
    )

    $failures.Add($Message)
}

$osArchitecture = [System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture
if ($osArchitecture -ne [System.Runtime.InteropServices.Architecture]::X64) {
    Add-Failure "Windows OS architectureはx64が必要です。現在: $osArchitecture"
}

function Test-RequiredCommand {
    param(
        [Parameter(Mandatory)]
        [string]$Name,
        [Parameter(Mandatory)]
        [string]$Remediation
    )

    if ($null -eq (Get-Command $Name -ErrorAction SilentlyContinue)) {
        Add-Failure "$Name が PATH にありません。$Remediation"
        return $false
    }
    return $true
}

$hasPwsh = Test-RequiredCommand "pwsh" "PowerShell 7 以上をインストールしてください。"
$hasCargo = Test-RequiredCommand "cargo" "rustup の公式Windows installerでstable MSVC toolchainをインストールしてください。"
$hasRustc = Test-RequiredCommand "rustc" "rustup の公式Windows installerでstable MSVC toolchainをインストールしてください。"

if ($Scope -eq "Full") {
    $hasGit = Test-RequiredCommand "git" "Git for Windows をインストールし、新しい pwsh で PATH を確認してください。"
    $hasPython = Test-RequiredCommand "python" "Python 3.12 以上をインストールし、python.exe を PATH に追加してください。"
    $hasUv = Test-RequiredCommand "uv" "Astral uv の公式手順で uv をインストールし、新しい pwsh で PATH を確認してください。"
    $hasNode = Test-RequiredCommand "node" "Node.js LTSをインストールし、node.exeをPATHに追加してください。"
    $hasNpm = Test-RequiredCommand "npm" "Node.jsに同梱されるnpmをインストールし、npm.cmdをPATHに追加してください。"
    $hasMake = Test-RequiredCommand "make" "GNU Make 3.81以上をインストールし、make.exeをPATHに追加してください。"
}

if ($hasPwsh -and ($PSVersionTable.PSVersion.Major -lt 7)) {
    Add-Failure "pwsh 7以上が必要です。現在: $($PSVersionTable.PSVersion)"
}

if ($Scope -eq "Full" -and $hasPython) {
    & python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)"
    if ($LASTEXITCODE -ne 0) {
        Add-Failure "Python 3.12以上が必要です。現在: $(& python --version 2>&1)"
    }
}

if ($Scope -eq "Full" -and $hasNode) {
    $nodeVersion = (& node --version 2>&1 | Out-String).Trim()
    if ($LASTEXITCODE -ne 0 -or $nodeVersion -notmatch '^v(?<version>\d+\.\d+\.\d+)$') {
        Add-Failure "Node.jsのversionを確認できませんでした。Node.js 26.13.1以上を使用してください。現在: $nodeVersion"
    } else {
        $nodeRuntimeVersion = [version]$Matches["version"]
        if ($nodeRuntimeVersion -lt [version]'26.13.1') {
            Add-Failure "Node.js 26.13.1以上が必要です。現在: $nodeVersion"
        }
    }
}

if ($Scope -eq "Full" -and $hasMake) {
    $makeVersion = (& make --version 2>&1 | Select-Object -First 1)
    if ($LASTEXITCODE -ne 0 -or $makeVersion -notmatch 'GNU Make (\d+)\.(\d+)') {
        Add-Failure "GNU Makeのversionを確認できませんでした。GNU Make 3.81以上を使用してください。"
    } else {
        $makeMajor = [int]$Matches[1]
        $makeMinor = [int]$Matches[2]
        if ($makeMajor -lt 3 -or ($makeMajor -eq 3 -and $makeMinor -lt 81)) {
            Add-Failure "GNU Make 3.81以上が必要です。現在: $makeVersion"
        }
    }
}

$hasMsvcRustHost = $false
if ($hasRustc) {
    $rustInfo = (& rustc -vV 2>&1 | Out-String)
    if ($LASTEXITCODE -ne 0 -or $rustInfo -notmatch '(?m)^host:\s+x86_64-pc-windows-msvc\s*$') {
        Add-Failure "RustのMSVC Windows hostが必要です。rustupでx86_64-pc-windows-msvc stable toolchainを選択してください。"
    } else {
        $hasMsvcRustHost = $true
    }
}

if ($hasCargo -and $hasMsvcRustHost) {
    $probeDir = Join-Path ([System.IO.Path]::GetTempPath()) ("doggies-msvc-probe-" + [guid]::NewGuid().ToString("N"))
    try {
        New-Item -ItemType Directory -Path $probeDir | Out-Null
        $probeSource = Join-Path $probeDir "main.rs"
        $probeExe = Join-Path $probeDir "main.exe"
        Set-Content -LiteralPath $probeSource -Value "fn main() {}" -Encoding utf8NoBOM
        & rustc $probeSource -o $probeExe
        if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $probeExe -PathType Leaf)) {
            Add-Failure "MSVC native linkに失敗しました。Visual Studio Build ToolsのDesktop development with C++ workloadとWindows 11 SDKを追加してください。"
        }
    } finally {
        if (Test-Path -LiteralPath $probeDir) {
            Remove-Item -Recurse -Force -LiteralPath $probeDir
        }
    }
}

if ($failures.Count -gt 0) {
    Write-Host "windows-preflight: 必要な開発環境が不足しています。" -ForegroundColor Red
    foreach ($failure in $failures) {
        Write-Host "  - $failure" -ForegroundColor Yellow
    }
    Write-Host "自動インストールは行いません。修正後に対象のmake targetを再実行してください。"
    exit 1
}

if ($Scope -eq "Systap") {
    Write-Host "windows-preflight: OK (pwsh, Rust/MSVC)"
} else {
    Write-Host "windows-preflight: OK (git, pwsh, Python, uv, Rust/MSVC, Node.js, npm, GNU Make)"
}
