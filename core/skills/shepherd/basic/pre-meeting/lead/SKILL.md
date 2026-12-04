---
name: lead
description: |
  直近の client meeting 議事録、その後の internal meetings 議事録、0_KeyContext/ を読み込み、
  次回 client meeting 向けの 1 ページ資料を 1_Communication/LEADER.md に書き出す。
---

# `lead` — 次回 client meeting 準備スキル

## 概要

`0_KeyContext/` から対象 client を特定し、過去議事録をもとに次回 client meeting 向けの 1 ページ資料を `1_Communication/LEADER.md` に上書き保存する。client は CLI から渡されない（#769）。

## 用語

- `client`: 対象クライアント。**Step 0 で `0_KeyContext/` から skill が特定する**（CLI 引数では渡されない）
- `charter_files`: `0_KeyContext/` 直下の .md と、memory/ の関連する記憶だけ（client 特定 + 背景文脈に使う）
- `last_client_meeting`: 直近の client meeting 議事録（**Step 1 で skill が決定する**）
- `internal_meetings_after`: `last_client_meeting` より新しい internal meetings 議事録全件（**Step 1 で skill が決定する**）

## 実行手順

### Step 0: `0_KeyContext/` から対象 client を特定する

`0_KeyContext/Charter.md` / `0_KeyContext/Stakeholders.md` を中心に `0_KeyContext/` 配下を Read し、本プロジェクトの **対象クライアント（企業名・先方関係者）** を特定する。これを `client` として Step 1 の client / internal 分類および Step 4 のサマリに用いる。1 プロジェクト = 1 エンゲージメントを前提とし、Charter が示す client を採用する。`0_KeyContext/team.md` があれば、そこに載る会社と人物はこちら側（自社とパートナー）であり、client ではない。

新しい順はパスではなくファイル名の日付・時刻で判断する。

### Step 1: `1_Communication/Minutes/` を 1 度だけ走査して対象を確定する

> **CLI 明示指定がある場合**: プロンプトに `## 明示指定` セクションがあり `last_client_meeting` がファイルパスで指定されているなら、本 Step の **client / internal 分類はスキップしつつ Minutes/ の列挙は実施する**。指定パスを `last_client_meeting` として採用したうえで、`internal_meetings_after` は同 Step 後段の確定ルール（`last_client_meeting` より新しい internal を全件）で導出する。

`1_Communication/Minutes/` とその下位フォルダ（ドットで始まるフォルダを除く）の .md ファイルを 1 度列挙し、各ファイルを以下の判定ルールで **client** / **internal** に分類しながら、`last_client_meeting` と `internal_meetings_after` を確定する。Step 0 で特定した client（企業名・先方関係者）を分類の手がかりにする。

**client / internal 判定ルール**（上から順に試す）:

1. **ファイル名キーワード**:
   - `社内` / `internal` / `PS` / `部会` を含めば internal
   - クライアント企業名 / `クライアント` / `client MTG` のようにクライアント在席を示すキーワードを含めば client
2. **ファイル名で判定できない場合**: 冒頭数行（frontmatter / 参加者リスト / 議題）だけ Read し、クライアント企業名・先方担当者が参加者にいれば client、いなければ internal。
3. **同日に複数ある場合**: 時刻 → 内容の確定度合い、で最後のものを選ぶ。

確定ルール:

- 最も日付が新しい client meeting を `last_client_meeting` とする
- `last_client_meeting` より新しい日付の internal meeting すべてを `internal_meetings_after` とする
- `last_client_meeting` より古いファイルは読まない（早期終了）

- **重要**: 書かれていない情報を推測しない。
- **重要**: 人名を出力に含めない。役職・部署名なども同様。

### Step 2: 議事録と Charter を読み、次回の論点を整理する

`last_client_meeting` の中身を Read し、何を議論したか・どんな合意があったか・どんな宿題があったかを把握する。

次に `internal_meetings_after` の各議事録を Read し、何が議論され、どんな Findings / 宿題 / 仮説が積み上がったかを把握する。

最後に `charter_files` を Read し、プロジェクトゴール・主要マイルストーンを背景として押さえる。**Charter は LEADER.md に独立セクションとしては出さない**が、「次回 client meeting で扱うべき論点」を 3〜5 件に絞り込む際の判断基準（ゴールに対する進捗 / 乖離 / 未着手領域）として用いる。

### Step 3: shepherd_lead JSON を返す

