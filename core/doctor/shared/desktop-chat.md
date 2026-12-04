## Desktop の会話のイベント（#3437）

desktop の Husky と Doberman の会話では、子プロセスの stdout のイベントが applog に `conversation event dog=<犬> job_id=<id> event=<名前> turn_key=<tk>` として 1 件 1 行で残る。
返答の断片（`response_text_delta`）だけは 1 件ずつ書かず、件数だけを書く。断片の中身と時刻は、子の RunLog（`doggies doctor husky` / `doggies doctor doberman` が読む）にある。

- `event=response_text_done ... deltas=<件数>` は、返答のかたまり（1 つの文のブロック）に届いた断片の数。1 ターンに複数のかたまりがあれば（ツールの前の文と最後の答えなど）、かたまりごとに 1 行出る。
- `event=response_finished` / `turn_completed` / `turn_stopped` / `turn_failed` / `turn_rejected` / `command_rejected` の行に `deltas=` が付くのは、かたまりが閉じる前に止まった・失敗したときだけで、まだ数えていない断片の数。
- `conversation deltas_unlogged dog=<犬> job_id=<id> deltas=<件数>` は、ターンの終わりのイベントが来ないまま子プロセスが終わり、数えていない断片が残っていた。
- 古いターンや別の会話あての断片は数えず、従来どおり `conversation stale_turn` / `conversation mismatched_chat` の warn が出る。
