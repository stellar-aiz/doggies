"""Every stage's ``tools:`` declaration is now its actual tool ceiling (#1484).

``ClaudeAgentOptions.tools`` is built straight from ``tools:`` frontmatter, and
the ``claude`` CLI **silently drops names it doesn't recognise** — ``--tools
Read,BogusTool`` yields ``["Read"]`` with no error. A typo therefore removes a
capability at runtime with nothing in the logs, so the vocabulary is pinned
here instead.

The names below are the CLI's **display** names — what a stage's ``tools:``
declaration must spell, because that is what the ``PreToolUse`` hook in
``backend/claude.py`` receives as ``tool_name`` and matches the declaration
against. Do NOT validate a candidate name by checking that ``--tools`` accepts
it: ``--tools`` also accepts the CLI's older *internal* names and silently
normalises them, and the init message echoes the internal name back, so both
look fine while the hook denies every call with ``tool_not_in_stage_scope``.
That is exactly how ``Task`` (the internal name; the tool is presented to the
model as ``Agent``) sat here as an accepted name while making the sub-agent
unusable in all five stages that declared it (#1823). Confirm a new name by
observing what the model itself calls the tool.
"""

from __future__ import annotations

import pytest

from doggies.assets import dog_md_paths
from doggies.services.llm.manifest import load_stage_manifest


# Built-in tool names doggies stages may declare. Deliberately a subset of what
# the CLI ships: a name absent here is either a typo or a capability nobody has
# argued for yet, and adding one should be a reviewed decision rather than a
# silent drift.
KNOWN_BUILTIN_TOOLS = frozenset(
    {
        "Agent",
        "Bash",
        "Edit",
        "Glob",
        "Grep",
        "NotebookEdit",
        "Read",
        "Skill",
        "WebFetch",
        "WebSearch",
        "Write",
    }
)

# Tools that hand a stage a *discovery* path to whatever the host account has
# connected (claude.ai MCP connectors etc.). ``shepherd correct`` reached
# SharePoint through ``ToolSearch`` while declaring only file tools — the
# concrete incident behind #1484. Declaring one of these is a decision about
# the stage's blast radius, so it has to break this test first.
DISCOVERY_TOOLS = frozenset({"ToolSearch"})


ALL_AGENT_IDS = sorted(dog_md_paths())


def _declared_tools(agent_id: str) -> tuple[str, ...]:
    return load_stage_manifest(agent_id).allowed_tools


class TestDeclaredToolVocabulary:
    @pytest.mark.parametrize("agent_id", ALL_AGENT_IDS)
    def test_only_known_names(self, agent_id):
        unknown = [
            tool
            for tool in _declared_tools(agent_id)
            # ``mcp__{server}__{tool}`` names are synthesised by dogs at runtime
            # rather than declared in frontmatter, but tolerate them defensively.
            if not tool.startswith("mcp__") and tool not in KNOWN_BUILTIN_TOOLS
        ]
        assert not unknown, (
            f"{agent_id} declares unknown tool(s) {unknown}. The CLI drops unrecognised "
            f"names silently, so this would remove the capability at runtime. Fix the "
            f"spelling, or add the name to KNOWN_BUILTIN_TOOLS if it is a real tool."
        )

    @pytest.mark.parametrize("agent_id", ALL_AGENT_IDS)
    def test_no_discovery_tools(self, agent_id):
        declared = set(_declared_tools(agent_id)) & DISCOVERY_TOOLS
        assert not declared, (
            f"{agent_id} declares {sorted(declared)}, which lets the stage discover and "
            f"call tools nobody declared (account-level MCP connectors included). See #1484."
        )


class TestDeclarationIsSelfConsistent:
    """A stage's other frontmatter keys imply tools it must actually declare.

    While ``tools:`` was only an auto-approve list these could disagree without
    visible harm — a stage declared ``["Read"]``, required skill
    discovery, and happily invoked ``Skill`` 236 times anyway. Now the same
    disagreement silently removes the capability, so it has to fail here.
    """

    @pytest.mark.parametrize("agent_id", ALL_AGENT_IDS)
    def test_skill_discovery_implies_skill_tool(self, agent_id):
        spec = load_stage_manifest(agent_id)
        if not spec.requires_skill_discovery:
            pytest.skip("stage does not require skill discovery")
        assert "Skill" in spec.allowed_tools, (
            f"{agent_id} sets `requires.skill_discovery: true` but omits `Skill` from tools:, "
            f"so the skills it installs can never be invoked."
        )

    @pytest.mark.parametrize("agent_id", ALL_AGENT_IDS)
    def test_no_bash_policy_matches_bash_declaration(self, agent_id):
        # The inverse direction only: a stage may pick a Bash-permitting policy
        # defensively without declaring Bash, but declaring
        # Bash under NoBashPolicy is always a contradiction — the tool would
        # exist purely to be denied on every call.
        from doggies.domain.common.permissions import NoBashPolicy

        spec = load_stage_manifest(agent_id)
        if isinstance(spec.permission_policy, NoBashPolicy):
            assert "Bash" not in spec.allowed_tools, (
                f"{agent_id} declares Bash under `permission_policy: no_bash`; every call would "
                f"be denied, which is exactly the wasted-turn loop #1484 removed."
            )


class TestEveryStageIsCovered:
    def test_catalog_is_not_empty(self):
        # Guards the parametrisation itself: if ``dog_md_paths`` ever returns
        # nothing, the tests above would vacuously pass.
        # 下限は #1532 の shepherd stage 撤去で 25 → 24、pug 撤去で 16、
        # #1870 の進捗管理犬 5 stage 撤去で 11。
        assert len(ALL_AGENT_IDS) >= 11
