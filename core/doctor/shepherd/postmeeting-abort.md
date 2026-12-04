### 会議後処理を利用者が中断した（強制終了・`shepherd abort`、#2892）

会議後処理は時間では止めない（#1728）。止まったと判断した利用者が desktop の「強制終了」（会議後処理中は先に中断を要求し、15 秒で終わらなければ従来どおり kill）か `doggies shepherd abort` を使うと、session に `post-meeting.abort` が書かれる。host と議事録・図解の子は、それを event loop とは別の thread で見て、止まっていた箇所を残して終わる。

- `stack_dumped`（`reason=abort`、`role` = `host` / `minutes` / `meeting_diagram`）が**止まっていた箇所**。`threads[].stack` は thread ごと、`tasks[].stack` は asyncio の task ごとの待ち箇所で、task の最も内側のフレームが「何を待っていたか」（議事録の子なら `receive_response`、host の文字起こしなら認識子の待ち等）。子のスタックは子の run（`*-post-meeting-minutes` / `*-post-meeting-diagram`）にある。
- host の `post_meeting_aborted`（`child` = `none` 子なし / `exited` 子が自分で書いて終わった / `terminated` / `killed` host が止めた、`child_pid`、`elapsed_ms`）と `run_failed`（`kind=PostMeetingAborted`）。summary は `failed`、`error_type=PostMeetingAborted`。
- `child_stack_unavailable`（`child_pid`、`waited_s`）は子が中断要求に 5 秒応じなかった印。子自体が止まっていた（SIGSTOP・OS で固まった等）ので、子のスタックは取れていない。続く `confined_child_stopped`（`outcome` = `terminated` / `killed` / `already_exited`）で host が子を止めた。
- 強制終了したのに `post_meeting_aborted` が無く summary が `running` のままなら、host 自身が中断を処理できなかった（猶予の後に kill された）か、中断要求が届く前の段階（会議中・会議後処理の前）だった。desktop の applog の `listen_kill` と時刻を突き合わせる。
