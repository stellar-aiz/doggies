### 会議後の処理の観測（遅い・重い・作られない・落ちる、#2954）

prompt の末尾に「会議後の処理の観測（LLM を使わない集計）」が付いていれば、数値はそれを正とする（host が
RunLog・desktop の applog・git から決まった計算で出した値）。自分で数え直して違う値を書かない。

- `session_language{language, source, reason}`: 録音全体の文字起こしに使う会議の言語と、その出どころ（#3098）。
  `source: manifest` は session の `manifest.json` の `language`（聴取の開始時に `--lang` を残したもの）。
  `source: default` は記録を使えず既定の言語（ja）に倒した場合で、`reason` は `no_manifest`（manifest より前の
  録音か、#3202 より前に取り込んだ音声）/ `imported`（取り込んだ録音で、manifest に種別 `source_type` だけがある。
  取り込みには言語を選ぶ口が無い。level info）/ `unreadable`（manifest を読めない。level warn）/ `no_language`（言語の節が無い。
  level warn）。英語の会議の文字起こしが崩れているときは、まずここを見る。`file_transcription_started` と
  `file_transcription_finalized` の `language` が、実際に認識に使った言語（#3095）。
- `file_transcription_recognizers{purpose, language, model, chunking, chunk_seconds, chosen, requested, candidates, unready, dropped}`:
  会議後の文字起こしの開始時に、文字起こしの手段の表（`models/transcription.py`）から決めた手段（#3169）。
  `candidates` は試す順（`doggies-speech` → `transcribe-cpp:qwen3-asr-0.6b`。#3172）。会議後の文字起こしの表に
  whisper-cli の行は無い（#3176。設定 `whisper.model` はライブの文字起こしだけが読み、会議後の手段を変えない）。
  `candidates` に `whisper-cli:<モデル>` があり、`requested`（設定の指定で Qwen3-ASR より前に出したモデル）が付く記録は
  #3176 より前の版。Windows では `doggies-speech` がそろっていないので、`chosen` は Qwen3-ASR になる。
  そろっていない手段も試す順に残り、試した時点で
  失敗する。`chosen` はそろっている先頭で、`null` ならそろっている手段が 1 つも無い。`unready` はそろっていない手段と
  理由（`fetchable: true` は doggies が取得方法を案内できるもの。`reason` に無いファイルと取得方法が書いてある）。
  `dropped` は候補から外した手段で、`reason` は `language`（会議の言語を扱えない。Qwen3-ASR は日本語と英語だけ）。
  #3176 より前の記録には `not_selected`（設定で選べるモデル＝whisper-cli のモデルのうち、設定と言語別の既定で
  選ばれていないもの）も出る。
  `model` は録音 1 本を代表する行（`chosen`、無ければ候補の先頭。区間の切り方と同じ行。#3217）のモデルで、
  OS 内蔵の認識なら `null`。#3217 より前の記録は「候補のうちモデルを持つ先頭」で、実際に処理した手段と違うことがあった。
  文字起こしが残らない・想定と違うモデルで認識しているときは、まずここを見る。記録に無ければ古い版。
  `chunking` は録音 1 本の区間の切り方（#3175）。手段ごとではなく、その PC で使える先頭の手段（`chosen`）の行の宣言で
  録音 1 本につき 1 つに決まり、区間ごとに試す手段が変わっても切り方は変わらない。`fixed` = `chunk_seconds` 秒ごと
  （`chosen` が OS 内蔵の認識のとき。#3176 より前の記録では whisper-cli のときも）。`snap_to_silence` = 録音の全体を区間で覆い、切る位置だけ
  いちばん静かな所に寄せる（`chosen` が Qwen3-ASR のとき。`chunk_seconds` はその上限）。Windows は OS 内蔵の認識が
  そろわないので Qwen3-ASR になり、静かな所に寄せる。macOS で OS 内蔵の認識が使える PC は、予備として Qwen3-ASR が
  処理する区間も含めて 20 秒ごとのまま。`snap_to_silence` の録音で Qwen3-ASR が失敗した区間は、次の手段が無いので
  失敗のまま残り（`file_transcription_interval_failed`）、結果は未完になる（#3176。それより前は whisper-cli が受けていた）。
  Windows で 16 bit でない WAV や Python の `wave` が開けない WAV を取り込むと、こうなる。
  `chunking` が無い記録は #3175 より前の版（固定 `chunk_seconds` 秒）。
