### 議事録メンテ（correct）が対象を取り違える / 反映されない
- `permission_decision` が `decision="deny"` / `reason="path_outside_minutes_target"` → モデルが**対話の対象ではない議事録**へ書こうとして機構に弾かれた（#1998 の gate が働いた記録＝正常）。`payload.hint` に試みた先が載る。ただし**繰り返し出ているなら対象の指定が利用者の意図と食い違っている**疑いがあるので、`minutes_path` と利用者が開いていた議事録を突き合わせる。
- `minutes_offtarget_write` が `level="error"` → **対象外の議事録が実際に書き換わった**（gate の穴。run は `failed`）。`payload.paths` が書き換わった相対パス、`payload.target` が本来の対象。起票候補。
- `minutes_offtarget_write` が `level="warn"` / `measured=false` → 対象外書き込みの有無を測れなかった（議事録の読み取り失敗）。「変わらなかった」とは言えない。
- `minutes_changed` が `changed=false` なのに応答が「更新しました」と言っている → 提案止まり・Edit 失敗・実行不能依頼のいずれか（#1382）。同じ run の `tool_use` を見て `Edit` / `Write` が一度も出ていなければ提案止まり。
- `tool_use` の `input_hint` が `…` で始まる → 値が長かったので**先頭を落として末尾を残した**印（#1998）。パス・URL は末尾が固有なのでファイル名の特定には使える。
- `resume_state_missing`（level `error`）→ `--resume` 先の会話記録（Claude CLI の transcript）が無く、会話を続けられなかった（#2610）。CLI が `No conversation found with session ID` を返した（`payload.cli_message`）。記録の置き場は macOS の confined run なら `~/.doggies/conversations/conv-*/doggies-claude-home`。利用者には新しい会話を始めるよう案内している。記録が消える原因は置き場の削除・PC 移行・別 PC から同じ project を開いた等。加えて、会話 ID がターン間で変わると置き場の hash も変わる。#1998 以降は `--conversation-key` が会話の identity を持つので、desktop が古い（キーを渡していない）か、`--conversation-key` がターン間で揺れていないかも確かめる。
