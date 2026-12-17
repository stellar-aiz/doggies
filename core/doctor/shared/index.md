## 個人索引の確認と復旧

案件のルートから `doggies index list` で自分の公開版を確認する。
`databases` が空なら未作成。壊れている場合は失敗を返す。
`check` は公開版を変更せずに整合性を検査する。
`catalog` は用途、`schema [名前]` は表・ビューの定義、
`query "SELECT ..."` は読み取り専用の検索。結果は UTF-8 の JSON。

### 更新例

試験案件に `2_Data/売上.csv` がある場合、次の JSON を
`doggies index apply` の標準入力から渡す。実行用のファイルを案件に置く必要はない。

```json
{
  "expected": "missing",
  "sql": ["CREATE TABLE sales(amount INTEGER)", "INSERT INTO sales VALUES (120)"],
  "catalog": {
    "sales": {
      "description": "売上明細",
      "documentation": "1行が1明細。金額は円。",
      "sources": ["2_Data/売上.csv"]
    }
  }
}
```

次回は確認済みの `version` を `expected` に渡す。
変更した表とビューの用途・使い方・出典を指定する。削除した表は宣言から外す。
資料の版はファイル単位で、タグの ID があれば `object_id` として併記する。
フォルダの ID と各ファイルの版を混同しない。内容の正しさは原資料で確かめる。

### 診断

`.doggies/logs/index/<実行ID>/events.jsonl` の `index_completed` に操作名・返却量・行数、
`index_refused` に操作名と理由がある。失敗時は同じ実行の `summary.json` も確認する。
SQL 本文、入力値、検索結果をログに残さない。

| 理由 | 対処 |
|---|---|
| `host_only` | 犬の隔離環境からの `apply` は入力を読む前に拒否します。検索は目次や原資料に戻り、更新が必要なら利用者が案件の端末で行います。 |
| `missing` | 作成前。原資料と整備手順を確かめる。 |
| `busy`・`version_conflict` | 先の処理が終わってから公開版と手順を読み直し、変更を作り直す。版だけを差し替えない。 |
| `invalid_owner`・`owner_or_format_mismatch` | ログイン名・端末名・版の形式を確認し、衝突の疑いがあれば更新を止める。 |
| `invalid_input`・`invalid_declaration`・`catalog_mismatch`・`unexpected_result` | JSON、1要素1文、更新対象と宣言の一致を確認する。結果を返す SQL は query に分ける。 |
| `unsafe_path`・`source_missing`・`io_error` | 資料の場所、同期、リンク、権限と errno を確認する。 |
| `sql_denied`・`invalid_schema` | 管理表の変更、任意接続、拡張、トリガー、管理表への外部キーを除く。先頭が下線の表名は予約済み。 |
| `not_found`・`SQLITE_ERROR`・`sql_error` | 定義、表名、列名、SQL の構文を確認する。 |
| `SQLITE_INTERRUPT`・`result_limit`・`SQLITE_TOOBIG` | SQL の実行予算は接続あたり約5秒、返却は最大1,000行・1 MiB。条件と列を絞る。 |
| `size_limit`・`database_limit`・`SQLITE_FULL` | 入力と手順は各1 MiB、SQL は1,000文、DB は64 MiB まで。格納範囲を見直す。 |
| `sidecar_present`・`invalid_database`・`integrity_failed`・`SQLITE_CORRUPT` | 同期と書き手の状態を確認する。補助ファイルを勝手に消さず、既存目次と原資料へ戻る。 |
