[![CI](https://github.com/stellar-aiz/doggies/actions/workflows/ci.yml/badge.svg)](https://github.com/stellar-aiz/doggies/actions/workflows/ci.yml)

# Doggies — Hypothesis-Driven Consulting Multi-Agent System

Stellar AIZ の戦略コンサルタント向けマルチエージェント AI フレームワーク。shepherd（会議支援）/ husky（作業支援）/ doberman（計画・実績管理）の 3 匹が、プロジェクトの立ち上げから最終成果物までを支援する。

- **Desktop App**（利用者向け）: [docs/desktop-app.md](docs/desktop-app.md)
- **CLI**（開発者向け）: 以下

## 前提条件

- Python 3.12+、[uv](https://docs.astral.sh/uv/)、[Claude Code CLI](https://docs.anthropic.com/en/docs/claude-code)
- macOS 14.2+: [docs/macos_development_setup.md](docs/macos_development_setup.md)
- Windows 11 x64: [docs/windows_development_setup.md](docs/windows_development_setup.md)

## インストール

```sh
git clone https://github.com/stellar-aiz/doggies.git && cd doggies
make install            # macOS
make install-windows    # Windows
```

## 使い方

```sh
doggies project init                        # cwd をプロジェクトにする
doggies shepherd listen                     # 会議を録音し、議事録を作る
doggies husky chat /path/to/project         # 作業を頼む
doggies doberman chat /path/to/project      # 計画・実績を管理する
doggies doberman patrol /path/to/project    # 議事録・データ・作業を整備する
doggies doctor shepherd                     # うまく動かないとき
```

詳細は各 `--help`。設定は [docs/cli-settings.md](docs/cli-settings.md)。

### 案件内で共有する利用実績

デスクトップで案件を開いたとき、会話を送ったとき、録音や整備を始めたときに、
その案件の `.doggies/usage/` に日時・集計名・犬・操作・手動か自動かを記録します。
集計名には利用許諾の別名を使い、未設定の場合は「OS 利用者名@端末名」を使います。
同じ別名の端末も別々のファイルに書きます。案件を読める人がこの記録を読めます。

Husky で明示した利用可能なスキルはプラグイン名とスキル名を記録します。
Shepherd では議事録作成の成否も残します。依頼・回答・ファイル名・URL・エラー詳細は
利用実績に含めません。記録できなくても作業は続きます。
Doberman の自動整備で、旧端末の分を含め、最後の記録から30日経った日別ファイルを
整理します。自動整備を停止している間は残ります。

### 案件内の利用状況と活用事例を確認する

観測者の端末で次を実行します。現地時間で両端の日を含みます。

```sh
doggies usage-report --dir /path/to/project --from 2026-12-01 --to 2026-12-31
```

集計名ごとに、案件を開いた日と回数、能動操作、継続、利用の内訳、確認できた成果を表示します。
自動整備は能動操作に含めません。利用週数は月曜始まりで、間隔は利用日の差です。
記録のない期間は未観測です。一部だけ同期された日もあり、全員の利用率は算出できません。

比較したい期間ごとに実行します。30日以内に取得しておくと、共有元の整理後も
同じ端末で再集計できます。観測した日と内訳は実績 ID ごとに端末の
`~/.doggies/usage-reports/` に残ります。案件移動や端末交換では引き継ぎません。
事例は案件の完了した会話から毎回取得します。分岐で複製された同じ時刻・内容・結果の
発言は犬ごとに一度だけ数えます。別々の同一発言も一致すれば一つになります。
**出力は会話の抜粋を含むため案件内限定です。** 元の依頼・応答を確認してから応用してください。

### 会話から改善候補を抽出する

#### 未知の改善要件を探す

案件の観測者が、対象期間の Husky と Doberman の会話から、利用者が手直しした
作業や不便を探せます。あらかじめ改善対象を列挙する必要はありません。

**この操作は依頼文と応答を言語モデルの接続先に渡します。**
案件の会話を扱うことが許可された接続先を確認してから実行してください。
次は Codex を使う例です。接続先を省略すると案件・組織・個人の設定に従います。

```sh
doggies improvements --discover --backend codex --dir /path/to/project --from 2026-12-01 --to 2026-12-31
```

- 完了した発言を会話ごとに分析します。分岐で複製した同じ発言を除きます。
  期間の両端を含み、観測者の端末の日付を使います。
- 一度に最大60発言、依頼と応答の合計で最大24,000文字を扱います。
  長い会話は分割するため、境目をまたぐ手直しを見落とすことがあります。
  1発言だけで上限を超える場合は中止します。
- 案件の `.doggies/improvements/実行番号/discovery.json` に候補を保存します。
  `candidates` の各項目に対象機能、観測事実、原因の仮説、期待動作、改善案、
  根拠の発言番号が入ります。推測や案件固有の情報が含まれ得るため案件内限定です。
  実行に失敗した場合は候補なしと区別し、部分的な結果を提供用に使いません。

次のコマンドで実行番号と確認したい候補の番号（先頭は1）を指定します。
この操作はモデルを呼びません。端末の画面に元の会話が表示されます。

```sh
doggies improvements-review --dir /path/to/project --run 実行番号 --candidate 1
```

根拠を確認し、提供先に出せる内容かを判断してください。承認した候補だけを
同じフォルダの `share-1.md` などに新規保存します。自動で送信しません。
参照した履歴の変更、原文の長い一致、英数字やパス等の混入を検出すると停止します。
機械検査は日本語の固有名詞や文脈からの特定を完全には防げません。
判断できない場合は承認せず、案件内に留めてください。

#### 既知の4分類をモデルに送らず照合する

案件の観測者が次のコマンドで保存済みの会話を調べます。
期間は観測者の端末での現地日で、開始日と終了日を含みます。
定期的に調べる場合は、既存のタスクスケジューラなどから
対象期間を指定して同じコマンドを実行してください。

```sh
doggies improvements --dir /path/to/project --from 2026-12-01 --to 2026-12-31
```

実行ごとに案件の `.doggies/improvements/` に新しいフォルダを作ります。
同じ期間の複数の結果はそれぞれ独立した集計です。合算しないでください。

- `evidence.json` は案件内で根拠を照合するための記録です。会話と発言の鍵が
  含まれるため、案件外には出さないでください。`observations` の各分類について
  `evidence` から対象の会話と発言をたどれます。`released` が偽の分類は保留です。
- `share.md` は提供候補がある場合だけ作ります。提供前に根拠と照合し、
  共有が認められた内容だけを渡してください。自動送信はありません。
  本文、案件名、日時、件数、識別子は転記せず、定型文だけを使います。

Husky と Doberman の会話のうち、完了した発言で同じ種類の依頼や不便の申告が
同一会話内で 2 回以上あった場合に限り提供候補にします。停止・失敗は
`incomplete` に数え、原因を推測しません。元の会話と分岐先で犬・時刻・結果・
依頼・応答が同じ行は、会話の鍵の順で最初の 1 件にまとめます。
同時刻の同内容の別発言や、分岐前後にまたがる反復は見落とすことがあります。

検出対象はスライドの配置、グラフの表記、プラグインの読み込み、過去の会話の
再開です。利用者の依頼文の語句で判定し、会話内で直近に明示された機能を
引き継ぎます。対象が複数なら保留します。スキル名は改善先の候補です。
実際に使ったスキルやプラグインの特定、障害の断定はできません。
引用、別の資料への修正依頼、話題の転換でも誤検出し得ます。
根拠の強さは同じ種類の反復が確認できた会話の広がりを示し、
原因の確からしさや影響を受けた人数を示すものではありません。

### 個人索引を作る

案件のルートで、調べたいことと、AI に渡してよい原本を指定します。
Doberman が用途に合わせて、1行の意味、列、キー、ビューの条件、出典を提案します。
表やビューごとに原本のパスと版を記録します。各行から原本のどこをたどるかは、
提案の列と整備手順で確認してください。

たとえば、試算表に金額が載っていても、会議でその金額を採用したとは限りません。
議事録の該当箇所と試算表のセルをそれぞれ `doggies index cite` で照合し、
前後の文脈や後日の訂正を確認してから、採用の有無を判断します。

既存の用途と、巡回で見つかった索引の候補は `doggies doberman index` で確認できます。
自動整備では、この案件の直近90日の Husky への依頼を対象にします。
会話ごとの最新を優先して最大80件（各冒頭500文字）を調べ、別々の3会話以上で
役立つ用途を最大3件示します。本人の依頼に限定しません。
読めたカタログから複数の表の組み合わせも案内します。実際の結合や原本は未確認です。

既存表の案内は番号なしで表示し、回答を待たずに次の探索へ進みます。
新設候補から構築するときは、目的を省いて `doggies doberman index --source 原本` とし、
番号を選び、必要なら用途を修正します。構築前に従来通り定義と根拠を確認できます。
0で保留、見送りは個人・用途単位です。同じ会話で扱った別の用途は引き続き提案します。同じ用途は見送り後に新たな3会話が揃うまで再提案しません。
候補と採否は案件内の `.doggies/doberman/index-candidates/` に書き手別に保存します。
同じ案件の参加者が読めるため、共有範囲を事前に確認してください。

```sh
doggies doberman index "承認時の試算を調べたい" --source 1_Communication/Minutes/会議.md --source 2_Data/旧版.xlsx
doggies index catalog
doggies index schema
doggies index query "SELECT * FROM decisions LIMIT 10"
doggies doberman index --rebuild
```

手動で整備するのは1用途です。UTF-8 の md・txt・csv と xlsx の保存済みの値を扱います。
1回の抽出は資料32件・合計8 MiB、抽出入力は180,000バイトまでです。
`--rebuild` は個人の `MAINTENANCE.md` の宣言と同じ版の原本から読み直します。
表名は採用した提案に合わせてください。上の例では decisions です。
Doberman が表・ビュー・索引と投入内容を提案し、確認後にホストが公開します。
手順書末尾の追記も再抽出に渡します。確実に守る訂正は次のように
一つの SQL ブロックに一文ずつ記し、再構築して確認してください。
検査結果が 1 の一行一列にならない場合は公開を止めます。

```sql
SELECT count(*) = 1 FROM decisions WHERE id = 7 AND status = '延期'
```

別の用途を採用すると更新手順が切り替わります。旧形式の専用更新・復元は終了しました。
以前の表は query で参照できます。別名で提案し、既存の手順は末尾に残します。
旧索引の値は原本で確認してください。議事録とセルの照合はそれぞれ
`doggies index cite 表 公開版 パス 位置` を使います。
未反映の表示や失敗があれば
`doggies doctor doberman` で確認してください。

#### 巡回に合わせて更新する

上の作成例に `--scope 1_Communication/Minutes --scope 2_Data` を加え、
範囲と抽出条件を確認して採用すると、各フォルダ配下で指定原本と同じ拡張子の
新規資料・訂正も対象になります。関連表を含む用途全体を再抽出し、公開時に版を照合します。
全件が抽出上限を超える場合は公開を保留します。範囲を絞って再提案してください。
指定のない手順は引き続き手動です。

案件を開いたときに、保存済みの巡回結果と本人の公開版を比較します。
検索結果の `tables` で表ごとに観測時刻、更新時刻、未反映の資料を確認できます。
`fresh` でも観測後の変更は分かりません。回答には原本を照合してください。
公開に失敗したら `doggies doberman index --refresh` で再試行できます。
自動更新が手順書の置換直後に中断した場合、再試行時に旧 DB と手順書を照合し、
中断後の手修正がなければ旧手順に戻してから更新します。
手修正や移動先、旧版を確認できない場合は自動更新を止めます。
削除や範囲変更は対象を再指定し、提案を確認して採用してください。

#### 同じ案件の索引を横断する

原資料・索引・手順書を参加者全員が同じ範囲で閲覧できることを、共有前に確認してください。
権限が異なる場合や不明な場合は、共有場所への公開・横断利用を見合わせます。
doggies は同期サービス上の閲覧権限を確認しません。権限変更後も公開済みの値は残ります。

自分の索引がない人も参加できます。以下は売上明細と顧客表を照合する例です。
表名・列名・単位・粒度は実際のカタログと定義に合わせてください。

```sh
doggies index list
doggies index catalog --owner sales@one
doggies index schema customers --owner customers@two
doggies index query --attach sales@one=a --attach customers@two=b \
  --join-key a.sales.customer=b.customers.id \
  --sum a.sales.amount --group-by b.customers.id --group-by b.customers.name
```

`main` は本人です。通常の検索には SQL を指定します。横断合計では SQL を渡さず、
`--join-key 明細側=参照側` と `--sum 明細の列` を指定します。
`--group-by` は複数指定でき、省略すると全明細の合計を返します。
同名の顧客を区別するには顧客 ID も指定してください。
複数の参照表を使う場合は、結合済みの表から新しい表へ順にキーを指定します。
各結合で参照キーの重複・欠落と明細件数の変化を検査し、同じ条件で集計します。
単位の一致は保証しません。異なる解釈を合算せず、双方の原本を確認します。
`databases` の書き手と版を使い、`doggies index cite 表 版 パス 位置 --owner 書き手`
で照合します。同期先で同時に切り替わった保証はありません。

更新は各自の端末だけで行います。従来の DB や同名の新端末では、まず旧端末の更新を
止め、同期を完了し、自分の公開版を確認します。`doggies index claim 版` で引き継ぎを
承認してから更新してください。識別子は本人認証には使えません。同名端末での同期前の
同時初回作成や、外部からの直接変更は防げません。端末名が重複しないようにしてください。

## 開発

開発ルールと憲章は [AGENTS.md](AGENTS.md)。lint は `make lint`（push 前に hook が実行）、テストは CI。依存の更新は `make update-deps PKG=<名前>==<版>`（手順の決まりは `Makefile` のコメント）。

## リリース

1. `chore/release-vX.Y.Z` ブランチで `make release VERSION=X.Y.Z` し、PR を **Create a merge commit** でマージする
2. マージ後の main HEAD に `vX.Y.Z` の annotated tag を打って push する
3. [`desktop-release.yml`](.github/workflows/desktop-release.yml) が作る Draft Release にノートを書いて配布する
