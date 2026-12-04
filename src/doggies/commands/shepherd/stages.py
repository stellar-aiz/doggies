"""Shepherd ``StageSpec`` catalog (案 Y: agent .md frontmatter 由来)。

Stage 設定の実態は ``core/dogs/shepherd/*.md``
の YAML frontmatter にある。本モジュールは ``load_stage_manifest`` で読み出した
``StageSpec`` インスタンスを ``ALL_STAGES`` に並べる薄い宣言層。

shepherd は同じ persona (世界最高峰の戦略コンサルタント) が複数の session
lifecycle を担う 1:N 構造。案 Y では物理的にファイル分割し、persona body は
各ファイルに重複させつつ、stage 固有の指示を局所化する。設計の詳細は
``docs/history/20260518_stage-recipe-and-agent-md.md`` 参照。

``shepherd-pre-meeting`` は one-shot、``shepherd-post-meeting`` は one-shot で動く。
``shepherd-backyard-chat``（#1353）は listen 中のバックヤード質問を受ける persistent
conversation。会議中の助言の stage（``shepherd-in-meeting``）は #3185 で無くなった。
``shepherd-lead`` は会議事前準備の one-shot stage (#764)。
``shepherd-meeting-diagram`` は書き終えた議事録から会議の図解 HTML を作る one-shot stage（#2540）。
``shepherd-correct``（議事録メンテ、#1277）は継続対話の 1 ターンを担い、``commands/edit_turn.py``
の共有ランナーで動く（文脈メンテ reframe は #1947 で doberman へ移った）。
"""

from __future__ import annotations

from doggies.services.llm.manifest import load_stage_manifest
from doggies.services.llm.ports import StageSpec


SHEPHERD_PRE_MEETING = load_stage_manifest("shepherd-pre-meeting")
SHEPHERD_BACKYARD_CHAT = load_stage_manifest("shepherd-backyard-chat")
SHEPHERD_POST_MEETING = load_stage_manifest("shepherd-post-meeting")
SHEPHERD_MEETING_DIAGRAM = load_stage_manifest("shepherd-meeting-diagram")
SHEPHERD_LEAD = load_stage_manifest("shepherd-lead")
SHEPHERD_CORRECT = load_stage_manifest("shepherd-correct")
SHEPHERD_DOCTOR = load_stage_manifest("shepherd-doctor")
SHEPHERD_DOCTOR_GITHUB_ISSUE = load_stage_manifest("shepherd-doctor-github-issue")


ALL_STAGES: tuple[StageSpec, ...] = (
    SHEPHERD_PRE_MEETING,
    SHEPHERD_BACKYARD_CHAT,
    SHEPHERD_POST_MEETING,
    SHEPHERD_MEETING_DIAGRAM,
    SHEPHERD_LEAD,
    SHEPHERD_CORRECT,
    SHEPHERD_DOCTOR,
    SHEPHERD_DOCTOR_GITHUB_ISSUE,
)
