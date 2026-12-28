---
kind: guide
---

# Desktop App（beta）— 導入・認証・ローカル開発

doggies の desktop app（Tauri、macOS / Windows）の利用者向け手順と、開発者向けの起動手順。アプリはバックエンドを持たず、同梱した doggies CLI を subprocess として実行する。層責務は `desktop/src/architecture-contract.test.ts` が機械検査する正本。

## インストール

配布担当者から共有された `.dmg`（macOS）/ `-setup.exe`（Windows）を通常のアプリと同様にインストールする。配布利用者は開発用の `make` target を実行する必要はない。開発ツールも不要（Windows 版は frozen Python core・Rust sidecar・同梱 Claude CLI・PortableGit subset を含む。同梱している第三者ソフトウェアの一覧とライセンスは、配布物に同梱した生成物 `THIRD_PARTY_NOTICES.md` が正本で、アプリの **設定 → 構成 → ライセンス** から本文を読んで保存できる）。

- macOS: `.dmg` をマウントし `doggies-desktop.app` を Applications へドラッグする。ad-hoc 署名のため**初回起動は必ず Gatekeeper にブロックされる**（次節）
- Windows: `doggies-desktop_<version>_x64-setup.exe` を実行する。「Windows によって PC が保護されました」が出たら「詳細情報」→「実行」（一度だけ）。リリースには `.msi` も含めている。配布先の情報システム部門が自社の配布ツールで配る場合は、こちらを渡す

## macOS の初回起動（Gatekeeper の許可）

初回は「"doggies-desktop" は開けません」でブロックされる。どちらか一方を一度だけ行う。

**方法 A: システム設定から許可する**

1. アプリをダブルクリックし、ダイアログで「完了」を押す（「ゴミ箱に入れる」は押さない）
2. システム設定 → プライバシーとセキュリティ を開き、下へスクロールする
3. 「"doggies-desktop" はブロックされました」の横の「このまま開く」を押して認証する。このボタンはブロック直後（約 1 時間）しか出ない。無ければ 1 からやり直す
4. 再度起動する

**方法 B: quarantine 属性を外す**

```sh
xattr -dr com.apple.quarantine /Applications/doggies-desktop.app
```

macOS 15 以降では「右クリック →「開く」」の抜け道は使えない。

## 利用許諾ファイルと利用実績の別名

配布者は、同一人物が使う複数の端末に同じ集計名を指定できる。
新規に発行する利用許諾ファイル（AKF）の `payload.akf_version` を `2` にし、
`payload.accounts` に端末とアカウントの組ごとに 1 件を記載する。

```json
{
  "target": {
    "os": "windows",
    "machine": "PC-001",
    "domain": "EXAMPLE",
    "username": "A004821"
  },
  "alias": {"name": "member-a"}
}
```

1. まず利用者のアプリを `akf_version` 対応版に更新する。
   既存の `payload.format`（整数の 1 または 2）は期限まで再発行せずに使える。
   更新前のアプリに発行する場合は、そのアプリが読める版を旧名 `format` で指定する。
2. 発行側で形式 1 の各行を `target` に移し、`name` を `username` に変える。
   `os`、`machine`、`username` は必須、`domain` は任意。
   照合は大文字と小文字を区別せず、未知の照合項目がある行は使わない。
   同じ別名でも契約上は端末とアカウントの組ごとに数え、発行側で上限を守る。
3. 任意の `alias` を加え、変更後の `payload` 全体を従来どおり署名して再発行する。
   利用者は許諾画面か `doggies activation import <ファイル>` で読み込み、
   `doggies activation status` で有効なことを確認する。配布後の編集は署名を無効にする。

署名と期間を検証し、端末に一致した行から、前後の空白を除いた空でない文字列
`alias.name` だけを集計に使う。別名の他の項目は将来の拡張用に無視する。
複数の候補があれば `issued_at` が最新のものを優先する。発行日時に時差がない場合や
読めない場合は最も古い候補とし、同時なら Unicode 順で最初の別名を使う。
別名がない場合や、許諾が不要で検証用の公開鍵がない場合は個人索引と同じ
`user@host` を使う。別名では許諾を得られず、個人索引の書き込み先も変わらない。
他端末の会話を続けるには、同じ別名でも分岐が必要になる。

## 表示言語

設定 → 一般 → 表示言語で、日本語 / English を切り替えられます。初期値は日本語です。選択はこの端末の Desktop の WebView に保存され、メイン画面と設定ウィンドウへ即時反映されます。再起動後も保持されます。OS やプロジェクトの言語設定からは独立しています。

