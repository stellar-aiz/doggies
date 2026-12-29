### backend が意図と違う（全 verb）
- `llm_backend_resolved` — **どのランにも 1 行ある**。`payload.backend`（`claude` / `codex`）と `payload.source`（`flag` / `project` / `org` / `user` / `default`）で「何で走ったか」と「なぜそれになったか」が分かる。
- `auth_relay` — 通常ログインを host が更新し、refresh token の無い写しを隔離した子へ配る見張り（#2876。Claude は #2851、Codex は #2831）。親の RunLog に出る。
  `payload.provider`（`claude` / `codex`）で読み分ける。経路は macOS（seatbelt）の Claude と Codex、Windows（tool-gate）の Codex。Windows の Claude は env で渡すので出ない。
  過去の RunLog にある `claude_auth_relay`（provider=claude）と `codex_auth_relay`（provider=codex）は同じ意味の旧名として読む。
  host が未ログインならこの行は出ず、子の CLI の案内（Claude は `/login`、Codex は `codex_auth_preflight` の `codex login`）に任せる。
  `outcome=delivered` は写しの配送、`saved` は更新後に新しい token と期限が正本に保存されたことの確認。`refresh_started` だけでは成功ではない。
  起動時の `not_chatgpt_login`（Codex で ChatGPT 以外のログイン）・`invalid_credentials`（形式不正。Codex は CLI の書きかけ（空・途中まで）を最大 0.5 秒読み直したうえでの判定）・`store_unavailable`（Keychain の拒否・timeout や正本の読み取り失敗）・
  `delivery_failed`（子の設定ホームへの書き込み失敗。差し替え検出を含む）・`expired_reauthenticate`（期限切れ）は、子を起動せずに「Claude / Codex の認証を準備できません（名前）」で止まる。
  実行中に出た場合は見張りの記録で、子は直前に配った世代で続く（期限切れなら子のファイルは消える）。`credentials_missing` が実行中に出たら host がログアウトしたので、子のファイルを消している。
  `cli_missing` / `cli_start_failed` / `cli_io_failed` / `cli_exited_without_save` は更新に使う同梱 CLI の起動を点検する。`save_unconfirmed` は 60 秒以内に保存を確認できなかった状態で、認可取り消しと断定しない。
  同じ世代の更新は 60 秒間隔で最大 3 回で、`refresh_exhausted` の後も正本の変更監視は続く。host の CLI でログイン状態を確かめ、必要なら再ログインする。
  `work_cleanup_failed` は更新器の作業ディレクトリ（一時フォルダの `doggies-{provider}-refresh-*`）を、止めた後にやり直しても消せなかった記録で、直前の更新の outcome とは別に出る。更新器が書いたものが残りうるので、その一時フォルダを消す（Windows で更新器を止めた直後にディレクトリが掴まれたまま、など。#576）。
  `cancelled` / `stopped` は run / worker の終了。秘密値は記録しない。子に API キー・長命トークンが渡る経路でこの見張りが動いていたら、経路選択の不具合として扱う。
- `auth_retry` — 隔離した子が認証エラーを受けたとき、host の配り直しを待って続きから再開する再試行（#2876）。子の RunLog に出る。`payload.provider`（`claude` / `codex`）と `payload.stage` で読み分ける。
  対象は、子の設定ホームの認証ファイルが host から配られた写しの経路だけ（API キー・長命トークン・非隔離では出ない）。`attempt` は doggies の追加試行の番号で最大 3（`max_retries`）、`interval_seconds` は待機秒数（20）。CLI 内部の短い再試行はここに数えない。
  `waiting` は待機の開始、`retrying` は依頼を送り直さない再開（Claude は同じ接続への空の入力、Codex は同じ会話の入力の無い turn）、`recovered` は再開後の成功。
  `exhausted` は追加 3 回でも認証エラーだった終了、`copy_withdrawn` は待機中に host が写しを取り下げた（期限切れ・ログアウト）終了、`failed` は再開中の別のエラー、`stopped` / `cancelled` は利用者の停止・タスク終了。
  同じ時刻帯の親の `auth_relay`（`delivered` / `saved` / `refresh_exhausted` / `expired_reauthenticate`）と照らし、配り直しが届いていなければ host のログイン状態を確かめる。
- `codex_auth_preflight` — Codex の依頼前認証確認。`payload.state` は `authenticated` / `unauthenticated` / `unknown`、`payload.reason` は判定経路の機械名。原則として後二者は依頼を送らずに止める。資格情報の値は記録しない。`unknown` は同梱 CLI を点検する。`api_key_not_verified` だけは例外で、明示された API key を SDK のメモリ内に登録し、最初の推論で有効性を確認する（#2881）。`api_key_registered` はメモリ内の登録と方式確認が済んだ状態で、まだ実キーの有効性確認ではない。登録失敗は `api_key_login`、推論時の認証エラーは既存の backend failure を確認し、Desktop の OpenAI API Key を更新する。`unauthenticated` も `codex login` を案内する。`doctor env` の `codex_auth_state` / `codex_auth_reason` も同じ判定を再実行する。
  - `source="user"` / `"project"` / `"org"` → その層の `settings.json` の `llm.backend` が効いている。ユーザーが `--backend` を打っていなくても backend が変わるのはこれ。戻すなら `doggies settings set llm.backend claude`。
  - `source="default"` → どの層にも宣言が無く最終既定の claude。
  - `source="flag"` → `--backend` で明示された。**confined 子のランは常に `flag` になる**（親が解決した名前を受け取るだけで、子は `~/.doggies/config/` を読めない）。子のログだけを見て「ユーザーがフラグを打った」と読まないこと。
  - この行が**無い**ランは LLM ターンに到達していない（`resolve` まで行っていない）。極端に短い実行で出力イベントも無ければ、黙った失敗を先に疑う。

### 処理別のモデル指定

`llm_backend_resolved` の stage と `payload.backend` を確かめ、
`payload.model` と `payload.model_source`（`runtime` は実行時、`user` は個人指定、
`frontmatter` は同梱値）を見る。接続先の由来 `backend_source` とは別に解決する。
`doggies models list --backend claude --json` の `default_model` が既定値、
`model` が次回の値。`doggies models available --backend claude --json` の
`models_available` は候補で、利用権限の保証はない。Codex は `--backend codex`。
拒否されたら設定の「AIプロバイダー」→「高度な設定」で該当処理の「Doggies に任せる」を選んで保存する。
隔離した子には接続先別の指定だけを `DOGGIES_STAGE_MODELS` で渡す。
