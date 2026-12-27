## 会話からの改善候補の抽出

観測者が `doggies improvements --dir 案件 --from 開始日 --to 終了日` を実行する。
RunLog は `dog=improvements`、`run_kind=extract`。日付は観測者の現地日で両端を含む。

- `improvements_completed` の `start`・`end` と `turns`（複製を除いた発言数）を確認する。
  `incomplete` は停止・失敗で分類に使わない。`released` は提供候補の分類数、
  `withheld` は反復が不足した分類や未対応分類の数。提供候補がなければ
  `share.md` は作らない。未検出でも問題がなかったとは限らない。
- 案件内の根拠は `destination` 配下の `evidence.json`。会話の鍵・発言の鍵を
  案件内で照合する。分岐の複製は保存時刻・依頼・応答・結果が同じなら同じ犬で
  最初の会話にだけ残る。履歴・根拠ファイル・診断ログを外部に提供しない。
- `improvements_refused` の `reason` が `history_tail_incomplete` なら書き込み中や
  中断の断片、`history_unreadable` なら壊れた履歴を確認する。同期や書き込みが終わってから
  再実行する。入出力エラーは `errno` と案件フォルダのリンク・権限・空き容量を確認する。
  失敗した実行の途中ファイルは提供に使わない。
