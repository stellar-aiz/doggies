## 個人索引の確認と復旧

案件のルートから `doggies index list` で公開版を確認する。
`owner` は自分の名前。`databases` は検査に通った版、`unavailable` は取得できなかった対象。
自分の公開版が壊れており読める版がなければ失敗を返す。
`check` は公開版を変更せずに整合性を検査する。
`catalog` は用途、`schema [名前]` は表・ビューの定義、
`query "SELECT ..."` は読み取り専用の検索。結果は UTF-8 の JSON。

### 全件目録

初回整備後は `query "SELECT id, type, path, properties FROM _objects LIMIT 10"` で確認する。
用途別の表との結合も可能。管理表なので用途別の一覧には出ず、通常の SQL では変更できない。
未整備なら表が存在せず、整備済みで対象がなければ結果が空になる。
旧版はこの表を含む DB を `invalid_schema` として拒否する。DB を削除せず、端末の版を揃える。
`invalid_object` はタグの種別・ID・属性を確認する。ID が重複すると
`SQLITE_CONSTRAINT_PRIMARYKEY` で更新が止まる。元の資料を確認するまで ID を付け替えない。

### 原本の照合

`doggies index cite 表名 公開版 案件相対パス 位置` に、検索した表かビューの名前、
`query` が返した `version`、原本と位置（`L2` や `試算!B2`）を渡す。
公開版の識別子と原本のハッシュは別。対象の表が宣言した資料に限り、
原本のハッシュを照合して同じバイト列から読んだ行やセルを `value` に返す。
`2_Data` では原本の前に `TAG.md` を確認する。登録時にフォルダ ID があり、
現在の ID が異なるか取得できない場合も `source_changed` として止める。
表にその行が存在することや、回答の解釈までは保証しない。

例として、議事録の2行目に「初版.xlsx（試算!B2）を使用した。」とある場合は次のように照合する。
`VERSION` は検索結果の公開版に置き換える。データを開く前にフォルダの `TAG.md` を確認する。

```sh
doggies index cite personal_evidence VERSION 1_Communication/Minutes/会議.md L2 \
  --book 2_Data/初版.xlsx --cell '試算!B2'
```

議事録と試算表の両方の版、使用記載、セルを確認できた場合にだけ `amount` を返す。
ファイルだけを確認する場合は `--book` のみ指定する。セル単独の値は採用額の根拠にならない。
試算表の数式は再計算しない。照合できなければ目次や原本に戻り、未確認の範囲を示す。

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
| `undeclared_source`・`source_changed` | 指定した表に出典がないか、公開時の原本と版が異なる。候補を選び直し、古い値を採用しない。 |
| `invalid_location`・`unconfirmed_link` | 原本の行・セル、ファイル名の重複、使用の明記を確認する。ファイル名だけではセルの使用は未確認。 |
| `unsupported_source`・`invalid_source`・`input_limit` | UTF-8 の md・txt・csv か xlsx に限る。破損、大きさ、展開後の容量や行列数を確認する。 |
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

### 検索結果の鮮度

`catalog`・`query`・`schema` の `tables` に表・ビューごとの状態がある。
`checked_at` は案件の観測時刻、`updated_at` はその表の公開時刻。
`pending` は追加・変更を観測した未反映のパスで、1件でもあれば `stale`。
`unconfirmed` は以前の出典で今回の属性を確認できないもの。削除とは断定できない。
未反映がなくても、観測が浅い場合や記録がない旧版は `unknown` になる。
`fresh` は巡回時の属性と一致したという意味で、原本の版は引き続き `cite` で照合する。

巡回の確認と観測の `observation_id` が一致しない場合は `unknown` とし、
次回の実走査を待つ。再走査を省略しても過去の観測で自動更新しない。
自動更新中の `index-recovery.json` は旧手順と版の照合に使う。
中断後は `doggies doberman index --refresh` を試し、手修正がある場合は本人と確認する。

### 横断検索と同名端末の復旧

- 全員の閲覧権限が同じ案件に限る。権限差がある、または不明なら共有公開も検索も止める。
- `catalog`・`schema`・`cite` の `--owner` は一覧の書き手名。横断検索は
  `query --attach 利用者@端末=別名`。別名は英字始まりの英数字と下線で31字まで、
  大小を区別せず `main`・`temp`・重複を拒否する（`invalid_alias`）。
- `attach_limit` は追加4件、`total_size_limit` は本人込み128 MiB の上限。
  各 DB は64 MiB、SQL 実行は5秒、結果は1,000行・1 MiB まで。対象を絞る場合は別検索と明示する。
- `incomplete` なら `databases` の版と各失敗理由、ログの `index_refused` の `causes` を見る。
  `missing` は不在。未同期と削除は断定しない。`io_error` は取得失敗。
  `invalid_database`・`integrity_failed`・`sidecar_present` は同期完了後に再取得し、
  読めなければ書き手が原本から再構築する。他人の DB や付随ファイルを消さない。
- `missing_table` は版と表名を確認。`join_key_required`・`invalid_join_key` は
  SQL を外し、`--join-key a.sales.customer=b.customers.id --sum a.sales.amount` と
  必要な `--group-by` を指定する。合計列は最初の明細表に限る。参照先は毎回新しい表にする。
  SQL と集計指定の併用やキー・合計列の片方だけの指定は `invalid_input`。
  `duplicate_join_key` は参照キーの重複・NULL、`join_mismatch` は欠落・件数不一致。
  集計を保留し、単位・粒度と双方の出典を確認する。他端末との時刻・モード差だけなら鮮度は未確認。
- `writer_conflict` は識別子不一致または旧版。旧端末の更新停止と同期を確認し、
  `index check` の版が本人の引き継ぎ元ならホストの端末で `doggies index claim 版` を実行する。
  `invalid_writer` は端末記録または DB の識別子の異常。バックアップと原本を確認し、
  正常な記録を復元する。端末の `index-device.json` は Windows のローカルアプリデータ、
  それ以外ではホーム直下の `.doggies/config/` に置く。この場所を同期しない。
