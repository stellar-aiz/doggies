---
# 汎用の札（タグ）の型と項目（Issue #89）。読み方と検査は src/doggies/domain/common/tags.py。
# YAML のアンカー・エイリアス・重複したキーは使えない（宣言の全体を拒む）。
# 型に書けるのは name・label・prefix（ID を持つ型だけ）・fields。
# 項目に書けるのは name・label・type・writer と、type ごとの max_items・max_chars・target。
#   type:   id / name（1 行の名前）/ names（名前の一覧）/ datetime / link（target の型の ID）
#   writer: machine（機械）/ maker（作った者）/ maker_or_maintenance（作った者。空なら整備の LLM）
#           / user（利用者に聞く。整備では埋めない）
# 値の得方（抜粋の作り方、管理用の値）はここに書かない。型ごとのコードが持つ。
types:
  - name: minutes
    label: 議事録
    prefix: minutes
    fields:
      - {name: id, label: ID, type: id, writer: machine}
      - {name: title, label: 題名, type: name, writer: machine, max_chars: 200}
      - {name: date, label: 日時, type: datetime, writer: machine}
      - {name: participants, label: 参加者, type: names, writer: maker_or_maintenance, max_items: 100, max_chars: 100}
      - {name: topics, label: 話題, type: names, writer: maker_or_maintenance, max_items: 5, max_chars: 50}
  - name: work
    label: 作業
    prefix: work
    fields:
      - {name: id, label: ID, type: id, writer: machine}
      - {name: date, label: 日時, type: datetime, writer: machine}
      - {name: report_to, label: 報告対象, type: name, writer: user, max_chars: 200}
      - {name: previous_work, label: 前の作業, type: link, writer: machine, target: work}
      - {name: routine, label: 使ったルーチン, type: link, writer: machine, target: routine}
      - {name: topics, label: 話題, type: names, writer: maker_or_maintenance, max_items: 5, max_chars: 50}
  - name: data
    label: データ
    prefix: data
    fields:
      - {name: id, label: ID, type: id, writer: machine}
      - {name: name, label: 名前, type: name, writer: machine, max_chars: 200}
      - {name: date, label: 日付, type: datetime, writer: machine}
      - {name: topics, label: 話題, type: names, writer: maker_or_maintenance, max_items: 5, max_chars: 50}
  - name: routine
    label: ルーチン
    prefix: routine
    fields:
      - {name: id, label: ID, type: id, writer: machine}
      - {name: name, label: 名前, type: name, writer: maker, max_chars: 200}
---

汎用の 4 つの型の宣言。札の検査、整備の LLM に聞く項目とその出力の形、目次の列は、ここから機械が導く。
