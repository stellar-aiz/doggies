### 2原音・速報設定・助言の鮮度（#2484）

- 会議中は録音だけで、文字起こしは会議後に録音全体から行う（#3185）。会議中に転写・助言が出ないのは故障ではない。
  会議中の文字起こしの設定 `whisper.realtime_transcription` と、Google Meet のセッションの置き場 `env.GOOGLE_MEET_STORAGE_STATE_PATH`（#3506。`shepherd/join.md`）は撤去した。利用者の設定ファイルに値が残っていると、
  効かせずに RunLog `settings_ignored{keys}`（`keys` は無視した設定の名前の一覧。値は残さない）を run ごとに 1 回残す。
  `stage="listen"` で残る。
  設定ファイルは書き換えない（利用者が別の設定を保存したときに消える）。`settings_ignored` があっても録音には影響しない。
- listen は `onsite.wav` / `remote.wav` を残し、session の `manifest.json` の `sources`（音源名ごとの
  `started_at` / `ended_at` / `frames` / `incomplete`）とともに確認する。manifest より前の録音は、同じ中身を
  `audio-capture.json` に持つ（#3100。読み口は manifest に `sources` が無ければ旧ファイルを読み、RunLog に
  `session_record_legacy{section, file}` を残す。旧ファイルは書き換えない）。
  PC音声未取得と実際の無音を混同しない。原音の開始時刻差は統合時に位置合わせする。
- `audio_captured` は音源ごとに約 1 秒 1 行（#101）。区間はかたまりを**受け取った時刻**で切り、区間の最初の
  かたまりから 1 秒以上たって届いたかたまりまでを 1 行にする。項目は `source`、`start_frame`（区間の最初）、
  `frames`（区間の合計）、`chunks`（かたまりの数）、`captured_from` / `captured_at`（区間の最初と最後の
  かたまりの収音時刻。どちらもかたまりの終わりの時刻）。PC 音声（`source=remote`）は `sequence`（最後の連番）と
  `sample_rate`（systap が送った入力の rate）も持つ。`start_frame` と `frames` は 48 kHz に直した後の数で、
  音源ごとの `frames` の合計は `audio_capture_finished` の `frames` と一致する。停止・エラー・取り消しで
  終わるときは、書きかけの区間を `audio_capture_finished` より前に書く。
  受け取りの遅れの読み方: `chunks` は正常なら PC 音声で 1 行約 101、マイクで約 11（区間を閉じたかたまりも含む）。
  これを下回り続ける行は、受け取りが遅れている（#101 より前は、ログの書き込みが遅い PC で約 10 まで落ちた）。
  行の `ts` と `captured_at` の差が、最後のかたまりの受け取りの遅れ。かたまりが届かない間は区間が開いたままで、
  次のかたまりか停止で書かれる（`captured_from` から `captured_at` までが長い行になる）。
  #101 より前の run はかたまり 1 個ごとに 1 行（`chunks` が無く、PC 音声の `frames` は入力の rate の数）。
  `audio_capture_diagnostic` は OS ヘルパーの診断。OS由来の警告だけで欠損とは断定せず、停止応答と原音を確認する。
  `level` は `[systap] error:` の行が `error`、`dropped` / `overran` を含む行が `warn`、それ以外が `info`。
  停止時には音源ごとに `audio_capture_finished`（`source`、`frames`、`started_at` / `ended_at`、
  `problems`）が 1 回出る。PC 音声（`source=remote`）は `problems` に不完全にした行の語
  （`error` / `overran` / `dropped`）、`problem_lines` にその行数、`incomplete` に保存の完全性が載る。
- join（`--join`）は `audio.wav` 1 本で、`manifest.json` の `sources.join` に `started_at` / `incomplete` と、
  収音が例外なく終わり欠けも無いときだけ `ended_at`（最後に音声が届いた時刻。議事録の所要時間になる）を残す（#3237）。
  停止時に `audio_capture_finished{source=join, started_at, ended_at, incomplete, failed, ended_at_omitted, saved, error}`
  が 1 回出る。`ended_at` は manifest に書いた値。`ended_at_omitted` は書かなかった理由で、`failed`（収音が例外で
  終わった）/ `incomplete`（欠けがある。WebRTC の `audio_recording_incomplete` と `audio_chunk_dropped`
  を見る）/ `no_audio`（音声が 1 度も届かなかった）、書いたときは null。`saved: false` は manifest を書けなかった
  （`error` に理由）。level は書いて保存できたときだけ `info`、それ以外は `warn`。プロセスごと落ちた録音ではこの
  イベントも `sources` も残らない（所要時間の理由は `no_sources`）。
