"""Husky ``StageSpec`` catalog: 継続対話 (chat) と、メンションへの答え。

Stage 設定の実態は ``core/dogs/husky/*.md`` の YAML frontmatter にある。
本モジュールは ``load_stage_manifest`` で読み出した ``StageSpec`` を
``ALL_STAGES`` に並べる薄い宣言層。

7 phase 直列パイプライン（issue / issue-structuring / workplan / research /
synthesis-{storyline, chart-design, chart-build}）は #1003 で廃止され、
継続対話の実行を担う ``chat`` が残る。認識合わせも同じ会話で行う（#2402）。

``mention-question`` / ``mention-answer`` は、チャットのメンションに答える 2 段（#177）。スレッドを読む役と案件を
読む役を分けるため、1 つの stage にしない（``mention_answer``）。
"""

from __future__ import annotations

from doggies.services.llm.manifest import load_stage_manifest
from doggies.services.llm.ports import StageSpec


HUSKY_CHAT = load_stage_manifest("husky-chat")
HUSKY_MENTION_QUESTION = load_stage_manifest("husky-mention-question")
HUSKY_MENTION_ANSWER = load_stage_manifest("husky-mention-answer")


ALL_STAGES: tuple[StageSpec, ...] = (HUSKY_CHAT, HUSKY_MENTION_QUESTION, HUSKY_MENTION_ANSWER)
