### 会議に入れない（join）
- `listen_failed`（`reason="playwright_unavailable"`）は参加に必要な Playwright を読み込めず、
  会議の準備前に終了した記録。入室待ちや通信障害の調査は不要。利用者自身で会議に参加して
  「この場の会議を聴く」を選ぶ。配布版では同梱物を、開発環境では browser extra を確認する。
- `listen_failed`（`reason="unsupported_meeting_url"`）→ `shepherd join` に、対応していない会議 URL を渡した run。対応は Teams（`teams.microsoft.com`、`teams.live.com`）と Google Meet（`meet.google.com`）。入口で断ったので、session のフォルダは作られず、ブラウザも起動せず、録音も議事録も無い。wire には `error`（`payload.reason` が `unsupported_meeting_url`）と `session_ended`（`reason="error"`）が出て、終了コードは 0 以外。断る文言（「サポートされていない会議 URL です（対応: teams.microsoft.com / teams.live.com / meet.google.com）」）は URL を含まない。同じ実行の `listen_start` の `join_url` には画面種別だけを記録する。対処: 対応している会議サービスの URL を使うか、利用者が自分で会議に入って「この場の会議を聴く」（`shepherd listen`）を使う。
- `audio_source_not_ready` の `reason` が join 失敗系（`lobby_waiting`=ホスト承認待ち / 終端理由 / `post_click`）→ Bot が入室できていない。Google Meet の「参加できません」系は anti-bot ブロック（署名済み専用アカウント推奨）。
- **Google Meet のログイン済みセッション（#3506）**: Google Meet に入る run は、会議参加のセッションを提供する connector からセッションを受け取る。受け取りの記録 `meeting_session{status}`（`stage="connector"`）の読み方は共有の手引きの connector の節。`no_provider` なら続く `audio_source_unavailable` の「ログイン済みのセッションが必要です」で止まる（`doggies connector add` と `doggies connector setup <名前>` が要る）。`ambiguous` / `failed` / `invalid` は参加を始めずに `listen_failed`（`code` / `connectors` つき）で止まる。受け取ったセッションは案件フォルダと会話の session tmp の外の一時ファイル（本人だけが読める）に置き、参加が終わると消す。`meeting_session_removed{removed}`（`stage="join"`）が消せたかを示す（`false` なら OS の一時ディレクトリの `doggies-meeting-session-*` が残っている）。
- `meeting_session_legacy{found}`（level warn）→ 以前の仕組み（撤去した `doggies login google`）の残りがある。`found` は `setting`（設定 `env.GOOGLE_MEET_STORAGE_STATE_PATH` が残っている。`settings_ignored` にも同じ名前が出る）/ `env`（host の環境変数 `GOOGLE_MEET_STORAGE_STATE_PATH`）/ `default_file`（案件フォルダの `.doggies/google-meet-storage-state.json`）。どれも今は使わない。設定や環境変数が指すファイルと案件フォルダのファイルはログイン済みの cookie なので、削除するよう伝える（doggies は読まないし、消さない）。
- `audio_source_not_ready` が `source="join"` かつ `reason="unknown"` → **入室経路の例外**。`payload.phase` で読み分ける（#2231）。
  - `phase="pre_click"` → 「参加」click **前**で止まった。同じ run の `join_failed`（`level="warning"`）が同じ `reason` / `detail` / `phase` を持ち、`payload.evidence` に screenshot（命名規則 `{provider}-pre-click-failure-*.png` / `{provider}-prejoin-failure-*.png` / `teams-prejoin-disabled-*.png`。`provider` は `teams` / `google_meet`。個別列挙ではなく規則で読む）、隣に同名 `.html` の DOM、`payload.url` に止まった時点の画面種別 がある。click 前なので冪等 ＝ retry 可で 2 回試行されるのが正常。`detail` は例外の型名と段階（例 `TimeoutError: pre_click`）
  - `phase=null` → まだどの枠にも入っていない窓で落ちた。click **後**（音声ダイアログ〜参加確定）の bare 例外がこれに当たる（#894 で未対応）。`audio_capture_started` が出ていれば click は通過している
  - `phase="post_click"` → `confirm_join` が分類済み。`join_failed` の `missed` / `evidence` を見る
- `join_direct_url`（Teams、`payload.reason` / `url` / `elapsed_ms`）→ **Teams join のどの経路で prejoin へ向かったか。join の run には必ず 1 行ある**（#2230）。Teams の launcher は `/meet/` → launcher 1 段目 → v2 → launcher 2 段目 → `light-meetings/launch` の 3 段 redirect で、2026-08 以降この途中で 30 秒 navigation が止まる間欠障害があった。最終到達点を自分で組み立てて直行するのが現在の主経路。
  - `reason="prejoin_visible"` → 直行成功（redirect ゼロ）。`elapsed_ms` は実測 3,000 ms 前後が正常
  - `reason="fallback_prejoin_absent"` → 直行したが名前欄が 10 秒出ず、launcher 経路へ落とした。**この行が続くようなら Teams 側が直行 URL の受け口を変えた疑い**。画面種別が `teams_direct` なら直行先の表示を確認する。後続に `prejoin_race_resolved` が出る
  - `reason="fallback_unsupported_url"` → 招待 URL が `/meet/<code>?p=<passcode>` 形式でなく直行 URL を組み立てられなかった（`/l/meetup-join/` 形式・`teams.live.com`・passcode 無し）。これは仕様で、故障ではない。後続に `prejoin_race_resolved` が出る