- `file_transcription_bounds{identity, chunking, max_seconds, intervals, length_s{min, median, max}, decide_s, measured, ...}`
  （#3175）: 録音を区間に切った結果。`intervals` は区間の数、`length_s` は区間の長さの分布、`decide_s` は境界を決める
  のにかかった秒（静かな所に寄せるときは、録音を 1 回読んで音の大きさを測る時間を含む）。`measured`（静かな所に寄せる
  ときだけ）: `loudness` = 0.032 秒の枠ごとの音の大きさ（16 bit の標本の二乗和。整数）を前後 7 枠で均し、区間の始点から
  上限の半分〜上限の範囲でいちばん静かな枠の真ん中で切った（`frame_samples`・`loudness_frames` 付き）/ `not_needed` =
  上限以下の録音で 1 区間（長さ 0 なら 0 区間）/ `unsupported_sample_width`（level warn）= 16 bit でない WAV で
  音の大きさを測れず、すべて上限で切った（`sample_width` はバイト数）/ `loudness_failed`（level warn）= 録音を読んで
  音の大きさを測る途中で失敗し（読み込みのエラーなど）、すべて上限で切って続けた（`error_type`・`error` に理由）。境界は保存しない。計算は整数だけなので、
  同じ録音からは必ず同じ境界が決まり、再開のときも同じ区間の途中結果を使い回す。発話の検出器のモデルは使わない。
- `file_transcription_started`: 区間数 `intervals`・音声の長さ `audio_s`・既に済んでいた区間 `already_done`・
  録音の照合にかかった時間 `identity_s`・論理プロセッサ数 `logical_processors`・物理コア数 `physical_cores`・
  スリープを除く時計の名前 `clock`。録音 1 本を代表する行のモデル `model`（`file_transcription_recognizers` の
  `model` と同じ。`qwen3-asr-0.6b` = Qwen3-ASR、`null` = OS 内蔵の認識。#3217）と `model_file`（ファイル名。`null` なら
  モデルのファイルを持たない手段）。`kotoba-v2`・`medium-q5_0` などは #3176 より前の版の whisper-cli のモデル。予備の手段が
  処理した区間があっても、この値は変わらない（区間ごとの実際の手段とモデルは区間の `engine`・`model`）。1 つの録音は始めた時点のモデルで最後まで通す（#2993）。記録に無ければ古い版。
