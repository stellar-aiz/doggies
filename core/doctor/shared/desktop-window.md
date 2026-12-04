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
