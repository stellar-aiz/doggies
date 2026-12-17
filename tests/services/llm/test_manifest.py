"""Tests for manifest.py — load_stage_manifest."""

from __future__ import annotations

import pytest

from doggies.services.llm import manifest
from doggies.services.llm.manifest import ManifestError, load_stage_manifest


class TestLoadStageManifest:
    def test_shepherd_stage_lifecycles_are_split(self):
        assert load_stage_manifest("shepherd-pre-meeting").requires_persistent_conversation is False
        assert load_stage_manifest("shepherd-backyard-chat").requires_persistent_conversation is True

    def test_husky_chat_allows_web_search_and_fetch(self):
        spec = load_stage_manifest("husky-chat")
        assert {"WebSearch", "WebFetch"} <= set(spec.allowed_tools)

    def test_husky_chat_requires_persistent_conversation(self):
        assert load_stage_manifest("husky-chat").requires_persistent_conversation is True

    def test_husky_chat_execution_limits_are_typed(self):
        spec = load_stage_manifest("husky-chat")

        assert spec.execution_limits is not None
        assert spec.execution_limits.max_turns == 200
        assert spec.execution_limits.max_cost_usd == 20.0
        assert spec.execution_limits.task_tokens is None
        assert spec.execution_limits.max_model_responses == 200
        assert spec.execution_limits.max_duration_seconds == 1800
        assert spec.execution_limits.subagents is not None
        assert spec.execution_limits.subagents.max_depth == 1
        assert spec.execution_limits.subagents.max_concurrent == 4
        assert spec.execution_limits.subagents.max_total == 4

    def test_post_meeting_names_its_entry_skill(self):
        """#2770: 議事録 stage は最初の turn で ``meeting-minutes`` を名指しする。宣言は leaf 名だけ。"""
        spec = load_stage_manifest("shepherd-post-meeting")
        assert spec.entry_skill == "meeting-minutes"
        assert spec.entry_skill in spec.skill_names and "Skill" in spec.allowed_tools

    def test_only_post_meeting_declares_an_entry_skill(self):
        from doggies.assets import dog_md_paths

        declared = {agent_id for agent_id in dog_md_paths() if load_stage_manifest(agent_id).entry_skill}
        assert declared == {"shepherd-post-meeting"}

    @pytest.mark.parametrize(
        ("frontmatter", "fragment"),
        [
            ("tools: [Read, Skill]\nentry_skill: no-such-skill\n", "is not a skill of this dog"),
            ("tools: [Read]\nentry_skill: meeting-minutes\n", "requires ``Skill``"),
            ("tools: [Read, Skill]\nentry_skill: [meeting-minutes]\n", "must be one skill name"),
        ],
    )
    def test_entry_skill_is_checked_at_import_time(self, tmp_path, monkeypatch, frontmatter, fragment):
        """#2770: 自犬の skill に無い・``Skill`` 未許可・1 つでない宣言は起動前に止める。"""
        stage = tmp_path / "fake-stage.md"
        stage.write_text(f"---\nname: fake-stage\n{frontmatter}---\npersona\n", encoding="utf-8")
        monkeypatch.setattr(manifest, "agent_file_source_path", lambda _agent_id: stage)
        monkeypatch.setattr(manifest, "declared_skill_names", lambda _agent_id: ("meeting-minutes",))

        with pytest.raises(ManifestError) as excinfo:
            load_stage_manifest("fake-stage")
        assert fragment in str(excinfo.value)

    def test_every_stage_loads(self):
        from doggies.assets import dog_md_paths

        for agent_id in dog_md_paths():
            load_stage_manifest(agent_id)

    @pytest.mark.parametrize("effort", [None, "low", "medium", "high"])
    def test_effort_is_optional_and_typed(self, tmp_path, monkeypatch, effort):
        stage = tmp_path / "fake-stage.md"
        effort_line = "" if effort is None else f"effort: {effort}\n"
        stage.write_text(f"---\nname: fake-stage\n{effort_line}---\npersona\n", encoding="utf-8")
        monkeypatch.setattr(manifest, "agent_file_source_path", lambda _agent_id: stage)

        assert load_stage_manifest("fake-stage").effort == effort

    @pytest.mark.parametrize("raw", ["xhigh", "unknown", "123", "{level: low}"])
    def test_invalid_effort_fails_fast(self, tmp_path, monkeypatch, raw):
        stage = tmp_path / "fake-stage.md"
        stage.write_text(f"---\nname: fake-stage\neffort: {raw}\n---\npersona\n", encoding="utf-8")
        monkeypatch.setattr(manifest, "agent_file_source_path", lambda _agent_id: stage)

        with pytest.raises(ManifestError) as excinfo:
            load_stage_manifest("fake-stage")

        assert "fake-stage" in str(excinfo.value)
        assert "effort" in str(excinfo.value)
        assert repr({"level": "low"}) in str(excinfo.value) if raw.startswith("{") else raw in str(excinfo.value)


