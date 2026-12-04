### 同じセッションの会議後処理が既に走っていて断った（#2893）

同じ録音セッションの会議後処理（文字起こし → 議事録）は同一マシンで同時に 1 本だけ。listen / join の host は録音開始から会議後処理の終了まで、`regenerate-minutes` / `ingest` は実行中だけ、`.doggies/shepherd/session-locks/<session_ts>.lock` を OS のロック（他の犬の会話セッションと同じ `commands/session_lock`）で持つ。持ち主はプロセスが開いている handle そのもので、プロセスが死ねば OS が解放する（pid の生死で判定しない。ロックファイルは残るが空で、消さなくてよい）。後から来た方は待たずに断る。

- 作り直しの run に `post_meeting_refused`（`reason`、`session_lock_unavailable` なら `cause`）があり summary が `failed` → 断った。wire の `post_meeting_failed` にも同じ `reason` が載る。
  - `reason=session_busy`: 別の生きている処理が持っていた。**不具合ではない**（二重に走らせないための拒否）。相手は同じ `session_ts` を持つ他の run（`*-listen` / `*-join` / `*-regenerate-minutes`）で、その RunLog が `running` のまま終わっていないもの。相手の run が終わっていれば再実行できる。
  - `reason=session_lock_unavailable`: ロックを取れなかった（`cause` は `commands/session_lock` の理由名。`lock_io_failure:*` は OS のエラー、`aliased_lock_entry` / `reparse_entry` は別名の混入、`invalid_session_key` は session_ts の形式）。`.doggies/shepherd/session-locks/` が作れない・書けない権限や同期ストレージの問題を疑う。処理は始めていない。
- 同じ run の `resource`（`component=session_lock`、`reason=lock_acquired` / `lock_refused` / `lock_released`、`lock_name`）が取得・拒否・解放の生の記録。
- listen の `listen_failed` に同じ `reason` があれば、録音を始める前に断った（同じ `session_ts` を別の処理が持っていた。通常は起きない）。
- 相手の run が終わっているのに `session_busy` が続くなら、その run のプロセスが handle を持ったまま残っている（ゾンビ）。`shepherd abort`（#2892）か強制終了で止める。
- `shepherd list-recordings --json` の各録音の `busy`（#2931）は、その時点で別の処理がロックを持っていたか（未議事録の録音だけ、ロックを一瞬取って返して確かめる。RunLog は開かない）。desktop はこれで「議事録化を実行」を無効にし「会議後処理中」と見せる。`busy: true` なのに同じ `session_ts` の `running` な run が無ければ上のゾンビ。`busy: null` は確かめられなかったで、`busy_error` が理由名（`session_lock_unavailable` の `cause` と同じ語彙）。同じ理由は stderr に `doggies: shepherd list-recordings: セッション <ts> の処理中を確かめられません（<理由名>）` と 1 行出る（desktop 経由なら applog に残る。画面は「確かめられませんでした」とだけ出す）。未議事録の録音は一覧のたびに確かめるので、初回の一覧で `<session_ts>.lock` ができる（空のまま残ってよい）。Windows は権限で開けない（`EACCES`）も「持たれている」側に倒すので、`busy: true` が続くときは置き場の権限も疑う。一覧の確認が本物の処理と同じ瞬間に重なると、本物の側が `session_busy` で断られることがある（再実行で通る。desktop は自分の作り直しジョブ中は一覧を取り直さない）。
- Zoom のコンテナ前段（コンテナ内の listen）はロックを取らない。host の `join` run が持つ。
