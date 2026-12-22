### Windows の PC 音声（Rust の systap、#2493）

Windows の `remote.wav` は、packet を QPC 時刻で壁時計上に置き、何も届かなかった間を無音で埋めて保存する。
「音が無かった」と「音を失った」は別の行で残り、`remote` の `incomplete=true` は後者だけで立つ。

- `audio_capture_diagnostic`（`source=remote`）の `[systap:target] …` は、PC 音声の保存が何を録っているか（#45、#408）。
  収音の開始時に 1 行、機器を移ったとき（下の `switched`）にもう 1 行出る。同じ内容が wire `audio_capture_target`
  （`mode` / `name`）で会議中画面の「PC音声」の横に出る。
  - `mode=device follow=sessions name=…` → 再生先 1 台のループバックで録り、録る機器は「アプリの音が出ている再生先」
    から選んで追う（#408）。`name` が今録っている機器。選び方:
    - 約 0.25 秒ごとに全再生先のアプリのセッションのメーターを読み、約 1 秒ぶんの最大値で決める。`peak` が 0.002
      以上（`[systap:sessions]` の `audible` と同じ閾値）のセッションを「音が出ている」とし、systap 自身は数えない。
    - 録っている機器に音が無く、別の再生先に音がある → いちばん大きい再生先へすぐ移る。どこにも音が無ければ留まる。
    - 録っている機器にも音があり、別の再生先のほうが大きい状態が 3 回（約 3 秒）続いた → そちらへ移る。
    - 開始時は音の出ている再生先（いちばん大きいもの）、無ければ Windows の通常用の既定先。
    - 録るのは 1 台だけなので、複数の再生先で同時に音が出ていると、録っていない再生先の音は `remote.wav` に入らない。
      どちらで鳴っていたかは `[systap:sessions]` の `device` で分かる。
  - `mode=process scope=all_apps exclude_pid=N` → #45〜#408 の run。プロセス単位のループバックで、systap 自身以外の
    すべてのアプリの音を録る方式だった。この方式では、通話用（`AudioCategory_Communications`）として再生された音
    （Teams デスクトップの通話の声など）が全標本 0 で届く（#408、下の「無音だった録音の切り分け」）。
    `selected` / `switched` / `invalidated` / `switch_failed` / `default_changed` は出ず、
    `[systap:stats] buffer` の `actual_frames=unknown` と `default_period_ms=0.0` はこの方式では取れない値で、異常ではない。
  - `mode=device role=Communications name=… fallback_reason=…` → #45〜#408 の run で、プロセス単位を開けずに通話用の
    既定先 1 台を録った。`fallback_reason` の無い行は機器を移ったときの行。
  - この行が無い run は #45 より前の systap で、通話用の既定先だけを録っている。
- RunLog `remote_audio_missing`（`level=warn`、`source=remote`）→ マイクに直近 `threshold_s`（30）秒以内の音があるのに、
  PC 音声の packet が `silent_for_s` 秒届かなかった（#45）。会議中画面に案内を出した記録で、届かない間ごとに 1 回。
  `mic_active_ago_s` はマイクに最後に音があってからの秒数、`mode` / `name` はその時に録っていた対象。
  - `mode=device` で `follow=sessions` の run（#408 以降）→ 録っている機器（`name`）で何も再生されていなかった。
    アプリの音がどこにも出ていなければ機器は移らないので、まず `[systap:sessions]` で会議アプリの `session` が
    `audible=true` だったかを見る。`audible=true` で別の `device` なら、その後の `follow_target` / `switched` /
    `switch_failed` を見る。案内の文面（Teams のスピーカーを `name` にそろえる）は #45 のままで、この方式では
    そろえなくても会議アプリの再生先へ移る。
  - `mode=device` で `role=Communications` の run（#408 より前）→ 会議アプリのスピーカーが Windows の通話用の
    既定先（`name`）と違う可能性が高い。
  - `mode=process` → 出力先の違いは原因にならない。会議アプリが音を出していない（ミュート・音量 0・通話が無い）か、
    録れないアプリ（systap と同じプロセスツリー）から出ている。
  - `[systap:target]` を出さない systap（macOS や #45 より前）では見張らないので出ない。
