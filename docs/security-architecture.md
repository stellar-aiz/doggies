---
kind: guide
---

# doggies セキュリティアーキテクチャ

本書は、doggies を組織に導入する際のセキュリティ審査に答えるための資料である。「どこで処理が走り」「どこへデータが出て」「何が制限されているか」を、実装の該当箇所とともに示す。2026-09-12 時点の `main` の実装を基に作成し、実行構成・資格情報・隔離方式は 2026-11-19 時点の実装と再照合した。設計の前提は [`AGENTS.md`](../AGENTS.md) の憲章（confinement / provider 非依存 / minimum deps）。

## 要旨

1. **doggies は利用者の PC 上だけで動く。ステラアイズが運用するサーバは経路上に存在しない。** バックエンドサーバ・テレメトリ・自動更新の問い合わせは実装されていない。
2. **成果物は OneDrive / Box 等のローカル同期フォルダに置かれる。** doggies は通常のローカルファイルとして読み書きするだけで、同期・権限管理・監査は貴社が既に審査済みの同期クライアントとテナントが担う。
3. **外部通信は LLM プロバイダ（Anthropic / OpenAI）が中心で、認証は利用者自身の資格情報を使う。** ステラアイズが API を仲介・代理することはない。OpenAI 経路は `OPENAI_BASE_URL` で社内プロキシへ向けられる。 Claude 経路は、利用者が個人設定で指定した URL（社内の LLM ゲートウェイ等）へ向けられる（6 章）。
4. **エージェントのファイルアクセスは OS ネイティブの sandbox で作業プロジェクトに閉じ込められる（macOS / Linux）。** 同じ同期フォルダに並ぶ他クライアントのフォルダ、`~/` 全体、資格情報ディレクトリは読み取り不可。**Windows は tool 層のゲートによる制限**で、OS レベルの隔離ではない。Windows の Codex は自前の sandbox を使わず、利用者本人の権限で動く（§4）。
5. **子へ渡す資格情報は、選択した接続先の LLM 認証に限る。** 子プロセスの環境変数は allowlist で構成し、Slack / GitHub / AWS 等のトークンは環境変数としては構造的に届かない。macOS / Linux では資格情報のディレクトリも読めない。Windows ではシェルや任意コードからファイル経由で読みうる（§4）。

## 1. 実行構成

```mermaid
flowchart LR
  subgraph PC["利用者の PC（処理はすべてここで走る）"]
    D["doggies desktop<br/>renderer"]
    R["doggies desktop<br/>Rust 会話監督"]
    C["doggies CLI<br/>(subprocess)"]
    W["Qwen3-ASR / SpeechAnalyzer<br/>ローカル文字起こし"]
    S[("OneDrive / Box<br/>ローカル同期フォルダ")]
    D -->|単発コマンドの起動| C
    D -->|会話の操作・状態取得| R
    R -->|Husky・Doberman の会話子プロセスを起動・監督| C
    C --> W
    C -->|ファイル読み書き| S
  end

  subgraph EXT["外部（クラウド）"]
    A["Anthropic / OpenAI<br/>LLM API"]
    T["Microsoft 365 / Box<br/>貴社テナント"]
    X["Slack / GitHub<br/>いずれも任意設定"]
  end

  ST["ステラアイズが運用するサーバ<br/>（経路上に存在しない）"]

  C -->|"HTTPS / 利用者自身の API 資格情報"| A
  S <-->|"各社の同期クライアント<br/>doggies は関与しない"| T
  C -.->|"設定した場合のみ"| X

  classDef absent stroke-dasharray: 5 5,color:#888,stroke:#888
  class ST absent
```

