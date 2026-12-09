## 依存パックから入れたモデルと plugin（setup_pack_*）

desktop の「AI のセットアップ」や設定画面の「ファイルから入れる」、CLI の `doggies deps ensure --pack <フォルダ>` は、
音声認識モデルをダウンロードせずに、利用者が選んだフォルダ（依存パック）から入れる。パックに `plugins/<name>/` があれば、
モデルに続けて plugin も入れる（#59）。パックは配布者が `scripts/build_deps_pack.py` で作る（`models/<モデルのファイル名>` と
`plugins/<name>/`）。導入の持ち主は `commands/deps`（どの犬のものでもない）。

- RunLog の置き場: project に属さない操作なので `~/.doggies/logs/deps/<日時>-pack/`（`dog=deps`、`run_kind=pack`）。
  #59 より前の版は `~/.doggies/logs/shepherd/<日時>-setup-pack/` に残していた。中の語彙は同じだが、新しい診断は読まない。
- 読む口: `doggies doctor env` の「依存パック」の節（`--json` の `recent_pack`）。LLM を使わず、project も要らない。直近 1 件の
  run（ディレクトリ名の時刻、同じ秒なら通し番号 `-pack-<n>` の数で一番新しい物）の `run_id`・`ok`（`summary.json` の `failed_assets` が空か）・`pack`・`pack_exists`・`missing_files`（パックに無かった
  モデルのファイル）・`succeeded_assets` / `failed_assets`・`failed_reasons`・`asset_errors[{asset, error}]`・
  `plugins[{name, outcome, version, previous_version, detail_code, message}]`・`plugins_skipped`（`plugins/` の直下で
  候補にしなかった物の名前）・`plugins_error`（`plugins/` を読めなかった理由。ふだんは `null`）を出す。人が読む表示では
  「plugins/ で飛ばした物」「plugins/ を読めない」の行。`outcome` は下の `installed` / `replaced` / `unchanged`
  か、入れなかったときの `refused`。run が無ければ `checked: false`（未検査）で、成功と取り違えない。
  `summary.json` に `succeeded_assets` が無ければ途中で終わった（`ok: null`）。
- 旧の置き場（`~/.local/share/whisper-cpp/models`）にモデルが残っていれば、同じ RunLog に `model_moved` /
  `model_move_skipped` / `model_move_failed` が `setup_pack_started` の後・写す前に出る（語彙は `doggies doctor shepherd` の手引きの
  「旧の置き場から移した音声認識モデル」）。移せたモデルは写さずに成功で終わる。
- `setup_pack_started` → 選んだフォルダ（`pack`）、フォルダがあったか（`pack_exists`）、探したファイル
  （`files[].path`、`files[].exists`）。フォルダの直下の `models/<モデルのファイル名>` を探す。`exists=false` なら、
  選んだフォルダが違うか、パックの形が違う（`models/` の 1 段下に置いていない）。`plugins[{name, path, is_dir}]` は
  `plugins/` の直下に見つけた plugin の候補（ディレクトリとリンク）。`plugins/` が無ければ `[]` で、モデルだけを入れる。
  - `plugins_skipped` → `plugins/` の直下にあったが候補にしなかった物の名前（ファイルと、`.` で始まる物。`desktop.ini`・
    `Thumbs.db`・`.DS_Store`・README など）。失敗ではない。入るはずの plugin の名前がここにあれば、フォルダでなく
    ファイル（zip のままなど）で置かれている。
  - `plugins_error`（ふだんは `null`）→ `plugins/` を読めなかった OS エラー。plugin は 1 つも入れず、アセット `plugins` の
    `setup_pack_asset_download_failed`（`failed_assets` に `plugins`、`doctor env` の `asset_errors`）で失敗に終わる。
    モデルは入れる。
- `setup_pack_asset_download_started` / `setup_pack_asset_download_completed` → 写し始めた / 照合して置き場へ置き終えた。
  名前に download とあるのは、ダウンロードと同じ進捗の語彙を使っているため。通信はしない。
- `setup_pack_asset_download_failed`（`level=error`）→ `error` が理由。
  - `依存パックにモデルのファイルがありません` → `files[].exists=false` と同じ。ダウンロードには切り替えない。
  - `サイズが合いません` → 版の違うモデルか、コピーの途中で切れたファイル。
  - `SHA256 が合いません` → 中身が壊れている。置き場には何も残らない（`.part` も消す）。