- `file_transcription_interval_done` / `file_transcription_interval_failed`（`ok`）: 1 区間ごとの観測。
  - 時間: `elapsed_s`（壁時計）・`awake_elapsed_s`（スリープを除く）・`slept_s`（差。5 秒以上ならその区間の間に
    スリープしていた）。`clock=monotonic_fallback` は Windows でスリープを除く時計が使えなかった（`slept_s` は 0 に近く出る）。
  - whisper-cli の内訳（#3176 より前の記録だけ）: `load_ms`（モデルの読み込み）・`encode_ms`・`decode_ms`・`batchd_ms`・
    `total_ms`・`model_size_mb`。計算は `total_ms - load_ms`。処理時間（`elapsed_s`）と `total_ms` の差は起動と書き出し。
  - transcribe.cpp（`engine: transcribe-cpp`、#3170）の内訳: `mel_ms`・`encode_ms`・`decode_ms`。計算はその和。
    モデルは録音 1 本につき 1 回だけ読み込むので、`load_ms` は読み込んだ区間にだけ付く。`child_usage_source:
    in_process_process_time` の `child_cpu_s` は、doggies の処理の中で動かしたその区間の CPU 時間（プロセス全体の差）で、
    `child_peak_memory_mb` は取らない。
  - `skipped`: 前回終わらなかったので、この区間で飛ばした手段（`file_transcription_unfinished` を参照）。
  - 負荷: `threads`・`priority`（`default` = 指定なし。`not_lowered` = 処理の中で動かす transcribe.cpp で、POSIX では
    下げると戻せないので下げていない）・`child_cpu_s`（文字起こしの CPU 時間）・`cores_used`
    （CPU 時間 ÷ スリープを除く処理時間 = 何コアぶん使ったか）・`child_peak_memory_mb`・`system_cpu_percent`
    （PC 全体。Windows のみ）・`load_avg_1m`（POSIX）・`memory_available_mb_start/end`・`memory_total_mb`。
    `child_usage_source=getrusage_children_max_rss` の最大メモリは「これまでに終わった子の最大」で区間ごとではない。
  - `model`: その区間を処理した手段のモデル（#3217）。OS 内蔵の認識が処理した区間は `null`、予備の Qwen3-ASR が
    処理した区間は `qwen3-asr-0.6b` で、`file_transcription_started` の `model`（代表の行）と違うことがある。どの手段でも
    本文を得られなかった区間は最後に試した手段のモデル、無音の区間（`silent: true`）と例外で終わった区間は `null`。
    doctor は代表の行のモデルと、それと違うモデルで処理した区間のモデル（「予備の手段が処理した区間のモデル」）を並べる。
    #3217 より前の記録は、どの区間も `file_transcription_started` と同じ値を写していた。
  - `other_transcribers`: 区間の開始時に同じ PC で走っていたほかの文字起こしの実行ファイル（会議後の表の実行基盤の名前。
    いまは doggies-speech）の数。ほかの会議・ほかの project のものも数える。1 以上なら CPU を取り合っていた。
    #3176 からは whisper-cli（ライブの文字起こしや古い版の doggies が動かすもの）を数えない。それより前の記録は数えている。
  - `unavailable`: 取れなかった値の名前。値が無い理由は「取れなかった」であって 0 ではない。
  - 判断の目安: `cores_used` が論理プロセッサ数に近い → 文字起こしが CPU を使い切っている（操作が重い）。
    `load_ms` が処理時間の大半 → 区間ごとのモデル読み込みが積み上がっている。`encode_ms`+`decode_ms` が大半 →
    計算そのものが遅い。作業中だけ遅い・`system_cpu_percent` が高いのに `cores_used` が小さい → ほかの処理との取り合い。
- `file_transcription_runtime_loaded{runtime, recognizer, model, model_file, version, provider, backends, threads,
  priority, import_s, load_s, arch, variant, log_file}`（#3170）: doggies の処理の中に実行基盤（transcribe.cpp）を読み込んだ。
  録音 1 本につき 1 回で、2 件以上あれば読み込みが繰り返されている。`backends` は `CPU` だけのはず（GPU は使わない）。
  `log_file` は native のログと faulthandler の書き先（RunLog の debug ログ）。読み込みや転写の失敗は
  `file_transcription_failed{engine: transcribe-cpp, recognizer, phase, error_type, error}` で、`phase` は `read_audio`
  （16 bit の WAV でない、または WAV として読めない。サンプルレートが 0 や 384 kHz を超える壊れた WAV も。`error` に
  元の Hz・ch・bit）/ `load`（読み込めない。同じ録音では読み直さない）/ `run`。失敗すると表の次の手段で処理を続ける。
  doctor は `phase: read_audio` の記録を「**音声を読めなかった**: N 件。`error_type`: `error` の 1 行目（件数）」と出す（#3176）。
  OS 内蔵の認識が無い PC（Windows）では次の手段が無いので、16 bit でない WAV はこれと「失敗した区間」が並ぶ（次回も同じ
  理由で失敗する）。Python の `wave` が開けない WAV（浮動小数の WAV など）は区間に切らずに 1 回で渡す経路を通り、
  `file_transcription_started` / `finalized` が無いので、doctor は「WAV として区間に切れない音声を 1 回で渡し、本文を
  得られなかった」とこの行だけを出す。
