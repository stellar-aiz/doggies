"""継続対話の会話の共通 stage カタログ（#1963）。

``commands/{dog}/stages.py`` / ``project_stages.py`` と同型の薄い宣言層。設定の実態は
``core/dogs/chat/title.md`` の YAML frontmatter にあり、本モジュールは
``load_stage_manifest`` が返す ``StageSpec`` を ``ALL_STAGES`` に並べるだけである。

**犬ではない stage がここに住む理由**: 会話の題名の生成は特定の犬の仕事ではなく、
継続対話 verb（husky chat / doberman reframe / shepherd correct …）が共通に使う機構である。
どれか 1 匹の ``commands/{dog}/stages.py`` へ間借りさせると、他の犬がその犬を import する
ことになり犬間 import 0 件の契約（``tests/commands/test_dog_isolation.py``）を破る。
``doggies models list`` では ``dog="chat"`` として並ぶ（desktop の model-badge は犬 id で
絞るので、どの犬の表示も変わらない）。
"""

from __future__ import annotations

from doggies.services.llm.manifest import load_stage_manifest
from doggies.services.llm.ports import StageSpec


CHAT_TITLE = load_stage_manifest("chat-title")


ALL_STAGES: tuple[StageSpec, ...] = (CHAT_TITLE,)
