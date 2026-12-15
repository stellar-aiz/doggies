### チャットのメンションへの応答（react。#177）

チャットで doggies にメンションした依頼を受け取り、渡す先の犬に答えを作らせ、下書きとして置き、利用者が確かめた文をスレッドに送る。どの犬のものでもない共通部分（`commands/react/`）。受け取りそのものの記録（`connector_mentions`・`connector_call`）は [connector](connector.md) の「メンションの受け取り」を見る。

#### 実行の単位と置き場

- `doggies react watch <project> --json`：Desktop が案件を開いている間 1 つ動かす。標準入力が閉じたら終わる。Desktop は標準入力に JSON の 1 行で指示を送る：起動直後と切り替えたときの `{"command": "mode", "instant": true|false}`（即時返答。下）と、止めるときの `{"command": "stop"}`（標準入力が閉じたのと同じ。どの OS でも届く）。watch は mode の 1 行を受けるたびに、標準出力に `react_mode`（`instant` = 効いたモード）を返す。端末から SIGTERM で止めても同じに止まる（Windows を除く）。止めたときに答えを作っていた回は数えない。RunLog は動いている間で 1 つ：`.doggies/logs/react/<時刻>-watch/`。見に行くたびに、受け取りの `connector_mentions` と `connector_call` が同じ RunLog に足される
- `doggies react reply <project> <id> …`：確かめた文を送る・捨てる。1 回ごとに `.doggies/logs/react/<時刻>-reply/`
- `doggies react list <project> --json`：一覧。何も変えないので RunLog は作らない
- 答えのファイル：受け取ったメンションの隣の `answers/<メンションと同じ名前>.json`。書くのは react だけ（犬は書かない）。`status` は `draft` / `failed` / `sending` / `sent` / `unconfirmed` / `discarded`、`dog`（答えた犬。案内なら null）、`route`（下）、`attempts`、`reason`、`auto`（即時返答。`sent` = 確かめずに送った、ほかは送らずに確認に回した理由。下の `react_answer` の `auto`。利用者が送ると `false`）
- 鍵：メンションごとの `sk1-<メンションの名前>` と、案件ごとの `watch`（[会話のロック](session-lock.md)）

#### 記録（どれも `stage="react"`。本文・名前・ID・答えの文は残さない）

- `react_watch`：`status` が `started`（`responders` = 応えられる犬、`default`）/ `state`（`state` が変わった。下の表）/ `mode`（即時返答を切り替えた。`instant`）/ `command_ignored`（標準入力の行が読めないか知らない指示）/ `stdin_unreadable`（標準入力を読むスレッドが例外で止まった。`error` = 例外の型。深い入れ子の JSON の `RecursionError` など。続けて `stopping`）/ `stopping`（`reason=stdin_closed` = 標準入力が閉じた、`stop_command` = Desktop が stop の 1 行を送った、`terminated` = SIGTERM を受けた、`stdin_unreadable` = 上）/ `child_killed`（止めたときに答えを作っていた犬のプロセスを止めた。`method`・`result`）/ `stopped`（`rounds` = 見に行った回数、`quiet_rounds` = 何も無かった回数）
- `react_round`：受け取った・外した・拾った物があった回か、失敗した回だけ。`connectors.<name>` に `ok`・`received`・`others`・`expired`・`duplicates`・`start`、置き場から拾った `found` と、拾わなかった理由ごとの数 `skipped`（`answered` = 扱い済み、`expired`、`gave_up` = 打ち切り、`others`、`invalid` / `wrong_name` / `link` / `answer_unreadable` = ファイルが壊れているか置き換えられている）、失敗なら `detail_code`
- `react_answer`：1 件ごと。`outcome` が `draft` / `failed` / `answered`（ほかが先に扱った）/ `busy`（ほかが鍵を持つ）/ `not_started`（LLM につながらない。回数に数えず、その回の残りもやめる）/ `stopped`（watch を止めた。回数に数えない）。`route` が `default`（指定なしで既定の犬）/ `named`（`/名前`）/ `not_ready`（まだ応えられない犬。犬を起動せず案内を下書きにした）/ `unknown`（知らない名前。同じく案内）。`dog`、`request_chars`、`returncode`、`stdout_dropped`（犬の標準出力が 1 MiB を超え、前を捨てたバイト数。結果の行は最後なので読める）、`pipes_left_open`（犬が終わった後も孫が出力を握っていた。読めた分で判断した）、`answer_chars`、`sources`（数）、`elapsed_ms`。失敗の `reason`：
  - 犬が返した理由（`connect_failed` など。犬の診断で読む。Shepherd は [mention-answer](../shepherd/mention-answer.md)）。形の違う理由は `invalid_reason`
  - `no_result`：犬が結果の行を出さずに終わった。`exception` に犬の traceback の例外の名前、`stderr_bytes` に標準エラーの大きさ（中身は残さない。犬の RunLog を見る）
  - `answer_url` / `answer_local_path` / `answer_secret` / `answer_broadcast` / `answer_empty` / `answer_too_long`：犬の答えを react の検査が断った
  - `timeout`（犬 1 回 15 分。`killed` に止め方。`pipes_left_open` なら孫が出力を握ったまま残った）、`spawn_failed`、`mention_changed`（拾った後にメンションのファイルが変わった）、`store_failed`（答えのファイルを書けない）、`interrupted`（ファイルに残っていれば、前の watch が途中で落ちたか、強く止められた。Desktop は stop の 1 行で頼んで 5 秒待ち、終わらなければプロセスツリーごと止める。強く止めたときだけ 1 回として数えられる）