- `file_transcription_attempt{recognizer, interval, attempt, start_sample, end_sample, ok, error_type,
  elapsed_s, timings_ms, chars}`（#3306）: 1区間内のnative呼び出し。標本範囲は変換後16kHz PCM内の相対位置で、
  終端は含まない。試行1が元の区間、2・3はQwenの反復時だけ中央で二分した先頭・後半。`chars` は成功した試行の
  本文の文字数（特殊トークンを除いた後。`file_transcription_done` の `chars` と同じ数え方。#3507）で、失敗した試行には無い。
  前半が失敗しても後半を試す（#3507）。
  `file_transcription_done` / `failed` の `recovery_attempted` は救済開始、`recovered` は両側の有効本文を
  回収できたこと。片側だけ成功したときは `file_transcription_failed` に `partial`（`first_half` / `second_half`。
  成功した側）と `partial_chars` が付き、`error_type` は失敗した側の理由になる（#3507）。その側の本文は議事録の
  材料（`partial.txt`）に入るが、区間は保存しないので `file_transcription_interval_failed` として失敗に数え
  （`partial_chars` 付き）、録音全体は未完のまま、やり直しでは区間全体を認識し直す。遅延文字起こしの候補にもならない。
  doctor は「前半だけ回収（N 字を材料に入れ、区間は失敗のまま）」と出す。試行の失敗を `file_transcription_interval_failed` と混同せず、区間数・進捗に加えない。
  救済中の取消は試行に `CancelledError` が残り、区間の最終結果が無いことがある。
  救済区間のnative時間内訳は初回失敗分が未取得なので集計に載せず、`unavailable` に名前を残す。
  CPU時間と区間経過時間は初回と救済を含む。原音と照合した認識精度や音声全体の完全性の証明ではない。
- `file_transcription_done{engine: transcribe-cpp, chars, removed_tokens, dropped_chars}`（#3172）: transcribe.cpp の
  1 区間の本文から取り除いた特殊トークン（`<|endoftext|>` など、山括弧と縦棒で囲まれた目印）の名前 `removed_tokens` と、
  終わりの目印（`endoftext`）の後ろで捨てた文字数 `dropped_chars`（モデルが終わりを越えて書いた、録音と無関係な文）。
  中身は残さない。同じ欄は `file_transcription_failed{engine: transcribe-cpp}` にも付く（取り除いたら本文が空になった
  場合など）。doctor は取り除いた区間の数と、捨てた文字数の合計を出す。議事録に意味の通らない英文や目印が混ざって
  いるときは、まずここを見る（記録に欄が無ければ古い版で、取り除いていない）。
- `file_transcription_done` / `file_transcription_failed{engine: transcribe-cpp}` の `converted_from`（#3215）: 16 bit の
  WAV で 16 kHz・mono でない区間（取り込んだ 44.1／48 kHz・ステレオの録音など）を、Qwen3-ASR に渡す前にメモリの上で
  16 kHz・mono に直したときの元の形式 `{rate, channels}` と、直すのにかかった時間 `ms`。`null` は直していない
  （16 kHz・mono の録音。doggies が自分で録った録音は常にこちら）。欄が無ければ古い版で、16 kHz・mono 以外は `read_audio`
  で失敗して次の手段へ回っていた。直し方はチャンネルの平均と、8 kHz より上の成分を捨てて長さを変えること（区間ごと）。
  録音ファイルと区間ファイルは元の形式のままで、次の手段（OS 内蔵の認識。#3176 より前は whisper-cli も）は今までどおり
  元の形式を受け取る。doctor は直した区間の数・元の形式・合計時間を出す。
- `file_transcription_resumed`（`audio_s` 付き）: 使い回した区間。
- `file_transcription_progress`: 区間ごと（と開始時）の進み具合。`done`・`total`・`audio_position_s`・`audio_total_s`・
  `seconds_per_audio_second`（直近 5 区間、スリープを除く）・`eta_s`（このままの速さでの残り時間の目安）。desktop の
  会議後の画面に出る値と同じもの（1 回だけ計算して、RunLog と画面の両方へ渡している）。止まったかどうかの判断には使わない。
