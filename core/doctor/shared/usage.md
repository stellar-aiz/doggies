## 案件の利用実績（#551）

まず端末の RunLog で `stage=usage` を確認する。案件選択は
`desktop` の `project-open`、会話・会議・一括整備はその犬の実行記録に残る。

- `usage_recorded` は案件の `.doggies/usage/{端末ID}/{YYYY-MM-DD}.jsonl`
  への追記成功。端末 ID は会話の作成元と共通で、集計用の別名とは別に扱う。
- `usage_write_failed` は記録できなかった操作。業務は続行する。
  `reason` が ValueError なら集計名・端末 ID の有無や形式を確認する。
  SessionBusy なら同じ書き手の操作が重なっている。SessionLockError や
  OSError なら [ロックの記録](session-lock.md)、権限とリンクを確認する。
- `usage_read_failed` は読み取れない書き手や日別ファイル。途中で切れた行や
  未知の形式は、その行以降を集計しない。同期の完了や書き手の版を確認する。
- `usage_cleanup` の `files` は全書き手の期限切れ日別ファイル数。
  `delete` が真なら削除件数。書き込み中・破損・アクセス拒否は
  `usage_cleanup_skipped` の `reason` で確認する。直近20件の保護はない。
  同じ端末で書き込みと削除を排他し、他の端末とは日付と書き手で分離する。

## 何を数えるか

各行は識別子 `id`、時差を含む日時 `at`、集計名 `alias`、犬 `dog`、
操作 `feature`、手動・自動 `mode`、状態 `outcome`、成果の種類 `artifact`、
`plugin`、`skill` のみ。該当しない成果・プラグイン・スキルは空文字。

| 操作 | 記録の境界 |
|---|---|
| `project_open` | デスクトップで登録案件の選択が変わった。未選択・同じ案件での犬の切替は除外 |
| `maintenance` | Doberman が一括整備を開始。手動は `manual`、自動は `automatic`。子処理・無人の整理提案を重複計上しない |
| `chat` | 会話の1ターンを開始、または会議中の質問を受理 |
| `record` | Shepherd が録音の準備を終えて会議を開始 |
| `create` | Husky が利用可能なスキルを明示した依頼を受理、または Shepherd が議事録の再作成を開始 |
| `result` | 議事録作成の結果を親が確認。`artifact=minutes`、成功は `completed`、失敗は `failed` |

開始の記録（`started`）だけでは成果物の完成を判断できない。
スキルの自動選択や、回答中のファイル名からの成果物の推定は行わない。

## 観測者による案件内の集計

`usage-report` は端末の `usage` の `report` に記録する。
`usage_report_completed` の `people` と `examples` は集計名と事例の数。
不足があれば同じ実行の `usage_read_failed`、対象期間と同期状況を確認する。
`usage_report_failed` は履歴の破損や末尾の未確定、端末の
`~/.doggies/usage-reports/` の権限や同時実行を確認する。
会話の同期や別の集計が完了してから再試行する。集計記録の削除は過去分を失う。