- **desktop に常駐 API サーバーはない。** 単発コマンドは renderer の `desktop/src/lib/doggies.ts` が doggies CLI を子プロセスとして起動し、標準出力を受け取る。Husky・Doberman の会話は `desktop/src-tauri/src/conversation_jobs.rs` の Rust host が CLI 子プロセスを所有し、停止・接続数・終了を監督する。renderer は会話状態の snapshot を取得し、画面の再表示時にも既存の会話状態を再取得できる（登録は `desktop/src-tauri/src/lib.rs`）。inbound のイベントを待ち受ける常駐プロセス（かつての Slack Socket Mode デーモン）は #1217 で廃止済みで、外から doggies を起動する経路は存在しない。
- **文字起こしは常にローカル完結。** 会議の録音も保存済み音声の取り込みも、会議後に macOS の SpeechAnalyzer（`swift/doggies-speech`）またはローカルのモデルファイルを使う Qwen3-ASR（transcribe.cpp を処理の中に読み込む）で処理する。会議中の逐次文字起こしは廃止した（#3185）。既定では録音だけを行い、利用者が遅延文字起こしを設定した場合は、蓄積した録音を別プロセスでローカル認識する。会議音声がクラウドへ送信される経路は存在しない（#1557 で Gemini 経由の再文字起こしを機能ごと撤去した）。
- **自動更新機構を持たない。** `desktop/src-tauri/tauri.conf.json5` に updater の設定はなく、更新チェックの通信は発生しない。配布物は GitHub Releases から手動で取得する。

## 2. ステラアイズのサーバと通信しないことの根拠

| 疑われる経路 | 実装上の状況 |
|---|---|
| アプリのバックエンド API | 存在しない。desktop は CLI の subprocess 実行に一本化されている |
| 利用状況テレメトリ / 分析基盤 | 送信コードが存在しない |
| 自動更新の問い合わせ | Tauri updater 未設定。更新チェック通信なし |
| LLM API の代理・中継 | 行わない。`claude` / `codex` CLI が利用者自身の資格情報で各社へ直接接続する |
| ライセンス認証 | 存在しない |

`stellar-aiz` のリポジトリから配布物や connector を利用者が取得する通信と、
ステラアイズ運営サーバへ業務データを送る通信を区別する。
後者の実装はなく、任意の取得・投稿先は §6 に示す。

## 3. データの置き場所

doggies はプロジェクトを「ローカルのディレクトリパス」としてのみ扱う。そこが同期フォルダであれば、書き込みは各社の同期クライアントを通じて貴社テナントへ反映される。doggies は同期処理に一切関与しない。

| 種類 | 置き場所 |
|---|---|
| 成果物（議事録・分析 md・PPTX 等） | プロジェクトディレクトリ配下（＝同期フォルダ内） |
| 実行ログ（RunLog） | `{プロジェクト}/.doggies/logs/{犬}/{実行時刻}/` |
| connector で取り込んだチャットの会話（本文・表示名・添付の名前） | `{プロジェクト}/.doggies/connector/{connector の名前}/`（＝同期フォルダ内。利用者が `doggies connector fetch` か `doggies shepherd chat-minutes --fetch` を実行したとき、または Desktop で「チャットから議事録を作成」を押したときだけ） |
| connector で受け取った自分のメンションと、そのスレッド（本文・表示名・添付の名前） | `{プロジェクト}/.doggies/connector/{connector の名前}/mentions/`（＝同期フォルダ内。利用者が `doggies connector mentions` か `doggies react watch` を実行したときだけ。利用者ごとに分かれる） |
| メンションへの答えの下書き（答えた犬・答え・読んだファイルの名前・送った文と、送った・捨てたの状態） | `{プロジェクト}/.doggies/connector/{connector の名前}/mentions/{利用者ごとのフォルダ}/answers/`（＝同期フォルダ内。`doggies react watch` が書く） |
| プロジェクト固有設定 | `{プロジェクト}/.doggies/settings.json` |
| 利用者個人の設定・API キー | `~/.doggies/config/settings.json`（同期フォルダの外） |
| Claude の長命トークン | OS のセキュアストレージ（macOS Keychain / Windows Credential Manager。service `doggies`） |
| doggies plugin の本体 | `~/.doggies/plugins/`（host だけ。どの犬の隔離にも開けない。#2502） |
| LLM CLI のセッション状態 | 実行ごとのセッション用一時ディレクトリ（`$CLAUDE_CONFIG_DIR` を差し替える。#987） |

