"""犬ごとに分かれた Rich Live ベースの CLI TUI 実装。

各犬に閉じた UI コンポーネントを ``tui/{dog}/`` 配下に置き、トップレベルの
``commands/{dog}/`` から具体実装を import する構成。``commands/`` ⇄ ``domain/``
と同じ犬スコープ命名でレイヤを揃える。

犬を問わない部品は ``tui/`` 直下に置く。``chat.py`` は Husky と Doberman の ``chat`` を
端末で開いたときの会話の画面（#3424）で、host は ``commands/conversation_screen.py``。
"""
