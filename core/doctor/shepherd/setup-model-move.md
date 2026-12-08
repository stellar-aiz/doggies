### 旧の置き場から移した音声認識モデル（model_move_*）

音声認識モデルの置き場は `~/.doggies/models`。以前は `~/.local/share/whisper-cpp/models`（Windows は
`%USERPROFILE%\.local\share\whisper-cpp\models`）だった。`doggies shepherd setup`（desktop は起動のたびに流す）と
`doggies deps ensure --pack` は、取得の前に旧の置き場のモデルを照合してから移す。取り直しを避けるため。

- RunLog の置き場:
  - `shepherd setup` / `deps ensure --stt-models` は、旧の置き場にモデルがあるときだけ
    `~/.doggies/logs/shepherd/<日時>-setup-model-move/` を作る。`summary.json` に `legacy_dir`（旧）と `model_dir`（今）が
    出る。旧の置き場が無いふつうの起動では作らない。
  - 同じ RunLog に、移したあとの取得の経過が `asset_queued` / `asset_download_started` /
    `asset_download_completed` / `asset_download_failed`（`error` が理由）/ `setup_completed` で続く。
    `summary.json` の `succeeded_assets` / `failed_assets` が結果で、失敗があると `failed_reasons` に `setup_failed`。
  - `deps ensure --pack` では、同じ `model_move_*` が依存パックの RunLog（`~/.doggies/logs/deps/<日時>-pack/`）に、
    `setup_pack_started` の後・モデルを写す前に出る。この RunLog は `doctor env` が読む。
- `model_moved` → 移した。`src`（旧）、`dest`（今）、`how`（`rename` は同じドライブの付け替え、`copy` は写してから旧を消した）。
- `model_move_removed_empty_dir` → 移したあと空になった旧のフォルダを消した（`path`）。ほかのファイルが残る
  フォルダは消さないので、このイベントが出ない。
- `model_move_skipped`（`level=warning`）→ 移さなかった。旧のファイルは消さずに残る。この後の取得が今の置き場へ
  取り直す（ダウンロードか依存パック）。`reason`:
  - `size_mismatch` → 途中で切れたファイルか、版の違うモデル。`size` が実際のバイト数。
  - `sha256_mismatch` → 中身が壊れている。
- `model_move_failed`（`level=error`）→ 移す途中の失敗（`error` が理由）。取得はそのまま続く。
- 今の置き場にすでに準備済みのモデルがあると、旧の置き場に残っていても移さず、イベントも出さない。
