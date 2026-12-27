## 診断対象

例外が RunLog の外へ伝わると、`summary.json` の `trace_frames` に本体のモジュール・
関数・行番号が直近 16 段まで残る。強制終了や例外の捕捉では残らないことがある。
任意の不具合報告（`doggies doctor report`）では現在の配布コードと照合できる位置だけを
提供する。`report_preview` は確認用で、確認後に記録が変化した場合もこれを返す。
`report_created` の `path` は端末上の ZIP の場所であり、ZIP の中身には含めない。
メールを作成するのは本人がデスクトップで操作したときだけ。送信は本人に委ねる。

- `summary.json` — 開始/終了時刻・最終 `status`・集計値（`turn_count` / `total_cost_usd` 等）。費用を返さない provider の turn は `cost_unreported_turns` に数え、全 turn 不明なら `total_cost_usd` を出さない。混在時の金額は判明分のみ。
- `events.jsonl` — 時系列イベント（1 行 1 JSON。`event` 名・`level`・`stage`・`payload`）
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

**`<案件ログ>/tool/{YYYYMMDD-HHmmss}-{plugin}-{name}/` も対象**（plugin の host 道具の呼び出し。`doggies tool <plugin>:<name>` が利用者の権限で動かしたスクリプトの run で、中身は `summary.json` / `events.jsonl` に加えて `request.json`（渡した封筒）/ `result.json`（道具の答え、無ければ core が補った物）/ `tool_stdout.log`）。語彙と `tool_refused.reason` の読み方は`shared/build.md` の「plugin の host 道具の呼び出し（#2441）」の項。shepherd の run と混ぜず、置き場ごとに新しい順に選ぶ。

- `summary_write_failed`（level `warning`）は、`summary.json` を最後まで書き換えられなかった記録（#41）。
  OneDrive などの同期クライアントが一時ファイルを掴むと、Windows の置き換えが共有違反
  （`winerror=32`）かアクセス拒否（`5`）で失敗する。この 2 つは短く待って最大 5 回まで試し、
  それでも通らなかったときと、ほかのエラーのときに出る（`error_type`・`errno`・`winerror`・`attempts`）。
  この行がある run、または `summary.json.tmp` が残っている run は、**`summary.json` を信用しない**
  （`status` が `running` のままでも実行が続いているとは限らない）。最後の状態は `summary.json.tmp` を読む。
