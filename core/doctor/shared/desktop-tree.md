## Desktop プロジェクトツリーの読み込み（#1656）

利用者が提供した desktop applog の `project_file ... entry=desktop_tree` を読む。confined なこの stage から project 外のログを直接取得しない。記録は語と数だけで、案件名・パス・ファイル名・エラー本文は載せない。右ペインは初回にルートだけを列挙し、フォルダを開いたときにその直下を列挙する。検索と「すべて開く」は `doggies list-tree` で全体を列挙する。

- `action=list` は Rust がフォルダ 1 つの直下を列挙した記録で、`elapsed_ms` は列挙だけにかかった時間。`depth` はルートからの段数（ルートは 0）、`entries` は返した件数（打ち切らず全件）、`links_skipped` は実体が project の外にあるリンク（symlink・ジャンクション）か壊れたリンクを返さなかった件数。`outcome=failed` の `kind`: `missing`（project かフォルダが無い）/ `not_directory`（ファイルを開こうとした）/ `outside_project`（実体が project の外）/ `path`（`..` などの不正な相対パス）/ `read`（OS の読み取り失敗。OneDrive の未取得や権限）。
- `action=render` は画面の記録で、`elapsed_ms` は案件を選んでからルートの行が画面に出るまでの時間。`outcome=ready` の `entries` はルートの件数、`failed` の `kind` は上の語（`ipc` は Rust との通信の失敗）、`stale` は表示前に別の案件へ切り替えた。`render` が `list`（`depth=0`）より大きく長ければ、待ちは列挙ではなく画面側か IPC にある。`list` が長ければ同期フォルダの列挙が遅い（OneDrive の同期中など）。
- `action=full_list` は検索か「すべて開く」の全体の列挙（`doggies list-tree` の起動から結果まで）。`entries` は全体の件数。`failed`（`kind=cli`）は CLI が結果を出さずに終わった。同じ時刻の `[list-tree]` の行が CLI の stderr で、画面の失敗表示にも末尾の 5 行が出る。`stale` は結果が届く前に別の案件へ切り替えた。
- 15 秒を超えた読み込みは画面が経過時間を出すだけで打ち切らない。`list` / `full_list` の記録が無いまま時間が経っていれば、列挙がまだ終わっていない。