- `audio_capture_diagnostic`（`source=remote`）の `[systap:device] selected follow=sessions reason=audible|console_default id=… name=…`
  は、この収音で最初に開いた再生先（#408）。`reason=audible` は開始時に音の出ていた再生先、`console_default` は
  どこにも音が無く通常用の既定先を選んだ。`open_failed="<ID>: <理由>; …"` が付いていれば、先に選んだ機器を開けず
  次の候補（通常用の既定先）で録っている。#408 より前は `selected role=Communications`（通話用の既定先、#3509）、
  さらに前は `role=Console`。文字起こし用の収音（`systap` の STT）は今も `selected role=Console` で通常用の既定先を録る。
  `id_error` / `name_error` は取得失敗で、録音の失敗を意味しない。
  #408 より前の run で、ID から機器を引いたところ（`name_error`、`switch_failed` の `reason`、`capture setup failed`）に
  `0x80070002`（ファイルが見つからない）が出ていたら、使っていたライブラリ（wasapi 0.23）が解放済みの ID を読んでいた
  不具合で、機器が無かったのではない。#408 で直した。
  起動時の `default role=Console|Communications id=…` は Windows の通常用・通話用の既定先。
  `default_query_failed` と `monitor_error` は既定先の監視に失敗したことを示す。
  起動時に ID を取得できず、その後取得できた場合は `default_observed` に現在の ID が載る。
- `[systap:device] follow_query_failed reason=… [at_unix=…]` → 録る機器を選ぶためのセッションの読み取りに失敗した
  （#408）。読めなかった再生先は選ばれない。同じ失敗が続く間は繰り返さず、失敗の内容が変わったときに出る。
  監視の開始時に出た（`at_unix` の無い行）なら、その run は開始時の機器から移らない。
- `[systap:device] follow_target follow=sessions reason=current_silent|louder old_id=… new_id=… peak=… old_peak=… at_unix=…`
  → 録る機器を移すと決めた（#408）。`current_silent` は録っている機器に音が無く `new_id` に音があった、`louder` は
  `new_id` のほうが大きい状態が 3 回続いた。`peak` / `old_peak` はその判断の約 1 秒ぶんの最大値（`none` は音が無かった）。
  `at_unix` はその音量を読み終えた時刻。続けて `switched`（移れた）か `switch_failed`（開けなかった）が出る。
  開けなかった機器を待ってから開き直すときは、`follow_target` を繰り返さない。移る前から読み始めた音量では判断しない
  （無くなった機器がまだ含まれるため）。
- `default_changed role=… old_id=… new_id=… at_unix=…` は収音中に Windows の既定先が変わった
  記録。`at_unix` は変更を観測した時刻（照会間隔は約1秒）。同じ役割・同じ ID のままなら繰り返し記録しない。
  #408 以降は既定先が変わっても録る機器は移らない（移るのはアプリの音が移ったとき）。#408 より前の run では
  `role=Communications` の変更で収音先がその機器へ移った。
- `[systap:device] switched follow=sessions old_id=… new_id=… name=… rate=R stream_rate=S changed_at_unix=… opened_at_unix=… missed_secs=…`
  → 収音先を新しい機器へ移した（#3509、#408。#408 より前は `role=Communications` で通話用の新しい既定先へ移った）。
  新しい機器を開いてから古い機器を止め、古い機器に溜まっていた
  音を読み切ってから閉じる（#3520）。古い機器は約 100 ms ぶん溜められるので、開くのがそれ以内なら古い機器の音は
  失わない。超えた分は古い機器の行（`[systap] dropped` や discontinuity）に出る。`rate` は新しい機器の
  サンプルレートで、`stream_rate`（録り始めのレート）と違えば変換して同じ `remote.wav` に続ける
  （隙間の行の `device_position` / `device_skip_frames` も録り始めのレートで数える）。
  `missed_secs` は移ると決めて（`follow_target` の `at_unix`）から新しい機器を開くまでの秒数で、その間に新しい機器から
  出た音は録れていない。音が出始めてから決めるまでの時間（最大約 1 秒、`louder` なら約 3 秒）は含まない。
  移った直後の隙間は `[systap:idle]`（音が無かった）として無音で埋まり、録音を不完全にしない。
  `buffer fallback` の行は、移った先の機器が大きい buffer を断ったときに `switched` の後に 1 回だけ出る。
