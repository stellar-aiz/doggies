"""継続対話の会話の共通 stage カタログ（#1963）。

``commands/{dog}/stages.py`` / ``project_stages.py`` と同型の薄い宣言層。設定の実態は
``core/dogs/chat/`` の YAML frontmatter にあり、本モジュールは
``load_stage_manifest`` が返す ``StageSpec`` を ``ALL_STAGES`` に並べるだけである。

**犬ではない stage がここに住む理由**: 会話の題名生成と保存済み会話からの改善要件の探索は、複数の犬に共通する。
どれか 1 匹の ``commands/{dog}/stages.py`` へ間借りさせると、他の犬がその犬を import する
ことになり犬間 import 0 件の契約（``tests/commands/test_dog_isolation.py``）を破る。
``doggies models list`` では ``dog="chat"`` として並ぶ（desktop の model-badge は犬 id で
絞るので、どの犬の表示も変わらない）。
"""

from __future__ import annotations

from doggies.services.llm.manifest import load_stage_manifest
from doggies.services.llm.ports import StageSpec


CHAT_TITLE = load_stage_manifest("chat-title")
CHAT_DISCOVER = load_stage_manifest("chat-discover")

ALL_STAGES: tuple[StageSpec, ...] = (CHAT_TITLE, CHAT_DISCOVER)
