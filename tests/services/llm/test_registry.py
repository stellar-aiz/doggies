"""Registry collect + naming-convention tests (案 Y: 1 file = 1 stage、kebab-case)。

Verifies the per-dog ``stages.py`` catalogs are well-formed:

1. ``collect(husky_stages, shepherd_stages)`` returns the full 8-entry map.
   husky は継続対話の order 1 stage のみ（#1003 で 7 phase pipeline を廃止）。
   shepherd の stage は pre-meeting / backyard-chat / post-meeting / lead /
   correct / doctor（RunLog 診断）/ doctor-github-issue（診断→起票）。
2. Each ``StageSpec.name`` matches its Python variable name in upper-snake form
   (e.g. ``HUSKY_ISSUE_STRUCTURING ↔ "husky-issue-structuring"``) so a typo
   in either field is detected mechanically.
3. Duplicate names raise ``RegistryError``.
4. ``ALL_STAGES`` is not missing any locally-defined ``StageSpec``.
"""

from __future__ import annotations

import inspect

import pytest

from doggies.commands.doberman import stages as doberman_stages
from doggies.commands.shepherd import stages as shepherd_stages
from doggies.commands.husky import stages as husky_stages
from doggies.services.llm.ports import StageSpec
from doggies.services.llm.registry import RegistryError, collect


ALL_STAGE_MODULES = (husky_stages, shepherd_stages, doberman_stages)


class TestCollect:
    def test_collects_full_catalog(self):
        out = collect(*ALL_STAGE_MODULES)
        # husky 1 + shepherd 11 + doberman 7 = 19
        # husky: chat（#2402で承認専用stageを撤去）。
        # shepherd: pre-meeting + backyard-chat（#1347。会議中の助言の in-meeting は #3185 で撤去）
        #           + post-meeting + meeting-diagram（#2540 の会議の図解）+ lead
        #           + chat-minutes（#161 のチャットの議事録）
        #           + mention-question + mention-answer（#177 のメンションへの答え）
        #           + correct（#1277 の議事録メンテ継続対話）
        #           + doctor（RunLog 診断 verb）+ doctor-github-issue（診断 context を引き継ぐ起票 stage）。
        # doberman: reframe（#1947 の文脈メンテ継続対話。#1872 では shepherd の stage だった）
        #           + digest（#2669 の議事録の要点の書き出し）
        #           + tag-minutes（#3206 の議事録のメタデータの補完）
        #           + tag-work（#3210 の作業のメタデータ）
        #           + tag-data（#3212 のデータのメタデータ）+ tag-data-folder（#3501 のデータのフォルダのタグ）
        #           + bury（#3393 の MAINTENANCE.md のフォルダへしまう判断）。
        #           track（#3551）は Issue #113 で撤去。
        assert len(out) == 20  # 個人索引の提案・チャットの議事録・メンションへの答え（2 つ）を含む

    def test_husky_stage_names_present(self):
        out = collect(*ALL_STAGE_MODULES)
        assert "husky-chat" in out

    def test_shepherd_present(self):
        out = collect(*ALL_STAGE_MODULES)
        assert "shepherd-pre-meeting" in out
        assert "shepherd-in-meeting" not in out  # 会議中の助言の stage は #3185 で撤去
        assert "shepherd-post-meeting" in out
        assert "shepherd-lead" in out
        assert "shepherd-correct" in out
        assert "shepherd-reframe" not in out
        assert "shepherd-doctor" in out
        assert "shepherd-doctor-github-issue" in out

    def test_doberman_present(self):
        out = collect(*ALL_STAGE_MODULES)
        assert "doberman-reframe" in out
        assert "doberman-digest" in out
        assert "doberman-tag-minutes" in out
        assert "doberman-tag-work" in out
        assert "doberman-tag-data" in out
        assert "doberman-tag-data-folder" in out
        assert "doberman-tag-data-bundle" not in out  # 束の説明は Issue #90 で撤去
        assert "doberman-index" in out
        assert "doberman-bury" in out
        assert "doberman-track" not in out  # 探し方の候補の段は Issue #113 で撤去

    def test_duplicate_name_raises(self):
        """Two modules contributing the same ``StageSpec.name`` is a code-level
        bug — registry must surface it at startup, not at first use."""

        import types

        from doggies.commands.husky.stages import HUSKY_CHAT
        from doggies.domain.common.permissions import NoBashPolicy
        from doggies.services.llm.ports import StageModelConfig

        dup = StageSpec(
            name=HUSKY_CHAT.name,  # 衝突
            models=StageModelConfig(claude="opus"),
            allowed_tools=("Read",),
            permission_policy=NoBashPolicy(),
            agent_id="fake",
        )
        fake_module = types.ModuleType("fake_stages")
        fake_module.ALL_STAGES = (dup,)

        with pytest.raises(RegistryError) as excinfo:
            collect(husky_stages, fake_module)
        assert "husky-chat" in str(excinfo.value)

    def test_modules_without_all_stages_are_ignored(self):
        """``collect`` should tolerate package modules that don't define
        ``ALL_STAGES`` — useful during incremental migration."""

        import types

        empty = types.ModuleType("no_stages_here")
        out = collect(empty)
        assert out == {}


class TestNamingConvention:
    """Every ``StageSpec`` constant must follow ``UPPER_SNAKE`` ↔ ``kebab-case``.

    This catches typos like declaring ``HUSKY_ISSUE_STRUCTURING`` but writing
    ``name="husky-issue-strcuturing"`` — the registry would happily accept the
    misspelling and the bug would only surface when settings.json overrides
    stopped matching.

    案 Y: ``StageSpec.name`` は core/dogs/{dog}/{stage}.md の stage 識別子
    ({dog}-{stage}) と一致する kebab-case。Python 変数名はそれを upper-snake に
    変換した形 (e.g. ``husky-issue-structuring`` ↔ ``HUSKY_ISSUE_STRUCTURING``).
    """

    def _check_module(self, module):
        for var_name, value in inspect.getmembers(module):
            if not isinstance(value, StageSpec):
                continue
            expected = value.name.upper().replace("-", "_")
            assert var_name == expected, (
                f"{module.__name__}.{var_name} declares name={value.name!r}; expected variable name {expected!r}"
            )

    def test_husky(self):
        self._check_module(husky_stages)

    def test_shepherd(self):
        self._check_module(shepherd_stages)


class TestAllStagesCompleteness:
    """``ALL_STAGES`` tuple must include every locally-declared ``StageSpec``.

    Catches the "I defined a new stage but forgot to append it" failure mode
    that the explicit-tuple design otherwise leaves to manual review.
    """

    def _check_module(self, module):
        declared = set(getattr(module, "ALL_STAGES", ()))
        found = {value for _, value in inspect.getmembers(module) if isinstance(value, StageSpec)}
        assert declared == found, (
            f"{module.__name__}.ALL_STAGES is incomplete: "
            f"declared={[s.name for s in declared]}, found={[s.name for s in found]}"
        )

    def test_husky(self):
        self._check_module(husky_stages)

    def test_shepherd(self):
        self._check_module(shepherd_stages)