切り替わるのは doggies が用意する固定 UI 文言です。プロジェクト名、ファイル・フォルダ名、文書、入力、会話履歴、AI の出力、CLI の診断文、外部 plugin の文言はそのまま表示します。会議の「聴取する言語」は別の設定で、表示言語を変えても変更されません。

保存・同期・設定タイトル更新の失敗は画面に表示され、既存の desktop applog に `[i18n]` の phase / outcome / language / window / exception を残します。英語の翻訳が欠けた固定文言は日本語へフォールバックし、欠落キーをログに残します。

開発時は固定 UI 文言を `desktop/src/locales/ja.json` と `en.json` に追加します。既存の日本語文言を安定したキーとして使い、文言を改訂するときはキーを維持して辞書の値を変更します。補間値には原文の名前やパスを渡します。辞書のキー・補間値の整合はテストで検査します。

## UI の責務境界（開発者向け）

横断変更は表示と実行状態の境界に沿って行います。依存方向は `desktop/src/architecture-contract.test.ts` が正本です。

- `AppProviders.tsx` はメイン画面の実行状態の接続を所有し、`App.tsx` は画面構成を所有します。表示設定・プロジェクトの変更で実行 Provider を作り直しません。設定ウィンドウは `SettingsApp.tsx` の独立した接続を使います。
- 稼働状態は `AgentRun.activity` の識別子で渡し、`agent-rail.tsx` が固定ラベルを決めます。会話の題名などの外部文字列は `detail` の原文を優先します。表示文の変更は Provider へ波及しません。
- 固定エラー・進捗は、純粋な `lib/ui-message.ts` のキーと補間値で保持します。状態管理は表示エンジンを初期化せず、表示側が文言を解決します。生の文字列は外部データとして扱います。
- 状態には原文と表示情報を二重に持たせません。既存の会話履歴・診断に必要な原文は `diagnosticUiMessage` から導出します。`lib/turn-error.ts` は表示 component から独立した純粋な組立てです。

## 起動後の設定

管理対象プロジェクトが 0 件なら「既存プロジェクトをインポート」/「新しいプロジェクトを作成」の画面が出る。左下「設定」から Anthropic API Key 等を入力する（`claude` CLI はアプリに同梱済み）。秘密は OS のセキュアストレージ（macOS Keychain / Windows Credential Manager、service `doggies`）に保存される。

通常起動やプロジェクト一覧など、資格情報を必要としない操作はセキュアストレージを読まない。必要な実行でも、同じkeyの読取はアプリプロセス内で1回に束ねられ、値は必要な子プロセスだけへ渡る。設定windowで保存・削除した内容は次の実行から反映される。読取理由とcache利用状況は値を含めずdesktop applogへ残り、`doggies doctor env` の `desktop Keychain access` セクションで確認できる。

**Claude Code のサブスクで回す場合は「Claude 長命トークン」を設定する**（#1903）。

```sh
claude setup-token
```

を 1 回実行し、表示された値を設定欄に貼る。この値は doggies が起動する claude 子プロセスの環境変数にだけ渡る。未設定だと子が対話セッションと同じ単回性リフレッシュトークンを奪い合い、マシン上の Claude Code 全セッションが一斉にログアウトする（1 日 1〜2 回）。

CLI だけを使う場合も保存先は同じ（#2006）。desktop を使わないなら次で直接保存できる（値はプロンプト入力）。

```sh
security add-generic-password -U -s doggies -a claude_code_oauth_token -w
```