- 既に置き場にモデルがあると、写さずに `setup_pack_asset_download_completed` も出さずに成功で終わる（`summary.json` の
  `succeeded_assets` には載る）。
- `summary.json` の `succeeded_assets` / `failed_assets` が結果。失敗があると `failed_reasons` に `setup_pack_failed`。
- plugin のアセットは `plugin:<name>@<version>`（宣言の `version` が読めなければ `plugin:<name>`）の名前で、モデルと同じ
  `setup_pack_asset_*` の語彙に乗る。desktop はこの名前から入れた plugin の名前と版を出す。
  - `setup_pack_plugin_installed` → 置き場 `~/.doggies/plugins/<name>/`（`dest`）へ入れた。`outcome` は `installed`（新規）/
    `replaced`（前に `pack` で入れた版を入れ替えた。前の版は `previous_version`）/ `unchanged`（同じ中身の `pack` が
    既に入っていたので写さなかった。`files` は 0。desktop の結果の表示は「入れました」のまま）。`version`・`files`（写したファイル数）・
    `kind`（常に `pack`）・`path`（パックの中の plugin）。
  - `setup_pack_plugin_refused`（`level=error`）→ 入れなかった。置き場は変えていない（入れ替えの途中で落ちても前の版が残る。
    下の `pack_restore_failed` だけが例外）。`detail_code` が理由で、`errors[{key, message}]` と `phase` は
    `doggies plugin validate` と同じ形。
    - `manifest_missing` / `manifest_invalid` / `api_mismatch` / `doggies_version_mismatch` など → `plugin add` と同じ判定に落ちた
      （語彙は共有の手引きの `plugin_lifecycle`）。置き場には何も書いていない。
    - `not_a_directory` → `plugins/<name>` そのものがリンク（symlink・ジャンクション。先が無いものも含む）。写さない。
      ファイルで置かれた物（zip のままなど）はここへ来ず、候補にならない。`setup_pack_started` の `plugins_skipped` を見る。
    - `pack_name_mismatch` → `plugins/<フォルダ名>/` が宣言の `name` と違う。
    - `not_pack_plugin` → 同じ名前の plugin が clone か link で入っているので上書きしない。`doggies plugin remove <name>` の後に入れ直す。
    - `pack_contains_link` → パックの plugin の中にリンク（symlink・ジャンクション）がある。写さない。
    - `pack_copy_failed` → OS エラーで写せなかった（`message` に OS の理由）。パックの宣言やファイルを読めない・
      置き場に既にある同じ名前の plugin を読めない・置き場に一時フォルダを作れない・写す途中・目印の書き込みのどれか。
      パックの plugin の中に読めないフォルダがあるときもこの語で、`errors[].key` がその相対パス
      （黙って飛ばして一部が欠けた写しにはしない）。入れ替えた後の読み直しが OS エラーになったときもこの語になり、
      このときだけ置き場は新しい版に替わっている（`doggies plugin list --json` で確かめる）。
    - `pack_swap_failed` → 置き場へ据える rename が失敗した。前の版があれば戻してあり（`message` に「前の版を残しました」）、
      新規の導入なら置き場には何も無い。
    - `pack_restore_failed` → 据える rename も、退避した前の版を戻す rename も失敗した。**置き場に `<name>/` が無い状態**で、
      前の版は置き場の一時フォルダ（`~/.doggies/plugins/.staging-*/<name>/`）に消さずに残してある。その場所は
      `errors[]` の `key: previous` の `message` と `message` の本文にある。`~/.doggies/plugins/<name>` へ名前を変えると戻る。
    - `migration_pending` → 同じ名前の本体がまだ旧置き場にある（共有の手引きの「置き場の移行」）。
  - 同じ中身の `pack` が既に入っていれば、写さずに成功で終わる（`outcome: unchanged`）。「同じ」は、パックのファイルが目印の記録と一致し、
    その全部が置き場にも同じ SHA256 で在ること。ただし中身が同じでも、入れるときに断る物は `unchanged` にせず、上の
    `setup_pack_plugin_refused` で断る: `plugins/<name>` がリンク（`not_a_directory`）、今の本体では `plugin add` と同じ判定を
    通らない（本体を上げた後の `doggies_version_mismatch` など）、フォルダの名前が宣言と違う（`pack_name_mismatch`）、
    置き場の同じ名前が `pack` でない（`not_pack_plugin`）。パックのファイルが置き場で消えた・書き換わった・リンクに替わった
    （途中のフォルダがリンクの場合も）ときは同じと見なさず、入れ替える（`outcome: replaced`。`previous_version` が同じ版でも異常ではない）。入れた後に置き場へ増えただけの
    ファイル（道具が書く `__pycache__` など）は見ない。
  - 結果（`setup_pack_plugin_installed` / `setup_pack_plugin_refused`）は 1 回の run で plugin 1 つにつき 1 件。
