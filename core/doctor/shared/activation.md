## 利用の許諾・activation key file（activation_checked / activation_imported）

fat のインストーラ（本体と依存を 1 つに固めた、配布者が顧客ごとに配る配布物。Windows x64 だけ）は、起動のたびに
利用の許諾を確かめる。許諾が無ければ、desktop は「利用の許諾が必要です」の画面だけを出す。OSS の配布物（slim）と、
同梱の CLI を直接使う経路は確かめない。検証・置き場・ファイルの形の正本は `services/activation.py`、入口は
`commands/activation.py`（どの犬のものでもない）。

- RunLog の置き場: project に属さないので `~/.doggies/logs/activation/<日時>-status/`（起動時と「もう一度確かめる」）と
  `<日時>-import/`（「許諾ファイルを読み込む」）。`dog=activation`。
- 読む口: `doggies activation status`（`--json` で `activation_status`）。LLM を使わず、project も要らない。
  終了コードは、許諾があれば 0、無ければ 1。
- 置き場: `~/.doggies/activation/`。読み込んだファイルを、中身の SHA256 を名前にして足していく。既存は上書きしない。
  1 つでもすべての確認を通れば使える（更新のファイルを早めに読み込んでも、今のファイルが残る）。
- `activation_checked` → `allowed`（使えるか）、`account`（この PC のアカウント。照合に使う値そのもの。`os`・`machine`・
  `name` と、Windows では `domain`。ドメインに入っていない PC では PC の名前と同じ値）、`store`（置き場）、`checked_at`（判定に使ったこの PC の時刻）、
  `files[{file, result, company, issued_at, effective_from, expires_at, contracted_max_accounts, accounts_count}]`。
  名簿の中身（ほかの人の PC とユーザーの名前）は残さない。件数だけ。
  - `files` が `[]` → 置き場にファイルが無い。まだ読み込んでいないか、`~/.doggies/` を消した。
- `activation_imported` → `source`（選んだファイルのパス）、`result`、`stored`（`copied` 写した / `existing` 同じ中身が
  既にあった / `refused` 写さなかった）、`file`（置き場での名前）。写すのは `result` が `ok` か `not_yet_effective` のとき
  だけ。
- `result`（最初に落ちた確認の名前。確認の順は 形 → 版 → 署名 → 開始 → 期限 → アカウント）
  - `ok` → すべて通った。
  - `unreadable` → 読めない。ファイルが無い、リンクである、1 MiB を超える、OS が読ませない。
  - `malformed` → JSON でない、`payload` と `signature` が無い、時刻が時差つきの ISO 8601 でない、`accounts` が配列でない。
    メールやチャットで本文に貼られたものを保存し直すと起きる。受け取ったファイルをそのまま使う。
    版の新旧両方の項目がある場合は、同じ整数かどうかも確認する。
  - `unsupported_format` → `payload.akf_version`（旧名 `payload.format`）がないか、
    対応する整数（1 または 2）でない。署名確認前の入力値は記録しない。
    発行元に版とアプリの対応を確認する。
  - `public_key_missing` → このビルドに検証用の公開鍵が入っていない。公開鍵はソースに無く、fat を作る配布者がビルド時に
    env `DOGGIES_ACTIVATION_PUBLIC_KEY` で渡し、同梱 core の `activation_public_key.pem` に焼き込む。配布物の作り方の
    誤りで、利用者の操作では直らない。開発の実行（`make desktop-dev`）では、起動時の同じ env を読む。
  - `bad_signature` → 署名が合わない。中身を書き換えた、別の鍵で署名した、鍵を入れ替える前の版のアプリで読んだ。
    改行や字下げが変わっただけでは落ちない（確かめる前に並べ直す）。
  - `not_yet_effective` → `effective_from` より前。`checked_at` と比べる。PC の時計が遅れていても起きる。
  - `expired` → `expires_at` を過ぎた。更新のファイルを発行して読み込む。
  - `account_not_listed` → `account` と一致する記録が `accounts` に無い。PC の買い替え・代替機・PC の名前の変更・
    ユーザー名の変更・ドメインへの参加と離脱で起きる。`account` の値を窓口に送り、発行し直す。大文字と小文字は区別しない。
  - `store_unwritable` → 置き場へ写せなかった（`error` に OS エラーの型名。置き場がリンクなら `store_is_link`）。
- desktop の applog には `[activation] <phase>: allowed=… results=…` が残る（`phase` は `startup` / `recheck` / `import`）。
  `[activation] <phase>: failed: …` は、CLI が結果を返さずに終わった（同梱 core を起動できない等）。このときは RunLog が無い
  ことがある。`[activation] bundled-deps: install started` は、許諾が通った後に同梱の依存パックから依存を入れ始めた
  （続きは「依存パックから入れたモデルと plugin」の手引き）。
- 止める相手は悪意のない横展開で、PC の時計を戻す・環境変数を書き換える・アプリを改造する回避は止めない（契約で扱う）。
  契約したアカウント数の上限を守るのは発行の道具で、アプリは一覧にあるかどうかだけを見る。

### 利用実績の集計名が期待と異なるとき

形式 1 では端末の `name`、形式 2 では `target.username` を
`activation_checked.account.name` と照合する。集計には、`ok` のファイルで
この端末に一致する行の `alias.name` だけを使う。別名自体は診断ログに残さない。
有効な別名が複数あるときは発行日時が最新のもの、同時なら辞書順の先頭が選ばれる。
別名がなければ、個人索引と同じ OS 由来の `user@host` を使う。
発行者には、この端末に一致する行と `issued_at` の確認を依頼する。
