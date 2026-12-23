### desktop が続いている録音を見つけ直した・止めた（Issue #306）

画面再読み込み後は `shepherd active --json` の `processing` が会議後の進捗。録音終了時に
`listen.recording` が `listen.post` に切り替わり、終了時に消える。更新失敗は
`post_marker_unwritable`。表示が止まったら RunLog の `post_meeting_stage` と
`file_transcription_progress`、保存結果を照合する。区間の `failed` が正なら一部未認識。

desktop の画面が読み込み直されると（WebKit の画面プロセスの復旧、開発版の再読み込み等）、録音の子のハンドルと wire を失い、録音だけが裏で続く。desktop は起動時と画面の再生成時に登録済みの全案件で `doggies shepherd active --json` を 1 回実行し、見つけた録音を会議画面に「録音中」として載せる。止めると既存の `shepherd stop` が停止の目印（`listen-host.stop`）を書き、録音は通常どおり畳まれて会議後処理（議事録生成）に進む。

- **録音中の判定**: セッションに `listen.recording`（録音中だけ host の `_listen` が置き、会議後処理の前と終了時に消す。中身は録音の pid）があり、その pid が生きていて、かつそのセッションのロック（`shepherd/session-lock.md`）が持たれていること。ロックだけ（会議後処理・作り直し・取り込み）は録音中に数えない。異常終了の残骸は、作り直し・取り込みがロックしていても pid が死んでいるので数えない。
- **確かめられなかった案件**: 目印やロックを確かめられないセッション、読めない案件は録音中にせず、`shepherd active` の stderr（desktop 経由なら applog）に `録音中を確かめられません（理由名）` / `案件を確かめられません（理由名）` を残し、その案件を `checked: false` で返す。desktop は停止後の確認で `checked: false` を「録音が終わった」とみなさず、表示を残して確かめ直す（一時的に読めない OneDrive 等）。
- **desktop の applog**（`doggies doctor env` の host 診断 `desktop_lifecycle`）:
  - `child_spawn` / `child_close` の `operation=shepherd_active`: 起動・画面の再生成ごとに 1 組、停止後は会議後処理が終わるまで約 3 秒おきに照会する。`code` が 0 以外なら問い合わせが失敗した。
  - `listen_session` の `operation=shepherd_rediscover`: 見つけ直した録音（`session`）。1 録音につき起動ごとに 1 行。
  - `listen_session` の `operation=shepherd_rediscover_none`: 問い合わせは成功し、録音中の会議は無かった。登録済みの案件が 0 件のときは問い合わせ自体をせず、この行も出ない。
  - `listen_session` の `operation=shepherd_rediscover_failed`: 問い合わせ自体が失敗した。理由は同じ時刻の `shepherd active` の `child_close`（終了コード）と stderr。
  - `listen_stop` の `operation=shepherd_rediscover`: 見つけ直した録音で「終了」を押した。送れたかは同じ `session` の `shepherd stop` の `child_close`（`code=0` なら停止の目印を書けた）。送れなければ画面は録音の表示を残し、理由を出して押し直させる。
  - `listen_session` の `operation=shepherd_rediscover_ended`: `shepherd active` の録音中・会議後処理中の両方から消えた。保存済みの判定には `.post-meeting-result.json` と議事録本体を使う。結果は同じ `session_ts` の listen run（`post_meeting_*`・`minutes_written`）で確認する。
- **見つけ直した録音で出来ないこと**: 音声入力の状態・文字起こし・会議チャット（入力欄ごと出さない）・強制終了は画面に出ない（元の子の wire が届かないため）。止まらないときは、その listen run の `worker_stop_phase` 等で畳めずにいる段階を見る。
- RunLog の `recording_marker_unwritable`（`level=warning`、`error_type`）: 録音中の目印を書けなかった。録音は続けるが、その録音は画面が読み込み直されると見つけ直せない。
- RunLog の `recording_marker_unremovable`（`level=warning`、`error_type`）: 録音の終わりに目印を消せなかった。会議後処理は続ける。残った目印は書いた pid が死ねば録音中に数えないので、見つけ直しの誤りにはならない。
