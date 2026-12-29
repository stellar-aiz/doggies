# 犬タブの反復試験（Windows desktop-dev）

同じ PC で対照 A、変更 B、変更 B、対照 A の順に実行する。1・2 と 3・4 が比較の組。
各回でアプリと WebView2 プロファイルを新しくする。画面サイズと前景を保ち、並行操作しない。
19 時間の連続稼働を再現する試験ではない。

## 準備

各版の worktree で Git Bash から実行する。id は worktree のディレクトリ名。
provision が ready で、chat_surface があることを確認する。出力先は実案件と分離する。

```bash
scripts/env-provision provision "$(basename "$PWD")" > perf-env.json
```

PowerShell で worktree のルートから次を実行する。配布版は使わない。
既存の desktop 開発環境、Rust、Node、uv が必要。識別子は普段のアプリと分ける。
同じビルド条件で比較し、フロントエンドのみの比較では同一 debug バイナリも利用できる。

```powershell
$e = Get-Content perf-env.json -Raw | ConvertFrom-Json
if (!$e.ready -or !$e.fixtures.chat_surface) { throw 'fixture unavailable' }
$env:VITE_DOGGIES_FIXTURE_HOME = $e.fixtures.desktop_home.path
$env:VITE_DOGGIES_REPO_ROOT = (Get-Location).Path
$url = [uri]$e.endpoints.desktop_dev
$id = 'com.stellar-aiz.tab-perf'
Set-Location desktop
npm ci
Set-Location src-tauri
$config = Get-Content tauri.local-dev.conf.json -Raw | ConvertFrom-Json -AsHashtable
$config.identifier = $id
$config.build = @{devUrl=$e.endpoints.desktop_dev}
$env:TAURI_CONFIG = $config | ConvertTo-Json -Depth 8 -Compress
cargo build
Set-Location ..
node node_modules/vite/bin/vite.js --port $url.Port --strictPort
```

## 実行と判定

別の PowerShell で対象版のルートから実行する。9649 は空いている専用ポートに置き換える。
各試行の終了後にアプリを閉じ、次の試行では以下を再実行する。

```powershell
$env:WEBVIEW2_USER_DATA_FOLDER = Join-Path $env:TEMP ("tab-perf-" + [guid]::NewGuid())
$env:WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS = "--remote-debugging-port=9649"
# make desktop-dev のビルド出力先（起動時に「desktop-dev: ビルド出力先:」と表示される。Issue #580）
$target = if ($env:CARGO_TARGET_DIR) { $env:CARGO_TARGET_DIR } else { Join-Path $env:LOCALAPPDATA "doggies-dev\target" }
$app = Start-Process (Join-Path $target "debug\doggies-desktop.exe") -PassThru
$app.Id
git rev-parse HEAD
```

以下は Playwright で操作を再現するための仕様。実行用スクリプトは同梱しない。

1. Playwright の `connect_over_cdp` で `http://127.0.0.1:9649` に接続し、provision が返した desktop_dev の画面を前面に出す。
2. 操作前と撮影の都度、表示全案件の名前とパスを fixture HOME の `.doggies/config/projects.json` と照合する。全パスの実体が同 HOME 内にあることを確認できない場合や一覧が一致しない場合は、撮影せず `BLOCKED[ENV]` で停止する。
3. chat-scroll-0 の Husky で「Scroll conversation 1」を開き、3ターン目の末尾まで読み込まれたことを確認する。ここまでの操作ログは除外する。
4. Shepherd → Doberman → Husky → Doberman → Shepherd → Husky の順にタブをクリックする。毎回 requestAnimationFrame を2回待ち、さらに100 ms後に対象タブの aria-selected が true であることを確認する。準備は2周、続けて6周ずつ8区間を測る。
5. 準備後と各区間末に CDP の `HeapProfiler.collectGarbage` を実行する。`Runtime.getHeapUsage` の usedSize、`Memory.getDOMCounters` の nodes と jsEventListeners、`performance.getEntriesByType('measure').length`、アプリ配下の WebView2 描画プロセスの Private Bytes を記録する。
6. 終了画面を保存する。記録には試行順、版、アプリと描画プロセスの PID、区間、操作番号、方向、所要時間を残す。実案件の本文やパスは出力しない。

## ログ照合と集計

`%LOCALAPPDATA%\com.stellar-aiz.tab-perf\logs` の doggies-desktop_*.log を時刻順に読み、最後に doggies-desktop.log を読む。
対象 PID と同じ起動インスタンスの `desktop_lifecycle` の `agent_tab` だけを抽出する。
Shepherd、Doberman、Husky は順に meeting、plan、work に対応する。
準備を含む300回の from と to を操作列と照合し、欠測・重複・順序違い、選択失敗、プロセス特定不能なら試行を無効にする。

準備12回を除く288回の duration_ms から、全体と方向別の中央値、p95（昇順274番目）、
最初と最後の各72回の中央値と後者÷前者を求める。Private Bytes は最終値から準備後の値を引く。
各組の比較と速度目標は #495 を参照する。