- `file_transcription_finalized` の追加項目: `model`・`model_file`・`elapsed_s`・`identity_s`・`intervals`・`reused`・`recognized`・`failed`・
  `slept_s`（スリープの合計）・`seconds_per_audio_second`（認識した区間の、音声 1 秒あたりの処理秒）。
  `elapsed_s` − 区間の `elapsed_s` の合計 = 区間の外で使った時間。
- `post_meeting_stage`（`step` = `transcription` / `minutes`）: 会議後の処理が通った段階。最後の `step` が
  止まった段階。`awake_clock_s`（スリープを除く時計の読み）と `clock` は、`listen_teardown_started` の同じ項目との差で、
  停止確定から会議後処理の最初の段階までの区間（worker の片付けと録音の確定を含む）のスリープを出すためのもの（#2986）。
  集計の「停止の確定のあと」がこの区間と片付け（`listen_teardown_done`）を、実時間・スリープを除く・スリープに分けて出す。run の `status`・`failed_reasons`・`post_meeting_aborted`・`post_meeting_no_input` と合わせて結末を書く。
- `post_meeting_minutes_frontmatter{keys, empty, rejected, id_source, id_issued_reason, id_recorded, id_unrecorded_reason, fields_block, field_errors, dropped_items, ignored_keys, agent_frontmatter_stripped}`
  （#3202、Issue #92）: 新しく作った議事録の先頭に付けたタグ（frontmatter）。値（人名・話題・ID）は残さない。タグの書式は
  共有の `write_tag`（`domain/common/tags.py`）で、1 キー 1 行の `key: <JSON>`（`participants: ["山田", "佐藤"]`）。`keys` は
  書いた Property の名前で、型の定義（`core/object_types.yaml` の `minutes`）の順の `id`・`title`・`date`・`participants`・`topics`
  のうち値のあるもの。`empty` は書かなかった Property の名前（値が空だったものと、`rejected` で外したもの。空の Property は
  タグに書かない）。`rejected` は型の定義に合わず外した Property と理由の名前
  （`too_many`＝話題 6 つ以上・参加者 101 人以上、`too_long`＝話題 51 字以上・参加者 101 字以上・題名 201 字以上、ほか
  `domain/common/object_types.py` の `check_object` の理由。level warn。議事録は保存する）。`date` が無いのは会議の時刻（session
  番号）が読めなかったとき。`id_source` は `existing_file`（保存先にあった議事録の ID を引き継いだ＝作り直し）か `issued`（発行した）。
  `id_issued_reason` は `no_file`（保存先に議事録が無い。初回・題名が変わった・月別のフォルダへ移した後の作り直し）/
  `no_id`（保存先の議事録のタグに ID が無い・読めない）/ `bad_id`（議事録の ID の形でない）。
  `id_recorded` は session の記録（`.doggies/sessions/{session}/manifest.json` の `minutes_id`）に ID を残せたか。`false` なら
  `id_unrecorded_reason` が `unreadable`（manifest が壊れていて上書きしなかった）か書き込みの例外名（level warn）。
  このとき議事録から会議（session）を引けない。`fields_block` は LLM が `<!-- MINUTES:FIELDS -->` の後ろに返した
  参加者・話題の JSON の結末で、`ok` / `missing`（区切りが無い）/ `invalid_json` / `not_object`（level warn。どれも議事録は
  保存し、参加者・話題は書かない）。`field_errors` はキーごとの問題（`missing_key` / `not_list`。その Property は書かない。
  文字列でない要素は `rejected` に `not_text` で出る）、`dropped_items` はキーごとに捨てた要素（空・重複）の数、`ignored_keys` は知らない
  キーの名前（以前の `agenda` を返したらここに出る）。`agent_frontmatter_stripped: true` は LLM が本文の先頭に書いた
  frontmatter を取り除いた。所要時間・取り込み方・言語・セッション番号は Issue #92 から議事録に書かない（manifest にある）。
  Issue #92 より前の run のこの記録は `keys` が 8 つ（`started_at`・`agenda` など）で、`duration_reason`（所要時間が空の理由。
  `no_sources`＝manifest に音源の記録が無い / `no_end`＝終了時刻が無い / `negative`）と `language_source`（`manifest` か
  `default`）を持つ。
  「議事録の参加者・話題が空」という申告はまずここを見る。
