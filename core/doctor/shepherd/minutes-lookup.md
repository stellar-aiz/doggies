### 議事録済みの会議が「未議事録」に見える・移動した議事録の探し直し（#3223）

`.post-meeting-result.json` の `minutes_rel` が指す先に議事録が無いと、Shepherd は `1_Communication/Minutes/` 以下を同じファイル名で探し直す（記録は書き換えない。他の犬が議事録を月別・年別フォルダへ移すため）。`Minutes/` 以下の `.md` は、名前（`INDEX.md` を含む）や先頭の frontmatter によらず、すべて議事録として数える（ドットで始まるもの・リンクの先は除く。doggies の目次は `.doggies/index/` の下だけ）。

- 会議後処理の run の `minutes_lookup`（`stage=post_meeting`、`session_ts`、`candidates` = 見つかった同名の議事録の project 相対パス）の `outcome`:
  - `moved`: 同名が 1 件だけ見つかり、それを議事録として使った（正常）。
  - `ambiguous`: 同名が 2 件以上あり、どれも選ばなかった → その会議は「未議事録」に見える。`candidates` のどれかを消すか改名すれば戻る。
  - `missing`: どこにも無かった（消された）→「未議事録」。
- `shepherd list-recordings` は RunLog を開かない。`ambiguous` のときだけ stderr に `doggies: shepherd list-recordings: セッション <ts> の議事録を同名の候補から選べません（<候補>）` と 1 行出る（desktop 経由なら applog に残る）。`moved` と `missing` は出さない（移動後は `moved` が当たり前になるため）。