class TestExecutionLimits:
    def _load(self, tmp_path, monkeypatch, yaml: str):
        stage = tmp_path / "fake-stage.md"
        stage.write_text(f"---\nname: fake-stage\n{yaml}---\npersona\n", encoding="utf-8")
        monkeypatch.setattr(manifest, "agent_file_source_path", lambda _agent_id: stage)
        return load_stage_manifest("fake-stage")

    def test_unspecified_stage_preserves_previous_behavior(self, tmp_path, monkeypatch):
        assert self._load(tmp_path, monkeypatch, "").execution_limits is None

    def test_all_fields_are_loaded(self, tmp_path, monkeypatch):
        spec = self._load(
            tmp_path,
            monkeypatch,
            """execution_limits:
  max_turns: 12
  max_cost_usd: 20.5
  task_tokens: 300000
  subagents:
    max_depth: 1
    max_concurrent: 2
    max_total: 3
""",
        )
        assert spec.execution_limits is not None
        assert spec.execution_limits.max_turns == 12
        assert spec.execution_limits.max_cost_usd == 20.5
        assert spec.execution_limits.task_tokens == 300_000
        assert spec.execution_limits.subagents is not None
        assert spec.execution_limits.subagents.max_total == 3

    @pytest.mark.parametrize(
        "yaml",
        [
            "execution_limits: 10\n",
            "execution_limits:\n  typo: 1\n",
            "execution_limits:\n  subagents: 4\n",
            "execution_limits:\n  subagents:\n    typo: 1\n",
            "execution_limits:\n  max_turns: true\n",
            "execution_limits:\n  max_turns: 0\n",
            "execution_limits:\n  max_cost_usd: -1\n",
            "execution_limits:\n  max_cost_usd: .inf\n",
            "execution_limits:\n  task_tokens: -1\n",
            "execution_limits:\n  subagents:\n    max_depth: -1\n",
            "execution_limits:\n  subagents:\n    max_concurrent: 5\n    max_total: 4\n",
        ],
    )
    def test_invalid_values_fail_fast(self, tmp_path, monkeypatch, yaml):
        with pytest.raises(ManifestError) as excinfo:
            self._load(tmp_path, monkeypatch, yaml)

        assert "execution_limits" in str(excinfo.value)


class TestSchemaPlaceholderRejected:
    """schema は body に埋め込まず output_schema() で渡す。書き戻しは読み込み時に止める（#2260）。"""

    def test_placeholder_in_body_raises_with_stage_name(self, tmp_path, monkeypatch):
        stage = tmp_path / "fake-stage.md"
        stage.write_text("---\nname: fake-stage\n---\nprefix {{schema:shepherd_advice}} suffix\n", encoding="utf-8")
        monkeypatch.setattr(manifest, "agent_file_source_path", lambda _agent_id: stage)

        with pytest.raises(ManifestError) as excinfo:
            load_stage_manifest("fake-stage")

        assert excinfo.value.agent_id == "fake-stage"
        assert "fake-stage" in str(excinfo.value)
        assert "{{schema:" in str(excinfo.value)


