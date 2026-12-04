### desktop で終了処理中に「戻る」を押した（#3474）

desktop は会議の「終了」を押した直後から後処理が終わるまでの間、「戻る」で聴取を始める画面に戻れる。戻っても後処理のプロセスは止めず、同じプロジェクトで次の会議を始められる。前の会議は画面の札に残り、そこから後処理の画面（進み具合・強制終了・議事録）を開き直せる。

- 押すと desktop の applog に `listen_back` が 1 行残り、`doggies doctor env` の host 診断 `desktop_lifecycle` に出る。`session` は戻した会議の録音（`session_ts`。録音の開始前に押したときは `None`）、`reason` は押した画面: `back_while_stopping`（会議中の画面で「終了」を押した直後。録音の確定待ち）/ `back_while_post`（会議後の処理の画面）。
- `listen_back` は画面の表示を切り替えただけで、処理を止めた記録ではない。その会議の後処理の結果は、同じ `session_ts` の会議後処理の run（`post_meeting_*`・`minutes_written`）を読む。利用者が札から開き直して強制終了したなら、続けて `listen_kill`（`reason=force_button`）が同じ `session` で出る。
- `listen_back` のあと、同じ時刻帯に別の `session` の `listen_session`（`doggies doctor env --json` の `desktop_lifecycle`）があれば、同じプロジェクトで前の会議の後処理中に次の会議を始めた。2 本は別々の run で、録音の排他は録音ごと（#2893）なので互いを止めない。前の会議の文字起こしと次の録音が重なった負荷を疑うときは、両方の run の時刻を突き合わせる。