**機密値は同期フォルダへ書き出さない。** 設定はプロジェクト / 組織 / 利用者の 3 層で解決される。秘密の項目（通知の connector の token 等）は connector の宣言で組織層に固定され、同期されるプロジェクト層へは `--force` でも書けない（`src/doggies/commands/project_settings.py` の secret ガード、#1318・#2495）。API キーの正本は利用者層（`~/.doggies/config/`）か OS のセキュアストレージに置かれる。

Desktopは資格情報の読取とprocess cacheをRust hostに集約する。rendererは値をReact state、localStorage、ファイルへ保持せず、犬の起動時に型付きcapabilityを宣言するだけである。資格情報なしが既定で、Claude認証は型付きcapabilityとして必要な子プロセスにだけ渡す。applogにはkey名・要求元・native read/cache hit・結果だけを残し、値・長さ・prefixは記録しない（#2181）。

## 4. エージェントの隔離（confinement）

利用者のプロジェクトを扱う犬の LLM エージェント（`claude` / `codex` CLI とその子プロセス）は、
doggies の confinement 経路から起動する（`src/doggies/services/confinement/`）。
macOS / Linux は OS sandbox、Windows は tool 層のゲートを既定とする。

Codex 自身の sandbox と承認は使わず、Doggies の confinement だけで到達範囲を決める。
Windows の Codex にはファイルアクセスを強制する檻がなく、利用者本人の権限で届く。
`doggies doctor shepherd` は開発者用の CLI 道具として confinement を通さず動く。
この診断経路には上記の project 隔離保証を適用しない。

| OS | 機構 | 保証 |
|---|---|---|
| macOS | Seatbelt（`sandbox-exec` profile）。kernel が権限チェック | ファイル読み書きを全子孫プロセス（Bash 含む）に強制 |
| Linux | bubblewrap（mount namespace） | 許可外のパスは物理的に存在しない |
| Windows | **windows-tool-gate**（Claude の Read / Write / Glob / Grep / Edit 等を hook でパス検査） | **シェルと任意コード実行は OS で隔離しない。** Codex には同じ hook 接続がなく、Provider 自身の制御と区別する。全経路の読み取り隔離を保証するものではない |

### ファイルアクセス

以下は許可資源の方針である。Windows で物理的なファイルアクセス全体に強制される
保証ではなく、上表の制御範囲に限る。

| 操作 | 方針 |
|---|---|
| 書き込み | **既定拒否**。作業中のプロジェクト配下・セッション用一時ディレクトリ・利用者が承認した bind（project 設定 `plugins.<name>.bind` の提案を `doggies project bind approve` で承認したフォルダ。`~/.doggies/repos/` 配下に限る）のみ許可（#2442） |
| 読み取り | **既定拒否**。作業中のプロジェクト配下・エージェントのスキル定義・doggies 自身のランタイムと宣言的資産・犬へ注入する plugin の skill の置き場・セッション用一時ディレクトリ・承認した bind だけを allowlist で許可。列挙は `assets.own_asset_roots()` が唯一の正本で、固定の個数として数えない |

plugin の host 道具（`doggies tool <plugin>:<name>`）を檻の中の犬が turn の途中で呼べるのは、利用者が `doggies project tool allow` で事前に許可した `(project, 道具, 引数の先頭)` の組だけである（`~/.doggies/config/tool_grants.json`。LLM は書けない）。turn の途中では承認を聞く相手が無いため、名前だけの許可は作らず、引数の先頭で縛る（#2451、#2421 意思決定 15）。台帳に書く口（`project tool allow` / `project bind approve`）と host で道具を直接動かす口（`doggies tool <plugin>:<name>`）の承認は、端末の y か、呼び手が確認済みを宣言する `--yes` のどちらかだけで、どちらも無ければ書かない・動かさない（#2659。desktop はダイアログの後に `--yes` を付けて spawn する）。檻の中からは `--yes` でも `host_only` で拒み、台帳そのものも檻に開けない。 依頼と答えのやり取りに使う session tmp は LLM が書ける場所なので、host はそこで symlink を辿らず（`O_NOFOLLOW` / `dir_fd`）・既存の名前に上書きせず、道具そのものは host 自身の一時 dir で動かす（判定に使った引数と道具に渡す引数が同じ物であることを、LLM が書ける file に依存させない）。

