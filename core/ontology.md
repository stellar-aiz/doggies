---
# 同梱の Ontology（Issue #89）。読み方と検査は src/doggies/domain/common/ontology.py。
# YAML のアンカー・エイリアス・重複したキーは使えない（全体を拒む）。
#
# object_types: 物の種類。name・label・prefix（ID を主キーに持つ型だけ）・properties・shared・links を書く。
#   ID は Property ではなく型の主キー。prefix を持つ型は ID（{prefix}_{26 字}）を持ち、タグのキーは id。
#   prefix を書かない型（ID を持たない抽象の物）も書ける。
# properties: 値の項目。name・label・type・writer と、type ごとの max_items・max_chars を書く。
#   type:   name（1 行の名前）/ names（名前の一覧）/ datetime（ISO 8601 の日付か日時。書き手は machine だけ）
#   writer: machine（機械）/ maker（作った者）/ maker_or_maintenance（作った者。空なら整備の LLM）
#           / user（利用者に聞く。整備では埋めない）
# shared_properties: 型をまたいで共通の Property。ここで 1 回だけ定義し、型の shared に名前で並べる。
# links: ほかの Object を ID で指す関係。name・label・target（ID を持つ型）・writer（machine だけ）を書く。
# 値の得方（抜粋の作り方、管理用の値）・最新の印はここに書かない。型ごとのコードが持つ。
shared_properties:
  - {name: topics, label: 話題, type: names, writer: maker_or_maintenance, max_items: 5, max_chars: 50}
object_types:
  - name: minutes
    label: 議事録
    prefix: minutes
    properties:
      - {name: title, label: 題名, type: name, writer: machine, max_chars: 200}
      - {name: date, label: 日時, type: datetime, writer: machine}
      - {name: participants, label: 参加者, type: names, writer: maker_or_maintenance, max_items: 100, max_chars: 100}
    shared: [topics]
  - name: work
    label: 作業
    prefix: work
    properties:
      - {name: date, label: 日時, type: datetime, writer: machine}
      - {name: report_to, label: 報告対象, type: name, writer: user, max_chars: 200}
    shared: [topics]
    links:
      - {name: previous_work, label: 前の作業, target: work, writer: machine}
      - {name: routine, label: 使ったルーチン, target: routine, writer: machine}
  - name: data
    label: データ
    prefix: data
    properties:
      - {name: name, label: 名前, type: name, writer: machine, max_chars: 200}
      - {name: date, label: 日付, type: datetime, writer: machine}
    shared: [topics]
  - name: routine
    label: ルーチン
    prefix: routine
    properties:
      - {name: name, label: 名前, type: name, writer: maker, max_chars: 200}
---

同梱の Ontology。議事録・作業・データ・ルーチンの 4 つの Object Type を宣言する。タグの検査、整備の LLM に聞く
Property とその出力の形、目次の列は、ここから機械が導く。
