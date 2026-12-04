# Claude コンサル型スライド・キット（Stellar AIz マスター版）

> このフォルダのテンプレート・見本帳・作例は、Stellar AIz のスライドマスターに合わせてある（`10_house_rules.md` §0）。マスターが更新されたら `sh brand/rebuild_stellar.sh 新しいマスターのPPTX` で作り直す。

Claude に「戦略コンサル品質」のスライドを作らせるための一式です。
新人コンサルタントに渡すのと同じ **4つの仕組み** に、v2 で **5つ目の仕組み（第三者の目で読む検品）** を足し、Claude が読める形にしています。
v3 で、テンプレート（値）・プロファイル（対応表）・ルール（判断）の3層に分け、**会社ごとにテンプレートを差し替えるだけで使える**ようにしました。
v5 で、人のレビューを **① ストーリー（メッセージの縦読み）→ ② ロジック（1枚1行の証明のしかた）→ ③ 可視化（ラフ画像の一覧）** の3段階・各1画面にし、作図はラフを1対1で写して見比べる形にしました。

| # | 仕組み | ファイル | 役割 |
|---|---|---|---|
| 1 | スライドマスター | `01_template.pptx` | 定位置・ドット＆ダッシュ・色・フォント・既定スタイル・ガイド線・11レイアウトを内蔵。**値の持ち主**（会社ごとに差し替える） |
|   | 対応表【v3】 | `template_profile.toml` | 役割（強調色・チャート＋示唆レイアウト・メッセージ枠など）とテンプレートの対応。値は持たない |
|   | マスター外のルール | `03_design_rules.md` | 1枚1メッセージ、空・雨・傘、色の意味、文字、チャートの基本ルール。役割名だけで書き、どの会社でも共通 |
|   | ハウスルール【v3】 | `10_house_rules.md` | 会社ごとの作法（文体の既定・機密区分・表記など） |
|   | 提出前チェック | `04_final_check_rules.md` | 役割を分けた5層の検品（lint・一覧画像の目視・構造の確認・数字と事実・言い切りの一覧＝人が見る）と報告形式 |
| 2 | 型の見本帳 | `02_chart_patterns.pptx` | 53の型を統一テンプレートで作成（v2で4型を追加）。ノートに使う場面・構成・作り方・落とし穴 |
|   | 型のカタログ | `05_chart_pattern_catalog.md` / `05b_pattern_details.md` | 「やりたいこと→型」早見表（最初に読む）／各型の解説（`deck_tools.py pattern 3-2` で必要な型だけ出す） |
| 3 | ストーリーライン先行 | `06_storyline_process.md` | ① ストーリー → ② ロジック → ③ 可視化（ラフ）→ 作図の順番、縦読み、storyline の持ち込み、骨子ファイル（1枚1行の骨子表）【v5】 |
|   | ラフ画像【v5】 | `rough.py` | 作図前の完成イメージを slide_kit で PPTX に描いて画像にする（ブラウザ不要）。人のレビュー面、作図の下書き、見比べ・照合に使う |
| 4 | @doggies ステッカー | `07_review_with_stickers.md` | スライド上の付箋で修正を指示・反映する手順 |
|   | 外の PPTX の編集【v5.3】 | `08_edit_external_pptx.md` / `pptx_edit.py` | ほかの人・ほかのツールで作られた PPTX を、その資料の書式のまま直す手順と道具（inspect・lint --before・compare・複製・表・グラフ・画像の差し替え） |
|   | AI臭の言い換え集【v2】 | `09_ai_smell_lexicon.md` | AIっぽい語彙・構文・装飾と、その直し方 |
| ― | 部品と検品ツール | `slide_kit.py` / `deck_tools.py` / `template_profile.py` / `chart_preview.py` | PPTXを組む部品（値はテンプレートから読む）／titles・lint・render・notes・outline・ghost・check-design・design・coverage・clear-notes・claims・pattern・summary・adopt・preview・profile-init・profile-check・sync-notes |
| ― | 型のコード | `patterns_src/` | 型を描いた Python（Claude が作り方を参照）。1-1・1-8・5-1 は手で作ったスライドのみ。v2で追加した4型は `p6_added_v2.py` |
| ― | ブランドの作り直し | `brand_master.py` / `brand/` | Stellar AIz マスターの型を移すスクリプトと、作り直し用の元ファイル |
| ― | 作例 | `sample/` | 骨子（v5）→ ラフ（`sample/rough/`）→ ステッカー付き v1 → 反映後 v2 |
| ― | スキル定義 | `SKILL.md` | フォルダごと Claude のスキルとして登録する場合 |