- `[systap:device] invalidated id=… reason=… at_unix=…`
  → 録っていた機器が無くなった（ヘッドセットを外した等。`AUDCLNT_E_DEVICE_INVALIDATED`、#3520）。音を失ったのではない
  ので録音を不完全にしない。その場で（約 0.2 秒おき）移る先を決める。最後に読んだ音量で無くなった機器以外に音の
  ある機器があればそこへ、無ければ通常用の既定先へ `switched` で移る（#408。同じ ID の機器が戻った場合も開き直す）。このときの `changed_at_unix` は
  機器が無くなった時刻で、`missed_secs` は無くなってから移るまでの秒数。
- `[systap:device] switch_failed follow=sessions current_id=… target_id=… reason=… at_unix=…`
  → 移る先の機器を開けず、元の機器を録り続けている。同じ機器への失敗は 1 回だけ記録し、開き直す間隔は
  2 秒から失敗のたびに倍になり最大 60 秒（#3520。開く処理は録音の読み取りと同じスレッドで動くため）。
  後に `switched` が出れば移れた。出ないまま終わった run では、その機器から出た音は録れていない。
- `mode=device` で収音先が移らないまま `remote` の `audio_input_status` が来ない（画面の「入力待ち」）なら、
  `follow=sessions` の run では、どの再生先にもアプリの音が出ていなかったか（`[systap:sessions]` の `audible`）、
  セッションを読めなかった（`follow_query_failed`）可能性がある。`role=Communications` の run（#408 より前）では、会議アプリが
  通話用の既定先と別の機器へ出している可能性がある。マイクに音があれば `remote_audio_missing` が残り、画面は「届いていません」に変わる。Teams 側の
  スピーカー設定はログに残らないので、それが無い run では経路と原因は未確定として報告する。

- 音が無かった（不完全にしない）:
  - `[systap:idle] no audio for Xs before a packet, filled with N silent frames, waited_ms=W device_skip_frames=M (…)`
    → 取り込みが gap の半分以上を engine の合図待ちで過ごした（engine が何も渡さなかった）。何も再生していない間
    （ループバックは packet を渡さない）と、再生を始めた瞬間に engine がループバックを約 0.2 s 止めた間がこれ。
    集計は `timeline … no_audio_gaps=…`。
  - `[systap:stats] discontinuity device_position=… …` → engine の discontinuity の印。録音開始の最初の packet
    （`device_position=0`）と、ループバックが再び動き出すときに毎回付く。印だけでは失ったとは言えないので、
    失ったかどうかは下の `dropped` の行で決まる。
- 音を失った（不完全にする）:
  - `[systap] dropped: Xs of audio did not reach the capture loop before a packet, filled with N silent frames,
    waited_ms=W device_skip_frames=M (…)` → 取り込みが読み続けていたのに、engine が数えた音が届かなかった。
    中身が無音だったかは分からない。集計は `timeline … gaps=…`。
    - 0.2 s 未満で `discontinuity=1`、かつ (device_skip_frames + 1056) ÷ 480 が整数 → engine のまとめ書きが
      22 ms の buffer に入りきらなかった。`[systap:stats] buffer` 行が `actual_frames=4800 (100.0 ms)` なら
      通常は出ない。出ていれば buffer 行と `buffer fallback` 行を見る。
    - 式に合わない短いもの（288・672 frames など）→ engine 側の欠落。buffer の大きさでは防げない。
  - `dropped: capture read failed` / `could not read packet size` → WASAPI の読み出し失敗。
  - `dropped: writer backlog over …` / `writer backlog drained; N captured frames were sent as silence`
    → 読み手（Python）が止まって書き出しが滞り（下の `writer stalled`）、その間の実音を無音に置き換えた。
    置き換えの始まりと終わりに 1 行ずつ。止まったまま停止したときは終わりの行は出ず、`writer resumed at stop` が出る。
  - `dropped: writer did not drain within 9s (…); END1 not sent` / `could not write PCM to stdout`
    → 末尾を書き切れなかった。
