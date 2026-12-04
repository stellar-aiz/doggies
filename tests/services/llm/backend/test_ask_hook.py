"""CLI の ask を「檻」と「stage の宣言」だけで allow / deny に畳む hook（#3141）。

doggies は headless で、Claude Code の「許可しますか」に答える人がいない。答えは
``PermissionRequest`` hook が決める: 檻の中 × ``os-kernel`` × 宣言済みの道具だけ allow。
"""

from __future__ import annotations

from typing import Any, cast

import pytest

from claude_agent_sdk import HookContext, HookInput

from doggies.services import confinement
from doggies.services import runlog as runlog_mod
from doggies.services.llm.backend.claude import _ask_path_denial, _build_ask_hook, _resolve_cli_ask
from tests.link_fixtures import make_symlink
from tests.services.llm.backend.test_claude import _FakeRunLog

DECLARED = frozenset({"Read", "Write", "Edit"})


class TestResolveCliAsk:
    def test_declared_tool_in_os_kernel_cage_is_allowed(self):
        assert _resolve_cli_ask(
            "Write", path_denial=None, declared=DECLARED, confined=True, isolation_class="os-kernel"
        ) == (
            "allow",
            "os_kernel_cage",
        )

    @pytest.mark.parametrize(
        ("isolation_class", "reason"),
        [("tool-layer", "tool_layer_cage"), ("unknown", "isolation_unknown"), ("", "isolation_unknown")],
    )
    def test_cage_that_is_not_os_kernel_is_denied(self, isolation_class, reason):
        assert _resolve_cli_ask(
            "Write", path_denial=None, declared=DECLARED, confined=True, isolation_class=isolation_class
        ) == (
            "deny",
            reason,
        )

    def test_outside_a_cage_is_denied_even_when_the_platform_default_is_os_kernel(self):
        """``isolation_class`` は檻の名前から引くだけで、檻が適用済みかは示さない。"""
        assert _resolve_cli_ask(
            "Write", path_denial=None, declared=DECLARED, confined=False, isolation_class="os-kernel"
        ) == (
            "deny",
            "not_confined",
        )

    def test_undeclared_tool_is_denied_in_os_kernel_cage(self):
        assert _resolve_cli_ask(
            "mcp__claude_ai_M365__search",
            path_denial=None,
            declared=DECLARED,
            confined=True,
            isolation_class="os-kernel",
        ) == ("deny", "tool_not_in_stage_scope")

    def test_empty_declaration_allows_nothing(self):
        """``tools: []`` の stage では PreToolUse の宣言チェックが働かず、MCP の ask がここへ届く。"""
        assert _resolve_cli_ask(
            "mcp__claude_ai_M365__search",
            path_denial=None,
            declared=frozenset(),
            confined=True,
            isolation_class="os-kernel",
        ) == ("deny", "tool_not_in_stage_scope")

    def test_declared_tool_without_an_inspectable_path_is_denied(self):
        """Bash の ask は、どこへ書くかをこの hook から確かめられない。"""
        assert _resolve_cli_ask(
            "Bash", path_denial=None, declared=DECLARED | {"Bash"}, confined=True, isolation_class="os-kernel"
        ) == ("deny", "not_a_file_tool")

    def test_path_denial_is_passed_through_as_the_reason(self):
        assert _resolve_cli_ask(
            "Write", path_denial="hidden_path", declared=DECLARED, confined=True, isolation_class="os-kernel"
        ) == ("deny", "hidden_path")


class TestAskPathDenial:
    """犬が書いた hook や task を、利用者の git やエディタが檻の外で動かさないための線。"""

    @pytest.mark.parametrize(
        "path",
        [
            "3_Work/a.md",
            "docs/git/readme.md",
            "a.b/c.d.md",
            "",
            ".",
            "売上120%.md",
            "50%〜80%.md",
            "a$.md",
            "report~2026.md",
        ],
    )
    def test_plain_paths_inside_the_project(self, tmp_path, path):
        assert _ask_path_denial(path, str(tmp_path)) is None

    def test_absolute_path_inside_the_project(self, tmp_path):
        assert _ask_path_denial(str(tmp_path / "3_Work" / "a.md"), str(tmp_path)) is None

    @pytest.mark.parametrize(
        "path",
        [
            ".git/hooks/pre-commit",
            ".vscode/tasks.json",
            ".claude/settings.json",
            "sub/.GIT/config",
            ".mcp.json",
            "repo/.envrc",
            ".mise.toml",
            ".pre-commit-config.yaml",
            ".github/workflows/ci.yml",
            ".doggies/notes.md",
        ],
    )
    def test_hidden_names(self, tmp_path, path):
        assert _ask_path_denial(path, str(tmp_path)) == "hidden_path"

    @pytest.mark.parametrize("path", ["../other/a.md", "3_Work/../../a.md", "/etc/hosts"])
    def test_paths_outside_the_project(self, tmp_path, path):
        assert _ask_path_denial(path, str(tmp_path)) == "path_outside_project"

    @pytest.mark.parametrize(
        "path",
        [
            "GIT~1/hooks/x",
            "docs/a.md:stream",
            "docs./a.md",
            "docs /a.md",
            "a.md.",
            "~/notes.md",
            "~user/notes.md",
            "a$HOME.md",
            "${HOME}/a.md",
            "%USERPROFILE%/a.md",
            "GIT~12/hooks/x",
            "PROGRA~1.md",
        ],
    )
    def test_spellings_resolved_differently_by_the_cli_or_windows(self, tmp_path, path):
        """CLI は ``~`` をホームへ解き、Windows は末尾の ``.`` や 8.3 短縮名を別の名前へ解く。"""
        assert _ask_path_denial(path, str(tmp_path)) == "path_alias_spelling"

    def test_symlink_into_a_hidden_directory(self, tmp_path):
        (tmp_path / ".git" / "hooks").mkdir(parents=True)
        make_symlink(tmp_path / "plain", tmp_path / ".git", target_is_directory=True)

        assert _ask_path_denial("plain/hooks/pre-commit", str(tmp_path)) == "hidden_path"

    def test_project_under_a_hidden_ancestor_is_judged_from_the_project_root(self, tmp_path):
        project = tmp_path / ".hidden" / "proj"
        project.mkdir(parents=True)

        assert _ask_path_denial("3_Work/a.md", str(project)) is None


