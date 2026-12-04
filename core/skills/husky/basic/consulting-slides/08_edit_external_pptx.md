# 外で作られた PPTX を直す【v5.3】

> このスキル以外で作られた PPTX（ほかの人・ほかのツール・お客さまの資料、別のテンプレートの資料）を、**その資料の書式のまま**直す手順。
> 骨子表（storyline.md）・ラフ（rough/）・ビルドスクリプトが無いことは、直せない理由にならない。**外の資料では PPTX そのものが正**なので、PPTX を直接直す。
> 道具は `pptx_edit.py`（`"${DOGGIES_BIN:-doggies}" tool exec --python <SKILL_DIR>/pptx_edit.py` で使い方が出る）。このスキルのテンプレート・対応表・slide_kit には頼らない。

---

## 0. どの入口か

| 渡された PPTX | 入口 |
|---|---|
| ノートに `[骨子 S{No}]` か `[ラフ]` の札がある、または同じ会話・フォルダに storyline.md・rough/ がある | このスキルで作ったデッキ → ⑥修正（`07_review_with_stickers.md`） |
| 札が無い（外で作られた資料） | **この 08** |
| 自作のデッキに、外の枚が混ざっている | 札のある枚は 07、札の無い枚は 08 の規律で直す |
| 外の資料を材料にして**別の新しい資料**を作る（「この過去の提案書をもとに新しい提案書を」「別の顧客向けに」）、または「Stellar AIz のマスターで作り直して」「このスキルの品質で作り直して」 | 08 ではない。中身を骨子表に起こして新規作成の入口へ（`06_storyline_process.md`「持ち込みの場合」）。作り直しになることを1行で確かめてから進める |

札は `"${DOGGIES_BIN:-doggies}" tool exec --python <SKILL_DIR>/deck_tools.py notes 資料.pptx`（「骨子 S{No}」と出る）か、`pptx_edit.py inspect` のノートの行で見る。

---

## 1. 規律（作成のルールとは逆向き）

1. **その資料の書式が正。** 色・フォント・文字サイズ・行頭記号・揃え・余白は、資料の中の既存の要素から借りる。`03_design_rules.md`・`10_house_rules.md`・Stellar AIz のマスター・役割名の色（`emph` など）は当てはめない。**slide_kit・Deck()・rough.py は使わない**（Stellar AIz のテンプレートを読み込み、その色・フォントで描くため）。
2. **頼まれた所だけ直す。** ただし、**頼まれた直しから計算で決まる数字は、一緒に直す**（ウォーターフォールの後ろの棒の位置と合計、表の合計行・構成比・伸び率、グラフの値ラベル、同じ数字を指す本文の箇所）。対応表に「連動して直した」と書く。**言い分（結論・示唆・評価の言葉）が変わってしまうものは直さず**、@you で聞く。 メッセージ60字・常体・1枚1メッセージ・アイコンなど、作成のルールで勝手に直さない。気づいたことは、報告の最後に「気づいた点（直していない）」として3つまで書く。
3. **言葉はその資料に合わせる。** 敬体の資料なら敬体、「ユーザ」と書く資料なら「ユーザ」。`09_ai_smell_lexicon.md` は、自分が書き足した文にだけ使う。
4. **元のファイルは上書きしない。** 直した資料は Husky が決めた今回の保存先に書き出す（`pe.save` は上書きを止める）。ファイルのプロパティ（作成者・タイトル）も変えない（ステッカーを消すときは `deck_tools.py clear-notes` ではなく `pptx_edit.py clear-notes`）。
5. **直すスクリプトを残す。** `edit_v1.py`・`edit_v2.py` … に、何をどう直したかを書く。外の資料では、これがビルドスクリプトの代わりの記録になる。
6. **数字と事実**：わからない出所を作らない（「出所：要確認」）。数字を足した・変えたら、①同じ枚のタイトル・本文の言い分（「3年で1.5倍」など）、②ほかの枚の同じ数字（合計・内訳・年度）と合っているかを確かめる。食い違いは直さず、報告の「気づいた点」に書く。グラフはネイティブのまま直す（画像にしない）。頼まれていない脚注・出所・単位を勝手に足さない（足す案は「気づいた点」へ）。
7. **新しく描くより、写す。** 箱を足すなら既存の箱を `clone_shape`、スライドを足すなら近い枚を `duplicate_slide`。白紙から描くのは、写せる物が無いときだけ（`box`・`text`。色はテーマの名前か、`inspect` の「よく使われている色」から）。

