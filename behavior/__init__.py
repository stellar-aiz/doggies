"""製品の振る舞いを実機で確かめる試験（#3449）。何を確かめるかは ``.feature`` に書く。

既定の ``pytest``（``testpaths = ["tests"]``）の対象の外に置き、フォルダとタグを指定したときだけ流す。
どの OS でも同じ scenario は ``behavior/features/``、OS ごとに違う scenario は ``behavior/<os>/features/`` に置く。
流し方・結果の読み方・試験の足し方は ``behavior/README.md``。部品の単体試験は ``tests/behavior/``。
"""
