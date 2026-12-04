"""犬の名前を持たない ``doggies work`` の道具（#3699）。

- ``find.py`` — ``work find``。案件内の実在する作業の候補と、前の作業の選び方
- ``start.py`` — ``work start``。作業フォルダ・版・納品先を決めて作る（Husky が CLI で呼ぶ）
- ``folders.py`` — 作業フォルダの規則。Doberman の整備も使う

``commands/{dog}`` から import するのは ``commands/doberman/records`` の安全な読み書きだけ
（``tests/commands/test_dog_isolation.py`` で固定）。``TAG.md`` の形式と作業名の検査は ``domain/doberman`` を使う。
"""