async def _ask(hook, tool_name: str, path: str = "3_Work/a.md") -> dict[str, Any]:
    hook_input = cast(
        HookInput,
        {"tool_name": tool_name, "tool_input": {"file_path": path}, "tool_use_id": "t1", "agent_id": "a1"},
    )
    return cast(dict[str, Any], await hook(hook_input, "t1", cast(HookContext, {"signal": None})))


@pytest.fixture
def fake_runlog(monkeypatch):
    fake = _FakeRunLog()
    monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
    return fake


def _in_cage(monkeypatch, enforcement: str) -> None:
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    monkeypatch.setenv(confinement.CONFINEMENT_ENV, enforcement)


class TestAskHook:
    @pytest.mark.asyncio
    async def test_allow_is_returned_and_recorded(self, monkeypatch, fake_runlog, tmp_path):
        _in_cage(monkeypatch, "seatbelt")
        hook = _build_ask_hook(dog="husky", stage="chat", declared=frozenset({"Write"}), cwd=str(tmp_path))

        out = await _ask(hook, "Write")

        assert out["hookSpecificOutput"] == {"hookEventName": "PermissionRequest", "decision": {"behavior": "allow"}}
        assert fake_runlog.events == [
            {
                "name": "cli_ask_resolved",
                "stage": "chat",
                "level": "info",
                "dog": "husky",
                "tool": "Write",
                "tool_use_id": "t1",
                "agent_id": "a1",
                "agent_type": None,
                "decision": "allow",
                "reason": "os_kernel_cage",
                "isolation_class": "os-kernel",
                "confined": True,
            }
        ]

    @pytest.mark.asyncio
    async def test_tool_use_id_falls_back_to_the_callback_argument(self, monkeypatch, fake_runlog, tmp_path):
        """実 CLI の ``PermissionRequest`` 入力には ``tool_use_id`` が無かった（2026-11-12 実測）。"""
        _in_cage(monkeypatch, "seatbelt")
        hook = _build_ask_hook(dog="husky", stage="chat", declared=frozenset({"Write"}), cwd=str(tmp_path))

        await hook(cast(HookInput, {"tool_name": "Write"}), "toolu_arg", cast(HookContext, {"signal": None}))

        assert fake_runlog.events[0]["tool_use_id"] == "toolu_arg"

    @pytest.mark.asyncio
    async def test_tool_layer_cage_denies_with_guidance(self, monkeypatch, fake_runlog, tmp_path):
        _in_cage(monkeypatch, "windows-tool-gate")
        hook = _build_ask_hook(dog="husky", stage="chat", declared=frozenset({"Write"}), cwd=str(tmp_path))

        out = await _ask(hook, "Write")

        decision = out["hookSpecificOutput"]["decision"]
        assert decision["behavior"] == "deny"
        assert decision["message"].startswith("tool_layer_cage: ")
        assert "承認を求めてはならない" in decision["message"]
        assert "stage の権限設計" not in decision["message"]
        (event,) = fake_runlog.events
        assert (event["decision"], event["reason"], event["isolation_class"], event["level"]) == (
            "deny",
            "tool_layer_cage",
            "tool-layer",
            "warn",
        )

    @pytest.mark.asyncio
    async def test_unconfined_run_denies(self, monkeypatch, fake_runlog, tmp_path):
        monkeypatch.delenv(confinement.IN_CONTAINER_ENV, raising=False)
        monkeypatch.setenv(confinement.CONFINEMENT_ENV, "seatbelt")
        hook = _build_ask_hook(dog="husky", stage="chat", declared=frozenset({"Write"}), cwd=str(tmp_path))

        out = await _ask(hook, "Write")

        assert out["hookSpecificOutput"]["decision"]["behavior"] == "deny"
        assert fake_runlog.events[0]["reason"] == "not_confined"
        assert fake_runlog.events[0]["confined"] is False

    @pytest.mark.asyncio
    async def test_path_is_read_from_the_tool_input(self, monkeypatch, fake_runlog, tmp_path):
        _in_cage(monkeypatch, "seatbelt")
        hook = _build_ask_hook(dog="husky", stage="chat", declared=frozenset({"Write"}), cwd=str(tmp_path))

        out = await _ask(hook, "Write", ".vscode/tasks.json")

        assert out["hookSpecificOutput"]["decision"]["behavior"] == "deny"
        assert fake_runlog.events[0]["reason"] == "hidden_path"

    @pytest.mark.asyncio
    async def test_no_runlog_still_answers(self, monkeypatch, tmp_path):
        _in_cage(monkeypatch, "seatbelt")
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: None)
        hook = _build_ask_hook(dog="husky", stage="chat", declared=frozenset({"Write"}), cwd=str(tmp_path))

        assert (await _ask(hook, "Write"))["hookSpecificOutput"]["decision"]["behavior"] == "allow"
