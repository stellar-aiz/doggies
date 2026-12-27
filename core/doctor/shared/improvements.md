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

### 未知の候補を探す場合（#561）

`--discover` を明示した場合だけ、隔離した子で `chat-discover` を呼ぶ。
`run_kind=discover` の記録を確認する。通常の4分類との件数比較はできない。

- `discovery_batch` は会話ごとの入力単位。完了した発言に限り、
  60発言または合計24,000文字で区切る。期間や分岐による重複除去も確認する。
- `discovery_completed` の `turns` は完了発言数、`candidates` は案件内の候補数。
  0件でも不便がないとは言えない。`run` が `discovery.json` の親フォルダ名。
- `discovery_failed` の `reason` で、タイムアウト、応答形式、根拠番号、
  1発言の長さや履歴の破損を確認する。`turn_too_long` は1発言が文字数を超過、
  `invalid_reference` は存在しない番号・重複、`empty_field` は空白だけの記述。
  接続先の診断と隔離の記録も参照する。
  失敗した実行では別の接続先に自動で切り替えない。

`improvements-review` はホストの `run_kind=review` を見る。
`discovery_cancelled` は利用者の取消、`discovery_withheld` は対話端末や
提供文の検査による保留。`discovery_review_failed` は実行番号・候補番号、
探索後の履歴変更、同名の提供文や書き込み権限を確認する。
`discovery_approved` は提供文の保存成功。送信の記録ではない。
元の会話、候補の記録や端末出力を外部に転記しない。
