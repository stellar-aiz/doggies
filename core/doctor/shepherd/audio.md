### 音声が取れない（listen）
- `audio_source_not_ready` で `source="local"` かつ `reason="ended"` → whisper-stream が 1 行も出さずクリーン終了。**ggml モデル未ダウンロード**が最有力（#799）。会議中の文字起こしを ON にしていた #3185 より前の run だけに出る（いまの listen は録音だけで whisper-stream を起動しない）。いまの版に更新すれば起きない。
- `audio_source_not_ready` で `reason="unknown"` → **`payload.source` で読み分ける**。`source="local"` なら whisper-stream バイナリが無い/即例外（対処: `brew install whisper-cpp`）。`source="join"` は音声ではなく入室経路の失敗なので、`shepherd/join.md`へ進む。
- `audio_source_unavailable`（`level="error"`）→ マイク/画面収録の OS 許可が無い等の集音例外。`payload.detail` を見る。対処: システム設定 > プライバシーとセキュリティ > マイク/画面収録 を許可。
- Windows の `sleep_inhibit_acquired` / `sleep_inhibit_released` は録音中の自動スリープ抑止の取得・解除。`sleep_inhibit_failed` / `sleep_inhibit_release_failed` は `payload.error` に OS のエラーがあり、取得失敗でも聴取は続く。取得成功だけでスリープしなかったとは断定しない。Modern Standby のバッテリー駆動では Windows が要求を打ち切る場合がある。
- `audio_chunk_dropped` が多発 → 集音はできているが処理が追いつかない/デバイス不調。`source="webrtc"`（Teams 等の join）なら、ブラウザから Python への転送が溜める上限（300 秒分）を超えて古い分を捨てた記録で、`dropped`（0.1 秒のチャンク数、PulseAudio 経路と同じ単位）に加えて `dropped_seconds` と `first_at` / `last_at` がその区間（#2693）。
- `audio_hook_error`（`source="webrtc"`、警告）→ join の音声フックで起きた失敗。`where` が `send`（Python への転送が 1 回失敗。同じ分を次の音声の刻みで再送するので、これ単独では欠けない）/ `track`（音声トラック 1 本の接続失敗。その 1 本だけ諦め、他は続く）/ `context`（音声処理の初期化失敗。次のトラックで再試行）。`error` に理由の文面（同じ文面の繰り返しは 1 回しか出ない）。**一度失敗しても以後を捨てる状態は無い**（#2693 で廃止）。
- `audio_track_attached` / `audio_track_ended`（`source="webrtc"`、info、#3104）→ join の音声フックが会議の音声トラックを繋いだ / 外した記録。`tracks` は**そのフックでいま繋がっている本数**（接続後 / 切断後。通算ではない）、`track_id` はブラウザが付けた識別子。`hook` はフック（frame）ごとの id で、Teams は複数 frame にフックが入るため、本数はフックごとに読む。`at` は JS 側の発生時刻、行の時刻は Python が受けた時刻。`bot_joined` との前後関係はこの `at` で見る。接続記録が参加確認より前にしかない / 後にもある、という事実までは読めるが、**それだけでは「参加後の音声を取り損ねた」とも「音声処理が無音を流した」とも判定できない**（トラックは `ended` まで繋がり続け、記録に各トラックの中身は無い）。事実を書き、原因の断定はしない。
- 取り出し方（`source="webrtc"`、#2264）→ join の音声フックは、音声トラックが 1 本のあいだは MediaStreamTrackProcessor の待ち行列から読み（`method="mstp"`）、それ以外は WebAudio の ScriptProcessor で全トラックを混ぜて取り出す（`method="script_processor"`）。ScriptProcessor は描画の時計でしか進まず、bot が後回しにされて時計が遅れた分は欠けて戻らない。`audio_track_attached` / `audio_track_ended` の `method` がそのときの方式。
- `audio_hook_switched`（`source="webrtc"`、警告、#2264）→ フック全体を ScriptProcessor に切り替えた記録。以後 MSTP には戻らない。`from`（直前の方式。最初のトラックで切り替えたなら null）/ `to` / `tracks`（その時点で生きている本数）/ `reason`: `two_live_tracks`（1 本目が生きているうちに 2 本目が来た。join の Teams 音声は 1 本の想定なので、これが出たら想定外の構成）/ `unsupported`（ブラウザに MSTP が無い）/ `sample_rate`（frame が 48 kHz でない。`error` に実際の値）/ `reader_error`（MSTP の作成・読み取りで例外。`error` に文面）。切り替えの瞬間に MSTP の待ち行列に残っていた未読分は捨てる（量は数えられない）ので、その時刻の前後で短い欠けがありうる。
- `audio_capture_rate`（`source="webrtc"`、info、#2264）→ 約 60 秒ごと（退出時は端数の区間）の取り出し量。`produced_seconds` がその区間に取り出して送信列へ入れた音声の秒数、`wall_seconds` が実際に経過した時間（タイマーが遅れてもその実測値）、`method` と `tracks` がその時点の方式と本数。音声が来ない区間も `produced_seconds=0` で出る。
- `audio_rtp_stats`（`source="webrtc"`、info、#2264）→ 同じ間隔の、受信・デコード段の統計（ブラウザの `inbound-rtp` の区間差分、受信トラックごと）。`total_samples_received`（デコードしたサンプル数。48 kHz なら 48000 で 1 秒）/ `concealed_samples`（欠けを埋めた合成サンプル）/ `packets_lost` / `jitter_buffer_delay` / `track_id` / `wall_seconds`。
- 録音が会議の時間より短い run は、段ごとに**観測**を書く: `total_samples_received` が `wall_seconds` に見合わない → 受信・デコード段で足りていない / 受信は足りているが `produced_seconds` が `wall_seconds` に足りない → 取り出し段で足りていない（`method="script_processor"` なら描画の時計の遅れ）。CPU の枯渇などの**原因は断定しない**（受信トラックがページで再生されていないときもデコード量は 0 になる）。取り出し段の不足は録音の `incomplete` を変えず、`dropped_seconds` にも入らない（それらは送信の失敗と上限超過だけを表す）。
- `audio_hook_recovered`（`source="webrtc"`）→ 失敗していた送信が通った。`attempts` が試した回数、`seconds` がその批量の長さ。`audio_hook_error`（`send`）の後にこれが無く `audio_input_status` が途絶え `idle_exit_warning` → `auto_exit_idle` に至った run は「転送が死んだまま戻らなかった」で、無音ではない。
- `audio_input_device`（`source=onsite`、info、#345）→ listen の開始時に、マイクとして開いた入力機器。`device` に
  `name` / `index` / `hostapi` / `default_samplerate` / `max_input_channels`、取れなければ `error` に理由。Windows では
  `microphone_consent` に、マイクのプライバシー設定の値（`Allow` / `Deny`）を取得元（`hive` と `key`）ごとにそのまま
  載せる（読めなかった取得元は `error` に例外の名前）。値から実際に許可されていたかまでは判定していない。`Deny` が
  あれば事実として書き、Windows の「設定 → プライバシーとセキュリティ → マイク」を案内する。macOS / Linux では `null`。
  `device.name` は利用者の PC で付いている名前のままで、個人名が入りうる（「〇〇の AirPods」など）。どの機器で録ったかの
  切り分けに要るので残している。調査結果を外へ出すときは伏せて種類で書く（扱いは `shepherd/windows-audio.md` の
  「無音だった録音の切り分け」の末尾、#348）。
