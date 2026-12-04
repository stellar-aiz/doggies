### 議事録メンテ（correct）が中断された
- `.doggies/chat/shepherd/correct/in-flight/` にマーカーが残っている → そのターンは**完走していない**（#1999）。`summary.json` の `status` が `running` のまま止まっている run と対応する。原因はアプリ終了・クラッシュ・PC スリープでの SIGKILL。`session_id` があれば `doggies shepherd correct --resume <session_id> --minutes-path <rel> -- <project>` で続けられる。マーカーが溜まっているなら、そのぶんユーザーの依頼が失われている。
- **マーカーが残っていて、かつ対象議事録が書き換わっている**ことはありうる（SIGKILL なので、モデルが既に当てた編集はディスクに残る）。「中断＝未反映」と断定しない。`tool_use` に `Edit` / `Write` が出ていれば、その時点までに書き換えを**試みている**。反映されたかは同じ `tool_use_id` の `tool_result` の `is_error` で確かめる（`tool_use` は呼び出しの記録で、成否は持たない）。
