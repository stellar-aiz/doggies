### Slack の初投稿が「⛔️ …」に書き換わった（途中中断 / 会議に入れなかった）
- `slack_thread_marked_abandoned` → run が途中で終わったので初投稿を書き換えた（#2196）。`payload.reason` が終わり方、`payload.thread_ts` が書き換えた初投稿:

| `reason` | 終わり方 |
|---|---|
| `gate_submitted_empty` / `gate_quit_key` / `gate_interrupt` / `gate_eof` / `gate_no_result` | 会議後処理の選択画面で何も選ばず確定・`q`・Ctrl+C・入力終端・結果なし（利用者の「何もせず終了」） |
| `no_transcript_and_no_audio` | 文字起こしも録音も空で会議後処理をスキップした |
| `interrupted` | listen / join 中の中断（KeyboardInterrupt・キャンセル） |
| `error` | listen / join 中の例外。同じ run の `error` イベントに真因 |
| `audio_never_ready` | 音声を一度も取得できなかった（入室失敗等）。`listen_failed` の `error` に真因 |
| `container_exit` | Zoom などコンテナ join で、コンテナが 0 以外で終わった（退出前の異常終了、または 2 回目の Ctrl+C による強制終了）。同じ run の `container_exited` に exit code |
| `post_meeting_cancelled` | 議事録生成中の 2 回目 Ctrl+C による中止 |

- `slack_thread_marked_join_failed` → **会議に入れないまま終わった** run なので、初投稿を「⛔️ 会議に入れませんでした（理由）」へ書き換えた（#2201）。`payload.reason`:

| `reason` | 終わり方 |
|---|---|
| `audio_never_ready` | listen / Teams join で音声を一度も取得できなかった（入室拒否・lobby timeout・STT 起動失敗）。真因は `listen_failed` の `error` |
| `join_not_confirmed` | コンテナ join（Zoom 等）で、host がコンテナの入室確定を最後まで観測できなかった。同じ run に `container_join_confirmed` が無いことと対応する |

- 書き換えは **1 run で 1 回**。入室に失敗した run では「会議に入れませんでした」が勝ち、後から来る `container_exit` / `error` は `slack_thread_mark_abandoned_skipped`（`reason="already_marked"`、`payload.requested` に後から来た理由）として残る。

- `slack_thread_mark_abandoned_skipped` → 書き換えを試みたがしなかった。`payload.reason` が `no_channel`（Slack 未設定）/ `no_parent`（初投稿が無い。Slack 未設定か開設に失敗した run で、後者なら `slack_thread_open_failed` が直前にある）/ `already_marked`（同じ run で既に書き換え済み。`payload.requested` は後から来た理由）/ `unsupported`（書き換えを試みたが、どの宛先の部品も `update_card` に対応しておらず初投稿は書き換わっていない。同じ run の `notification_delivery_summary`〔`operation=update_card`〕も `unsupported`）/ `missing_parent`（どの宛先でも初投稿の参照が欠けていて飛ばした。同 summary は `skipped`。初投稿は書き換わっていない）。この 2 つのときは `slack_thread_marked_*` は残らない。
- `slack_thread_marked_abandoned` / `slack_thread_marked_join_failed` があるのに Slack 上で書き換わっていない → 同じ run の `slack_update_failed` を見る（書き換え API の失敗はそちらに残る）。
- 議事録の生成失敗（`post_meeting_minutes_failed`）では書き換えない。初投稿が「起動した」表示のまま残っていても、それだけで「実行中」とは限らない。