- パックから入れた plugin は `plugin list --json` と `doctor env` で `kind: pack`。どのパックから・いつ入れたかは
  `pack{path, installed_at, files}`、`source` はパックの中の plugin のパス。置き場の直下の `.doggies-pack.json` が目印で、
  写したファイルの SHA256 を持つ。目印があっても直下に `.git` があれば `clone`（目印をコミットしてある repo を
  `plugin add <url>` で clone した物を `pack` と取り違えない）。パックの plugin の直下の `.git` は写さない。`doggies plugin update <name>` は `pack_plugin` で断る（git を持たないので、新しい版のパックを入れ直す）。
- desktop での見え方: 初回のセットアップで依存パックを選ぶと、モデルと plugin を同じ run で入れる。plugin が断られる
  （`failed_assets` に `plugin:*` か `plugins` が入る）と run は失敗で、進捗の箱は「AI のセットアップに失敗しました」と
  断られた plugin の行（理由はツールチップと診断情報）を出したまま残る。ただし Shepherd が会議を始められるかの判定では、
  失敗が `plugin:*` / `plugins` だけなら準備済みとして扱い、会議は始められる。モデル・`chromium` の失敗や、プロセス・
  spawn の失敗（診断情報の `error.source`）があれば従来どおり始められず、ペインに「音声認識アセットのセットアップに
  失敗しました」が出る。設定画面の「ファイルから入れる」は、モデルを実際に写したとき（`setup_pack_asset_download_completed`
  がモデルのアセットに出たとき）だけ「音声認識モデルを入れました。」を出す。揃っていた・plugin だけを入れ直した run では出ない。
- 入れた plugin がハスキーのおすすめ操作に出ないとき（#74）。desktop は取り込みが終わると（成否にかかわらず）、plugin の
  一覧を読み直すよう全ウィンドウに知らせる。再起動しなくても、次に開く新しい会話に出る。プロジェクト設定の plugin の入口
  （`actions.project_settings`）も同じ一覧から出るので、出ないときは同じ行を読む。desktop の applog（`[plugins]`）を読む。
  取り込みの直後（1〜2 秒のうち）に、次の 3 行が出る。初めの 2 行はふつう `reloading` → `announced` の順になる（`announced` は
  送り終えてから書くので、その間に受け手が先に書く）。この 2 行の前後は、読み直しの成否に関係しない。
  - `[plugins] plugins changed, reloading husky suggestions` → main が受けて読み直し始めた。
  - `[plugins] announced plugins changed` → 取り込みを走らせたウィンドウが知らせ終えた。
    `[plugins] announce plugins changed failed detail=…` なら知らせられなかった（main のおすすめ操作と入口は古いまま。再起動で出る）。
  - 続く
    `[plugins] listed husky suggestions=<plugin>.<family>=<prompt>,…` が読み直した結果（無ければ `-`）。ここに plugin が無ければ、
    入っていない（上の `setup_pack_plugin_refused`）か、読める状態でない（`doctor env` の plugins 節）。
    `[plugins] plugin suggestions failed detail=…` は `plugin list` が失敗した（同時に `desktop_lifecycle` の
    `{"event":"plugin_action","action":"list_failed"}` も残る。おすすめ操作も入口も前の一覧のまま）。
  - `[plugins] plugins changed listener failed detail=…` → main が合図を受け取る登録に失敗した。起動からやり直すまで読み直さない。
  - CLI の `plugin add` / `remove` / `update` は desktop に知らせない。desktop を再起動すると出る。