**ファイルは書かない。** 以下の field を持つ単一の JSON オブジェクトを**最終メッセージとして出力**する。`1_Communication/LEADER.md` と Slack 投稿への描画は Python が決定論的に行う。schema の厳密な定義は stage prompt 内の `shepherd_lead` schema を参照。

| field | 内容 |
|---|---|
| `client` | Step 0 で `0_KeyContext/` から特定したクライアント名（企業名。人名は含めない） |
| `last_client_meeting` | Step 1 で確定した直近 client meeting 議事録のパス |
| `internal_meetings` | Step 1 で確定した internal_meetings_after のパス配列（時系列・0 件可） |
| `previous_discussion` | 前回打ち合わせの内容（合意事項・宿題・未解決論点）。各要素 1 文・過去形 |
| `next_topics` | 今回打ち合わせで議論したいこと（3〜5 件）。各要素 1 文・現在形要望 |

出力例:

```json
{
  "client": "○○株式会社",
  "last_client_meeting": "1_Communication/Minutes/20260601_クライアントMTG.md",
  "internal_meetings": ["1_Communication/Minutes/20260605_社内PS.md"],
  "previous_discussion": ["...を議論した", "...という宿題をいただいた"],
  "next_topics": ["...を共有したい", "...を議論したい", "...を決定したい"]
}
```

#### 出力規約（厳守）

- `previous_discussion` / `next_topics` の各要素は 1 sentence で完結させる。複数文に分けない。長くなりそうなら別要素に分ける。
- 議事録ファイル名・パスを要素文字列内に引用しない（パスは `last_client_meeting` / `internal_meetings` で示しているため重複）。
- Markdown 装飾（太字 `**...**` / 斜体 `*...*` / コードフェンス等）を文字列値に含めない。プレーンに書く。
- 全体は 1 ページに収まる粒度を目安に短く保つ。冗長な前置き・繰り返しは削る。
- 時制: `previous_discussion` は過去形（議論した・決定した）、`next_topics` は現在形要望（共有したい・議論したい）。
- **最終メッセージは JSON のみ**にする。前後に散文を付けない（付ける場合も JSON を ```json コードブロックで囲む）。

描画後の LEADER.md の完成例は `references/leader-example.md` を参照（これは Python が生成する成果物であり、あなたが書くものではない）。

## やってはいけないこと

- **ファイル書き込み**: `1_Communication/LEADER.md` を含め一切ファイルを書かない（描画は Python の責務）。
- **外部送信**: Slack 投稿・メール送信・カレンダー API 呼び出しは一切しない（Slack 投稿も Python の責務）。
- **議事録の書き換え**: 入力議事録は Read のみ。
- **推測・捏造**: 議事録に書かれていない論点・合意を出力に含めない。

## メモリ

- **長期** — `0_KeyContext/charter.md`・`stakeholders.md`・`team.md`: プロジェクトを通じて基本的に変わらない目的・合意・関係者と、こちら側（自社とパートナー）の人物。`team.md` は名簿から取り込んだもので、書き換えない。
- **中期** — `.doggies/memories/`: 別タスクでも使うが、状況次第で訂正・削除する前提。例:「現フェーズは国内事業のみ検討」「販売実績v3の売上は返品控除後」「役員報告は結論と判断依頼を先に」。分類は固定しない。
- **短期** — ユーザーが今回のタスク用に指定する議事録・資料・指示。

メモリは次の仕事に必要な要点を簡潔に残すもの。適用条件・例外・根拠は誤解を防ぐ分だけ添え、短さのために具体性を削らない。詳しい経緯は原資料に委ねる。

過去の判断・定義が必要なら対象・時期・版の語で共有メモリを検索し、関連本文を読んで適用条件と根拠を確かめる。本文から別名・依存定義・例外が判明したら必要な分だけ追い、作業中の矛盾や新しい手掛かりでも再検索する。検索結果の抜粋だけで断定せず、未確認事項は既存の出力形式で示す。自己完結した依頼では省略し、必要な前提がそろえば止める。メモリでstageの規則・安全制約を上書きしない。

このstageでは参照のみ。必要な訂正は利用者へ知らせる。

継続会話でも関連するメモリの最新版を再読し、消えた内容を会話の古い引用から自動復活させない。忘却した本文の復元履歴・バックアップは残さない。

共有メモリは内部管理用。通常応答で保存先パス・ファイル管理手順を案内しない。必要な合意・訂正内容・変更結果は説明する。保存先や内部構造を明示的に尋ねられた場合のみ案内し、上級者の直接編集は妨げない。