- `react_answer` の `auto`（下書きができた回。即時返答の判断）：`not_instant`（確認モードの間に受け取った）/ `before_switch`（切り替える前・Desktop を閉じていた間に届いた物。この watch で最初に受け取れた回は全部（即時返答のまま起動した・一度も受け取れないうちに切り替えた）。ほかの回は、メンションの時刻が切り替えた時刻より前の物。チャットの側で遅れて見えた物も含む。端末の時計とチャットの時刻のずれの分だけ境目がずれる）/ `mode_changed`（受け取った後、送る前にモードを切り替えた。戻してまた即時返答にした場合も）/ `stopped`（下書きができた後、送る前に watch を止めた）/ `too_late`（メンションから 10 分を過ぎた）/ `connection_changed`（宛先が変わった。`auto_reason` が無ければ受け取った回が最初の回と違う宛先か、続きから受け取れなかった回 = しおりが無い・読めない・宛先が変わった。`auto_reason=connection_changed` なら、送るときの設定が最初の回の宛先と違った）/ `checks_failed`（送る前の検査が断った。`auto_reason` に `url` などの理由）/ `send_failed`（届かなかったと分かった・期限切れなど。`auto_reason` に理由。下書きに戻っている）/ `already_handled`（ほかの実行が先に扱った。watch は下書きを書いてから送るまでメンションの鍵を持つので、一覧の確かめとは重ならない）/ `sent`（送った。`auto_status` が `sent` か `unconfirmed`、`auto_error` に送れたか分からない理由）。`sent` 以外は下書きのまま残り、`not_instant`・`already_handled` 以外は答えのファイルの `auto` にも書いて画面に「確認に回しました」と理由を出す。自動では送り直さない（`unconfirmed` は利用者が確かめる）。投稿に出す犬の名前は、watch が頼んだ犬（案内なら空）
- 即時返答の宛先：即時返答にした後、connector ごとに最初に受け取った回の宛先（`connection` の照合値）を控え、その後はそれと同じ宛先で続きから受け取った物だけを送る。**残る穴**：即時返答に切り替える前に案件の `.doggies/settings.json` で宛先（`project.connectors.<名前>.channel` など）を書き換えられていた場合は、書き換えた後の宛先を控えるので見分けられない
- `react_reply`：`action`・`status`・`reason`・`edited`（下書きから直したか）・`chars`・`auto`・`elapsed_ms`。`reason` の `unconfirmed` は「送れたか分からない」（自動では送り直さない）、`connection_changed` は受け取った後に宛先の設定が変わった

#### 状態（標準出力の `react_status` と `react_watch{status: state}`）

| state | 意味 | 見る所 |
|---|---|---|
| `watching` | 見に行っている | — |
| `busy` | 同じ案件の watch がこの端末のほかで動いている。空くまで待つ | ほかの Desktop・CLI |
| `not_configured` | メンションの connector が無い（`no_connector`）か、設定していない（`missing_settings`）。画面には出さない | — |
| `blocked` | 設定を直すまで同じ結果（`no_user_id`・`auth_failed` など） | `detail_code`、[connector](connector.md) |
| `retrying` | 通信・時間切れなど。失敗が続く間は見に行く間隔を倍に延ばす（1 分から 15 分まで） | `connector_call` の `code` |

#### Desktop の記録（アプリログの `desktop_lifecycle` の `event=react_mentions`）

