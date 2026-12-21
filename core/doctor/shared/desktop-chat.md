## Desktop の会話のイベント（#3437）

desktop の Husky と Doberman の会話では、子プロセスの stdout のイベントが applog に `conversation event dog=<犬> job_id=<id> event=<名前> turn_key=<tk>` として 1 件 1 行で残る。
返答の断片（`response_text_delta`）だけは 1 件ずつ書かず、件数だけを書く。断片の中身と時刻は、子の RunLog（`doggies doctor husky` / `doggies doctor doberman` が読む）にある。

- `event=response_text_done ... deltas=<件数>` は、返答のかたまり（1 つの文のブロック）に届いた断片の数。1 ターンに複数のかたまりがあれば（ツールの前の文と最後の答えなど）、かたまりごとに 1 行出る。
- `event=response_finished` / `turn_completed` / `turn_stopped` / `turn_failed` / `turn_rejected` / `command_rejected` の行に `deltas=` が付くのは、かたまりが閉じる前に止まった・失敗したときだけで、まだ数えていない断片の数。
- `conversation deltas_unlogged dog=<犬> job_id=<id> deltas=<件数>` は、ターンの終わりのイベントが来ないまま子プロセスが終わり、数えていない断片が残っていた。
- 古いターンや別の会話あての断片は数えず、従来どおり `conversation stale_turn` / `conversation mismatched_chat` の warn が出る。
- `command_rejected` の `reason=turn_in_progress`（Husky・Doberman 共通。子の RunLog では `stdin_rejected` も並ぶ）は、同じ会話で前の依頼が受理済み・実行中（停止の結果待ちを含む）のうちに届いた依頼を断った。断った依頼は後から実行しない（Issue #386）。Desktop と端末の画面は前の依頼が終わるまで送らないので、出ていれば送り手（生の JSON Lines を書くスクリプトなど）が前の依頼の終わりを待たずに送っている。
- `command_rejected` の `reason=invalid_json` / `not_an_object` / `line_too_large`（Husky・Doberman 共通。子の RunLog では `stdin_rejected` も並ぶ）は、標準入力の 1 行が JSON として読めない（不正な UTF-8 を含む行も、置き換えずにここで断る）・JSON のオブジェクトでない・64 MiB を超えた。超えた行は残りを読み捨て、次の行から読み続ける。空の行は無視する。`error` の `reason=stdin_reader_failed` は、標準入力の読み取り自体が失敗した（`kind` に例外の型）。どちらの犬も同じ読み手（`commands/conversation_host.stdin_commands`、Issue #388）を使う。
