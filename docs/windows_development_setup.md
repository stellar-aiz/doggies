---
kind: guide
---

# Windows向け環境構築手順

本書は、Windows 11 x64 のローカルcheckoutでdoggies自体を開発し、 `make install-windows`、`make desktop-prepare-windows`、`make desktop-dev`を実行する開発者向けの手順である。配布版desktopアプリの利用者には不要である。

OSレベルの前提ツールはユーザーが導入する。以下の前提ツールのインストールコマンドは、内容を確認したユーザーが明示的に実行する。

リポジトリのpreflight、bootstrap、Desktop devは標準ユーザーのPowerShell 7で実行する。terminal全体を管理者起動することを前提にしない。

## 1. 必要なツール

| ツール | 要件 | 用途 |
|---|---|---|
| Windows | Windows 11 x64 | 開発bootstrapの実機Acceptance対象 |
| Git for Windows | PATHから`git`を実行可能 | checkout、worktree判定、開発操作 |
| PowerShell | 7以上、PATHから`pwsh`を実行可能 | Windows固有scriptの実行 |
| Python | 3.12以上、x64 | doggies CLIとPyInstaller onedirの構築 |
| uv | 現行安定版 | Python依存関係・tool環境の管理 |
| Rust | stable `x86_64-pc-windows-msvc` | `cargo`と`rustc`、Rust/WASAPI systapの構築 |
| Node.js / npm | Node.js 26.13.1以上 | desktop frontendとTauri CLI |
| GNU Make | 3.81以上、PATHから`make`を実行可能 | Makefile targetの入口 |
| MSVC Build Tools | Desktop development with C++ | Rust/Tauriのnative link |
| Windows SDK | Windows 11 SDK | Windows APIのheaderとlink library |
| WinGet | 任意 | 以下の前提ツールの導入例で使うpackage manager |

資料化（PPTX）にLibreOfficeは使わない（#2946）。

## 2. WinGet

Windows 11では、MicrosoftのApp Installerに含まれるWinGetを利用できる。以下の前提ツールの導入例に使用する。WinGetを使用する場合は、まず確認する。

```powershell
winget --version
```

