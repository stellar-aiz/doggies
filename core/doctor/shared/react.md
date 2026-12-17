### チャットのメンションへの応答（react。#177）

チャットで doggies にメンションした依頼を受け取り、渡す先の犬に答えを作らせ、下書きとして置き、利用者が確かめた文をスレッドに送る。どの犬のものでもない共通部分（`commands/react/`）。受け取りそのものの記録（`connector_mentions`・`connector_call`）は [connector](connector.md) の「メンションの受け取り」を見る。

#### 実行の単位と置き場

- `doggies react watch <project> --json`：Desktop が案件を開いている間 1 つ動かす。標準入力が閉じたら終わる。RunLog は動いている間で 1 つ：`.doggies/logs/react/<時刻>-watch/`。見に行くたびに、受け取りの `connector_mentions` と `connector_call` が同じ RunLog に足される
- `doggies react reply <project> <id> …`：確かめた文を送る・捨てる。1 回ごとに `.doggies/logs/react/<時刻>-reply/`
- `doggies react list <project> --json`：一覧。何も変えないので RunLog は作らない
- 答えのファイル：受け取ったメンションの隣の `answers/<メンションと同じ名前>.json`。書くのは react だけ（犬は書かない）。`status` は `draft` / `failed` / `sending` / `sent` / `unconfirmed` / `discarded`、`dog`（答えた犬。案内なら null）、`route`（下）、`attempts`、`reason`
- 鍵：メンションごとの `sk1-<メンションの名前>` と、案件ごとの `watch`（[会話のロック](session-lock.md)）

#### 記録（どれも `stage="react"`。本文・名前・ID・答えの文は残さない）

- `react_watch`：`status` が `started`（`responders` = 応えられる犬、`default`）/ `state`（`state` が変わった。下の表）/ `command_ignored`（標準入力の行が読めないか知らない指示）/ `stopping`（`reason=stdin_closed`）/ `child_killed`（止めたときに答えを作っていた犬のプロセスを止めた。`method`・`result`）/ `stopped`（`rounds` = 見に行った回数、`quiet_rounds` = 何も無かった回数）
- `react_round`：受け取った・外した・拾った物があった回か、失敗した回だけ。`connectors.<name>` に `ok`・`received`・`others`・`expired`・`duplicates`・`start`、置き場から拾った `found` と、拾わなかった理由ごとの数 `skipped`（`answered` = 扱い済み、`expired`、`gave_up` = 打ち切り、`others`、`invalid` / `wrong_name` / `link` / `answer_unreadable` = ファイルが壊れているか置き換えられている）、失敗なら `detail_code`
- `react_answer`：1 件ごと。`outcome` が `draft` / `failed` / `answered`（ほかが先に扱った）/ `busy`（ほかが鍵を持つ）/ `not_started`（LLM につながらない。回数に数えず、その回の残りもやめる）/ `stopped`（watch を止めた。回数に数えない）。`route` が `default`（指定なしで既定の犬）/ `named`（`/名前`）/ `not_ready`（まだ応えられない犬。犬を起動せず案内を下書きにした）/ `unknown`（知らない名前。同じく案内）。`dog`、`request_chars`、`returncode`、`stdout_dropped`（犬の標準出力が 1 MiB を超え、前を捨てたバイト数。結果の行は最後なので読める）、`pipes_left_open`（犬が終わった後も孫が出力を握っていた。読めた分で判断した）、`answer_chars`、`sources`（数）、`elapsed_ms`。失敗の `reason`：
  - 犬が返した理由（`connect_failed` など。犬の診断で読む。Shepherd は [mention-answer](../shepherd/mention-answer.md)）。形の違う理由は `invalid_reason`
  - `no_result`：犬が結果の行を出さずに終わった。`exception` に犬の traceback の例外の名前、`stderr_bytes` に標準エラーの大きさ（中身は残さない。犬の RunLog を見る）
  - `answer_url` / `answer_local_path` / `answer_secret` / `answer_broadcast` / `answer_empty` / `answer_too_long`：犬の答えを react の検査が断った
  - `timeout`（犬 1 回 15 分。`killed` に止め方。`pipes_left_open` なら孫が出力を握ったまま残った）、`spawn_failed`、`mention_changed`（拾った後にメンションのファイルが変わった）、`store_failed`（答えのファイルを書けない）、`interrupted`（ファイルに残っていれば、前の watch が途中で落ちた）
- `react_reply`：`action`・`status`・`reason`・`edited`（下書きから直したか）・`chars`・`auto`・`elapsed_ms`。`reason` の `unconfirmed` は「送れたか分からない」（自動では送り直さない）、`connection_changed` は受け取った後に宛先の設定が変わった

#### 状態（標準出力の `react_status` と `react_watch{status: state}`）

| state | 意味 | 見る所 |
|---|---|---|
| `watching` | 見に行っている | — |
| `busy` | 同じ案件の watch がこの端末のほかで動いている。空くまで待つ | ほかの Desktop・CLI |
| `not_configured` | メンションの connector が無い（`no_connector`）か、設定していない（`missing_settings`）。画面には出さない | — |
| `blocked` | 設定を直すまで同じ結果（`no_user_id`・`auth_failed` など） | `detail_code`、[connector](connector.md) |
| `retrying` | 通信・時間切れなど。失敗が続く間は見に行く間隔を倍に延ばす（1 分から 15 分まで） | `connector_call` の `code` |

#### よくある症状

- **メンションしたのに下書きができない**：`react_round` が無ければ connector が見つけていない（[connector](connector.md)）。`skipped.others` なら `user_id` の値が違う。`react_answer` の `outcome` と `reason` を見る。`route=not_ready` / `unknown` なら、案内の文が下書きになっている
- **同じメンションにもう答えない**：`attempts` が 2 になると `gave_up` として拾わない。直してから試すには、その `answers/` のファイルを消す
