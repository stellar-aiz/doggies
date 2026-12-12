### チャットの議事録が無い・古い・二重にある（#161）
`doggies shepherd chat-minutes` は、`doggies connector fetch` が取り込んだ会話から 1 日 1 つの議事録を作る。記録は `.doggies/logs/shepherd/<時刻>-chat-minutes/`。会話を取ってくる側の失敗はここに出ないので、共有の手引きの connector の節を見る。
- `chat_minutes_input`（1 行。level warn は `skipped_runs` か `state=unreadable` があるとき）: `connectors`・`threads`・`runs`（読めた回の数）・`pending`（作る日）・`unchanged`（前に作ったときから発言が変わっていない日の数）。
  - `threads=0`: 取り込んだ会話が無い。先に `connector fetch` を実行する。
  - 期待した日が `pending` に無い: 発言が変わっていないので作らない（仕様）。その日の会話が取り込まれていないこともある。
  - `skipped_runs[{connector, run, reason}]`: 読めずに飛ばした回。`invalid_response` = 形が違うかリンク、`response_too_large` = 64 MiB 超、ほかは例外の名前（`FileNotFoundError` = 回のフォルダに `threads.jsonl` が無い）。その回だけにあった発言は議事録に入らない。
  - `state`: `read` / `absent`（初めて）/ `unreadable`（`.doggies/shepherd/chat-minutes.json` が壊れているかリンク。全部の日を作り直す。改名・移動した議事録は見つけられないので、同じ日の議事録が 2 つできることがある）。
- `chat_minutes_day`（作る日ごとに 1 行）: `date`・`messages`（その日の発言の数）・`earlier`（経緯として添えた発言の数）と `outcome`。
  - `created` = 新しく作った / `rebuilt` = 同じファイルを作り直した。`path` が保存先、`minutes_id` が議事録の ID。`id_source=issued` なのに `rebuilt` なら、前のファイルの先頭の ID が消えていた（`id_issued_reason`）。`rejected`・`empty`・`fields_block`・`field_errors` は会議の議事録のタグと同じ読み方で、話題や参加者が付かなかった理由。
  - `skipped` + `reason=nothing_decided`: 決定も依頼も未決の論点も無いと LLM が判断した。発言が変わるまで試さない。作らせたいときは `chat-minutes.json` のその日の項目を消す。`kept_minutes=true` は、前に作った議事録をそのまま残したこと。
  - `failed`: 前の議事録と状態は変えていない。次の実行でもう一度試す。`reason`: `empty` / `no_topic_heading` / `has_title` = 応答を議事録にできない（出し直しを 1 回させた後）、`minutes_unreadable` = 前に作った議事録が見つからず、読めない議事録がある（二重に作らないために止めた）、ほかは例外の名前で `error` が説明。
- `chat_minutes_invalid_response`（warn）= 応答が議事録の形でなく、1 回だけ出し直させた。`chat_minutes_existing_topics` = 依頼に入れた既存の話題の件数（`from_chat` はチャットの議事録のタグから、`count` と `sources` は目次から）。`post_meeting_turn_transport_error` は共通の再送の記録で、ここでも出る。
- 議事録の場所は ID で探すので、利用者の改名や、整理による移動の後も同じファイルを作り直す。タグの `id` を消したか、ファイルを消した後に発言が増えると、新しく作る。`20261210_チャット_2.md` のような番号は、同じ名前の、自動で作った物でないファイルがあったとき。
- 取り込んだ会話の本文と発言者の名前は、上の記録には残さない。LLM が書いた議事録の文は、ほかの stage と同じく `assistant_text` に残る。