class TestSkillNames:
    """``StageSpec.skill_names`` は自犬の道具箱だけを載せる（#1483）。

    user scope（``~/.claude/skills/``）は全犬 + ユーザー手置きが flat に同居する
    共有空間なので、ここが漏れると犬が他犬の skill を掴む（#1479 で報告された
    「husky が他犬の PPT 描画スキルを掴む」経路）。

    ``core/skills/`` から独立に導出した leaf 名との**一致**を全 stage で要求する
    ことが、他犬の skill と manifest 外（ユーザー手置き）の両方を同時に締め出す
    ゲートになっている（後者に opt-in 口は作らない、という仕様判断）。
    """

    def _leaf_names(self, dog: str) -> set[str]:
        from doggies.assets import SKILLS_DIR

        return {skill_md.parent.name for skill_md in (SKILLS_DIR / dog).rglob("SKILL.md")}

    @pytest.mark.parametrize(
        "foreign",
        ["make-3points-pptx", "manage-pptx", "meeting-minutes", "sniff"],
    )
    def test_husky_chat_excludes_other_dogs_skills(self, foreign):
        spec = load_stage_manifest("husky-chat")
        assert foreign not in spec.skill_names

    def test_shepherd_stages_share_one_pinned_toolbox(self):
        # #1532: shepherd の道具は pin した数だけ。``core/skills/shepherd/basic/{pre-meeting,post-meeting}/``
        # の分割は人間向けの整理でしかなく、``_iter_skill_leaves`` は leaf 名だけを集めるので、
        # 置いた瞬間に **全 stage** の listing に載る。実際 #878 で凍結したはずの MUTATING な skill
        # （議事録から GitHub Issue を起票する）が会議中の listen に 4 か月間露出し続けた。
        # 期待値を実名で pin し、道具が増減したら必ずここが落ちるようにする — 増やす側に
        # 「会議中の listen からも見える」ことを自覚させるのが目的。
        # ``meeting-diagram``（#2536）は議事録から図解 HTML を応答本文で返すだけで、ファイルも外部も
        # 触らない（MUTATING でない）ので、会議中に見えても害は無い。
        from doggies.commands.shepherd.stages import ALL_STAGES

        with_toolbox = [spec for spec in ALL_STAGES if "Skill" in spec.allowed_tools]
        assert with_toolbox, "Skill を宣言する shepherd stage が 1 つも無い"
        for spec in with_toolbox:
            assert set(spec.skill_names) == {"lead", "load-context", "meeting-diagram", "meeting-minutes"}, spec.name

    def test_every_skill_declaring_stage_has_a_non_empty_toolbox(self):
        from doggies.assets import AGENT_SKILL_DIRS, dog_md_paths

        for agent_id in dog_md_paths():
            spec = load_stage_manifest(agent_id)
            if "Skill" not in spec.allowed_tools:
                continue
            assert spec.skill_names, (
                f"Stage {agent_id!r} は Skill を宣言しているのに道具箱が空 — "
                f"AGENT_SKILL_DIRS への登録漏れ（現在: {AGENT_SKILL_DIRS.get(agent_id)}）"
            )
            own = set().union(*(self._leaf_names(d) for d in AGENT_SKILL_DIRS[agent_id]))
            # 等号を保つことが「他犬の skill と手置き skill を同時に締め出す」ゲートなので、
            # 包含（<=）へは緩めない（#1483）。
            assert set(spec.skill_names) == own

    def test_husky_chat_sees_consulting_slides_and_not_the_official_route(self):
        """#2946: PPTX を作る・直す経路は consulting-slides だけ。公式 PPTX スキルと意匠スキルは候補に無い。"""
        spec = load_stage_manifest("husky-chat")
        assert "consulting-slides" in spec.skill_names
        assert "document-skills:pptx" not in spec.skill_names
        assert "stellar-deck-design" not in spec.skill_names

    def test_husky_chat_sees_the_excel_rules(self):
        # Excel の規約層（#2941）。公式 xlsx の allow-list 追加は SBOM・canary と併せて別途行う。
        spec = load_stage_manifest("husky-chat")
        assert "consulting-excel-rules" in spec.skill_names


