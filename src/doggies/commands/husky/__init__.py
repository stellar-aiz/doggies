"""Husky CLI アダプタ。

``chat.py`` が 1 会話につき backend を 1 回開き、stdin JSONL の prompt / stop と
EOF を処理する。``interactive.py`` はこのプロセスを駆動する TUI の Husky の入口で、画面と子の駆動は
犬を問わない共通の部品（``commands/conversation_screen.py``・``tui/chat.py``、#3424）にある。
会話の継続は ``sk1`` キーで指定し、provider の session_id は保存記録が管理する。
``event_handlers.py`` が JSONL wire 契約を、``stages.py`` が
``core/dogs/husky/chat.md`` 由来の ``StageSpec`` を担う。
"""
