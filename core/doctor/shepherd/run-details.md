## 診断対象

`.doggies/logs/shepherd/{YYYYMMDD-HHmmss}-{run_kind}/` 配下の各 run ディレクトリ。1 回の実行 = 1 ディレクトリで、中身は:

- `summary.json` — listen / join の会議中 LLM（pre-meeting / バックヤードチャット。#3185 より前の run は助言も）は confined worker が回すので、host run の `total_cost_usd` には入らない。**その費用は `worker_cost_usd` / `worker_turn_count` / `worker_cost_unreported_turns`**（confined worker の RunLog＝`worker_run_id` の `turn_metrics` から集計、#1966）を見る

`run_kind` は `listen`（listen も Teams join も `listen`）/ `join`（Zoom などコンテナ join の host 側。コンテナ exit 後の会議後の処理もこの run に載る。コンテナ内の集音は同じ project に別の `listen` run を残す）/ `regenerate-minutes`（作り直し・取り込み）/ `post-meeting-minutes`（議事録を生成する檻の中の子）/ `lead` / `correct` / `doctor` 等。#3368 より前のコンテナ join は、会議後の処理を `join` の内側の別の `post-meeting` run に残していた（#3368 で `join` に統合）。診断は **listen / join / 会議後の処理** の挙動に集中し、`doctor` 自身の run は対象外でよい。

Codex の議事録修正では `correct-operation` の短い RunLog が MCP 道具呼び出しごとに残る。`minutes_tool_operation` は道具名・成功可否・変更有無、`minutes_tool_rejected` は拒否した道具名と理由を示す。対象本文は記録しない。`correct` の `minutes_renamed` と `minutes_changed` は親ターンが新しい対象パスを受け取った結果なので、道具側と突き合わせる。`path_outside_minutes_target`、`unsafe_minutes_entry`、`old_text_not_unique` は別の理由として扱う。

RunLog 以外に 1 か所だけ読む場所がある。`.doggies/chat/shepherd/correct/in-flight/{run_id}.json` は**議事録メンテの実行中ターンのマーカー**（#1302 / #1999）で、ターン開始で書かれ正常完了で消える。**残っているマーカーは「中断されたターン」を意味する** — アプリ終了・クラッシュ・PC スリープで SIGKILL されたターンは RunLog に終了イベントを書けないので、これが唯一の証拠になる。中身は `run_id` / `prompt` / `session_id` / `resume_session_id` / `started_at`。

診断自身の挙動を調べる場合は、`doctor_start.system_prompt_chars` が索引を含む初期指示の文字数（空白や改行も含む）、`doctor_guides_read.guides` が読み取り道具が本文を返した節の ID。索引または節を使えず起動前に止めた場合は `doctor_guide_unavailable` にファイルと例外の型が残る。
