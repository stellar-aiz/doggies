### Slack（通知先）に投稿されない（致命ではない・集音は動く）
- **Slack は本体から外れ、Slack connector（`doggies connector add github.com/stellar-aiz/doggies-slack-connector@v0.1.1`）で送る**（#2495）。connector を入れるまで Slack には送らない（自動導入しない）。旧設定（`env.SLACK_BOT_USER_OAUTH_TOKEN` / `project.slack.channel.id`）が残っているのに connector が入っていなければ、`notification_resolved` に `status=connector_missing`（level warn、`detail` に導入コマンド）が出て、lead / listen の表示にも同じ案内が出る。入れた後は旧設定をそのまま読む（下の connector の節の `sources`）。
- `notification_resolved`（`status` が `connector_missing` 以外）は宛先ごとの解決の記録。読み方は`shared/connector.md`。2026-10 より前のログの `destination=default`・`status=unconfigured` / `missing_credentials`・`credentials_source` / `destination_source` は本体に Slack があった頃の語彙（`unconfigured` = channel 未設定、`missing_credentials` = token 不足）。
- `notification_delivery` は宛先別の `operation` / `status` / `reason`。
  `status=failed` の `reason` は connector が秘密を除いた原因。
  `status=skipped, reason=missing_parent` は返信・更新対象の親投稿がない。
  初投稿失敗でも議事録は別途 `post_card` を試み、親がある宛先は `say` で返信する。
  `upload` の失敗は本文投稿の失敗と区別する。`document` は本文と添付をまとめた結果。
- `notification_delivery_summary` は操作単位の `succeeded` / `failed` / `skipped` / `unsupported` と
  `status=success/partial/failed/unsupported/skipped`（`unsupported` が 1 件以上なら level warn）。部分失敗では成功先へ再送していないか確認する。
  `slack_*` の名前のログは今も shepherd の通知の記録として出る（宛先が Slack でなくても同じ名前）。`thread_ts` は host の不透明な
  `doggies-notification-v2:` 参照（宛先ごとの接続の識別と参照の封筒。v1 は 2026-10 より前）であり、Slack の ts として API に渡してはいけない。
- `notification_ref_rejected`（level warn）→ 返信・更新・削除・添付の親として渡された参照を捨てた（#2495 AC-7）。`payload.reason`: `connection_mismatch`（その宛先の設定や org が参照を作ったときと違う。古い参照を別の接続へ渡さない）/ `malformed`（封筒の中のその宛先の項目が壊れている）/ `legacy_format`（v1 や生の ts など旧形式）。捨てた宛先は「親なし」として扱い、返信・更新は `skipped(missing_parent)`、議事録は独立投稿になる。参照の中身は記録しない。
- `slack_thread_open_failed` で `channel_not_found` → channel の ID が誤り、Bot が channel 未招待、または **別ワークスペースの token が使われている**（#1363）。対処: `doggies connector test slack --dir <project>` が切り分ける（auth → channel → テスト投稿）。
- `slack_thread_skipped` で `reason="no_channel"` → そもそも Slack 未設定（情報。問題ではない）。`reason="join_not_confirmed"` は #2201 より前の古いログ（当時は入室が確定するまでスレッドを開かなかった）。現在は初投稿を必ず出し、入室に失敗したら書き換える（上記「会議に入れない」節）。
- `slack_minutes_post_failed`（`level="warn"`）→ 議事録はできたが、**議事録の投稿そのもの**が Slack に拒まれた（#1365 / #2072）。`payload.error_kind` / `payload.message` が真因、`payload.file` が議事録。run は `completed` のまま＝**成功に見える失敗**。利用者の申告が「議事録が Slack に来ない」ならここを見る。`channel_not_found` / `not_in_channel` / `invalid_auth` 等の設定起因なら `doggies connector test slack --dir <project>` が切り分ける。
- `slack_minutes_upload_failed`（`level="warn"`）→ 議事録の投稿は出たが、**スレッドへのファイル添付だけ**が落ちた。`payload.file` が添付しようとしたファイル（トライアル運用なら PDF）。`payload.error_kind` / `payload.message` が真因。
- 上の 2 つは wire（desktop）にも `post_meeting_step_failed`（`payload.step="slack"`、`level="warn"`）として出る（#2072）。desktop 側の申告で wire しか手元に無いときの突き合わせ先。
- `slack_minutes_posted` の `payload.thread_ts` が議論サマリと議事録を置いたスレッド、`payload.reply_broadcast=true` なら初投稿スレッドへの reply をチャンネル直下にも出している（#2196）。`false` は初投稿が無かった run で、サマリカード自体を親として立てた。
- `slack_minutes_skipped` で `reason="step_not_selected"` → gate で「通知先に投稿」（2026-10 より前は「Slack に投稿」）を外した（議事録は作成済み）。初投稿スレッドに「✅ 通知先への投稿はスキップされました」（旧「✅ Slack投稿はスキップされました」）を残している＝**意図どおり**（#2196）。`reason="no_channel"` は Slack 未設定。
- `slack_minutes_skipped`（`level="warn"`）で `reason="minutes_path_not_resolved"` → 議事録パスを driver に渡せないまま post-meeting 完了処理に到達した防御的経路（#1700）。呼び出し側の契約では議事録が無い経路は driver を呼ばないため通常は発生しない。旧実装はここで完了 announce を打っており、Slack 上で「事故が成功に見える」不具合になっていた。続発するなら post_meeting の呼び出し元（議事録生成経路）を疑う。
- `minutes_summary_unstructured`（`level="warn"`）→ 議論サマリが「背景 / トピック / 議論の流れ / 結論」の 4 欄に読めず、生テキストのままカードにした（#2196）。配信は成功している。`payload.length` が要約の文字数（本文は載せない）。`0` なら LLM が要約自体を出していない。続発するなら post-meeting の出力規約の乖離を疑う。
- `post_meeting_summary_invalid` と `slack_minutes_posted` の `payload.with_summary` は、2026-09-23〜09-28 の実装（#2254。議事録本文とサマリを schema `shepherd_post_meeting` の JSON で受けた）の語彙で、#2307 で撤去した。この期間の RunLog で `post_meeting_no_minutes` や `subtype=error_max_structured_output_retries` が出ていたら、議事録本文を JSON の文字列に入れたことによる JSON 崩れが原因（#2307）。
