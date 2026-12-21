## 遅延文字起こし（#3092）

- `delayed_setting` の minutes は開始時のuser設定。0はOFF、不正値はreasonとともにOFF。
  8分は暫定の意思決定であり、性能や安全の保証値ではない。
- `delayed_started` と `delayed_child` の child_run_id・session・parent_run_id で親子を結ぶ。
  子の `delayed_plan` に環境依存の file_threads_rule・logical_cpus・区間規則がある。
  file_threads_ruleは既存のスレッド選択規則の値で、認識器が実際に用いた値とは区別する。
  実際の認識器・model・threads・priority は `delayed_interval_done` と既存native読込ログを読む。
- `delayed_waiting` は未書き出し・音源の状態などの理由、`delayed_interval_failed` は空の認識結果。
  音源の状態で待つときの reason は `unknown_source`（未知の音源）・`sources_unsettled`（音源の構成が欠けている）。
  それ以外は例外の型名。失敗はしていないがまだ音が来ていない音源（PC 音声が鳴る前など）では待たず、
  その時点では無い音源としてもう片方だけで進める（#3505）。開始済みの音源が途中で欠けても（incomplete）待たない（#413）。
  旧版は途中で欠測した音源を `source_dropped` として会議の終わりまで待った。
  `delayed_failed` のphaseとerror_type、親の `delayed-stderr.log` も確認する。
- `delayed_stopping` → `delayed_stopped` で回収を確認する。reaped=falseなら原音を保存して混合前に停止する。
  forced・normalは子の終了理由。reaped=trueなら強制・異常終了でも完了候補を区間ごとに照合する。
  子の回収確認と、各区間の結果の有効性を別々に判断する。
- `delayed_candidate_checked` のreasonが採用・再認識の根拠。no_matching_intervalは同じ標本位置の候補がない。
  時計補正で可変区間の境界が変わる場合がある。waveform_changedは波形の不一致。
  recognition_changed・sources_changed・invalid_record・unconfirmed_reapを無視して採用しない。
  先行認識の時点で未開始だった音源は、確定後も始まらなかったか、その区間の終わり以降に始まったなら同じ音源とみなす
  （#3505。途中から PC 音声が鳴った会議で、鳴る前の区間を採用する）。区間の終わりより前に始まっていれば sources_changed。
  確定後の音源が unknown_source・sources_unsettled なら、その名前を reason に残して採用しない。
  開始済みの音源が途中で欠けただけ（incomplete）では不採用にせず、区間・音源・認識条件・波形の照合で採否を決める（#413）。
  旧版のログの source_dropped は、途中で欠測した音源を一律に不採用にした記録。
  旧版のunconfirmed_reapには回収済みかつnormal=falseも含まれるため、delayed_stoppedと照合する。
- `file_transcription_finalized.delayed_reused_s` は先行結果から採用した音声秒数。
  `file_transcription_delayed_reused` は採用した区間で、既存途中結果の再開とは区別する。
  `delayed_cleanup_failed` は回収後に一時WAVを削除できなかった記録。原音や候補JSONの失敗ではない。
  既存途中結果の再開（file_transcription_resumed）と分ける。区間成功数から待ち時間や原音の完全性を推定しない。
  会議アプリへの支障、音源別の欠け、議事録の誤断定・抜けは実機の別評価が必要。