- 時刻を推定して置いた（不完全にしない。音の中身は書かれているが、位置が確かでない）:
  - `[systap:timing] packet without a usable time` / `packet time Xs behind the track` /
    `packet time Xs ahead of the track, too far to fill` → 使える時刻が無い・トラックより前の時刻・
    3 時間を超える先の時刻の packet を、直前の続きに置いた。集計は `timeline … timing_anomalies=…`。
    QPC は戻らないので通常は出ない（これまでの録音では 0 件）。続けて出ていれば時計の対応
    （`calibration`）か engine の時刻を疑う。
- 古い systap（この区別が入る前）は、無再生の区間の埋めも `dropped: gap of …`、印も
  `the capture buffer overran …` と書き、どちらも不完全にしていた。その録音の `incomplete` は当てにしない。
- 統計の行（`[systap:stats] …`。不完全にしない）:
  - `buffer requested_ms=… actual_frames=…`: 取り込みの buffer。`buffer fallback requested_ms=100.0 retried_ms=0.0 reason=…`
    は 100 ms を断られて engine の最小（22 ms）で開き直した記録で、上の短い欠落が戻りうる。
  - `calibration width_ms=…`: QPC と壁時計の対応の幅。
  - `timeline real_frames=… filled_frames=… gaps=… no_audio_gaps=… timing_anomalies=… lead_ms=…`:
    停止時の配置の集計。`gaps` が音を失った gap、`no_audio_gaps` が音が無かった gap の数。
  - `capture packets=… max_busy_ms=…`: 取り込みスレッドが WASAPI から離れた最長。
  - `waits signaled=… timeouts=… failed=… slept_ms=… max_read_gap_ms=…` と `resume …`: 待ちと読み出しの間隔。
    `failed` が多い・`slept_ms` が大きいときは待ちそのものの失敗を疑う。
  - `writer stalled queued_messages=… backlog_frames=… (limits … messages, … frames); …` と
    `writer resumed [at stop] after_ms=… deferred_frames=… replaced_frames=…`: 書き出しの滞り（#2744）の始まりと終わり。
    読み手が止まり、書き出し待ちが上限（実音 120 s 分か、その 10 ms packet の 2 倍の 24,000 メッセージ）に達すると
    `stalled` になり、次に実音が収まるまで何も行列に積まない。その間の無音（実音を置き換えた分と埋め）は
    1 本にまとめて持ち（`deferred_frames`）、終わりに 1 メッセージで積む。無音だけでは終わらない。
    `replaced_frames=0` なら音は失われていない（無音だけが遅れた）。0 でなければ上の `dropped` の行も出ている。
  - `write frames=… write_ms=… lag_ms=…`（10 ms 以上かかった書き出しだけ）と
    `writer finished=ended|writer_failed|timed_out … replaced_frames=… unsent_frames=… max_queue_messages=…
    stalls=… max_deferred_frames=…`: 書き出しの集計。`replaced_frames` / `unsent_frames` が 0 でなければ実音が失われている。
    `max_queue_messages` は書き出し待ちの行列の最大メッセージ数（上限 24,000。停止時に 1 だけ超えうる）。
    `stalls` は滞った回数、`max_deferred_frames` は滞った間にまとめて持った無音の最大の長さ。
- #3185 より前の run で会議中の文字起こしが ON のとき、文字起こし用 systap の stderr は RunLog に残らない（起動失敗時の末尾だけ）。
  `buffer fallback` などはこの経路では見えないので、保存用（`systap-pcm`）の行で判断する。

### 無音だった録音の切り分け（#345）

マイクも PC 音声も無音だったとき、利用者に機器や設定を聞かずに、次の記録で原因を切り分ける。
ログで確かめられたことと、ほかの証拠が要ることは分けて書く。

- `audio_capture_diagnostic`（`source=remote`）の `[systap:device] default role=Console|Communications id=… name=…` は、
  開始時の Windows の既定の再生先とその名前（#345 より前の run は `id` だけ）。
