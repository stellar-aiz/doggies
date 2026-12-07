### ファイルから入れた音声認識モデル（setup_pack_*）

desktop の「AI のセットアップ」や設定画面の「ファイルから入れる」、CLI の `doggies deps ensure --pack <フォルダ>` は、
音声認識モデルをダウンロードせずに、利用者が選んだフォルダ（依存パック）から入れる。project に属さない操作なので、
RunLog は `~/.doggies/logs/shepherd/<日時>-setup-pack/` に残る。

- `setup_pack_started` → 選んだフォルダ（`pack`）、フォルダがあったか（`pack_exists`）、探したファイル
  （`files[].path`、`files[].exists`）。フォルダの直下の `models/<モデルのファイル名>` を探す。`exists=false` なら、
  選んだフォルダが違うか、パックの形が違う（`models/` の 1 段下に置いていない）。
- `setup_pack_asset_download_started` / `setup_pack_asset_download_completed` → 写し始めた / 照合して置き場へ置き終えた。
  名前に download とあるのは、ダウンロードと同じ進捗の語彙を使っているため。通信はしない。
- `setup_pack_asset_download_failed`（`level=error`）→ `error` が理由。
  - `依存パックにモデルのファイルがありません` → `files[].exists=false` と同じ。ダウンロードには切り替えない。
  - `サイズが合いません` → 版の違うモデルか、コピーの途中で切れたファイル。
  - `SHA256 が合いません` → 中身が壊れている。置き場には何も残らない（`.part` も消す）。
- 既に置き場にモデルがあると、写さずに `setup_pack_asset_download_completed` も出さずに成功で終わる（`summary.json` の
  `succeeded_assets` には載る）。
- `summary.json` の `succeeded_assets` / `failed_assets` が結果。失敗があると `failed_reasons` に `setup_pack_failed`。
