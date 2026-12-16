### チャットのメンションへの答え（#177）

`doggies shepherd answer-mention` は、react（共有の手引き [react](../shared/react.md)）が渡したメンション 1 件の依頼に、案件の資料から答えを 1 つ作る。受け取り・下書きの保存・送信は react がするので、ここには出ない。記録は `.doggies/logs/shepherd/<時刻>-mention-answer/`（1 件に 1 つ）。答えは react へ標準出力で返し、案件には RunLog のほかは書かない。

- `mention_answer`（1 行）: `outcome`（`draft` / `failed`）、`backend`、`mention`（メンションのファイルの名前。チャットの ID から作った sha256 の先頭 32 字で、ID そのものではない。同じメンションの react の記録と結び付けるのに使う）、`request_chars`（依頼の字数）、`thread_messages`、`question_chars`、`note_count`（質問に添えたスレッドの話の数）、`tool_calls`・`tool_refused`（読めない場所を頼まれて断った数）・`tool_unreadable`、`sources`（数）、`answer_chars`、`elapsed_ms`。失敗なら `reason` と `error`（例外の名前）。
  - `invalid_request` / `empty_request` = react から渡った依頼の行が読めない・空（`@doggies` だけで依頼が無い）。
  - `mention_changed` = react が確かめた後に、メンションのファイルが変わったか読めなくなった。同期の状態を確かめる。
  - `question_*` / `answer_*`（`_url`・`_too_long`・`_empty`・`_local_path`・`_secret`・`_broadcast`）= LLM の文が検査に 2 回外れた。1 回目は `mention_answer_rejected`（warn。`step`・`reason`）に残る。`question_too_long` が続くなら、スレッドが長く要点が収まらない。
  - `unexpected_tools` = LLM に見えている道具が渡した物と違ったので、答える前に止めた（Claude だけ。利用者のコネクタやプラグインが混ざった）。
  - `timeout` = 質問は 90 秒、答えは 300 秒で打ち切った。
  - `connect_failed` / `auth_required` = LLM につながらない。react には `not_started` として返り、回数に数えない。[backend](../shared/backend.md) を見る。
  - `backend_unavailable` = backend を作れなかった（Codex・Claude に未ログイン、選んだ backend が stage の求めに合わない）。`detail` に理由の文が残る。react には `not_started` として返り、回数に数えない。
  - ほかは例外の名前。
- RunLog が無い: 檻に入る前に止まった。react の `react_answer` の `reason` が `confinement_failed`（sandbox を適用できない）か `invalid_mention`（置き場の外のファイルを渡された）なら、ここには何も残らない。`no_result` なら react の `exception` を見る。
- 本文・質問・答えの文・発言者の名前は、上の記録には残さない。LLM の文は、ほかの stage と同じく `assistant_text` に残る。