### 直せないもの（人に伝える）
- **SmartArt の中の文字**：`inspect` に「SmartArt」と出る。PowerPoint で図形に変換してもらうか、同じ見た目を図形で描き直す案を出す（勝手に置き換えない）。
- **埋め込み（Excel のオブジェクト・動画・音声）の中身**：位置と大きさだけ動かせる。
- **.ppt（古い形式）・.key・.odp・PDF**：PowerPoint で .pptx に保存し直してもらう。パスワード付きも開けない。
- **アニメーション**：図形を消す・複製すると、その図形のアニメーションの設定が外れることがある。アニメーションのある枚を直したら報告に書く。
- **リンクされたグラフ（外部の Excel を参照）**：値は差し替えられるが、リンク元の Excel は直らない。報告に書く。

---

## 2. 手順

1. **受け取る**：渡されたファイルを作業フォルダにコピーし、元はそのまま残す。
2. **見る**
   ```bash
   "${DOGGIES_BIN:-doggies}" tool exec --python <SKILL_DIR>/pptx_edit.py inspect 元.pptx --brief          # 1枚1行の目次（枚数が多い資料はまずこれ）
   "${DOGGIES_BIN:-doggies}" tool exec --python <SKILL_DIR>/pptx_edit.py inspect 元.pptx --slides 3,5     # 直す枚の中身（[id]・位置・文字・表・グラフの値・資料の書式）
   "${DOGGIES_BIN:-doggies}" tool exec --python <SKILL_DIR>/deck_tools.py render 元.pptx before            # 画像にして Read する（グラフ・フォントは近似）
   "${DOGGIES_BIN:-doggies}" tool exec --python <SKILL_DIR>/deck_tools.py notes 元.pptx                    # @doggies ステッカーがあれば一覧
   ```
3. **指示を対象に割り当てる**：1つの指示を「どの枚のどの図形（[id]）をどう変えるか」の1行にする。
   - 次のものは直さずに確かめる：対象がはっきりしない／頼まれた範囲を超える／資料の書式と食い違う。ステッカーで返してもらう運用、または「任せる」と言われているときは、`pe.question()` で @you を残して先に進む。
   - 了承が要るのは、**頼まれていない中身を Claude が足すとき**（新しい図・構成の変更・文言の書き起こし）だけ。先に1〜3行の方針を見せる。「この枚を複製して」「表に行を足して」のように、やることが指示に書いてあるものは、そのまま進めてよい。
   - **指示どうしの順番**：同じ枚に「足す」と「複製する」があれば、足してから複製する（複製した枚にも反映される）。消す・並べ替えは最後に、後ろの番号から。
   - 「案2を作る」のように中身が決まっていない指示は、写しを作ったうえで、何を変えるかを @you で聞く（中身を作り込まない）。
   - **「最後まで任せる」と言われたら**：質問のために止まらず、判断が要るものは @you を残して最後まで直し、報告の「確認待ち」にまとめる（新規作成の「①ストーリーの確認だけは取る」は当てはまらない）。
   - **番号のずれ**：消す・並べ替え・複製で番号がずれるので、直す前に `s6 = pe.slide(prs, 6)` のように枚を控え、`pe.delete_slide(prs, s6)`・`pe.move_slide(prs, s7, s2)`（s2 のすぐ後ろへ）のように控えた枚で指す。順番は「中身を直す → 複製 → 消す → 並べ替え」。
4. **直す**：`edit_v1.py` に `pptx_edit` で書いて流す（下の早見表）。
   ```python
   import sys; sys.path.insert(0, "<このスキルのフォルダ>")
   import pptx_edit as pe
   prs = pe.load("元.pptx")
   s = pe.slide(prs, 3)
   pe.replace_text(s, "120", "125")
   pe.save(prs, "v1/outputs/元.pptx")
   ```
