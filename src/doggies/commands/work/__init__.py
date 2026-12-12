"""犬の名前を持たない ``doggies work`` の道具（#3699）。

- ``find.py`` — ``work find``。案件内の実在する作業の候補と、前の作業の選び方
- ``start.py`` — ``work start``。作業フォルダ・版・納品先を決めて作る（Husky が CLI で呼ぶ）
- ``folders.py`` — 作業フォルダの規則。Doberman の整備も使う
- ``tag.py`` — 作業とルーチンのタグの置き場と読み書き（共有の ``domain/common/tags.py`` を使う）。
  ``work routine-id``（Issue #91）

``commands/{dog}`` から import するのは ``commands/doberman/records`` の安全な読み書きだけ
（``tests/commands/test_dog_isolation.py`` で固定）。``domain/doberman`` は import しない。作業名の検査と版の形は
``paths.py`` を使い、``TAG.md`` の形は型の定義（``core/object_types.yaml``）に従う（``tag.py``）。
"""