## 使い方

1. **置く**：フォルダごと Claude のスキルとして登録する（`SKILL.md` に進め方とルールが入っているので、指示を書く必要はない）。
   プロジェクトのナレッジに入れて使う場合は、プロジェクトの指示に次の1行だけ書く。
   ```
   資料作成は、ナレッジの SKILL.md の進め方とルールに従ってください。
   ```
2. **頼む**：ブリーフ（`06_storyline_process.md` の Step 0）を渡すだけ。書きかけでもよい（空欄は Claude が質問にして返す）。
3. **答える**：Claude が段階の終わりごとに「次は〇〇に進みますか？」と聞いてくるので、返事をするだけ。

   | 言いたいこと | 返事の例 |
   |---|---|
   | 次へ進める | OK／進めて |
   | 直してからもう一度見たい | 3と4を1枚にまとめて |
   | 前の段階に戻る | ストーリーに戻って、市場の章を1枚足して |
   | ラフを直す | S6 は矢印の上に変化量を、S8 は物流コストだけ青に |
   | まとめて任せる | 最後まで任せる（①ストーリーの確認だけは取ってくれる） |
   | スライド上で直す | @doggies 付箋を貼った PPTX を渡す（手順は 07） |
   | 今どこか確認する | 今どこ？ |
   | 外で作られた資料を直す | PPTX を添付して「3枚目の表に東北を足して、5枚目を複製して案2に」（手順は 08） |

4. **育てる**：修正のたびに Claude が「03_design_rules.md に追記しますか？」と聞くので、今後も守りたいものは追記する。

doggies の Husky に内蔵したスキルです（`/consulting-slides`）。plugin の追加や専用の setup は要りません。スクリプトは `"${DOGGIES_BIN:-doggies}" tool exec --python` で動かし、python-pptx・Pillow・matplotlib・lxml は doggies に入っています。ネット・LibreOffice・ブラウザは使いません。

検品とラフの画像化（`render`）は、doggies が用意する `rhodopsin`（独立 CLI。stellar-aiz/rhodopsin）と `fonts/` の日本語フォント（Noto Sans CJK JP のサブセット・Gelasio。どちらも SIL OFL）で描きます。グラフは rhodopsin が描けないため、画像化のときだけ matplotlib の近似画像に差し替えます（資料のグラフはネイティブのまま）。rhodopsin が使えないときは理由を残して止まり、画像での確かめを飛ばして先へ進みません（理由は `doggies doctor husky` で確かめられます）。Anthropic のスキル（/pptx）には依存しません。

このフォルダ（スキルの正本）は書き換えません。テンプレートの差し替えや作例の作り直しは、project 内に写した作業コピーで行います（`SKILL.md`「テンプレートを替えるとき」）。

## レビュー観点集【v4.6】

`11_review_lessons.md` に、人から受けた指摘を「次から自分で当てる観点」として残す。`review-sheet` がスライドごとに当てはまる観点だけを抜き出す。指摘を受けたら Claude が1行の案を作り、了承を得て足す（07 2-C）。

## アイコン【v4.2】

`icons/` に線画アイコン69個（Lucide v0.460.0・ISC ライセンス、`icons/LICENSE_lucide.txt`）を基本色の PNG で同梱（白は使うときに形から作る）。`slide_kit.icon(s, "truck", x, y)` で置く。一覧と用途は `icons/INDEX.md`、使い方の決まりは `03_design_rules.md` §4。

## ツールの例

