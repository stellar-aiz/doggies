### LLM が何を書いたか・なぜそうしたか（全 verb、#2479）
- `tool_use.input` → そのツール呼び出しの**入力の全文**（書いた本文、`Edit` の `old_string` / `new_string`、コマンドの全文、読んだファイルのパス）。Codex では書き換えが `input.changes[]`（`path` / `kind` / `diff`、全ファイル）、画像を見たことが `tool: "Read"` の `input.file_path` で残る。**試みた入力**であって、反映されたかは同じ `tool_use_id` の `tool_result.is_error` で確かめる。
- `input_truncated: true` → 1 件 256 KiB を超えたので削った印。`input_bytes` が削る前の大きさ。長い欄ほど多く削り、各欄は先頭が残って末尾に `…[truncated N bytes]` が付く（短い欄はそのまま）。`input` が**文字列の配列**なら、構造だけで上限を超えたので欄の名前だけを残した。
- `assistant_text` → ツール呼び出しの合間とターン最後に LLM が**明示的に書いた文**（`text`。削ったときは `text_truncated` / `text_bytes`）。`tool_use` と届いた順に並ぶので、「画像を見た → 何と書いた → 何を直した」を順にたどれる。Codex は `phase`（`commentary` / `final_answer`）が届いたときだけ付く。内部の思考（thinking / reasoning）は残さないので、**判断理由の完全な記録ではない**。文が無いことは「理由が無かった」ことを意味しない。
- Codex の記録は turn の終わりにまとめて書く。**turn が失敗するとその turn の `tool_use` / `assistant_text` は 1 件も残らず**、記録の時刻は個々の操作の時刻ではなく turn の終わり。
- `omitted` → 応答をログに残さない実行で、書く前に落とした欄の名前（`text`・`input`・`input_hint`・`content_preview`・`result`・`errors`）。値が無いのは記録の失敗ではない。CLI のエラーの説明（`result`・`errors`）も落ちるので、原因は同じイベントの `subtype`・`reason` などの残った欄と `claude-stderr.log` で確かめる。
- `omitted` が無い実行では、本文・差分・コマンドは伏せずに残る（秘密が混じればそのまま残る）。調査結果を外へ出すときは引用の範囲に気を付ける。

### 文脈量と圧縮（context_usage / context_compacted、#2667・#168）
- `context_usage` → turn の終わりの文脈量（`total_tokens` / `max_tokens` / `percentage`）。Codex は自動圧縮の閾値と有効かどうかを返さないので、`auto_compact: "not_reported_by_provider"` が付く。
- `context_compacted` → 会話の途中で古いやり取りが要約（圧縮）された印で、1 回の圧縮につき 1 行。`pre_tokens` / `post_tokens` が圧縮前後の文脈量、`duration_ms` が圧縮にかかった時間。文脈メーターが急に下がったときは、この行があれば圧縮であって不具合ではない。要約の本文は残さない。
- Claude と Codex は同じ共通の部品（`record_context_compacted`）で書く。値を取れなかった項目の名前は `missing_fields` に、受け取ったが残さなかった項目（型が違う値、要約の本文 `user_context` など）の名前は `dropped_fields` に入る。Claude は値を CLI から受け取る。Codex は圧縮の知らせに数値が無いので、前後の文脈量を前後に届いた使用量の通知から取る（例: 圧縮後に通知が来ないまま turn が終わった → `missing_fields` に `post_tokens`）。Codex の `trigger` は常に `auto`（Doggies は手動の圧縮を呼ばない）。