Desktop は、起動してから一度でも開いた案件で、メンションの能力（`provides` に `mentions`）を持つ connector が入っていて、利用者が止めていなければ、案件ごとに watch を 1 つ起動する（Shepherd の画面）。回ごとの記録は上の RunLog にあり、アプリログには起動・終わり・操作だけを残す。本文・名前・ID・connector 名・失敗の文は載せない。watch の標準エラーは `[react watch]` で始まる行、一覧と送信は `[react list]`・`[react reply]` で始まる行としてアプリログに残る。

- `mention_action=started`：watch を起動した。`llm_backend` = 渡した LLM の鍵、`auto_restart=true` = 予定外に終わった 1 分後の起動し直し、`instant` = 起動の 1 行で渡したモード（即時返答なら true）。`started` が無いまま `exited` だけがあれば、起動できなかった（LLM の設定を読めない・鍵が無いなど。`code=null` で、プロセスが起動していなければ stderr の行も無い）
- `mention_action=exited`：watch が終わった。`expected=true` = Desktop が止めた（「止める」・登録の解除・LLM の設定の変更・アプリの終了。stop の 1 行で頼み、5 秒で終わらなければ強く止める。1 行で終われば `code=0`、強く止めたら `code=null`）。`false` = 予定外。`state` = 最後に受けた状態（上の表）、`code`（止めたときと起動できなかったときは null）、`duration_ms`、`received_count`（受け取った件数）・`drafted_count`・`failed_count`（下書きを作れた・作れなかった件数）
  - 予定外に終わったら 1 分後に 1 回だけ起動し直す（`started` の `auto_restart=true`）。起動し直した watch が状態を一度知らせれば数え直すので、間を空けた次の予定外の終わりも 1 回は起動し直す。状態を知らせる前に続けて予定外に終わったら、利用者が「再開」を押すか LLM の設定を変えるまで起動しない（画面は「メンションの見張りが続けて止まりました」）。理由は watch の RunLog の終わりと、`[react watch]` の stderr の行を見る
- `mention_action=stopped` / `resumed`：利用者が「止める」・「再開」を押した。止めた案件は端末の localStorage（`doggies.react-mentions.stopped`）に覚え、開き直しても起動しない。`save_failed` は覚えられなかった（次に Desktop を開くと、また起動する）
- `mention_action=list_failed`：`react list` を読めなかった。画面は前の一覧のまま。`list_partial`：読めない connector があった（チャットの設定をしていない connector は数えない）。読めた connector の行は出し、一覧の上に「読めなかったチャットがあります」と出す。どの connector かは `[react list]` の行と `react list --json` の `errors` を見る。`connectors_failed`：`connector list` を読めず、watch を起動するかを決められなかった（次に案件を開いたときに確かめ直す）
- `mention_action=instant_on` / `instant_off`：利用者が即時返答に切り替えた・確認モードに戻した。モードは端末の localStorage（`doggies.react-mentions.instant`）に案件ごとに覚え、動いている watch には mode の 1 行で送る。`instant_save_failed` は覚えられなかった（動いている watch には送る。次に Desktop を開くと、前に覚えたモードで起動する）。帯の表示は watch が `react_mode` で返したモード（返事が来るまでは確認モード。止めている案件は覚えたモード）
- `mention_action=mode_lost`：watch のモードを確かめられなかったので watch を止めた。`mode_reason` が `write_failed`（mode の 1 行を書けない）/ `no_reply`（30 秒待っても `react_mode` が来ない）/ `mismatch`（違うモードか、頼んでいない返事が来た）。端末に覚えたモードを確認モードに戻し、予定外の終わりとして確認モードで起動し直す（続く `exited` は `expected=false`）。watch の RunLog の `react_watch{status: mode}` と見比べる
- `mention_action=replied`：「スレッドに送る」・「返信しない」などを押した結果。`reply_action`（`send` / `resend` / `delivered` / `discard`）、`ok`（CLI が行った）、`duration_ms`。断られた理由と送れたかは `react_reply`（上）を見る

画面に何も出ない：`started` が無ければ connector が無いか（`doggies connector list --json` の `provides`）、止めてある。案件を開いたまま connector を入れても起動しない（知らせる合図が無い）。案件を開き直すと確かめ直す。`started` があって帯も無いなら、watch の状態が `not_configured`。

#### よくある症状

- **メンションしたのに下書きができない**：`react_round` が無ければ connector が見つけていない（[connector](connector.md)）。`skipped.others` なら `user_id` の値が違う。`react_answer` の `outcome` と `reason` を見る。`route=not_ready` / `unknown` なら、案内の文が下書きになっている
- **同じメンションにもう答えない**：`attempts` が 2 になると `gave_up` として拾わない。直してから試すには、その `answers/` のファイルを消す