- `join_phase(phase="prejoin")` の `elapsed_ms` は **#2230 以降は最初の `goto` を含む**（直行と launcher を跨いで比べられるようにした）。それ以前のログは最初の `goto` を含まないので、そのまま比べない
- `prejoin_race_resolved`（`payload.winner` / `elapsed_ms` / `url`）→ prejoin race の決着（#2231）。**直行が成功した run にはこの行が無い**（race 自体を走らせない。直行 URL は Teams のみ #2230）。以下は Teams の読み方。**Teams の launcher のどの段まで進んだかはこの 1 行で決まる**。
  - `winner="continue_browser"` → launcher 1 段目の「このブラウザーで続ける」が出た（＝まだ prejoin 画面ではない）。この後 `phase="pre_click"` で落ちていれば、click 後の redirect（v2 → launcher 2 段目 → light-meetings）が返ってこなかったケース。`join_failed.url` が `teams_v2` か `teams_launcher` のどちらで止まったかを示す（#2230 の間欠障害）
  - `winner="name_input"` → prejoin 画面に直接到達した（launcher を経由しなかった）
  - `winner=null` → どちらも出ず `fail_prejoin` 経路。`join_failed` の `evidence` と `url` で何が表示されていたかを見る
  - `elapsed_ms` は goto 完了から race 決着までの実測。正常時の Teams は数百 ms〜数秒
- 入室に失敗した run でも worker の turn があるのは正常な挙動（pre-meeting は入室と並行して走る）。費用が全件判明すれば失敗の `error` 末尾に `（worker の LLM 費用 $X / N turn が発生済み）`、全件不明なら `（worker の LLM 費用不明 / N turn）`、混在なら「判明分 $X」と不明 turn 数が付く。host の `worker_cost_collected` と `summary.json` は、全件不明なら金額キーを出さず `worker_cost_unreported_turns` と `worker_turn_count` を残す。混在時の `worker_cost_usd` は判明分のみ。`worker_cost_unavailable`（`reason="worker_runlog_not_found"`）は worker の RunLog 自体を host が見つけられなかった印で、費用が不明な turn とは異なる（`*-listen-worker` の run を直接見る）
- 終了ボタンから議事録までが遅い（#2784）→ 親 run の `worker_exited` の `astop_ms`（停止送出）と `wait_ms`（worker の終了待ち）で、遅れが worker の終了にあるかを確かめる（文字起こし・議事録生成の遅れとは別）。`wait_ms` が大きければ `*-listen-worker` の run を見る。`worker_stop_phase`（`phase` = `spine_exited` / `gateway_closed`。#3185 より前の run は `backend_exited` も、`since_stop_ms` は SIGTERM 受信からの経過）の隣り合う差が大きい区間が遅れた段階。`worker_aux_task_done`（`task` = tail / sink / sentinel / chat_tail、`outcome` = ok / timeout / cancelled / error、`elapsed_ms`）は補助 task ごとの待ち。`timeout` はその task が stop を見ずに猶予（12 秒）を使い切った印。`worker_backend_close`（`which` = pre_meeting / chat、`elapsed_ms`。#3185 より前の run は `lazy` もある）は `gateway.aclose()` 内の閉じごとの所要。#3185 より前の run の `gateway_closed` → `backend_exited` の差は会議中の段の backend 自身の終了。SIGTERM 受信後のイベントが 1 件も無ければ、worker は spine の中（進行中の turn など）で止まっている。録音保存（`audio_wav_saved`）から worker への停止送出までが長いときは、親 run の `listen_teardown_started`（停止確定）→ `listen_task_cancelled`（`task` = spine / idle / listen_start / max_duration / mic / systap / drainer、`since_stop_ms` は停止確定からの経過）→ `listen_teardown_done` → `worker_teardown_started`（停止送出の直前）の隣り合う差で、どの task の畳みが長いかを特定する。Windows の `since_stop_ms` はスリープ中も進む。`awake_since_stop_ms`（スリープを除く経過）・`slept_ms`（うちスリープ）・`clock` を併せて見て、スリープを遅れと取り違えない（#2986）。`slept_ms` が `null` ならスリープを除く時計が取れなかった（`clock=monotonic_fallback`）か途中で替わった（`clock` に `a->b`）で、0 ではない。
- Slack の初投稿は listen / join のどちらでも**コマンド実行直後**（`slack_thread_opened`）に出る。これは「誰かが shepherd を起動した」という周知なので、入室の成否とは独立している（#2201 で #1966 の入室確定待ちを撤回した。`slack_thread_deferred` が出るのは #2201 より前の古いログ）
- **入室できないまま終わった run は初投稿が「⛔️ 会議に入れませんでした（理由）」に書き換わる**（#2201）。RunLog には `slack_thread_marked_join_failed` が残り、`payload.reason` は `audio_never_ready`（listen / Teams join。真因は `listen_failed` の `error`）。スレッドには `⚠️ 音声ソースを準備できませんでした: …` の reply も残る
- 参加者一覧の名前が違う・既定名の「Shepherd」のまま（#3665）→ `bot_display_name`（`payload.platform` / `source` / `sanitized` / `skipped`）を読む。Bot の参加者名は `Shepherd for {起動した人の名前}` で、名前は host の OS から フルネーム → ログイン ID の順に取る。人名は個人情報なのでこの行には値を出さず、出どころだけを残す（参加ボタンが押せないときの `join_failed` の `detail`（`display_name_value`）や prejoin 失敗時の画面・DOM には、従来どおり名前欄の中身が写る）。`listen` の RunLog に 1 行出る。
  - `source="full_name"` / `"login"` → その名前を使った。`sanitized=true` は Teams の文字規則（英数字と `- ' . _ @` のみ。#1965）で一部の文字を落とした
  - `source="default"` → どちらも使えず既定名で入った。`skipped` が候補ごとの理由: `empty`（OS に登録が無い。Windows のローカル／個人の Microsoft アカウントで起こる）/ `no_allowed_chars`（Teams で日本語だけの名前など、文字規則で全部落ちた）/ `error:{例外型}`（取得に失敗）
  - `source="google_profile"` → Google Meet。ログインしたアカウントの名前が出て変えられないので、名前を探さない（#1066）