5. **確かめる**（最大3周）
   ```bash
   "${DOGGIES_BIN:-doggies}" tool exec --python <SKILL_DIR>/pptx_edit.py lint v1/outputs/元.pptx --before 元.pptx      # 直した所だけを見る。資料に無かった色・フォント、あふれ、はみ出し、表記ゆれ、文体
   "${DOGGIES_BIN:-doggies}" tool exec --python <SKILL_DIR>/pptx_edit.py compare 元.pptx v1/outputs/元.pptx cmp        # 変わった枚・足した枚だけを左右に並べる（赤枠＝変わった範囲）
   ```
   `cmp/cmp_NN.jpg` を1枚ずつ Read して、①頼まれた所が直っているか、②**頼まれていない所が変わっていないか**（赤枠が広すぎないか）、③はみ出し・重なり・折り返しを見る。「変わっていない枚」の数も報告に使う。lint の「値を直した → タイトルと合っているか」の INFO は、§1 の 6 のとおりに確かめる。
   - **画像は近似**：①テーマの書式（`p:style` の fontRef・fillRef）で決まる文字・塗りの色は描かれないことがある（紺の箱の白文字が黒く見えるなど）、②グラフは matplotlib の近似で色はテーマどおりでない、③フォントは同梱フォントに置き換え。**元の画像（BEFORE）でも同じに見えるものは描画の違いなので直さない。** BEFORE と AFTER で違うところだけを見る。
   - 言い切り（「最大」「唯一」など）を書き足したときは `"${DOGGIES_BIN:-doggies}" tool exec --python <SKILL_DIR>/deck_tools.py claims v1/outputs/元.pptx` の表を報告に添える。
6. **ステッカーを消す**：`"${DOGGIES_BIN:-doggies}" tool exec --python <SKILL_DIR>/pptx_edit.py clear-notes v1/outputs/元.pptx <次の保存先>` の保存先を同じ場所にすると上書きになるので、Husky が決めた今回の保存先に出すか、`edit_v1.py` の最後で `@doggies` の図形を `pe.delete_shape` で消してから保存する。
7. **報告する**（作成の段階の表示「⓪〜⑤」や storyline.md・rough/ の場所は出さない）：
   - 対応表：
     ```
     | スライド | 指示 | 対応 | 状態 |
     |---|---|---|---|
     | 3 | 表に東北を追加 | 九州の行の書式で末尾に追加 | 済 |
     | 6 | 案2を作る | 5枚目を複製し、タイトルを変更。中身は @you で確認 | 確認待ち |
     ```
   - 変えた枚・足した枚・消した枚・並べ替え（`compare` の出力）と、比較画像
   - 確認待ち（@you・質問）、直せなかったもの（上の「直せないもの」）
   - 気づいた点（直していない。3つまで）
   - 出したファイル名

### 直し方の早見表（`import pptx_edit as pe`）