bind の実体（plugin の道具が置く開発 repo の clone）は `~/.doggies/repos/{provider}/{org}/{repo}` に限り、**OneDrive / SharePoint / Box 等の同期フォルダの外に置く**（#2421 意思決定 2・8）。project の資料は同期フォルダにあってよいが、git の repo を同期フォルダに置くと同名ファイルの大量発生や `.git` の破損が起きるので、clone を project の中や同期対象の場所に作る形は採らない（旧方式 `{project}/.doggies/repos/` は廃止済み）。

bind は **設定ファイルに書いてあるだけでは開かない**。project の `settings.json` は LLM が書けるので、そこにあるのは提案で、承認は LLM が書けない `~/.doggies/config/binds.json` に project ごとに記録される（`services/bind_consent`）。開くのは「提案にあり、かつ承認があり、かつ縛り（`~/.doggies/repos/` 配下で root そのものでない・他の bind と親子で重ならない・symlink で外へ抜けない・実在する）を毎 turn 通った」フォルダだけで、settings から消えれば閉じる。bind の中の秘密ファイル（`.env` や鍵）は名前では隠さない。承認画面が「配下の秘密も含めて読み書きできる」と明記するので、**bind の中に秘密を置かない**ことが利用者の約束になる（#2442 意思決定 1）。

macOS / Linux の confined な犬では、「A 社の作業中に B 社のフォルダを読んでしまう」経路は、列挙による拒否ではなく既定拒否で塞がれている。allowlist 外は、利用者のホームディレクトリも外付けディスクも別マウントの共有フォルダも読めない。macOS では Spotlight・LaunchServices・Keychain 検索といった filesystem 外の間接参照も同時に遮断される。

- macOS の read は 2026-08-04 以前「既定許可＋denylist」で、列挙し忘れた場所（同期フォルダの構成によってはプロジェクトの 2 階層以上上）が読めていた。#1544 で既定拒否へ反転した
- **hardlink 経由の脱出を塞ぐ**（#1597）。プロジェクト内に他クライアントのファイルと同じ inode を指す hardlink があると path 検査では読めてしまうため、macOS は profile で動的に拒否し、Linux は起動前に走査して mask する
- **凍結配布（desktop アプリ同梱の PyInstaller ビルド）でも同じ sandbox が効く**（#1620）
- **macOS / Linux で sandbox の適用に失敗したら犬を実行しない**（unsandboxed fallback は無い）

### 環境変数と資格情報

sandbox 内の子プロセスは host の環境変数を継承しない。渡すのは allowlist（`PASSTHROUGH_ENV`）にある名前だけで、①プロセス起動の前提（`PATH` / `HOME` 等）②LLM 認証（`ANTHROPIC_API_KEY` / `CLAUDE_CODE_OAUTH_TOKEN` / `OPENAI_API_KEY` / `OPENAI_BASE_URL`）③locale ④プロキシと TLS 証明書（`HTTPS_PROXY` / `SSL_CERT_FILE` 等）に限る。**Slack / GitHub / AWS のトークンは環境変数としては構造的に子へ届かない**（`EGRESS_CREDENTIAL_ENV` との積が空であることをテストが固定する。#1598）。ファイルに置かれた資格情報（`~/.aws` 等）は、macOS / Linux では sandbox が読ませない。Windows の tool-gate はシェルと任意コードのファイルアクセスを止めないので、そこからは読みうる。Slack 投稿（Slack connector。#2495）や GitHub Issue 起票は sandbox の外の host 側が行う。落とした環境変数の名前は実行ログに残す（値は残さない）。

Claude の長命トークンは、利用者が `claude setup-token` で発行し OS のセキュアストレージに保存したものを doggies が読み出して子へ渡す。ステラアイズが鍵を保持・仲介することはない。

### ネットワーク