- 参加者タイルに Shepherd のアイコンではなく緑・黄色のパックマン状の映像が出る（#2171）→ Chromium 既定のフェイク映像で入った。ブラウザ起動ごとに `avatar_video_ready` か `avatar_fallback` のどちらかが 1 行出る（`listen` の RunLog）。
  - `avatar_video_ready`（info、`avatar` / `video`）→ アバター画像から映像ファイルを作り、ブラウザの起動引数に指定した。入室や映像の送出が成功したことまでは示さない
  - `avatar_fallback`（warn）→ 作れずに既定の映像で参加を続けた。`reason="avatar_missing"` は `avatar` のパスに画像が無い（checkout が欠けている）。`reason="convert_failed"` は `step`（`read`=画像を読めない・壊れている / `write`=OS の一時ディレクトリに書けない）と `error_type` / `error` で読む
  - どちらも無い run は #2171 より前の版で、`ffmpeg` が PATH に無いと無言で既定の映像になっていた。今の版は `ffmpeg` を使わない

## 会議参加の進捗と収音の区別（#439）

画面と同じ順序で `join_progress.phase` を追う。

- `launching` は起動開始。`control_failed` はブラウザの起動・操作に失敗。
  Windows 配布版では既存 Edge の実行と開発者ツールの管理制限を確認する。
  制限を解除せず、参加できない場合は「この場の会議を聴く」を案内する。
  `edge_cdp`（stage=listen）の phase は launch（専用起動）、connect（制御接続）、
  storage（状態復元）、controlled（操作可能）、attach（子フレームの準備と再開）、
  resume_child（開始待ちの子処理の再開。target_type が worker なら Web Worker、
  worklet なら音声処理など。旧版の resume_worker は Web Worker のみ）、receive / reply
  （音声受理と応答）、disconnect（接続断）、close / cleanup（終了・一時領域削除）。
  起動前の compat_layer_removed は、Edge の再起動を防ぐため会議用プロセスの環境から
  Windows の互換設定（__COMPAT_LAYER）を除いた記録。設定値は保存しない。
  失敗時は error_type と直前の進捗、録音不完全の記録を照合する。
  flush_failed の NoFrame は退出前に文書が消失し、末尾の回収を確認できなかったことを示す。
  開始前の欠落は `cdp_unavailable`（配布版の制御機能）、
  `playwright_unavailable`（開発版など）、`driver_unavailable`（旧版）、
  `edge_unavailable`（端末の Edge）を区別する。配布物の欠損と端末の導入状況をそれぞれ確認する。Chromium の追加取得は不要。
- `controlled` は操作可能、`page_ready` は会議ページの表示。
  この間に失敗したら、会議へのアクセス可否と参加前画面の判定を調べる。
- `lobby` は主催者の許可待ち。`declined` は拒否。`join_cancelled` は入室前の中止。
- `joined` は入室確定。会議音声の受信は `audio_input_status` の
  `source=meeting` で別に確かめる。記録なしは未受信、`silent` は無音の
  データを受信、`active` は信号あり。受信しないときは相手に発話を依頼する。
