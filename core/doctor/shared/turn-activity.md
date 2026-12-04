### LLM が何を書いたか・なぜそうしたか（全 verb、#2479）
- `tool_use.input` → そのツール呼び出しの**入力の全文**（書いた本文、`Edit` の `old_string` / `new_string`、コマンドの全文、読んだファイルのパス）。Codex では書き換えが `input.changes[]`（`path` / `kind` / `diff`、全ファイル）、画像を見たことが `tool: "Read"` の `input.file_path` で残る。**試みた入力**であって、反映されたかは同じ `tool_use_id` の `tool_result.is_error` で確かめる。
- `input_truncated: true` → 1 件 256 KiB を超えたので削った印。`input_bytes` が削る前の大きさ。長い欄ほど多く削り、各欄は先頭が残って末尾に `…[truncated N bytes]` が付く（短い欄はそのまま）。`input` が**文字列の配列**なら、構造だけで上限を超えたので欄の名前だけを残した。
- `assistant_text` → ツール呼び出しの合間とターン最後に LLM が**明示的に書いた文**（`text`。削ったときは `text_truncated` / `text_bytes`）。`tool_use` と届いた順に並ぶので、「画像を見た → 何と書いた → 何を直した」を順にたどれる。Codex は `phase`（`commentary` / `final_answer`）が届いたときだけ付く。内部の思考（thinking / reasoning）は残さないので、**判断理由の完全な記録ではない**。文が無いことは「理由が無かった」ことを意味しない。
- Codex の記録は turn の終わりにまとめて書く。**turn が失敗するとその turn の `tool_use` / `assistant_text` は 1 件も残らず**、記録の時刻は個々の操作の時刻ではなく turn の終わり。
- 本文・差分・コマンドは伏せずに残る（秘密が混じればそのまま残る）。調査結果を外へ出すときは引用の範囲に気を付ける。