- `[systap:sessions] at_unix=… defaults=N sessions=N audible=N errors=N` で始まるまとまりは、Windows の既定の機器と、
  アプリの音のセッションの様子。録音の開始時に 1 回、その後は 30 秒ごとに見て、前回と変わったときだけ出る。
  録音の終わりにも、変わっていれば 1 回出る。まとまりの中の行は次のとおり。
  - `[systap:device] default role=… id=… name=… muted=… volume=…` は既定の再生先、`default_input role=…` は既定の録音先
    （マイク）。`muted=true` や `volume=0.000` はそのままミュート・音量 0 を表す。読めなかった値は `*_error=` に理由が入る。
  - `[systap:sessions] session process=… pid=… state=active|inactive|expired device=… muted=… volume=… peak=… audible=…`
    は、どのアプリがどの再生先に音を出していたか。`peak` はその 30 秒の間に 1 秒ごとに読んだメーターの最大値で、
    `audible=true` は 0.002 以上（`input_state_of` と同じ閾値）。`process_error="system sounds (no process)"` は pid 0 の
    システム音。
  - `[systap:sessions] error=…` は、列挙や読み取りに失敗した箇所と理由。失敗した部分は空になるので、無いことを
    「音が出ていなかった」と読まない。
- 終了時の `[systap:stats] packets silent_flag=N zero=N nonzero=N` は、WASAPI から受け取った packet を、モノラルにする前に
  分けた数。`silent_flag` は `AUDCLNT_BUFFERFLAGS_SILENT` 付き、`zero` はフラグなしで全標本が 0、`nonzero` はそれ以外。
- 切り分けの読み方（`shepherd/audio.md` の `audio_recording_all_silent` から来たときもここを使う）:
  - 会議アプリ（`ms-teams.exe` など）の `session` が `audible=true` で、その `device` が `default` と違う名前（例:
    ヘッドセット）→ 会議の音はその機器から出ていた。`follow=sessions` なら録る機器はそこへ移る（`follow_target` /
    `switched`）。`mode=process` なら PC 音声に入るはずなので、次の項目を見る。
    マイクが無音なのは、スピーカーの音をマイクが拾えない状態（ヘッドセットで聞いていた）と読める。
  - 会議アプリの `session` が `audible=true` なのに `packets` が `zero` と `silent_flag` だけ（`nonzero=0`）→ アプリは音を
    出していたが、ループバックには 0 で届いた。`mode=process`（#45〜#408 の run）なら、通話用
    （`AudioCategory_Communications`）として再生された音がプロセス単位のループバックで 0 になる Windows の挙動に当たる
    （#408。Windows 11 で再現。microsoft/Windows-classic-samples#414）。Teams デスクトップの通話の声がこれで録れなかった。
    `follow=sessions`（#408 以降）は機器単位で録るのでこの挙動の影響を受けない。それでも 0 なら、録っていた機器（`name`）と
    会議アプリの `device` が同じかを見る。同じなら Windows 側の制約やセキュリティ製品による遮断の疑いがあるが、
    ログだけでは原因を断定しない。
  - 会議アプリの `session` が無い、または `audible=false` のまま → 会議アプリが音を出していなかった（ミュート・音量 0・
    通話が無い）。`session` の `muted` / `volume` を添える。
  - `default_input` が `muted=true` または `volume=0.000` → マイクのミュート・音量 0。`audio_input_device`
    （`shepherd/audio.md`）の機器名と同じ機器かを名前で確かめる（MME の名前は 31 文字で切れる）。
- 機器名とアプリ名の扱い（#348）: 次の値は、利用者の PC で付いている名前を伏せずにそのまま残す。ヘッドセットで
  聞いていたか、どの型番の機器かを切り分けるのに名前が要るため。
  - 機器名: `[systap:device]` の `name`、`[systap:sessions]` の `device`、`[systap:target]` の `name`（wire
    `audio_capture_target` の `name` と、会議中画面の「PC音声」の横の表示も同じ値）、`audio_input_device` の `device.name`
  - アプリ名: `[systap:sessions]` の `process`（実行ファイル名。パスは含まない）
  - Bluetooth のヘッドセットやイヤホンの名前には、ペアリングした端末の持ち主の名前（例: 「〇〇の AirPods」）が入りうる。
    機器名とアプリ名には、利用者が付けた名前が入りうる。調査結果を外へ出すときは、これらの値を伏せて種類で書く
    （例: 「Bluetooth のヘッドセット」「会議アプリ」）。切り分けの結論に名前そのものは要らない。

### 同じ時刻の機器と録音を照合する（#442）