**ファイルの隔離はネットワーク通信を対象としない。** エージェントは LLM プロバイダと通信するため通信自体は許可され、`WebSearch` / `WebFetch` による公開 Web の参照も意図的に許可している（会議中の裏取りに使う）。したがって「エージェントがプロジェクト内の情報を URL に載せて外部へ送る」ことは doggies の設計では防いでいない（§7）。通信面の統制は §6 の一覧と、貴社ネットワーク側の統制（プロキシ・許可ドメイン）で担保する。プロキシと社内 CA は上記の環境変数で子へ引き継がれる。

### 観測

各実行のログ（RunLog）に、適用した隔離の種類（OS レベルか tool 層か）、落とした環境変数の名前、mask した hardlink のパスが記録される。「何が制限されたか」は事後に監査できる。

## 5. シーケンス: 会議支援（`shepherd listen`）

```mermaid
sequenceDiagram
  autonumber
  actor U as 利用者
  participant D as doggies desktop
  participant C as doggies CLI<br/>(利用者 PC)
  participant W as SpeechAnalyzer / Qwen3-ASR<br/>(ローカル)
  participant AG as エージェント<br/>(sandbox 内)
  participant S as 同期フォルダ<br/>(OneDrive / Box)
  participant AN as Anthropic / OpenAI

  U->>D: 会議支援を開始
  D->>C: subprocess 起動

  rect rgb(240,247,255)
    note over C,W: 音声処理はすべて PC 内で完結
    loop 会議中
      C->>S: マイク音声＋システム音声を録音
    end
    opt 遅延文字起こしを設定した場合
      C->>W: 蓄積した録音を別プロセスで認識
      W-->>C: 会議後に照合する候補
    end
  end

  opt 会議中に利用者が質問したとき（バックヤードチャット）
    D->>C: 質問を渡す
    C->>AG: 質問を渡す
    AG->>S: 関連資料を読む（sandbox: プロジェクト配下のみ）
    AG->>AN: HTTPS / 利用者自身の API 資格情報<br/>（人格 + 質問 + 参照資料）
    AN-->>AG: 回答（必要なら Web 検索で裏取り）
    AG-->>C: 回答
    C-->>D: 画面に表示
  end

  U->>D: 会議終了
  C->>W: 録音を認識（条件を満たす遅延候補は再利用）
  W-->>C: 文字起こし
  C->>S: 文字起こしを保存
  C->>AG: 議事録生成
  AG->>AN: 文字起こし全文
  AN-->>AG: 議事録
  AG->>S: 議事録 md を書き出し
  opt 設定した場合のみ（sandbox の外で）
    C->>C: Slack へ投稿 / GitHub Issue を起票
  end

  note over C,AN: ステラアイズのサーバは経路上に現れない
```

## 6. 外部通信（egress）一覧

組み込みの主な外向き通信を示す。任意に導入する plugin / connector の通信先は、その実装・設定を別途確認する。「実行時」は業務中に発生する通信、「導入時」は初回セットアップやモデル取得のときだけ発生する通信。

| 宛先 | 送信されるもの | 有効化の条件 | 無効化 |
|---|---|---|---|
| Anthropic API | プロンプト（人格・指示・参照したプロジェクト内資料・会議の文字起こし） | 既定の LLM 経路。実行時 | OpenAI 経路へ切替 |
| Anthropic 経由の Web 検索・取得 | 検索クエリと取得対象 URL | 調査工程と会議中の裏取り。実行時 | 該当工程を使わない |
| OpenAI API | 上と同じ | Codex backend を選択した場合。実行時 | Anthropic 経路を使う |
| Slack API | 投稿する議事録・メッセージ（`doggies react reply` で送る、メンションへの返事を含む） | Slack connector を導入し token を設定した場合のみ。実行時、sandbox の外の connector プロセス。会話の取り込みに対応した connector では、`doggies connector fetch` か `doggies shepherd chat-minutes --fetch` を実行したときと、Desktop で「チャットから議事録を作成」を押したときに会話を受信する。メンションの受け取りに対応した connector では、`doggies connector mentions` を実行したときと、`doggies react watch` が動いている間 1 分ごとに、メンションとそのスレッドを受信する | 導入しない |
| GitHub API | Issue 本文 | リポジトリを登録した場合のみ。sandbox の外 | 登録しない |
| Teams / Google Meet | 会議参加のためのブラウザ通信 | 会議に自動参加させる場合のみ | 手動参加で運用 |
| Hugging Face | なし（文字起こしモデルの受信のみ） | 導入時 | 事前配布したモデルを配置 |
| GitHub Releases | なし（doggies 配布物の受信のみ） | 導入時 | 事前配布 |