- `post_meeting_existing_topics{count, truncated, sources, skipped_rows}`（Issue #92）: 議事録の依頼に入れた「案件ですでに使われている
  話題」。議事録・作業・データの目次（`.doggies/index/{minutes,work,data}/ALL_INDEX.md`。他の犬が作る）を共有の
  `domain/common/index.py`（`index_rows`）で読み、行（`- {"id": …, "path": …, "topics": […]}` の JSON 1 行）の `topics` を集める。
  `count` は依頼に入れた件数（上限 100。目次の並びの先頭から）、`truncated: true` は上限に達して集めるのを止めた（後の目次は
  `sources` に載らない）。`sources` は目次ごとに `read` /
  `absent`（目次が無い。他の犬が目次をまだ作っていない）/ `linked`（リンクなので読まなかった）/ `unreadable` /
  `no_topics_property`（型の定義に `topics` が無い）。`skipped_rows` は読んだ目次ごとの、`- {` で始まるのに形か値（型の定義）が
  合わず使わなかった行の数。古い形の行（`- 場所 | 話題: …`）は `- {` で始まらないので数えず、話題も拾わない。値（話題の名前）は
  残さない。「既存の話題と違う名前が付いた」という申告は、まず `count` が 0 でないか、`sources` が `read` か、`skipped_rows` が
  0 かを見る（0 でなければ目次を作った側の行の形を疑う）。
- `post_meeting_minutes_saved`（`path` は project 相対）: 議事録の保存先。利用者が「作られない」と言うのにこれがあれば、
  見ている場所が違う。confined の子で議事録を作った run では、この記録は子の RunLog（`run_kind: post-meeting-minutes`）に残る。
- `post_meeting_minutes_child`（親の run）: 議事録の子の RunLog の `child_run_id` と子の `exit_code`（子の起動自体が例外なら `null`）。
  集計の「議事録の保存先」はこれをたどって子の `post_meeting_minutes_saved` を出す。`level="warn"` で
  `reason="child_run_id_not_written"` なら、子が run_id を返す前に死んだか、起動できなかった（子の stderr と `exit_code` を見る）。
  「子の記録を読めなかった」は、記録された子の run のディレクトリに `events.jsonl` が無い。#2985 より前の run にはこの記録が無く、
  子で保存した議事録も「保存の記録なし」と出る（`*-post-meeting-minutes` の run を直接見る）。
  作り直し（`*-regenerate-minutes`）・取り込みの run も #3352 から子を持ち、議事録 turn の `turn_metrics` と費用は子の RunLog に残る。
  #3352 より前の作り直しの run は議事録の LLM を自分の中で回していたので、`turn_metrics` と費用が親の run 自身にある。
- `post_meeting_parent`: 起動元。`desktop_child_id` は desktop の applog の `child_id` と同じ値で、desktop 側の
  `child_spawn` / `child_close` と突き合わせる。`unavailable` に入っていれば端末から起動したか、古い desktop。
- `wire_write_failed`（`wire_event`・`error_type`・`errno`）: desktop への書き込みに初めて失敗した。読み手の desktop が
  この時刻より前に消えていた。以後もこの run の記録が続いていれば、処理は desktop が消えた後も続いていた
  （desktop から止められない状態）。気づくのは次に書いたとき（文字起こし中は区間ごと）で、時刻は最大 1 区間遅れる。
- 集計の「版」: 動いていた commit と、手元の `origin/main` からの遅れ（取得時刻つき。fetch はしない）。遅れの間に
  shepherd・desktop の関連 PR があれば、まず更新して再現するかを確かめるよう書く。
- 報告者が推測で書いた値（「20 秒に 30 秒」「落ちているようで」）は、この集計の値で置き換えて書く。