|観測した記録|判断と次の確認|
|---|---|
|機器側の `audible=true` と録音側の `audio_input_status` の `remote=silent`|再生先には信号がある。録音先の `target` と実際の通話の出力先を照合する。|
|両方が `silent` で `audio_inputs_silent`、終了時に `audio_recording_all_silent`|警告と保存結果を区別する。マイクのミュート、入力許可、相手が発話した時刻を確認する。|
|`state=failed` または `audio_recording_incomplete`|取得失敗。対象の音源、開始時か途中か、機器切断と再選択の順を確認する。|
|`join_progress` が `control_failed`|入室前のブラウザ制御失敗。Edge の実行可否を確認し、会議に自分で参加して「この場の会議を聴く」を使う。|

自動選択は `selected` の理由、切断、`switched`、新しい `target`、
その後の `audio_input_status` を順に読む。実収音の回復は `active` で確かめる。
記録がない区間を無音と決めつけない。信号があっても会話内容までは判断できない。

共有時は機器名・機器 ID・アプリ名を一貫した仮名に置き換え、同じ機器を追えるようにする。
会議の `url` と `join_url` は画面種別だけを使う。旧版の URL、例外本文、
録音、ページの画像・HTML、チャット本文は共有しない。

### 開始前の音源確認（#440）

- 候補の `default` は既定先。`[systap:target]` の末尾にある `id` は実際の再生取得先。
  既定先と一致しない場合は自動追従の判断を先に確認する。
- `devices[].peak` は機器側の瞬間値。`null` は未測定。マイク候補は機器側の値を取得しない。
  マイク名に併記するホスト API は同じ機器の別経路を区別する。
- 発声確認や既定出力への確認音を指定した場合、`inputs` の音源別 `peak` は確認中に
  収音できた最大振幅。未受信（`waiting`）、無音（`silent`）、取得失敗（`failed`）を
  区別する。会議中の `audio_input_status` は約 1 秒ごとの振幅で更新する。
- 事前確認の音声は保存せず、会議セッションや議事録は作らない。
  結果を共有する際には機器名と ID を伏せ、機器ごとの仮名で照合する。

### 収音先の指定と復旧（#441）

- `audio_device_selected` は音源別の指定。手動は `mode=manual`・`reason=user_selection`、
  自動へ戻すと `mode=auto`・`reason=auto_restored`。初期の自動では出ない。
  `device_hash` は同じ指定の再試行を照合するための値。共有時はこれも伏せる。
- 指定直後の `audio_input_status` は `waiting`。実際の機器はマイクなら
  `audio_input_device`、PC 音声なら `[systap:target]`（固定中は `follow=fixed`）で確認する。
  `active` が届いてから信号ありと判断する。
- `[systap] error: fixed_device_lost` は固定した再生先が使えなくなった場合。
  マイクの停止や照合失敗も `audio_recording_incomplete` に理由を残す。
  再指定できる画面では機器を選び直すか、自動へ戻すまで、失敗した音源は再開しない。
- `audio_switch_gap` の `padded_frames` は取得再開までの空白に補った無音の数（48 kHz）。
  3 時間を超える時計の飛びは `too_long=true` で補填を省く。
  音源別の WAV と `audio_capture_finished` の累積フレームには含み、実収音の振幅には含めない。
- `audio_control_rejected` は Desktop の指定を受け取れなかった記録。
  `reason` から形式・行長・パイプのエラーを区別する。指定の原文は記録しない。

### 切り替え前後の記録を読む（#442）

- 同じ音源の `audio_device_selected` ごとに区切る。切り替え前の `active` や
  終了時の累積最大値から、再開後も録れたと判断しない。新しい指定の後に
  `waiting` しかなければ未確認。`failed` なら機器を選び直す。
- `audio_recording_incomplete` は一度でも欠測した事実を示し、後で復旧しても残る。
  `at_startup` はその音源で最初のフレームを受け取る前の失敗かを示す。
  開き直した後に `active` があっても欠測中の発言は戻らない。
- OS や音声ライブラリの例外は本文を転記せず、例外名と取得できた数値コードを残す。
  入力機器の照会や許可の取得で失敗した場合は `audio_input_device` の
  `error` も確認する。共有する際は機器のハッシュも同じ仮名に置き換える。
- 固定先を開けない場合も、途中で失った場合も `fixed_device_lost` を残す。
  URL や認証項目を検出した診断行は詳細を伏せる。前後の選択、取得先、
  実収音の記録から判断し、情報が不足する場合は断定しない。