- `listen_started.payload.realtime_transcription`（wire）と `listen_start.payload.realtime_transcription`（RunLog、#2693）は
  #3185 より前の run だけにあり、開始時に確定した会議中の文字起こしの ON/OFF（同じ値）。`true` の run は会議中にエンジンが
  動いていた。#3185 からはこの欄は無く、会議中は常に録音だけ。`audio_input_status`（RunLog と wire）の
  `source=onsite|remote` と `state=active|silent|failed` はフレームの信号・取得失敗を表す。
  `active` は内容が正しく認識された証明ではない。join の `source=meeting` も `state` と `peak` を持つ（#3104）:
  `peak` は直近 1 秒に届いたチャンクの最大振幅（Float32 の絶対値、有効数字 3 桁）で、閾値 0.002 以上なら `active`、
  未満なら `silent`。listen の `onsite` / `remote` も同じ `peak`（1 秒ごとに見たフレームの最大振幅）を持つ。`silent` かつ `peak=0.0` は**全サンプルが 0（デジタル無音）**、`silent` かつ `peak>0` は
  閾値未満の微小信号。参加後に `source=meeting` の `silent` が続く run は「チャンクは届いているが信号が無い」
  で、チャンクが来ない idle（`audio_input_status` が途絶える）とは別。listen の音源は 1 秒ごとに 1 フレームを
  見るのに対し、meeting は 1 秒の窓の全チャンクを見る。窓は**到着時刻**で切るので、`audio_hook_error` /
  `audio_hook_recovered` の直後（溜まった分をまとめて届けた直後）は元の音声の時刻とずれる。
  実際に録音に音が入ったかは `audio.wav` の振幅と突き合わせる（`audio_input_status` は保存より前の観測）。
- listen の音源 1 つが取れなくなると、RunLog `audio_recording_incomplete` に `reason`
  （systap の `[systap] error: …` 行、無ければ例外の型と文言）と `at_startup`
  （原音が 1 フレームも届かないまま失敗したか）が載る。同じ内容が wire `audio_capture_failed`
  （level=error、PROTOCOL_VERSION 6）で Desktop に、TUI では Meta ペインの赤い固定行に出る。
  もう片方が生きていれば listen は止めずに続ける（#2570）。セッションを終わらせる
  `error` envelope とは別物。会議後の要約（`summary_text`・Slack 通知）の冒頭には、
  session の `manifest.json` の `sources`（古い録音は `audio-capture.json`）から
  「【録音の制約】PC音声: 取得できず（0 秒）」の形で欠けた音源が書かれる。
- listen（`--join` なし・macOS）の開始時に、今回使う Swift バイナリ（systap。#3185 より前の run では、会議中の
  文字起こしが ON で native STT なら speech も）の鮮度を RunLog `swift_binary_freshness{name, state, reason}` に残す。
  `state`: `fresh` / `stale`（パッケージ `swift/<pkg>` の最終コミットがバイナリより新しい）/
  `unknown`（git 履歴を取れない）/ `not_applicable`（未ビルド・配布同梱物）。`stale` のときだけ
  `preflight_warning{key: stale_swift_binary, name, binary_path, binary_mtime, source_commit_ts,
  rebuild_cmd}` と wire `warning` を 1 回出し、TUI の Meta ペインに黄色の固定行を出す。録音は止めない。
  時刻比較なので互換性までは分からない。食い違っていれば上の `audio_recording_incomplete` が続く（#1751）。
  `doggies doctor env` の systap 欄と speech 欄の `freshness` も同じ判定。
- 終了後は `post_meeting_started` → `post_meeting_progress(step=transcription|minutes)` を追う。
  `transcription` は録音全体の認識、`minutes` は議事録生成。
- Native PCM ヘルパーは停止要求後に残りを排出し、`END1` を返す。
  EOFだけ・強制終了・10秒以内に完了応答が無い場合は不完全として扱う。
- 収音がエラーで終わる（上の 10 秒の時間切れなど）と、その音源の書き出しは書きかけの 1 個を書き終えて
  WAV を閉じ（`audio_wav_saved`）、キューに残ったかたまりは書かずに捨てる（#86）。捨てた数は
  RunLog `audio_queue_dropped{path, received, written, dropped}`（level=warn）に残る。`path` は WAV、
  `received` は収音から受け取ったかたまりの数、`written` は WAV に書けた数、`dropped` はその差
  （キューに残っていた分と中継が持っていた分。かたまりは listen で 10 ms 分）。収音がエラーで終わっているので、
  manifest の `sources` のその音源は `incomplete: true` になり、統合はそのまま進む。並びは
  `audio_capture_finished{incomplete: true}` → `audio_wav_saved` → `audio_queue_dropped`。
  #86 より前の run で、PC 音声の `audio_capture_finished` の後に `remote.wav` の `audio_wav_saved` も
  `listen_teardown_done` も無ければ、書き出しが止まったまま後始末が終わらなかった（会議後の処理へ進まない）。
- `advice_suppressed` の `expired` / `conversation_advanced` / `already_presented`
  は古い自発助言を提示しなかった理由（#3185 より前の run だけに出る）。direct_answer は時間切れで抑止せず、
  `trigger_transcript` に回答対象の会話を保持していた。
