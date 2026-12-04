## 会議中の private chat（#2005）
#3288 以降は準備結果を表示専用とし、チャットには質問と現存する会話・共有メモリだけを渡す。空の文字起こし追尾と旧 `tool` IPC は廃止。過去の `worker-events.jsonl` の `event=tool` は当時の活動記録として読めるが、新しい受信側は無視する。モデル通知は `stage=pre-meeting` / `phase=pre` のみ。

Desktop の `--backyard-chat` は `chat_available` で開始可否を通知する。`chat_message` / `chat_reply` はユーザー専用 wire であり、助言・会議 chat・議事録の配信ではない。質問本文・回答を診断報告へ引用しない。送信専用 `chat` RunLog の `info`（action=accepted/rejected、reason）と会議 RunLog の worker 起動・失敗を突き合わせる。`chat.ready` が無い／host停止センチネルがあると送信は拒否される。正常終了で chat.jsonl / chat-reply.jsonl / chat.ready を削除する。session ディレクトリの `worker-events.jsonl` は worker が host へ運ぶ観測 event（pre-meeting・考え中・spine。1 行 1 JSON で `"event"` キー付き）で、終了後も残る。#3185 より前の session では同じ役のファイルが `advice.jsonl` という名前で、会議中の助言の行（`"event"` キーの無い行）も混ざっている。クラッシュ時に残った IPC を診断で無断再送しない。
