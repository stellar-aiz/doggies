"""Shepherd ``StageSpec`` catalog (案 Y: agent .md frontmatter 由来)。

Stage 設定の実態は ``core/dogs/shepherd/*.md``
の YAML frontmatter にある。本モジュールは ``load_stage_manifest`` で読み出した
``StageSpec`` インスタンスを ``ALL_STAGES`` に並べる薄い宣言層。

shepherd は同じ persona (世界最高峰の戦略コンサルタント) が複数の session
lifecycle を担う 1:N 構造。案 Y では物理的にファイル分割し、persona body は
各ファイルに重複させつつ、stage 固有の指示を局所化する。

``shepherd-pre-meeting`` は one-shot、``shepherd-post-meeting`` は one-shot で動く。
``shepherd-backyard-chat``（#1353）は listen 中のバックヤード質問を受ける persistent
conversation。会議中の助言の stage（``shepherd-in-meeting``）は #3185 で無くなった。
``shepherd-lead`` は会議事前準備の one-shot stage (#764)。
``shepherd-meeting-diagram`` は書き終えた議事録から会議の図解 HTML を作る one-shot stage（#2540）。
``shepherd-chat-minutes`` は取り込んだチャットの 1 日分の会話から議事録の本文を書く one-shot stage（#161）。
``shepherd-correct``（議事録メンテ、#1277）は継続対話の 1 ターンを担い、``commands/edit_turn.py``
の共有ランナーで動く（文脈メンテ reframe は #1947 で doberman へ移った）。
``shepherd-mention-question`` / ``shepherd-mention-answer`` は、チャットのメンションに答える 2 段（#177）。スレッドを
読む役と案件を読む役を分けるため、1 つの stage にしない（``mention_answer``）。
"""

from __future__ import annotations

from doggies.services.llm.manifest import load_stage_manifest
from doggies.services.llm.ports import StageSpec


SHEPHERD_PRE_MEETING = load_stage_manifest("shepherd-pre-meeting")
SHEPHERD_BACKYARD_CHAT = load_stage_manifest("shepherd-backyard-chat")
SHEPHERD_POST_MEETING = load_stage_manifest("shepherd-post-meeting")
SHEPHERD_MEETING_DIAGRAM = load_stage_manifest("shepherd-meeting-diagram")
SHEPHERD_CHAT_MINUTES = load_stage_manifest("shepherd-chat-minutes")
SHEPHERD_MENTION_QUESTION = load_stage_manifest("shepherd-mention-question")
SHEPHERD_MENTION_ANSWER = load_stage_manifest("shepherd-mention-answer")
SHEPHERD_LEAD = load_stage_manifest("shepherd-lead")
SHEPHERD_CORRECT = load_stage_manifest("shepherd-correct")
SHEPHERD_DOCTOR = load_stage_manifest("shepherd-doctor")
SHEPHERD_DOCTOR_GITHUB_ISSUE = load_stage_manifest("shepherd-doctor-github-issue")


ALL_STAGES: tuple[StageSpec, ...] = (
    SHEPHERD_PRE_MEETING,
    SHEPHERD_BACKYARD_CHAT,
    SHEPHERD_POST_MEETING,
    SHEPHERD_MEETING_DIAGRAM,
    SHEPHERD_CHAT_MINUTES,
    SHEPHERD_MENTION_QUESTION,
    SHEPHERD_MENTION_ANSWER,
    SHEPHERD_LEAD,
    SHEPHERD_CORRECT,
    SHEPHERD_DOCTOR,
    SHEPHERD_DOCTOR_GITHUB_ISSUE,
)
