### 議事録の PDF ができない（致命ではない・議事録と Slack 投稿は成立する）
- `minutes_pdf_step_failed`（`level="warn"`）→ gate で「PDF 版も作成」を選んだ run で、議事録 md の隣への `.pdf` 生成だけが落ちた（#2042）。`payload.error_kind` / `payload.message` に真因が載る。議事録本体と Slack 投稿は完走しているので run は `completed` のまま＝**成功に見える失敗**。利用者の申告が「PDF が出ない」ならここを見る。
- `minutes_pdf_step_written` があれば PDF は書けている（`payload.path` が出力先）。「見つからない」という申告ならパスの取り違えを疑う。
- どちらのイベントも無い → そもそも gate で `pdf` が選ばれていない。`post_meeting_gate_selected` の `payload.steps` を見る（非対話経路は既定に `pdf` を含まないので出ない。#2038）。desktop では会議の run ではなく、議事録のあとの別の run（`run_kind: post-meeting-extras`）で作られる。`shepherd/desktop-artifacts.md`を見る。