**シェルの rc に `export` しないこと。** `CLAUDE_CODE_OAUTH_TOKEN` は `claude login` の資格情報より[優先される](https://code.claude.com/docs/en/authentication#authentication-precedence)ため、普段の対話用 Claude Code まで推論専用トークンで認証され、Remote Control と claude.ai connectors が使えなくなる。

## 不具合を報告する

案件を開き、上部の虫のアイコン「不具合を報告」を選びます。事前に診断を実行する必要はありません。

1. 開発者のメールアドレスと説明を入力します。説明には個人情報や機密を書かないでください。
2. 「送付内容を確認」から「ZIP の全項目を表示」を開き、提供する情報を確認します。
   端末の環境、各犬の直近 3 回までの実行状況、確認できた例外の位置を含みます。
   会話、資料、生ログは含みません。実行記録がない場合も環境情報を提供できます。
3. 「確認した内容で ZIP を作成」を押し、「メールを作成」を選びます。
   「ZIP の場所を開く」で示したファイルをメールに手動で添付し、内容を確認して送信します。
   メールアプリが開かなければ、画面に残った宛先、件名、説明を手動でコピーできます。

送信するまではいつでも中止できます。作成済みの ZIP は端末の一時フォルダに残るので、
不要になったら削除してください。

## 表示の拡大・縮小

ブラウザと同じ標準ショートカットで表示倍率を変えられる（#2182）。設定ウィンドウでも同じように効く。

| OS | 拡大 | 縮小 | 100% に戻す |
|---|---|---|---|
| macOS | Cmd + `+` | Cmd + `-` | Cmd + `0` |
| Windows | Ctrl + `+` | Ctrl + `-` | Ctrl + `0` |

1 段階あたり 20%、20%〜1000% の範囲で動く。Ctrl（macOS は Cmd）を押しながらのホイール操作、Windows のタッチパネルではピンチ操作でも同じことができる。

**倍率は保存されない。** アプリを再起動すると 100% に戻る。

## 実行中の作業支援AI（ハスキー）の寿命

ハスキーのターンは**アプリのプロセスが所有する**（#2121）。画面の寿命とは切り離してあるので、次のように振る舞う。

| 操作 | 実行中のターン | 画面 |
|---|---|---|
| 画面のリロード・別プロジェクトから戻る | そのまま走り続ける | 同じプロジェクトを開き直すと、会話・進捗・停止アイコンが戻る |
| 停止アイコン（■） | プロセスツリーごと終了する | その場で止まる。中断ターンとして後から再開できる |
| アプリの終了 | 終了する（同梱 `claude` まで落とす） | 次回起動時に「前回のターンが中断されました」から再開できる |

アプリを終了すると実行中の作業は必ず中断される。長いターンを走らせている間はアプリを閉じないこと。

なお **UI が実行中を復元するのは「そのプロジェクトを開いたとき」** である。別プロジェクトを開いている間は走っている犬が画面に出ないので、止めたいときは対象プロジェクトへ戻る。

## 別の PC・別の人の会話を続ける（この会話から新しく始める）

ハスキーとドーベルマンの会話は、**作った PC と OS ユーザーの組み合わせ、作ったときの接続先（Claude / Codex）** のものになる（#383）。SharePoint・Box などで共有された案件では、ほかの人や別の PC の会話も一覧に出て、過去の発言を読める。読むだけでは何も変わらない。

会話を続けられるのは、**この PC・この OS ユーザーで作った会話を、作ったときと同じ接続先で送るとき** だけ。接続先は設定画面で選んだものを使う。それ以外の会話に送ると、元の会話には何も書かずに止まり、入力欄の代わりに「この会話から新しく始める」が出る。送ろうとした文は下書きに残る。

| 送った会話 | 結果 |
|---|---|
| 自分がこの PC で作り、設定の接続先も同じ | 今までどおり続く |
| 別の PC で作った会話（本人でも）・別の OS ユーザーが作った会話 | 止まり、「この会話から新しく始める」が出る |
| 作成元の記録が無い会話（この機能より前の版で作った会話を含む） | 同上。最初に開いた人のものにはならない |
| 設定の接続先が、会話を作ったときと違う | 同上。新しい会話は設定の接続先で始まる |

「この会話から新しく始める」は、自分の会話でもメニュー（… または右クリック）から選べる。選ぶと確認が出て、「新しく始める」で、これまでの確定した発言をコピーした新しい会話が 1 つでき、その会話が開く。元の会話（発言・接続先・成果物）は変わらない。依頼は自動では送らない。下書きを確かめて送ると、コピーした発言を最初の依頼にだけ添えて続きが始まる。「キャンセル」では何も作らない。元の会話が実行中のときは作れない（確認の中に理由が出る）。

CLI でも同じ判定を使う。続けられない会話を `doggies husky chat --chat-key <鍵>`（ドーベルマンは `doggies doberman chat`）で開くと、理由と次のコマンドを示して止まり、元の会話には何も書かない。

```bash
doggies husky fork-chat /path/to/project --from <元の会話の鍵>
# 表示された新しい会話の鍵で開く
doggies husky chat /path/to/project --chat-key <新しい会話の鍵>
```

**この仕組みの限界。** PC と OS ユーザーの区別には、PC ごとにランダムに作る ID（`~/.doggies/config/client-id`）を使う。本人確認やアクセス制御の仕組みではない。

- 1 つの OS アカウントを複数の人で使うと、同じ人として扱われる
- ID のファイルを別の PC にコピーすると、その PC も同じ PC として扱われる
- ID のファイルを消すと新しい ID が作られ、それまでの会話は別の PC の会話になる
- 同じ会話を同時に 2 か所で動かさないための排他は、この PC のこの OS ユーザーの中だけで効く。別の PC どうしの同時実行は、上の分岐で防ぐ

## 配布と更新

ad-hoc 署名のまま手動配布（Slack / SharePoint 等）。自動更新（updater）は無い（#953）。Developer ID 署名・notarization は組織側の証明書取得後の課題。

**Windows で会話のロックの置き場が変わる版（#201・#204・#203）への更新。** これらの版から、ハスキーの会話（#201）と、ドーベルマンの会話・提案・context の更新・Patrol（#204）と、シェパードの会議の後処理とドーベルマンの議事録の退避・整理が使う会議（#203）のロックを project の中ではなく利用者の端末内の領域（通常 `C:\Users\<名前>\AppData\Local\doggies\session-locks\`）に置く。会話中は project のフォルダとその親の名前を変えられない。新旧の版は互いのロックを見ないため、次の順で入れ替える。

1. 旧版の desktop を終了し、CLI の `doggies husky chat`・`doggies doberman`（会話・Patrol など）・`doggies shepherd`（録音・議事録の作り直し）と処理中の会話・会議の後処理もすべて終える
2. タスク マネージャーで `doggies` のプロセスが残っていないことを確かめる。確かめられないときは、入れ替えを中止する
3. 新しい版を入れて起動する。会話の履歴はそのまま続きから再開できる（作成元の記録が無い古い会話は「この会話から新しく始める」で続ける。上の「別の PC・別の人の会話を続ける」を参照）

新旧の版を同時に動かすことはサポートしない。project に残った旧いロックファイル（`.doggies\chat\husky\session-locks\`・`.doggies\chat\doberman\session-locks\`・`.doggies\doberman\patrol.lock`・`.doggies\shepherd\session-locks\`）は使われなくなるが、一括では消さない。

## 開発版の識別

ローカル開発版と `dev-*` タグの検証用配布版は、上部に紫のアクセントと「開発版」（Englishでは `DEV`）を常設する。サイドバーを閉じても残り、独立した設定ウィンドウにも表示する。通常配布版にはこの表示は付かない。

開発者向け: ビルド時入力 `DOGGIES_BUILD_CHANNEL=development|stable` はViteとRust双方で解決する。未指定ではViteのserve / Tauriのdevをdevelopment、Viteのbuild / Tauriのcustom protocolビルドをstableとする。`dev-*` CIはdevelopmentを明示する。最適化の有無（debug/release）とは独立し、`tauri build --debug` はstable。手動でチャネルを指定するときは、frontendとnativeを同じ環境でビルドする。既存desktop lifecycleログの `channel` / `channel_source` とdoctorから選択結果を確認できる。

## ローカル開発（`make desktop-dev`）

[前提条件](../README.md#前提条件)に加えて Node.js 20+ / npm と Rust ツールチェーン（[rustup](https://rustup.rs/)）が要る。

### macOS

```sh
make desktop-dev
```

開発の起動に、同梱する doggies core（`desktop/src-tauri/binaries/doggies`、git に入らない生成物）は要らない。開発ビルドは同梱 core を実行せず、repo のコードを `uv run` で動かす。そのため、`make desktop-dev` が渡す開発専用の設定（`desktop/src-tauri/tauri.local-dev.conf.json`）が、tauri の `bundle.resources` を外している。

同梱 core が要るのは `make desktop-build` で、release と同じ中身にするため毎回 PyInstaller で作り直す。同梱 core だけを作り直すときは `make desktop-prepare`。

フロントエンド（`desktop/src/`）の変更は Vite のホットリロードで反映される。

### Windows

環境構築は [Windows 向け環境構築手順](windows_development_setup.md)。`desktop-prepare-windows` は Rust/WASAPI sidecar と PyInstaller onedir を用意する（PortableGit は取得せず、`vendor/portable-git` があれば同梱、無ければ host の Git Bash へ degrade）。Python または Rust 側を変えたら再実行する。

```powershell
make install-windows
make desktop-prepare-windows
make desktop-dev
```

### 起動後

初回は会議支援 AI（シェパード）のセットアップ同意ダイアログが出る。「開始する」で音声認識モデル・ブラウザコンポーネント（数百 MB〜）をダウンロードし、完了まで会議支援 AI タブは「（準備中）」になる。進まないときはアプリの DevTools（右クリック →「検証」、`Cmd+Option+I`）の Console を見る。
