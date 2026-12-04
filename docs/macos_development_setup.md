---
kind: guide
---

# macOS 向け環境構築手順

本書は、macOS のローカル checkout で doggies 自体を開発し、`make install` / `make lint` / `pytest` を実行する開発者向けの手順である。配布版 desktop アプリの利用者には不要で、そちらは [Desktop App](desktop-app.md) を読む。Windows 版は [Windows 向け環境構築手順](windows_development_setup.md)。

`make install` は、ここに挙げる OS レベルの開発ツールをインストールしない。音声 sidecar（Swift）のビルド、Python 依存の同期、git hooks の設置、資料化ツールの取得までを行う。以下のインストールコマンドは、内容を確認したユーザーが明示的に実行する。

## 1. 必要なツール

| ツール | 要件 | 用途 |
|---|---|---|
| macOS | 14.2 以上 | shepherd の ScreenCaptureKit 音声取得 |
| Xcode Command Line Tools | `swift` / `clang` が PATH から実行可能 | 音声 sidecar（Swift + ScreenCaptureKit）のビルド |
| Homebrew | 現行安定版 | 以下の OS ツールの取得 |
| Python | 3.12 以上 | doggies CLI |
| uv | 現行安定版 | Python 依存関係・tool 環境の管理 |
| Claude Code CLI | 現行安定版 | 犬の実行系 |
| whisper.cpp | `whisper-cli` が PATH から実行可能 | shepherd の文字起こしでは使わない（会議後は #3176、会議中は #3185 で外した。前提から外すのは依存の整理と一緒に行う） |

macOS 26 以上では `make install` が Apple の Speech フレームワークを使う sidecar（`swift/doggies-speech`）も併せてビルドする。26 未満では自動で skip されるので、前提として追加で入れるものは無い。

## 2. Xcode Command Line Tools

```sh
xcode-select --install
```

既に入っていれば `xcode-select -p` がパスを返す。Swift の sidecar（`swift/doggies-systap`）は `make install` がここでビルドするので、CLT が無いと `make install` は最初の target で止まる。

## 3. Homebrew

```sh
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
```

会社管理 PC では、インストールや管理者権限の利用に組織の承認が必要な場合がある。Homebrew を使えない環境では、以下の各ツールを公式配布物から個別に導入する。doggies はどうやって揃ったかを問わず、`is_ready()`（実行可能なものが探索点に在るか）だけを見る。

## 4. Python 3.12 以上と uv

```sh
brew install python@3.12 uv
```

uv は [公式インストーラ](https://docs.astral.sh/uv/getting-started/installation/) からも入る。

## 5. Claude Code CLI

```sh
npm install -g @anthropic-ai/claude-code
```

## 6. whisper.cpp（旧認識経路の保守用）

現行の Shepherd の会議中・会議後の文字起こしには使わない。
旧 systap の whisper backend を直接点検するときの導入手順を残す。

```sh
brew install whisper-cpp
```

モデル本体（GGML）は brew では入らない。初回の `doggies shepherd listen` / `join` 実行時、または `doggies shepherd setup` が取得する。

## 7. 環境構築

```sh
git clone https://github.com/stellar-aiz/doggies.git && cd doggies
make install
```

`make install` が行うのは、音声 sidecar のビルド、資料化の画像化に使う rhodopsin のビルド、`uv sync`、`uv tool install`、git hooks（pre-commit / pre-push）の設置である。**OS の設定は一切書き換えない。**

## 8. テストを回す

```sh
uv run pytest tests/
```

テストは既定で並列実行される（`pyproject.toml` の `addopts` が `-n auto --dist loadfile`）。10 コアの端末での実測で、全体スイートは直列 85 秒に対して 24 秒である。

同一ファイルのテストは必ず同一 worker に割り当てられる（`--dist loadfile`）。プロセス単位でしか存在できない外部資源（単一インスタンスしか持てない GUI ツール、固定パスの IPC、OS のグローバル状態）を掴むテストを書くときは、それらを 1 ファイルにまとめれば同時実行されない。

**逆に、ファイルをまたぐ直列化はされない。** 別々のファイルに置いた 2 つのテストが同じ資源を掴めば、`tests/services/confinement/` をまとめて回したときに同時に走る。ファイルを分けたい場合は、分散方式に頼らず資源そのものにプロセス間ロックを張ること。

単一ファイルだけを回すときは、worker の起動ぶん `-n0` の方が速い（実測 0.84 秒 → 0.19 秒）。

**対話デバッグのときは `-n0` を付けて直列に戻す。** 並列実行中は `-s` も `pdb` も効かない。

```sh
uv run pytest tests/services/test_husky_office.py -n0 -s
```

push 時には `scripts/pre-push.sh` が `make lint` を回す。全体スイート（coverage 閾値 60%）は CI で実行する。手元で先に確かめたいときは `make lint` を直接叩く。

## 9. 任意: desktop アプリと Zoom 自動参加

desktop（`./desktop/`、Tauri v2）を開発する場合は Node.js と Rust を追加で入れる。desktop 開発に関わらない場合は不要である。

```sh
brew install node rust
make desktop-dev
```

`make desktop-dev` は開発バイナリを `desktop/src-tauri/target/debug/doggies-dev.app` という薄い .app 殻（Info.plist と、バイナリ・アイコンのコピーに ad-hoc 署名を当てたもの）の中から起動する（#2547）。cargo のリンカが付ける署名の識別子は `doggies_desktop-<hash>` で bundle の識別子と食い違い、その状態では OS が通知の許可要求をダイアログなしで未決定のまま返すため、殻の識別子で署名し直す。macOS はこの殻を bundle identifier `com.stellar-aiz.doggies.dev.<checkout のフォルダ名>`（英数字とハイフン以外は `-` に置き換える）、表示名 `doggies (DEV)` のアプリとして扱うので、OS の通知・マイクの許可と WebView の保存領域（`~/Library/WebKit/`）は配布版 `com.stellar-aiz.doggies` とも、他の checkout（worktree）の殻とも別に持つ。本体 checkout も同じで、そのため殻からの初回の通知許可・listen のマイク許可ダイアログは、配布版とは別に checkout ごとにもう一度出る。殻は起動のたびに作り直され、`cargo clean` で消える。配布物には含まれない。

通知のクリックは bundle identifier で宛先が決まるので、identifier を checkout ごとに分けることで、別 worktree の殻が起動して真っ白な画面が出る事象（#2863）を防ぐ。この変更より前に作られた殻は旧 identifier `com.stellar-aiz.doggies.dev` のまま `target/debug/doggies-dev.app` に残り、`dev-*` の配布ビルドも同じ旧 identifier を使う。旧殻が原因の白画面は `cargo clean` で消せる。どの殻で起動したかは `doctor` の `boot` 行の `bundle_id` で読める（旧殻は出さない）。

`shepherd join`（Zoom への自動参加）には Docker Desktop と `make container` でビルドした meeting image が要る。Teams は不要である。

## 10. 関連資料

- 利用者向けの導入・初回起動・認証: [Desktop App](desktop-app.md)
- CLI の設定項目: [CLI 設定](cli-settings.md)
- confinement（読みの隔離）の設計: [Security Architecture](security-architecture.md)
- Windows 版の手順: [Windows 向け環境構築手順](windows_development_setup.md)
