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

別の PowerShell で対象版のルートから実行する。スクリプトは全試行で同じものを使う。
下の版名と順番を各回更新し、空いている専用デバッグポートを指定する。
結果は新しい一連の試験ごとに空の専用ディレクトリへ保存する。

```powershell
$version = git rev-parse HEAD
uv run --isolated --no-project --with playwright --with psutil python scripts/desktop_tab_perf.py perf-env.json $version 1 "$env:TEMP/tab-perf-run1" --port 9649 --identifier com.stellar-aiz.tab-perf
```

chat-scroll-0 の Husky「Scroll conversation 1」から Shepherd → Doberman → Husky →
Doberman → Shepherd → Husky を繰り返す。ログ上は順に meeting、plan、work が各犬に対応する。
毎回 2 フレームと 100 ms 待ち選択を確認する。準備 12 回後と各 36 回の区間末に GC を行い、
JS ヒープ、DOM ノード、リスナー、PerformanceMeasure の件数、描画プロセスの Private Bytes を記録する。

順番ごとの PNG と JSON を確認する。samples[0] が準備後、以降は区間 1〜8。
rows は準備を除く 288 操作。summary は全体・方向別中央値、p95（昇順 274 番目）、
最初と最後の 72 回の中央値と後者÷前者、最終と準備後の Private Bytes の差。
欠測・重複・順序違い、プロセス特定不能は無効。画面照合に失敗したら撮影せず停止する。
無効なら原因を解消して新規起動から再試行する。速度とメモリの合否は #495 で判定する。
