## Desktop ウィンドウ消失（#2414）

`doggies doctor env --json` の host 診断 `desktop_lifecycle` は保持された applog 全世代を読む。
ユーザーから提供された診断があれば RunLog の session 時刻・stop センチネル・signal と照合する。
confined なこの stage から project 外の applog / OS log を直接読まない。未提供なら情報不足とし、
利用者に host 側の `doggies doctor env` の実行を案内する。

- `instance` は起動単位の identity。PID 単独で同一プロセスと見なさない。
- `normal_exit_recorded` は native Exit の記録。`recorded_panic` は許可した型・ソース位置だけ。
  renderer error は JS 側の障害記録であり、native window 消失の証明ではない。
- `parent_confirmed_signal` は **role=native** を直接 wait した親の結果。Tauri/Vite/launcher の
  code/signal、Shepherd の child close、settings の destroy を Desktop 全体の終了と混同しない。
- `parent_confirmed_exit`（#2880）は、親が native を直接 wait して終了コードを受け取ったが、native 自身の Exit の
  記録は無い。Windows には signal が無いので、外から止められても終了コードになる（観測側が止めたときは 1、
  `taskkill` 等の外部からの強制終了は呼んだ側が決めたコード）。同じ instance に `controller_lost`（`controller_lost=true`）
  があれば、watcher の再ビルド等で runner が消え、観測側が native を止めた。無ければ native が自分で、または外部から
  終わった。Windows の開発起動（`make desktop-dev` → `scripts/desktop-windows.ps1`）も #2880 以降はこの観測を通る。
  それ以前の Windows の開発起動には外側の記録が無く、`exit_record_missing_or_running` は情報不足のまま。
- `watcher_restart` は外側が観測した再ビルド。`controller_lost` 単独では watcher を断定しない。
  launcher identity と時刻を照合する。報告時間帯の外の再起動を原因にしない。
- `exit_record_missing_or_running` / `insufficient_history` は情報不足。SIGKILL・電源断・rotation・
  まだ稼働中等を区別できず、OOM や正常終了と断定しない。必要なら利用者が取得した OS 診断と照合する。
- `listen_stop` / `listen_kill` の `reason` は呼出経路名。`end_button` / `stop_and_start` / `force_button`
  は UI コールサイトを示すだけで、本人が意図して操作した証拠とは扱わない。
- `regenerate_requested`（#2931）は「議事録化を実行」が押された記録（押せる画面要素は今 1 つなので要素名は
  持たない）。`session` が対象の録音。続く `shepherd_backend`（`operation=shepherd_regenerate_minutes`）が
  CLI の起動で、`regenerate_requested` 無しに `shepherd_backend` だけがあれば画面のボタン以外から起動した
  （古い desktop か、別の経路）。逆に `regenerate_requested` が無いことは「押していない」の証明にならない
  （renderer の記録は書き込み失敗を握り潰す）。押したあとの実行結果は project 側の run を読む。

## 犬のタブ切替えの所要時間（Issue #213）

「タブの切替えが重い」と言われたら、`desktop_lifecycle` の `agent_tab` と、通常出力の
`agent tab` 行（JSON は `desktop_lifecycle.agent_tab`）を読む。

- 1 行が 1 回の切替え。`from` / `to` は切替え元・先の犬（`meeting` / `work` / `dev` / `plan`）、
  `duration_ms` はタブ操作の受付から、切替え先を画面に反映した後の最初の描画直前までの ms。
  **描画時間の近似値**で、描き終わった時刻の保証ではない。裏で動く CLI の完了は含まない。
- 記録しないもの: 初回表示・再表示・同じタブの再選択・タブ操作以外の表示の変化（案件の切替えで
  犬が表示対象から外れた等）。計測中に別のタブが押された、画面が非表示になった、破棄された計測も
  捨てる。記録が無いことは「切り替えていない」の証明にならない（記録の失敗は握り潰す）。
- 集計は保持中の全世代・全インスタンスが対象。`from`・`to`・`duration_ms` が揃い `from != to` の
  記録だけを数え、`measured`（計測件数）・`slow`（`threshold_ms`=300 を**超えた**件数。300 ちょうどは
  含めない）・`max_ms`（最大）を出す。欠けた行も残った項目は個別の行で読める。
- 通常出力の読み分け: `計測 N 件 / 300ms 超 K 件 / 最大 M ms` は遅い切替えあり、
  `遅い切替えなし（…）` は計測したが 300ms 超が無い、`計測記録なし` は検査できたが有効な記録が 0 件
  （古い desktop か、まだ切り替えていない）。`lifecycle 未検査` はログ自体を読めていない。
- 遅い切替えがあれば、その行の時刻の前後に裏の処理が動いていないかを、同じ applog の
  `[doberman-context-status]`（Doberman の字数・返事待ちの照会。旧版は `[doberman-overview]`。#237 より前は `[doberman-sniff]` の数え直し。読み方は `doggies doctor doberman`）と時刻で並べて
  人が照合する。自動では突き合わせず、同時刻であることを因果の証明とは扱わない。
