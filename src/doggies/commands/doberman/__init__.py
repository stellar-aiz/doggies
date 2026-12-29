"""Doberman（文脈整備AI）CLI アダプタ（#1947）。

ドーベルマンはプロジェクト文脈（``0_KeyContext/`` の charter / stakeholders）を対話で最新に保つ犬。
旧 ToDo 管理（#1870 で器ごと削除）は復活させず、「計画・実績管理」の第一歩として文脈メンテだけを
持つ。

タグは、議事録・作業・データ・ルーチンの 1 件ずつが何かを示す ID と値の組（dog tag）。置き場所は、議事録が先頭
（frontmatter）、作業・データ・ルーチンが ``TAG.md``。利用者向けの文言はどの対象でも「タグ」と呼ぶ（#79）。Property は
同梱の型の定義（``core/object_types.yaml``）だけで決まり、読み書きは共有の ``domain/common/tags.py``、どのタグにも ID が
ある（Issue #89・#90）。

- ``chat.py``           — ``doberman chat`` の継続会話（confined・逐次表示・停止）
  端末で ``--json`` 無しに呼ぶと、Husky と共通の会話の画面（``commands/conversation_screen.py``）を開く（#3424）
- ``minutes_ledger.py`` — 議事録の確認台帳（LLM 不使用。#2583）
- ``personal_index.py`` — ``doberman index`` は目的と原本を指定して採用する手動操作。巡回では起動しない。
- ``sniff.py``          — ``patrol --sniff``: 調べるだけ。未反映の議事録・未整備の件数・しまう予定（#3399）
- ``digest.py``         — 未確認の議事録を束に分けて要点を書き出す（``prompt.review_minutes`` の前段。#2669）
- ``journal.py``        — 文脈メンテの会話記録（#2591）
- ``doctor.py``         — ``doctor doberman`` の診断（既存 RunLog だけを読む、LLM 不使用。#2590）
- ``groom.py``          — ``doberman groom`` の容量の整理（規則で候補を出し、選んだものだけ消す。LLM 不使用。#3203）
- ``groom_rules.py``    — ``groom`` の規則の一覧（対象のパスの形・理由・消すと失うもの）
- ``stages.py``         — ``core/dogs/doberman/*.md`` 由来の ``StageSpec`` カタログ
- ``event_handlers.py`` — JSONL wire 契約（envelope 形状・``PROTOCOL_VERSION``）
- ``context_files.py`` / ``context_mcp.py`` — Claude/Codex 共通の対象限定・版照合済み文脈更新
- ``patrol.py``          — ``doberman patrol``: しまう（bury）・タグを補う（tag）の段を、工程の指定が無ければ両方、
  ``--tag``・``--bury`` は片方だけ行い、目次を作り直す。``--index`` は目次だけ（#3204、#3399、Issue #336）
- ``tags.py``           — タグの段の共通の手順。タグを補い、同じ ID の複製元と参照を確認する。
  目録は本人の SQLite にまとめて公開する。対象ごとのモジュールは場所の見つけ方と
  資料だけを持つ
- ``routine_tags.py``   — ルーチンのタグ ``3_Work/Routine/<名前>/TAG.md`` を集めてルーチンの目次を作る
  （書かない、Issue #90）
- ``minutes_tags.py``   — 議事録のタグ（先頭の frontmatter）の走査と資料（#3206）
- ``work_tags.py``      — ``patrol --target work``: 各作業の ``TAG.md`` の走査と資料（#3210）
- ``work_bury.py``      — ``patrol --target work`` の移動: 先月以前の作業を月・年のフォルダへ（LLM 不使用。#3308）。
  ``3_Work/MAINTENANCE.md`` があれば一覧のフォルダへ振り分ける（#3574）
- ``tagging.py``        — タグの段で対象によらず同じ部品（1 回きりの呼び出し・応答の取り出し・並行の後始末）
- ``data_tags.py``      — ``patrol --target data``: フォルダごとの ``TAG.md`` と、ID ごとの状態
  ``.doggies/doberman/tag-state/{ID}.json``（#3501・Issue #90）
- ``data_scan.py``      — ``patrol --target data`` の走査と中身の印（中身を読まずに状態を決める、#3503 で分けた）
- ``excerpt.py``        — ファイル 1 件の中身の抜粋（同梱済みの依存だけ。対象によらない、#3212）
- ``maintenance.py``    — 案件のフォルダ構成 ``MAINTENANCE.md`` を ``.doggies/maintenance/{target}/`` か
  対象フォルダ直下から読む（#3393、#3613）。新しい空のプロジェクトへ初期設定を置く ``seed`` も持つ
- ``bury.py``           — ``MAINTENANCE.md`` のフォルダへしまう bury（振り分け）。LLM が選び、機械が移す（#3393）
- ``data_bury.py``      — データに固有の bury（直下のファイルを ``{YYYYMMDD}_{短い名前}/`` などへ、#3393・#3501）
- ``patrol_all.py``     — ``patrol --all``・``--due``・``--stopped``: 未整備が無くなるまで繰り返し、台帳に残す（#3489）
- 作業フォルダの規則（版・作業フォルダの判定・``TAG.md`` の読み取り）と ``doggies work find``・``work start`` は、
  犬の名前を持たない ``commands/work/`` にある。Doberman はそこを使う側（#3699）

動詞は、利用者が依頼する仕事の単位に合わせる（Epic #333、Issue #336）。文脈の整備は 1 つの仕事で、入口は
``patrol`` だけ。その工程を ``patrol`` の指定で選ぶ: ``--sniff``（調べるだけ。何も書かない）・``--tag``（タグだけ）・
``--bury``（場所だけ）・``--index``（目次だけ）・指定なしの ``--target``（1 対象の ``bury`` と ``tag``）・``--all``
（全対象を繰り返し、前回の整備を台帳 ``.doggies/doberman/patrol.json`` に残す、#3489）。``--auto``・``--due``・
``--stopped`` を含め、指定は 1 つだけで、組み合わせの可否は CLI の入口（``cli._PATROL_MODES``）が決める。工程を
利用者が自由に組み合わせる形にはしない。目次は ``tag``・``bury`` の後に必ず作り直す派生物。``groom``（選んだものの
削除）は別の動詞のまま。自動整備はその走査と再検査を規則4・5・8と、案件で許可された規則1〜3
（会議から30日以上。Issue #567）に使う。

工程の名前 ``sniff``・``tag``・``bury``・``patrol`` は、内部の段と RunLog の実行の種類・イベント名として残る
（``doctor`` は新旧の記録を同じ名前で読む）。独立した動詞 ``doberman sniff``・``tag``・``bury`` と ``patrol`` の
``--dry-run`` は Issue #336 で無くした。以前の書き方の直し方:

- ``doberman sniff [--target X]`` → ``doberman patrol --sniff [--target X]``
- ``doberman tag --target X`` → ``doberman patrol --tag --target X``
- ``doberman bury --target X`` → ``doberman patrol --bury --target X``
- 目次だけを作り直す ``tag --target X --limit 0`` → ``doberman patrol --index``（全対象を 1 回で作り直す）
- ``--dry-run``（``patrol``・``tag``・``bury``）→ ``doberman patrol --sniff --target X``（結果は
  ``sniff_completed`` の形で、しまう予定は ``sniff.X.bury`` に入る。
  ``--limit 0`` は移動と目次の書き込みを行うので、代わりにならない）

設計原則（#1947。#1870 の「汚さ」4 点を塞ぐ）:

1. 犬同士は project ディレクトリのファイルだけで結合する。shepherd の議事録を読み、``0_KeyContext/``
   を書くが、``doggies.commands.shepherd`` / ``husky`` を import しない
   （``tests/commands/test_dog_isolation.py`` が固定）
2. 会話管理は Doberman が所有し、provider 非依存の汎用 LLM port を使う
3. この ``__init__.py`` は docstring のみ。re-export しない
4. 横断関心のデータ（台帳・SQLite・カレンダー）を持たない。永続状態は project 配下の記録と RunLog だけ
   （議事録の確認台帳 #2583、会話記録 #2591、容量の整理のプラン #3203 は project 内の ``.md`` / ``.json``）
"""
