"""Husky ``StageSpec`` catalog: 継続対話 (chat)。

Stage 設定の実態は ``core/dogs/husky/chat.md`` の YAML frontmatter にある。
本モジュールは ``load_stage_manifest`` で読み出した ``StageSpec`` を
``ALL_STAGES`` に並べる薄い宣言層。

7 phase 直列パイプライン（issue / issue-structuring / workplan / research /
synthesis-{storyline, chart-design, chart-build}）は #1003 で廃止され、
継続対話の実行を担う ``chat`` が残る。認識合わせも同じ会話で行う（#2402）。

設計の詳細・選択理由は ``docs/history/20260518_stage-recipe-and-agent-md.md``
を参照。
"""

from __future__ import annotations

from doggies.services.llm.manifest import load_stage_manifest
from doggies.services.llm.ports import StageSpec


HUSKY_CHAT = load_stage_manifest("husky-chat")


ALL_STAGES: tuple[StageSpec, ...] = (HUSKY_CHAT,)
