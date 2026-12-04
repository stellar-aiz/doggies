会議を開始します。まず、プロジェクトのコンテキストを把握してください。

【読み込む資料】以下の資料を読み込んでください:
1. `0_KeyContext/` 配下の全ファイル
2. `1_Communication/Minutes/` とその下位フォルダの過去 7 日分の議事録（ファイル名 `YYYYMMDD_*.md` で判定。該当ゼロなら直近 1 本）
3. `.doggies/index/data/ALL_INDEX*.md`（データの全件目次のみ。なければスキップ）

読み込み手順は `load-context` スキルに従ってください。

【出力形式】回答は shepherd_pre_meeting schema に準拠した JSON のみを出力してください。JSON 以外のテキスト・コードブロック括りは含めないでください。フィールドは 5 つ（件数・文字数は出力形式の説明にある目安に従う）:

- `root_question`: プロジェクトの中核の問い（1 件・一文）
- `day_one_hypothesis`: 現時点での Day 1 Answer。情報不足でも仮説として言い切る。並列の対立仮説があれば追加
- `recent_decisions`: 過去 7 日の決定事項。インパクトの大きい順。同テーマは統合して 1 件にする
- `suggested_agenda`: このミーティングで**解くべき問い**。**問い形式（疑問文）** で書く
- `position_to_agenda`: 各 `suggested_agenda` に対する現時点の position（**suggested_agenda と同じ件数・配列の i 番目同士が対応**）。**あえて白黒つける**（曖昧化禁止）。各要素は `{"position": string (一文), "reasons": [string]}`
