## 会話のロック（session_lock・#201・#204）

同じ会話・会議を同時に 2 つの処理が書かないよう、処理の間だけ OS のロックを持つ（犬の名前を持たない共有の `commands/session_lock`）。持ち主はプロセスが開いている handle で、プロセスが死ねば OS が解放する。ロックファイルは空のまま残り、消さなくてよい。

- **置き場。** Windows の Husky の会話は、project の外の利用者の端末内の領域 `<Local AppData>\doggies\session-locks\<project の実体の hash>\husky\<会話の鍵>.lock` に置く（#201。Doberman の会話・提案（固定の鍵 `sk1-000…0`）・context（`context-files.lock`）・Patrol（`patrol.lock`）も同じ領域の `…\doberman\` に置く。#204。Box Drive などの同期クライアントが、持たれ続けるロックファイルを上げられずに通知を出し続けたため）。`<Local AppData>` は OS がその OS ユーザーに返す Known Folder（通常 `C:\Users\<名前>\AppData\Local`）で、環境変数 `LOCALAPPDATA` は読まない。環境の違うプロセスが別のロックに着かないため。`<project の実体の hash>` は、開いた project のフォルダについて OS が返す実際の場所から作るので、別名ドライブ（`subst`・割り当てたドライブ）や大文字小文字の違いで開いても同じ会話は同じロックになる。ロックを持つ間は project のフォルダを開いたまま持つので、会話中は project とその親のフォルダの名前を変えられない（Windows が「使用中」で断る。名前が変わると別のロックに着くため）。会話を閉じれば変えられる。排他は同じ端末・同じ OS ユーザーの中だけ。Windows 以外の Husky・Doberman（会話・提案・context は `.doggies/chat/doberman/session-locks/`、Patrol は `.doggies/doberman/patrol.lock`）と、すべての OS の Shepherd の会議は、今までどおり project の `.doggies/` の下に置く。
- RunLog の `events.jsonl` の `resource{component: session_lock, reason, lock_name, location, cause, error_type, errno, winerror}`: `reason` は `lock_acquired` / `lock_released` / `lock_refused`。`location` は `project`（project の下）/ `local_area`（端末内の領域）。
- `lock_refused` で `location: local_area`:
  - `cause: local_area_unavailable`: OS が Local AppData の Known Folder を返さなかった、または絶対パスでなかった（`winerror` が OS の理由）。project に代わりのロックは作らず、会話を始めない（記録も変えない）。利用者のプロファイル（移動プロファイル・フォルダのリダイレクト）を確かめる。
  - `cause: project_identity_unavailable`: project のフォルダを開いて実際の場所を引けなかった（`error_type` / `winerror` が OS の理由）。パスの綴りで代用しない。
  - `cause` が空で `error_type` がある: 端末内の領域のフォルダを作れない・開けない（権限、リンク）。同じ時刻の `directory_pin_refused{operation, path}` の `path` が端末内の領域からの相対名（`doggies\session-locks` など）で、どこで断られたかを示す。
- `SessionBusy`（会話の画面では「別の処理がこの会話の状態を使用中です」）は、ほかのプロセスが同じ会話を持っている。
- **旧版からの更新。** #201 より前の版は Windows でも Husky のロックを project の `.doggies\chat\husky\session-locks\` に、#204 より前の版は Doberman のロックを `.doggies\chat\doberman\session-locks\` と `.doggies\doberman\patrol.lock` に置く。新旧の版は互いのロックを見ないので、旧版の desktop・CLI・処理中の会話をすべて終えてから新しい版に入れ替える（`docs/desktop-app.md` の「配布と更新」）。旧い置き場に残ったロックファイルは使われず、一括では消さない。