- `audio_input_status` の `peak` は、直近約 1 秒の窓に入ったすべての塊の最大振幅（#345 より前の listen は、1 秒に 1 つの
  塊だけを見ていた）。
- `audio_inputs_silent`（`level=warn`、#345）→ マイクにも PC 音声にも `threshold_s`（60）秒続けて音が無く、会議中の
  画面に「マイクにもPC音声にも音が届いていません」の案内を出した記録。同じ無音の間には 1 回だけ。`ever_active` は
  それまでにどれかの音源に音があったか、`failed` は取得に失敗していた音源。
- `audio_recording_all_silent`（`level=warn`、#345）→ 録音全体を通して、どの音源にも音（`peak >= 0.002`）が無かった。
  議事録は作られるが中身は無い。`sources` の音源ごとに `max_peak` / `frames` / `incomplete` / `failed` がある。
  `frames` があり `failed=false` なら「無音で録れた」、`failed=true` か `frames=0` なら「録れなかった」で、別の原因。
  Windows では `shepherd/windows-audio.md` の「無音だった録音の切り分け」で、機器・アプリ・packet の記録から原因を読む。

会議参加の診断では、ブラウザから届くエラーは例外種別で記録する。
`other` は分類対象外。本文を求めず、`where`、切り替え理由、回復と欠落量を照合する。
会議画面の種別は `teams_meet`、`teams_invite`（招待）、`teams_launcher`（転送）、`teams_v2`（中継）、
`teams_direct`（直行）、`teams_other`、`google_meet`、`invalid`（解析不能）、
`other`（その他）。共有前の確認は windows-audio.md を参照する。

`hook` と `track_id` は照合用のダイジェスト。参加ボタンが無効なら画面の警告件数、説明件数、名前の入力有無を確認する。
