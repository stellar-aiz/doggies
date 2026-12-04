"""``project`` サーフェスの ``StageSpec`` カタログ（#1906）。

``commands/{dog}/stages.py`` と同型の薄い宣言層。設定の実態は
``core/dogs/project/restructure.md`` の YAML frontmatter にあり、本モジュールは
``load_stage_manifest`` が返す ``StageSpec`` を ``ALL_STAGES`` に並べるだけである。

**犬ではない stage がここに住む理由**: ``project import --restructure`` は
特定の犬の仕事ではなく、どの犬にも渡す前の器（プロジェクトフォルダ）を整える
``doggies project`` サーフェスの操作である。犬の ``commands/{dog}/stages.py`` へ
間借りさせると担当領域（AGENTS.md「犬ごとのスコープ分離」）が濁るため、CLI
サーフェスと同じ名前で独立させた。
"""

from __future__ import annotations

from doggies.services.llm.manifest import load_stage_manifest
from doggies.services.llm.ports import StageSpec


PROJECT_RESTRUCTURE = load_stage_manifest("project-restructure")


ALL_STAGES: tuple[StageSpec, ...] = (PROJECT_RESTRUCTURE,)