| やりたいこと | 使うもの | 注意 |
|---|---|---|
| 図形を探す | `pe.find(s, "文字", kind="table")` / `pe.find(s, 12)` | 数字は `inspect` の [id]。当たりが複数なら候補を出して止まる。ステッカーは探さない |
| 文言を一部変える | `pe.replace_text(対象, 旧, 新)` | 対象は prs・slide・shape。太字の切れ目をまたいでも周りの書式は残る。`notes=True` でノートも |
| 枠の文を書き換える | `pe.set_text(shp, "文")` / `pe.set_text(shp, ["親", (1, "子"), "親"])` | 段落・最初の文字の書式を引き継ぐ。1段落の中で混ざった書式は1つになる（一部だけなら replace_text） |
| 同じ形の箱をもう1つ | `pe.clone_shape(shp, dx=2.5)` → `pe.set_text` | グループの中の図形なら同じグループに入り、グループの枠も広がる（縮尺のあるグループでも見た目どおり）。別の枚に置くなら `slide=`。画像・グラフも写せる |
| 新しい図形・文字 | `pe.box(s, x, y, w, h, "文", fill="accent1", color="lt1", size=14)` / `pe.text(…)` | 色はテーマの名前（accent1〜6・dk1・lt1・dk2・lt2・tx1・bg1）か、`inspect` の「よく使われている色」。フォントは指定しない。大きさは `inspect` の文字サイズの多い順から |
| 図形を動かす・消す | `pe.move_shape(shp, x=…, w=…)` / `pe.delete_shape(shp)` | 単位はインチ |
| スライドを足す | `pe.duplicate_slide(prs, 5, to=6)` → 中身を直す | 近い枚を複製する。グラフは別物として複製される（元の枚には響かない）。セクションも引き継ぐ。ステッカーは写さない |
| 消す・並べ替え・非表示 | `pe.delete_slide(prs, s6)` / `pe.move_slide(prs, s7, s2)` / `pe.set_hidden` | 番号（1から）か、先に控えた枚で指す。控えた枚で指せば番号のずれを気にしなくてよい。今の番号は `pe.slide_no(prs, s7)` |
| 表 | `pe.table_cell(shp, r, c, "文")` / `table_add_row(shp, copy_from=-1, texts=[…])` / `table_del_row` / `table_add_col` / `table_del_col` | r・c は0から。行・列を足すと表の枠も伸びる（下の図形と重ならないか compare で見る）。結合セルの行・列は止まる |
| グラフの値 | `pe.chart_data(shp)` → `pe.chart_update(shp, categories=[…], series={"売上": […]})` | 系列の色・ラベルは順番で引き継ぐ。足した系列はテーマの次の色。散布図は対象外。ウォーターフォール（積み上げで作ったもの）は、見えない土台の系列（base など）と合計も計算し直す |
| グラフの中の手書きの文字 | `pe.chart_labels(shp)` → `pe.chart_set_label(shp, "+140", "+40")`、まとめて置換は `pe.replace_text(…, charts=True)` | 値と連動しない固定のデータラベル・タイトル。`chart_update` が見つけると WARN を出すので、値を変えたら必ず直す |
| 画像の差し替え | `pe.replace_picture(shp, "new.png", fit="contain")` | contain＝枠に収める／cover＝枠いっぱいでトリミング／stretch＝伸ばす |
| ノート | `pe.notes(prs, 3)` / `pe.notes(prs, 3, "新しいノート")` | |
| 人に確かめる | `pe.question(s, "…ですか？", near=shp)` | @you ステッカー。lint は INFO で残っていることを知らせる |
| 上で足りないとき | python-pptx を直接使う | 最後の手段。`pe.save` が保存前に関係の切れ・ID の重複を確かめる（`"${DOGGIES_BIN:-doggies}" tool exec --python <SKILL_DIR>/pptx_edit.py check 資料.pptx` でも） |

---

## 3. 続けて直すとき

- **同じ会話の中で次の指示が来たら**：`edit_v1.py` に足して、元のファイルから流し直す（`edit_v1.py` が直しの全体の記録になる）。
- **人が PowerPoint で手直しした版が届いたら**：それを新しい元にして `edit_v2.py` を始める。前のスクリプトを流し直さない（人の手直しが消える）。
- 同じ種類の指摘が続いたら（「この会社の資料は表の見出しを太字にしない」など）、`10_house_rules.md` ではなく、その資料用のメモとして報告に添える（外の資料の作法は、このスキルのルールにしない）。

## 4. このスキルの中で、外の資料に使うもの・使わないもの

| 使う | 使わない |
|---|---|
| `pptx_edit.py`（全部）、`deck_tools.py` の `render`・`notes`・`claims`、`09_ai_smell_lexicon.md`（足した文だけ）。この 08 だけで手順が閉じるので、04・07 は読まなくてよい | `slide_kit.py`・`Deck()`・`rough.py`・storyline.md・`deck_tools.py lint`（`--external` なし）・`clear-notes`・`adopt`・`03`・`10`・`02` の見本帳 |