#: 全 stage の ``permission_mode`` の解決結果（#2320 で導き方を足す前に採った）。導き方を変えても値は変わらない。
_PERMISSION_MODES = {
    "doberman-digest": "default",
    "doberman-reframe": "acceptEdits",
    "doberman-tag-minutes": "default",
    "doberman-tag-work": "default",
    "doberman-tag-data": "default",
    "doberman-tag-data-folder": "default",
    "doberman-index": "default",
    "doberman-bury": "default",
    "project-restructure": "default",
    "chat-title": "default",
    "shepherd-backyard-chat": "default",
    "shepherd-chat-minutes": "default",
    "shepherd-mention-question": "default",
    "shepherd-mention-answer": "default",
    "shepherd-correct": "acceptEdits",
    "shepherd-doctor": "default",
    "shepherd-doctor-github-issue": "default",
    "shepherd-lead": "default",
    "shepherd-meeting-diagram": "default",
    "shepherd-post-meeting": "default",
    "shepherd-pre-meeting": "default",
    "husky-chat": "acceptEdits",
}


def test_permission_mode_of_every_stage_is_unchanged() -> None:
    """[LOGIC] ``permission_mode`` を ``requires.file_write`` から導くようにしても、全 stage の解決結果は同じ。"""
    from doggies.assets import dog_md_paths

    assert {sid: load_stage_manifest(sid).permission_mode for sid in sorted(dog_md_paths())} == _PERMISSION_MODES


@pytest.mark.parametrize(
    ("frontmatter", "expected"),
    [
        ({"requires": {"file_write": True}}, "acceptEdits"),
        ({"requires": {"file_write": False}}, "default"),
        ({}, "default"),
        ({"permission_mode": "default", "requires": {"file_write": True}}, "default"),
        ({"permission_mode": "acceptEdits"}, "acceptEdits"),
    ],
)
def test_permission_mode_is_derived_from_file_write_when_not_declared(frontmatter, expected) -> None:
    """[LOGIC] 明示していない stage は、ファイルを書くなら ``acceptEdits``（provider の設定は本体が導く。#2310 §8）。"""
    from doggies.services.llm.manifest import _resolve_permission_mode

    assert _resolve_permission_mode(frontmatter) == expected


def test_response_stream_is_separate_opt_in(tmp_path, monkeypatch):
    stage = tmp_path / "fake-stage.md"
    stage.write_text("---\nname: fake-stage\nrequires:\n  response_stream: true\n---\npersona\n")
    monkeypatch.setattr(manifest, "agent_file_source_path", lambda _: stage)
    spec = load_stage_manifest("fake-stage")
    assert spec.requires_response_stream
    assert not spec.requires_persistent_conversation


def test_only_the_mention_stages_check_the_exact_tools():
    """#177: 照合すると、利用者のコネクタが見えるだけで止まる。ほかの犬の stage には効かせない。"""
    from doggies.assets import dog_md_paths

    assert {agent_id for agent_id in dog_md_paths() if load_stage_manifest(agent_id).requires_exact_tools} == {
        "shepherd-mention-question",
        "shepherd-mention-answer",
    }


def test_conversations_enable_response_stream():
    from doggies.assets import dog_md_paths

    assert {agent_id for agent_id in dog_md_paths() if load_stage_manifest(agent_id).requires_response_stream} == {
        "doberman-reframe",
        "husky-chat",
    }
