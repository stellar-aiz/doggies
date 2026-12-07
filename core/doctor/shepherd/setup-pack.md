### ファイルから入れた音声認識モデルと plugin（setup_pack_*）

desktop の「AI のセットアップ」や設定画面の「ファイルから入れる」、CLI の `doggies deps ensure --pack <フォルダ>` は、
音声認識モデルをダウンロードせずに、利用者が選んだフォルダ（依存パック）から入れる。パックに `plugins/<name>/` があれば、
モデルに続けて plugin も入れる（#59）。project に属さない操作なので、RunLog は `~/.doggies/logs/shepherd/<日時>-setup-pack/` に残る。
パックは配布者が `scripts/build_deps_pack.py` で作る（`models/<モデルのファイル名>` と `plugins/<name>/`）。
この RunLog は project の外にあるので、`doggies doctor shepherd` の LLM は直接読まない。host が直近の `*-setup-pack` の run
（`-n` の件数まで）を読み、「ファイルから入れた依存パック」の集計（フォルダ、成功・失敗のアセット、失敗の理由、plugin ごとの
`installed` / `replaced` / 入れなかった理由）として渡す。project に shepherd の run が 1 つも無くても、この run があれば診断は走る。

- `setup_pack_started` → 選んだフォルダ（`pack`）、フォルダがあったか（`pack_exists`）、探したファイル
  （`files[].path`、`files[].exists`）。フォルダの直下の `models/<モデルのファイル名>` を探す。`exists=false` なら、
  選んだフォルダが違うか、パックの形が違う（`models/` の 1 段下に置いていない）。`plugins[{name, path, is_dir}]` は
  `plugins/` の直下に見つけた plugin（`.` で始まる物は除く）。`plugins/` が無ければ `[]` で、モデルだけを入れる。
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
    `replaced`（前に `pack` で入れた版を入れ替えた。前の版は `previous_version`）。`version`・`files`（写したファイル数）・
    `kind`（常に `pack`）・`path`（パックの中の plugin）。
  - `setup_pack_plugin_refused`（`level=error`）→ 入れなかった。置き場は変えていない（入れ替えの途中で落ちても前の版が残る）。
    `detail_code` が理由で、`errors[{key, message}]` と `phase` は `doggies plugin validate` と同じ形。
    - `manifest_missing` / `manifest_invalid` / `api_mismatch` / `doggies_version_mismatch` など → `plugin add` と同じ判定に落ちた
      （語彙は共有の手引きの `plugin_lifecycle`）。置き場には何も書いていない。
    - `pack_name_mismatch` → `plugins/<フォルダ名>/` が宣言の `name` と違う。
    - `not_pack_plugin` → 同じ名前の plugin が clone か link で入っているので上書きしない。`doggies plugin remove <name>` の後に入れ直す。
    - `pack_contains_link` → パックの plugin の中にリンク（symlink・ジャンクション）がある。写さない。
    - `pack_copy_failed`（写す途中の OS エラー）/ `pack_swap_failed`（置き場の入れ替えの rename が失敗し、前の版を戻した）。
    - `migration_pending` → 同じ名前の本体がまだ旧置き場にある（共有の手引きの「置き場の移行」）。
  - 同じ中身（ファイルの SHA256 がすべて同じ）の `pack` が既に入っていれば、写さずに成功で終わる。
- パックから入れた plugin は `plugin list --json` と `doctor env` で `kind: pack`。どのパックから・いつ入れたかは
  `pack{path, installed_at, files}`、`source` はパックの中の plugin のパス。置き場の直下の `.doggies-pack.json` が目印で、
  写したファイルの SHA256 を持つ。`doggies plugin update <name>` は `pack_plugin` で断る（git を持たないので、新しい版のパックを入れ直す）。
