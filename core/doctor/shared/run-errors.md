## 診断対象

- `summary.json` — 開始/終了時刻・最終 `status`・集計値（`turn_count` / `total_cost_usd` 等）。費用を返さない provider の turn は `cost_unreported_turns` に数え、全 turn 不明なら `total_cost_usd` を出さない。混在時の金額は判明分のみ。
- `events.jsonl` — 時系列イベント（1 行 1 JSON。`event` 名・`level`・`stage`・`payload`）。**実行中はここに無い**（Issue #540。下の「events.jsonl が無い run」）
- `claude-debug.log` — LLM SDK の生ログ（認証エラー等を確かめる最終手段。大きいので末尾だけ見る）
- `confined-stderr.log` — confined 子プロセスの生 stderr（檻の中で落ちた本当の理由。大きいので末尾だけ見る）

- `turn_process_error`（level `error`）は CLI の非 0 終了に伴う SDK の
  `ResultError` を捕捉した記録。`subtype` は結果の分類、`terminal_reason` は
  終端理由、`api_error_status` は API の HTTP 状態、`errors` は CLI の説明、
  `exit_code` は終了コード。フィールドの欠落だけから原因を断定しない。
  エラーの結果メッセージを受信した `turn_error_result` とは別の経路で、
  すべての失敗に両方が出るわけではない。例外本文には stderr の末尾と
  `full log` の場所が載る。全文は同じ RunLog の `claude-stderr.log` で確認する。
- `backend_failure`（level `error`）は backend が接続・応答に失敗した記録。`reason`・`phase`
  （`connect` / `query` / `turn`）・`error_type`（SDK の例外の型）。Claude の接続の失敗では、
  元になった例外の型を `cause_type`、OS のエラー番号を `cause_errno`・`cause_winerror`
  （Windows だけ）に残し、例外本文にも `cause:` の行が載る（#3358）。
  `error_type=CLINotFoundError` は「Claude Code が無い」とは限らない。SDK は起動時の
  `FileNotFoundError` をすべてこの型に包む。`cause_winerror=206` はコマンドラインが長すぎて
  Windows が起動を拒んだこと、`2` は実行ファイルが無いこと。CLI が起動していないので
  `claude-stderr.log` は作られない（例外本文の `full log` が指すファイルが無くても異常ではない）。
  Codex のターンが失敗で終わったときは、provider の分類名を `provider_cause`（`codexErrorInfo` の名前）、
  HTTP ステータスを `http_status`、provider のメッセージ（500 字まで）を `message` に残す（#32）。
  `reason=provider_rate_limited` は、Codex 自身の再試行が HTTP 429（`responseTooManyFailedAttempts`）で尽きた
  記録。提供元の一時的な混雑で、待ってから同じ依頼を送り直せば通りうる。利用上限（`provider_spend_limit`）とは
  違い、プランや残高の問題ではない。同じ時刻に自動整備などが同じ接続先を並行して呼んでいないかを見る。
  それ以外の分類名は `reason=provider_error` のまま `provider_cause` で区別する。
- `turn_execution_stopped`（level `error`）の `reason=provider_spend_limit` は、provider 側の利用上限でターンが止まった記録。
  Claude は `subtype`・`result`、Codex は `provider_cause`（`usageLimitExceeded`）と CLI の文 `result` を残す（#3496）。
  再試行しても直らないので、上限が戻るのを待つか、プランや残高を確認する。
- `system_prompt_file`（level `info`）は、Windows で指示文が `limit_chars` を超えたため、
  引数ではなく一時ファイルで Claude に渡した記録（#3358）。`chars` は指示文の文字数、`file` は
  一時フォルダ（檻の子では session tmp）に作ったファイルの名前。この行が無い run は従来どおり
  引数で渡している。ファイルは終了時に消す。消せなければ `system_prompt_file_cleanup_failed`
  （level `warning`。`file`・`error_type`・`errno`・`winerror`）が出る。中身は `core/` の宣言の
  写しで秘密は含まない。残っていれば一時フォルダから消してよい。

**`.doggies/logs/tool/{YYYYMMDD-HHmmss}-{plugin}-{name}/` も対象**（plugin の host 道具の呼び出し。`doggies tool <plugin>:<name>` が利用者の権限で動かしたスクリプトの run で、中身は `summary.json` / `events.jsonl` に加えて `request.json`（渡した封筒）/ `result.json`（道具の答え、無ければ core が補った物）/ `tool_stdout.log`）。語彙と `tool_refused.reason` の読み方は`shared/build.md` の「plugin の host 道具の呼び出し（#2441）」の項。shepherd の run と混ぜず、置き場ごとに新しい順に選ぶ。

- `summary_write_failed`（level `warning`）は、`summary.json` を最後まで書き換えられなかった記録（#41）。
  OneDrive などの同期クライアントが一時ファイルを掴むと、Windows の置き換えが共有違反
  （`winerror=32`）かアクセス拒否（`5`）で失敗する。この 2 つは短く待って最大 5 回まで試し、
  それでも通らなかったときと、ほかのエラーのときに出る（`error_type`・`errno`・`winerror`・`attempts`）。
  この行がある run、または `summary.json.tmp` が残っている run は、**`summary.json` を信用しない**
  （`status` が `running` のままでも実行が続いているとは限らない）。最後の状態は `summary.json.tmp` を読む。

## events.jsonl が無い run（Issue #540）

同期クライアントが書きかけの版を複製しないよう、`events.jsonl` は実行中は端末内の作業分に書き、終了時に一度だけ run のフォルダへ置く。

- 置き場: host の実行は `~/.doggies/runlogs/<案件の識別子>/<犬>+<run_id>.jsonl`、檻の子は session tmp の `doggies-runlogs/` の中。`doggies doctor husky` / `doberman` / `shepherd` の機械的な集計は、同じ端末なら作業分も読む。**別の端末で起きた実行の作業分は読めない**。
- run のフォルダに `events.jsonl` が無く `summary.json` の `status` が `running` なら、実行中か、強制終了してまだ回収していないかのどちらか。同じ端末で同じ案件の犬を次に動かすと回収する。
- `summary.json` の `events_unplaced`（`reason`・`errno`・`bytes`）は、終了時に配置できなかった記録。後から回収できてもこの欄は残るので、`events.jsonl` があれば回収済み。
- `runlog_events_recovered`: 前の実行の作業分を回収した記録。`recovered`（`<犬>/<run_id>`）・`recovered_count`・`kept`（残した run の `run`・`reason`・`errno`・`bytes`・`path`）・`kept_count`・`kept_bytes`。一覧は 20 件まで。
- `reason`: `existing_differs` は run のフォルダに別の内容の `events.jsonl` がある（どちらも変えていない。`path` の作業分と見比べる）、`run_dir_missing` は run のフォルダが消された（要らなければ `path` を消してよい）、`PermissionError` などの例外名は置き場の権限か同期クライアントの占有。
- `runlog_spool_unavailable`（level `warning`。`reason`・`errno`・`winerror`）: 端末内の置き場を使えず、run のフォルダへ直接追記した。この run では `events 2.jsonl` のような複製が増えうる。`reason` が例外名なら `~/.doggies` の権限と空き容量を見る。`session_tmp_not_given` は、檻の子が置き場を渡されていない（host と子の版が違う）。