見つからない場合は、Microsoft Storeで [App Installer](https://apps.microsoft.com/detail/9nblggh4nns1)を導入する。Storeを利用できない環境では、 [MicrosoftのWinGet導入手順](https://learn.microsoft.com/windows/package-manager/winget/) に従ってGitHub ReleasesのMSIX bundleを取得する。

会社管理PCでは、インストールや管理者権限の利用に組織の承認が必要な場合がある。 WinGetを使えない場合は、各項目の「代替」を利用する。

## 3. Git for Windows

```powershell
winget install --id Git.Git --exact --source winget
```

代替: [Git for Windows公式ダウンロード](https://git-scm.com/install/windows)からx64 installerを取得する。 PortableGitはこの開発bootstrapでは自動取得・必須化しない。

## 4. PowerShell 7

Windows標準搭載のWindows PowerShell 5.1（`powershell.exe`）とPowerShell 7（`pwsh.exe`）は別物である。Windows PowerShell 5.1では、この開発bootstrapのpreflight要件を満たさない。

fresh Windowsでは、Windows PowerShell 5.1またはcmdから次を実行する。

```powershell
winget install --id Microsoft.PowerShell --exact --source winget
```

導入時にはUACによる管理者資格情報の確認が必要になる場合がある。ただし、以後のdoggies developer commandは標準ユーザーのPowerShell 7で実行する。

PATHの変更が現在のterminalへ反映されない場合があるため、導入後はすべてのterminalを閉じる。Start menuからPowerShell 7を起動するか、Windows TerminalでPowerShell 7 profileを明示的に選択して開く。

新しいPowerShell 7内で次を確認する。`Get-Command`はPowerShell内のcommandである。

```powershell
pwsh --version
Get-Command pwsh
```

versionは7以上で、`pwsh.exe`がPATHから実行できる必要がある。`pwsh`が見つからない場合はinstallerの導入状態とPATHを確認し、terminalを開き直す。

代替: WinGetが使えない場合は、[MicrosoftのPowerShell導入手順](https://learn.microsoft.com/powershell/scripting/install/install-powershell-on-windows)からx64のMSIまたはMSIXを取得して導入する。導入後は同じ手順でPowerShell 7を開き直し、versionとPATHを確認する。

## 5. Python 3.12以上

既存CIと同じPython 3.12を導入する例:

```powershell
winget install --id Python.Python.3.12 --exact --source winget --architecture x64
```

代替: [Python.orgのWindows向けリリース一覧](https://www.python.org/downloads/windows/) からPython 3.12以上のWindows installer (64-bit)を取得する。installerでは `Add python.exe to PATH`を有効にする。

Microsoft Storeの実行エイリアスが先に解決される場合は、Windowsの「アプリ実行エイリアス」で不要な`python.exe` aliasを無効にし、新しいPowerShellで `Get-Command python`の結果を確認する。

## 6. uv

WinGetを使う場合:

```powershell
winget install --id astral-sh.uv --exact --source winget
```

Astral公式standalone installerを使う場合:

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

実行前にscriptを確認する場合:

```powershell
powershell -c "irm https://astral.sh/uv/install.ps1 | more"
```

代替: [uv公式インストール手順](https://docs.astral.sh/uv/getting-started/installation/) からGitHub ReleasesのWindows x64 binaryを取得する。

## 7. Node.js 26.13.1 以降の LTS / npm

```powershell
winget install --id OpenJS.NodeJS.LTS --exact --source winget
```

インストール後に `node --version` で 26.13.1 以上を確認する。WinGet の配信が旧版の場合は、[Node.js 26.13.1 公式 Windows x64 installer](https://nodejs.org/dist/v26.13.1/node-v26.13.1-x64.msi) を使用する。`npm`はNode.jsに同梱されるため、別installは不要である。

## 8. Visual Studio Build Tools / Windows SDK

RustのMSVC hostは、Rust toolchainだけではnative linkできない。MSVC x64/x86 build toolsと Windows 11 SDKを含む`Desktop development with C++` workloadを導入する。

管理者PowerShellからWinGetでstable Build Toolsを導入する例:

```powershell
winget install --id Microsoft.VisualStudio.BuildTools --exact --source winget `
  --override "--passive --wait --norestart --add Microsoft.VisualStudio.Workload.VCTools --includeRecommended"
```

`--includeRecommended`により、MSVC x64/x86 build toolsと推奨Windows 11 SDKを含める。組織でversionを固定している場合は、Visual Studio Installerで承認済みversionを選ぶ。

代替: [Visual Studio公式ダウンロード](https://visualstudio.microsoft.com/downloads/)から Build Tools for Visual Studioを取得し、installerで次を選択する。

- `Desktop development with C++`
- MSVC x64/x86 build tools
- Windows 11 SDK

component IDと収録内容は [MicrosoftのBuild Tools component一覧](https://learn.microsoft.com/visualstudio/install/workload-component-id-vs-build-tools) を参照する。

## 9. Rust stable MSVC

Build Toolsを導入した後、Rust公式の`rustup-init.exe`でstable MSVC toolchainを導入する。

```powershell
$rustupInit = Join-Path $env:TEMP 'rustup-init.exe'
Invoke-WebRequest -Uri 'https://win.rustup.rs/x86_64' -OutFile $rustupInit
& $rustupInit -y --default-host x86_64-pc-windows-msvc --default-toolchain stable
```

WinGetを使う場合はrustup導入後にx64 MSVC toolchainを明示する。

```powershell
winget install --id Rustlang.Rustup --exact --source winget
```

新しいPowerShellを開いて実行する。

```powershell
rustup toolchain install stable-x86_64-pc-windows-msvc
rustup default stable-x86_64-pc-windows-msvc
```

代替: [Rust公式インストールページ](https://www.rust-lang.org/tools/install)から64-bitの `rustup-init.exe`をブラウザで取得して実行し、MSVC host toolchainを選ぶ。GNU host toolchain （`x86_64-pc-windows-gnu`）ではなく`x86_64-pc-windows-msvc`が必要である。

## 10. GNU Make

GNUはWindows向けnative installerを配布していないため、WindowsではMSYS2の現行GNU Makeを使う。まずMSYS2を導入する。

```powershell
winget install --id MSYS2.MSYS2 --exact --source winget
```

MSYS2本体だけではGNU Makeが導入されていない場合がある。まず実体を確認する。

```powershell
Test-Path 'C:\msys64\usr\bin\make.exe'
```

`False`の場合は、PowerShellからMSYS2のpackage managerを呼び出してGNU Makeを追加する。

```powershell
& 'C:\msys64\usr\bin\bash.exe' -lc 'pacman -S --needed --noconfirm make'
```

導入後に実体が作成されたことを確認する。

```powershell
Test-Path 'C:\msys64\usr\bin\make.exe'
```

結果は`True`でなければならない。

### Make専用shimを作成する

`C:\msys64\usr\bin`全体をWindowsのPATHへ追加すると、MSVC/Rustが利用するnative toolと同名のMSYS2コマンドを誤って解決する可能性がある。そのため、MSYS2全体ではなく Make専用shimを置くディレクトリだけをユーザーPATHへ追加する。

```powershell
$shimDir = "$env:USERPROFILE\.local\bin"

New-Item -ItemType Directory -Force -Path $shimDir | Out-Null

@'
@echo off
"C:\msys64\usr\bin\make.exe" %*
exit /b %ERRORLEVEL%
'@ | Set-Content `
  -Path "$shimDir\make.cmd" `
  -Encoding ascii

$userPath = [Environment]::GetEnvironmentVariable('Path', 'User')

if (($userPath -split ';') -notcontains $shimDir) {
    [Environment]::SetEnvironmentVariable(
        'Path',
        "$shimDir;$userPath",
        'User'
    )
}
```

代替: [MSYS2公式サイト](https://www.msys2.org/)からx86_64 installerを取得し、既定の `C:\msys64`へ導入してから上記`pacman`とshim設定を行う。MSYS2のGNU Make packageは [MSYS2 package情報](https://packages.msys2.org/packages/make)で確認できる。

WSL内だけに入れた`make`はWindowsのPATHから解決できず、この手順の代替にはならない。

## 11. PowerShellを開き直して確認する

installerやPATH変更は現在のprocessへ反映されない場合がある。すべてのterminalを閉じ、新しいPowerShell 7を開いて確認する。

```powershell
git --version
pwsh --version
python --version
uv --version
cargo --version
rustc --version
rustc -vV
node --version
npm --version
make --version
```

`rustc -vV`の`host`は次でなければならない。

```text
host: x86_64-pc-windows-msvc
```

Make shimとPATH汚染がないことも確認する。

```powershell
Get-Command make
make --version
Get-Command link -ErrorAction SilentlyContinue
```

`Get-Command make`は`$env:USERPROFILE\.local\bin\make.cmd`を指し、`make --version`は GNU Make 3.81以上を表示しなければならない。`Get-Command link`がMSYS2側の `C:\msys64\usr\bin\link.exe`を返す場合は、MSYS2全体がPATHへ追加されていないか見直す。

## 12. doggiesのpreflightと構築

### 前提診断

標準ユーザーのPowerShell 7で、リポジトリルートからpreflightを実行する。

```powershell
make windows-preflight
```

preflightは必要コマンド、Python/GNU Makeのversion、Rust host、MSVC/Windows SDKによる native linkを検査する。失敗した場合は、表示されたremediationに従って不足を解消し、新しいPowerShellで再実行する。preflight自身はwingetやinstallerを実行しない。

次の表示は前提診断の通過を示す。bootstrap完了ではない。

```text
windows-preflight: OK (git, pwsh, Python, uv, Rust/MSVC, Node.js, npm, GNU Make)
```

### Bootstrap

前提診断の成功後にWindows向け開発環境を構築する。

```powershell
make install-windows
```

`make install-windows`は次の処理を行う。

- preflightと、既存scriptによるsystapの構築・`vendor/doggies-systap`への配置・hash照合。
- `doggies-shim.exe`のRust release build。出力は`rust/doggies-shim/target/release/doggies-shim.exe`で、`vendor/doggies-shim`へのcopyは行わない。
- Git hooks（pre-commit / pre-push）の導入（`make install-hooks`、#3046）。
- `uv sync --extra browser --extra dev`によるproject環境の同期と、editableなuv tool環境へのdoggies導入。
- doggiesのversionとsystap解決の確認。project／uv tool両runtimeでdoggies origin、repo root、Python runtime prefix、pypdfium2 import/version、今回のcloneのshim launcher解決を確認する。

`rhodopsin.exe`と`.target`（office shim）はinstall scriptでは生成しない。launcherを利用可能なHuskyのhost起動処理が既存の生成経路で用意する。

OS前提ツール（Git、PowerShell、Python、uv、Node.js/npm、MSVC Build Tools、Windows SDK、Rust、GNU Make、WinGet）は自動導入しない。

Git hooks（pre-commit / pre-push）は`make install-windows`が`make install-hooks`を通じて導入する。macOSと同じく、`scripts/pre-commit.sh` / `scripts/pre-push.sh`を呼ぶ転送スクリプトを置く（symlinkは使わない）。自分で置いたhookが既にある場合は書き換えずに止まるので、別名へ退避してから再実行する。pre-pushはgitleaksを使うので、`winget install gitleaks`で入れておく（[CONTRIBUTING.md](../CONTRIBUTING.md)の「push の前の検査」）。

bootstrap完了はproject／tool両runtime smokeの成功と、最後の次の表示で確認する。

```text
install-windows: ready (再実行可能)
```

再実行時の確認項目として、`make install-windows`をもう一度実行し、両runtime smokeとready表示まで成功することを確認する。この項目は最新scriptのfresh実機での実測PASSを示すものではない。

### Desktopの準備と起動

desktop UIまで準備する場合は、次の順に実行する。

```powershell
make desktop-prepare-windows
make desktop-dev
```

fresh checkoutでは`desktop/src-tauri/binaries/doggies`のonedir sidecarが未生成であることは正常で、先に`make desktop-prepare-windows`が必要である。prepareはDesktop用coreを構築・配置・検査し、devはsidecar確認後にnpm依存を準備してTauri devを起動する。

Windows の `make desktop-dev` は録音ヘルパーも起動前に確認する。ヘルパーが古いか未配置ならビルドして `vendor/doggies-systap` に配置し、最新なら既存の exe を再利用する。更新に失敗した場合は Tauri の起動を中断する。

Windows の `make desktop-dev` は、Rust のビルド出力先を `%LOCALAPPDATA%\doggies-dev\target` に置き、全ワークツリーで共有する（起動時に `desktop-dev: ビルド出力先:` と表示する）。深いワークツリーでは `link.exe` が 260 文字を超えるパスを開けず `LNK1104` で止まるためである。複数のワークツリーで同時にビルドすると、片方が終わるまでもう片方が待つ。別の場所に置くときは、起動前に `CARGO_TARGET_DIR` を設定する。`make desktop-build` の出力先は `desktop/src-tauri/target` のままである。

Viteのdev watcherは`**/src-tauri/target/**`だけを監視対象外にし、WindowsでCargo生成DLLがlockedになっている場合の`EBUSY`を回避する。frontend TSX/CSSやTauri側のRust watcherは除外しない。Desktop起動成功とは別に、frontend HMRとRust source変更時のrebuildを確認する。

### E2Eとconfinementの受入

Windowsの既定confinementは`windows-tool-gate`である。これはtool層の制限であり、OS sandboxではない。通常の既定経路で、次をbootstrap後のE2E確認対象とする。

- HuskyでConsulting SlidesのPPTXを生成し、同梱rhodopsinで全ページを画像にする。
- 描画画像を目視し、文字・図・日本語fontとレイアウトを確認する。
- Desktopのfrontend HMRとRust rebuildを確認する。

fresh Windows標準ユーザーでは、bootstrap readyと、Vite修正後のDesktop起動を確認している。Read拒否による画像目視QAには未解決事項がある。frontend HMR／Rust rebuildも個別の受入は未実施である。

旧方式を選ぶ `DOGGIES_CONFINEMENT` の上書き設定は解除し、既定経路で起動する。
直接ファイルツールの拒否と、シェル・任意コードの実行結果は分けて確認する。
tool-gate は任意コードのファイルアクセスを OS で制限するものではない。

## 13. 関連資料

- Windowsの利用上の注意: [Desktop App](desktop-app.md)（Windows Credential Manager）。システムオーディオは WASAPI loopback で取る。Bluetooth ヘッドセットのマイクを開くと音質が落ちるので、内蔵マイクか有線を使う
- 正式Windows buildに同梱するPortableGitの範囲とlicense: 配布物に同梱した生成物 `THIRD_PARTY_NOTICES.md`（アプリの設定 → 構成 → ライセンス。同梱集合の正本は [`scripts/portable-git-bundle.txt`](../scripts/portable-git-bundle.txt)、申告は [`scripts/portable-git-inventory.json`](../scripts/portable-git-inventory.json)）
