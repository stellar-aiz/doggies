### 会議後の全文認識（#2484）

- `file_transcription_resumed`: 音声と認識条件が一致する処理済み区間を再利用した。
  `identity` と `start_frame` / `end_frame` で再開位置を追う。
- `file_transcription_interval_failed`: 認識できなかった区間。原音は残り、次回に再試行する。
- `file_transcription_finalized`: `complete=false` は途中稿であり、最終稿を更新しない。
  途中稿はセッションの `transcription/<identity>/partial.txt` に残る。
- `file_transcription_unfinished{identity, interval, file, recognizer, decision, run_id, pid, started_at}`（level warn、#3170）:
  doggies の処理の中に読み込む手段（transcribe.cpp）は、区間を処理する前に「始めた印」を
  `transcription/<identity>/<区間>.<手段>.started` に置き、試し終われば消す。この記録は、印が残っていた区間で、
  前回その手段が終わらなかった（doggies ごと落ちたか、中断・スリープ後の再起動・desktop の終了で
  外から止められた）ことを示す。飛ばす手段は印のファイル名（`file`）で決め、中身は `run_id`・`pid`・`started_at` の
  表示にだけ使う（中身が読めなくても判断は変わらない。読めなかったことは `file_transcription_mark_failed` に残り、
  候補に無い手段の印で中身も読めなければ `recognizer: null`）。
  `decision` がこの run での扱い: `skipped` = その区間だけその手段を飛ばして次の手段で処理した（区間の記録の
  `skipped` に並ぶ）/ `retried` = 印のある手段を除くと、そろっている手段（`file_transcription_recognizers` の
  `unready` に無いもの）が残らないので、飛ばさずにその手段をもう一度試した（区間の記録の `skipped` は空。
  代わりが無く、その区間で必ず落ちるなら、実行のたびに同じ区間で落ちる。そのときは同じ区間・同じ手段の
  `retried` が run ごとに並ぶ）/ `not_candidate` = いまの候補に無い手段の印（古い印など）で、判断に使わなかった /
  `result_saved` = 区間の結果は保存済みで、使い回して印を消した。
  `retry_enabled`（#3292）= 飛ばした後に代替手段も失敗したため、その区間で飛ばした手段の印を解除した。
  次の実行で通常の順位で試す。同一実行内で試し直さない。本当にクラッシュする区間では、クラッシュと
  代替失敗・印解除が交互になることを許容する。解除に失敗した場合は `retry_enabled` は出ず、
  `file_transcription_mark_failed(action=clear)` が残る。正常な空の成功区間は従来どおり結果保存として扱う。
  `decision` が無い記録は古い版（飛ばした）。
  `run_id` の run に `post_meeting_aborted` があれば利用者の中断（その手段で固まっていた可能性）、
  無ければ落ちた可能性が高い。落ちた run の debug ログ（`claude-debug.log`）の末尾に、`[transcribe-cpp]` の行と
  faulthandler の Python のスタックが残る。印はその区間の結果保存時か、代替も失敗した後の次回再試行準備で消える。
- `file_transcription_mark_failed{action, file, error_type, error}`（level warn）: 印の書き込み（`write`）・削除（`clear`）・
  読み取り（`read`）に失敗した。処理は止めない。
- `post_meeting_partial_input`: 全文認識が未完了。議事録を停止せず、取得済み区間またはライブ転写を使用する。
  `origin` が入力由来。過去の確定稿は `transcripts/` に保持される。
- `post_meeting_transcription_failed{error_type, errno, where}`（level error）: 全文認識が例外で終わり、この回の本文は
  使えなかった。文字起こしを始める前からあった稿があればそれで続け（`post_meeting_partial_input`）、無ければ議事録は
  作られない（子の run に `post_meeting_no_input`）。`where` は発生箇所（ファイル名:行、右が最も深い）。
  認識済みの区間は `transcription/<identity>/` に残り、`regenerate-minutes` で再利用される。
- `file_transcription_cleanup_failed{target, error_type, errno}`（level warn、Issue #504）: 文字起こしの後の片付けに失敗した。
  これが原因で本文が失われることはない。`target` は `session` / `model` / `priority` / `faulthandler` / `log`。
  `log` は RunLog の debug ログを閉じる処理で、同期フォルダ（OneDrive 等）の時間切れなら `TimeoutError`
  （`errno` は macOS で 60、Linux で 110）。debug ログの末尾が欠けていることがある。
  この記録が無い古い版では、`file_transcription_finalized` の直後の `post_meeting_transcription_failed`
  （`TimeoutError`）が同じ失敗で、本文ごと捨てられていた。`regenerate-minutes` で作り直せる。
- WebRTC の `audio_recording_incomplete`（`source=webrtc`、#2693）は payload で読む。`reason=flush_failed` は退出時に未送信を送り切れなかった（`error` に理由の文面、`unsent_seconds` が欠けた末尾の長さ）。`error_type` があれば flush 自体が返らず Python 側で打ち切った（`TimeoutError` 等）ことを示し、そのときの `unsent_seconds` / `dropped_seconds` は送信口に依存しない `__shepherdAudioStatus` で回収した値（回収もできなければ無い）。`reason=chunks_dropped` は送り切れたが会議中に上限超過で捨てた分がある（`dropped_seconds`。区間は `audio_chunk_dropped` 側）。どちらも `audio-capture.json` の `incomplete` が true になる。

### 高度な設定で追加したモデル（#520）

- 端末の `~/.doggies/logs` 配下で `run_kind=speech-models` の実行を探し、
  `speech_model_action` の `action`、`ok`、失敗時の `error_type` と `reason` を見る。
  配布元の確認、取得、中止、選択、削除は独立した操作。取得だけでは選択は変わらない。
- `file_transcription_recognizers` の `model` が `hf-` で始まる場合は追加版。
  標準版・追加版とも定義を解決できた場合は `loader` と `revision` を照合する。
  準備状態は `unready` で確認する。録音の `manifest.json` の
  `speech_model` が空文字なら録音時に標準を選択。古い録音にこの節はない。
  `unready` が追加版の欠損なら高度な設定で同じ版を再取得するか標準へ戻す。
  標準の依存パックで追加モデルは復元されない。録音に固定した版が残っていて
  壊れている場合、再開には同じ版の修復が必要。削除済みなら現在の選択で再計算する。
- 「別の操作中」は選択の確定や設定変更で台帳が使用中のため、少し待って再試行する。
  「録音または認識中」はその版の削除を保護している。選択中の言語をすべて標準に
  戻してから、録音・先行認識・会議後の認識がすべて終わるのを待って削除する。
  共有中、リンク、未知のファイルがある場合は手でフォルダごと削除しない。