```bash
"${DOGGIES_BIN:-doggies}" tool exec --python <SKILL_DIR>/deck_tools.py titles deck.pptx                          # メッセージの縦読み
"${DOGGIES_BIN:-doggies}" tool exec --python <SKILL_DIR>/deck_tools.py outline sample/storyline.md --stage 1     # 【v5】人がレビューする1画面（1＝メッセージ、2＝論理と証明のしかた、3＝図のイメージ）
"${DOGGIES_BIN:-doggies}" tool exec --python <SKILL_DIR>/deck_tools.py check-design sample/storyline.md --stage 3   # 【v5】骨子の段階ごとの検査
"${DOGGIES_BIN:-doggies}" tool exec --python <SKILL_DIR>/rough.py init rough --from sample/storyline.md           # 【v5.2】ラフのひな形（rough/S{No}.py）
"${DOGGIES_BIN:-doggies}" tool exec --python <SKILL_DIR>/rough.py render sample/rough                             # 【v5.2】ラフを PPTX にまとめて画像にし、一覧（sheet_rough.jpg）を作る
"${DOGGIES_BIN:-doggies}" tool exec --python <SKILL_DIR>/rough.py build sample/rough ghost.pptx                   # 【v5.2】ラフのデッキ（ステッカーでレビューしたい人向け）
"${DOGGIES_BIN:-doggies}" tool exec --python <SKILL_DIR>/rough.py coverage sample/rough sample/deck_v2.pptx       # 【v5】ラフの数字・見出しが本番に出ているかを照合
"${DOGGIES_BIN:-doggies}" tool exec --python <SKILL_DIR>/rough.py compare-all sample/rough deck.pptx render cmp   # 【v5】ラフと本番を並べた画像（見比べて直す）
"${DOGGIES_BIN:-doggies}" tool exec --python <SKILL_DIR>/deck_tools.py pattern-code 5-3                           # 【v4.3】型の見本を作っているコードを出す（作図はこれを写す）
"${DOGGIES_BIN:-doggies}" tool exec --python <SKILL_DIR>/deck_tools.py review-sheet sample/storyline.md           # 【v4.6】レビュー観点集から、スライドごとのチェック表を出す
"${DOGGIES_BIN:-doggies}" tool exec --python <SKILL_DIR>/deck_tools.py lint deck.pptx                            # ルール違反の自動チェック
"${DOGGIES_BIN:-doggies}" tool exec --python <SKILL_DIR>/deck_tools.py render deck.pptx out/                     # 全スライドを画像化
"${DOGGIES_BIN:-doggies}" tool exec --python <SKILL_DIR>/deck_tools.py notes deck.pptx                           # @doggies ステッカーを文脈つきで一覧
"${DOGGIES_BIN:-doggies}" tool exec --python <SKILL_DIR>/deck_tools.py clear-notes v1/outputs/deck.pptx v2/outputs/deck.pptx        # 対応済みステッカーを削除
"${DOGGIES_BIN:-doggies}" tool exec --python <SKILL_DIR>/deck_tools.py claims deck.pptx                          # 言い切っていることの一覧（完成報告に貼り、人が見る）
"${DOGGIES_BIN:-doggies}" tool exec --python <SKILL_DIR>/sample/build_sample.py                                  # 作例を再生成
```

## カスタマイズ

### 自社のテンプレートに差し替える【v3.2】

Claude に頼むだけで差し替えられます。手順の詳細は `SKILL.md` の「テンプレートを替えるとき」にあります。

- **今使っている資料・テンプレートの見た目に合わせたいとき**：PPTX を添付して「このPPTXに合わせてテンプレートを作り直して、zip を更新して」と頼む。Claude がテーマカラー・フォント・ロゴ・組織名・スライドの大きさを取り込み（`deck_tools.py adopt`）、色の役割の推定とプレビュー画像を見せて確認を取ってから、更新した zip を返す。レイアウトと枠の骨組みはこのスキルのままなので、ルール・見本はそのまま使える。
- **自作・自社のテンプレートの骨組みをそのまま使いたいとき**：テンプレートを添付して「このテンプレートを使って」と頼む。Claude が対応表を作り（`deck_tools.py profile-init`）、どの枠がメッセージか・どの色が強調色かを確認してから使う。テンプレートに無い枠（出所・脚注・トラッカーなど）は slide_kit が決まった位置に描く。

どちらの場合も、色の意味（強調色・ネガティブ色など）は人が決めます。対応表とテンプレートが合っていないまま作り始めることはありません（足りないものを挙げて止まります）。

### 小さな変更

- ロゴ・イラスト・組織名だけを替えるときは、PowerPoint の［表示］→［スライドマスター］で差し替える（`summary` はその場で読むので作り直しは要らない）。
- レイアウト名や枠の名前を変えたときは、`template_profile.toml` の `[layouts]`・`[placeholders]` を合わせ、`profile-check` を通す。
- 色の値を変えたいときは、テンプレートのテーマカラー（とカスタム色）だけを変える。slide_kit と lint はテンプレートから読むので、コードは触らない。
- Mac 中心の環境では、テーマの和文フォントを「游ゴシック」に変えてもよい。
- パターン集・作例の企業名・数値はすべて説明用の架空のものです。

## クレジット

v2 の「AI臭の言い換え集」「誠実さのルール」「型は発想帳」「作成時のルールの一部」と、見本帳に追加した4型の考え方は、carnot-tech/consulting-pptx-skill（MIT License, Copyright (c) 2026 Carnot AI Inc.）を参考に、このスキルの構成と言葉づかいに合わせて書き直したものです。ライセンス文は `THIRD_PARTY_NOTICES.md` にあります。