**認証はすべて利用者自身の資格情報で行う。** LLM の認証には利用者の `ANTHROPIC_API_KEY`（従量）または `CLAUDE_CODE_OAUTH_TOKEN`（サブスクリプション）、OpenAI 経路では Codex のログイン状態または `OPENAI_API_KEY` を用いる。`OPENAI_BASE_URL` を指定すれば、社内プロキシや Azure OpenAI 等の審査済みエンドポイントへ向けられる。

**Claude の送り先は、利用者が個人設定で変えられる**（#242）。設定の「AIプロバイダー → 高度な設定 → 接続設定」の「Claude の接続先 URL」（`llm.claude_base_url`）に、Anthropic の Messages API と同じ形で応答する社内の LLM ゲートウェイ等を指定すると、上の表で「Anthropic API」へ送るもの（プロンプトと `ANTHROPIC_API_KEY`）が、その URL へ送られる。「Claude のプロキシ」（`llm.claude_proxy`）は、Claude の通信に使うプロキシを指定する。

- 読むのは個人設定（`~/.doggies/config/settings.json`）だけで、project と組織の設定からは読まない。project の設定は LLM が書き換えられるため、送り先を決めさせない。OS の環境変数 `ANTHROPIC_BASE_URL` も、隔離した子へは渡さない。
- URL を設定しているあいだ、送る認証は `ANTHROPIC_API_KEY` だけである。`CLAUDE_CODE_OAUTH_TOKEN` と通常ログインの資格情報は送らない。キーが無いときは Claude を起動しない。
- 受け付けるのは `https://` の URL（自分の PC 宛ての `localhost` / `127.0.0.1` / `::1` だけ `http://` も可）で、資格情報（`user:pass@`）を含む URL は 2 欄とも断る。値が検査に通らないときは Claude を起動せず、既定の Anthropic へも送らない。
- host 上で動く経路（セットアップ診断の診断ターンとモデル候補の取得）は OS の環境変数を引き継ぐ。URL を設定しているあいだは、`CLAUDE_CODE_OAUTH_TOKEN` と `ANTHROPIC_AUTH_TOKEN` を空の値で上書きして Claude に渡す（引き継いだ値を使わせない）。個人設定に URL が無いときに、OS の環境変数の `ANTHROPIC_BASE_URL` を渡さない保証は、隔離した子に限る。

## 7. 本書が保証しないこと

審査の前提を明確にするため、doggies の設計では担保していない範囲を明示する。

- **LLM プロバイダ側でのデータの取り扱い**（学習利用の有無・保持期間）は、貴社と各プロバイダとの契約・利用プランに従う。doggies はプロバイダの選択と接続先の切替を提供するのみである。
- **confinement はエージェントの通信先を制限する機能ではない。**
  エージェントがプロジェクト内の情報を Web 検索や URL 取得に載せて外部へ送ることは
  防いでいない。ファイルの読み書きと環境変数への制約は §4 の方式・経路ごとに異なる。
- **Windows の既定は tool 層のゲートであり、OS レベルの隔離ではない。**
  LLM が書いたコードの実行（Python / Node）やシェルからのファイルアクセスは、
  tool-gate では制限されない。直接ファイルツールの検査範囲も Provider により異なる。
  憲章の読み取り隔離を全経路で満たしたとは扱わない。
- **プロジェクトフォルダに置かれた情報は LLM プロバイダへ送信されうる。** エージェントが資料を読んで作業することが機能の本質であり、送信されない前提には立てない。統制すべきは「どの情報をプロジェクトフォルダに置くか」である。
- **同期フォルダ側のアクセス制御・監査ログ**は、OneDrive / Box 側の設定に依存する。doggies はそこに何も追加しない代わりに、何も迂回もしない。
