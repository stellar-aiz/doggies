"""``windows-tool-gate`` PreToolUse hook wiring（#1790 S3）。

S1（``tool_gate.path_within_roots``）と S2（``confinement.active_tool_gate_roots`` /
``Enforcement.isolation_class``）はそれぞれ独立にテスト済み。ここでは両者を配線した
``_build_permission_hook`` の file-path gate だけを見る:

- ``tool_gate_roots`` が渡ったときだけ file tool がパス判定を受ける
  （``None`` = tool-gate 配下ではない = 通常どおり declared-tools チェックのみ）。
- write 系 tool は ``write_roots``、read 系は ``read_roots`` を基準にする。
- ``Bash`` は tool_gate_roots の有無に関わらずパス判定を受けない。
- ``path_within_roots`` が例外を投げたら fail-closed（deny）。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, cast

import pytest

from claude_agent_sdk import HookContext, HookInput

from doggies.domain.common.permissions import NoBashPolicy
from doggies.services.llm.backend import claude as claude_module
from doggies.services.llm.backend.claude import ClaudeBackend, _build_permission_hook
from tests.services.llm.backend.test_claude import _CtxStub, _FakeRunLog, _spec


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    p = tmp_path / "proj"
    p.mkdir()
    (p / "work").mkdir()
    (tmp_path / "sibling").mkdir()
    return p


def _hook(*, tool_gate_roots, cwd):
    return _build_permission_hook(
        NoBashPolicy(),
        dog="shepherd",
        stage="listen",
        declared_tools=("Read", "Write", "Edit", "Glob", "Grep", "NotebookEdit", "Bash"),
        tool_gate_roots=tool_gate_roots,
        cwd=cwd,
    )


async def _call(hook, *, tool_name: str, tool_input: dict, tool_use_id: str) -> dict[str, Any]:
    hook_input = cast(HookInput, {"tool_name": tool_name, "tool_input": tool_input, "tool_use_id": tool_use_id})
    context = cast(HookContext, {"signal": None})
    result = await hook(hook_input, tool_use_id, context)
    return cast(dict[str, Any], result)


class TestFileToolPathGate:
    """``tool_gate_roots`` set: direct file tools are checked against roots."""

    @pytest.mark.asyncio
    async def test_read_in_project_passes(self, project: Path):
        hook = _hook(tool_gate_roots=((project,), (project / "work",)), cwd=str(project))
        out = await _call(hook, tool_name="Read", tool_input={"file_path": "notes.md"}, tool_use_id="t1")
        assert "hookSpecificOutput" not in out

    @pytest.mark.skipif(os.name != "nt", reason="Windows extended paths")
    @pytest.mark.asyncio
    @pytest.mark.parametrize("filename", ["notes.md", "slide.png", "slide.jpg"])
    @pytest.mark.parametrize("agent_id", [None, "child-agent"])
    async def test_read_extended_project_from_normal_path(self, project: Path, filename: str, agent_id: str | None):
        file = project / filename
        file.write_bytes(b"test")
        extended = Path("\\\\?\\" + str(project.resolve()))
        hook = _hook(tool_gate_roots=((extended,), (extended,)), cwd=str(extended))
        hook_input = cast(
            HookInput, {"tool_name": "Read", "tool_input": {"file_path": str(file)}, "agent_id": agent_id}
        )
        result = await hook(hook_input, "t1", cast(HookContext, {"signal": None}))
        assert "hookSpecificOutput" not in result

    @pytest.mark.asyncio
    async def test_read_outside_project_is_denied(self, project: Path):
        hook = _hook(tool_gate_roots=((project,), (project / "work",)), cwd=str(project))
        out = await _call(hook, tool_name="Read", tool_input={"file_path": "../sibling/secret"}, tool_use_id="t2")
        assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
        assert out["hookSpecificOutput"]["permissionDecisionReason"].startswith("path_outside_project")

    @pytest.mark.asyncio
    async def test_write_to_read_only_root_is_denied(self, project: Path):
        # read_roots=project (wide), write_roots=project/work (narrow) — a Write
        # outside work/ but inside project must still be denied.
        hook = _hook(tool_gate_roots=((project,), (project / "work",)), cwd=str(project))
        out = await _call(hook, tool_name="Write", tool_input={"file_path": "outside_work.md"}, tool_use_id="t3")
        assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
        assert out["hookSpecificOutput"]["permissionDecisionReason"].startswith("path_outside_project")

    @pytest.mark.asyncio
    async def test_write_inside_write_root_passes(self, project: Path):
        hook = _hook(tool_gate_roots=((project,), (project / "work",)), cwd=str(project))
        out = await _call(hook, tool_name="Write", tool_input={"file_path": "work/result.md"}, tool_use_id="t4")
        assert "hookSpecificOutput" not in out

    @pytest.mark.asyncio
    async def test_glob_without_path_passes(self, project: Path):
        # No path argument (e.g. Glob searching cwd) — nothing to gate.
        hook = _hook(tool_gate_roots=((project,), (project / "work",)), cwd=str(project))
        out = await _call(hook, tool_name="Glob", tool_input={"pattern": "*.md"}, tool_use_id="t5")
        assert "hookSpecificOutput" not in out

    @pytest.mark.asyncio
    async def test_denial_is_recorded(self, monkeypatch, project: Path):
        import doggies.services.runlog as runlog_mod

        fake = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
        hook = _hook(tool_gate_roots=((project,), (project / "work",)), cwd=str(project))
        await _call(hook, tool_name="Read", tool_input={"file_path": "../sibling/secret"}, tool_use_id="t6")
        assert len(fake.events) == 1
        ev = fake.events[0]
        assert ev["name"] == "permission_decision"
        assert ev["tool"] == "Read"
        assert ev["decision"] == "deny"
        assert ev["reason"] == "path_outside_project"
        assert ev["command_hint"] == "../sibling/secret"


class TestNoToolGate:
    """``tool_gate_roots=None`` (not under tool-gate, e.g. macOS/seatbelt): file
    tools are not path-gated — only Bash/tool-scope logic applies."""

    @pytest.mark.asyncio
    async def test_read_of_any_path_passes(self, project: Path):
        hook = _hook(tool_gate_roots=None, cwd=str(project))
        out = await _call(hook, tool_name="Read", tool_input={"file_path": "../sibling/secret"}, tool_use_id="t7")
        assert "hookSpecificOutput" not in out


class TestBashNeverPathGated:
    @pytest.mark.asyncio
    async def test_bash_ignores_tool_gate_roots(self, project: Path):
        hook = _hook(tool_gate_roots=((project,), (project / "work",)), cwd=str(project))
        out = await _call(hook, tool_name="Bash", tool_input={"command": "cat ../sibling/secret"}, tool_use_id="t8")
        # NoBashPolicy denies all Bash — but for the Bash reason, not the
        # file-path gate's reason.
        assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
        assert out["hookSpecificOutput"]["permissionDecisionReason"].startswith("no_bash_policy")


class TestFailClosed:
    """A security gate must not fail open on an unexpected error from
    ``path_within_roots``."""

    @pytest.mark.asyncio
    async def test_raising_path_within_roots_denies(self, monkeypatch, project: Path):
        import doggies.services.confinement.tool_gate as tool_gate_module

        def _boom(*_args: object, **_kwargs: object) -> bool:
            raise ValueError("boom")

        monkeypatch.setattr(tool_gate_module, "path_within_roots", _boom)
        hook = _hook(tool_gate_roots=((project,), (project / "work",)), cwd=str(project))
        out = await _call(hook, tool_name="Read", tool_input={"file_path": "notes.md"}, tool_use_id="t9")
        assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
        assert out["hookSpecificOutput"]["permissionDecisionReason"].startswith("path_outside_project")


class TestToolScopeIsolationClass:
    """``_record_tool_scope`` includes ``isolation_class`` derived from the
    active enforcement (#1790 S3)."""

    def test_defaults_to_os_kernel_on_seatbelt(self, monkeypatch):
        import doggies.services.runlog as runlog_mod

        fake = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
        monkeypatch.setattr(claude_module.sys, "platform", "darwin")
        monkeypatch.delenv("DOGGIES_CONFINEMENT", raising=False)

        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
        backend._record_tool_scope(backend._build_options())

        assert fake.events[0]["isolation_class"] == "os-kernel"

    def test_falls_back_to_unknown_on_unsupported_platform(self, monkeypatch):
        import doggies.services.runlog as runlog_mod

        fake = _FakeRunLog()
        monkeypatch.setattr(runlog_mod, "current_runlog", lambda: fake)
        monkeypatch.setattr(claude_module.sys, "platform", "some-unsupported-os")
        monkeypatch.delenv("DOGGIES_CONFINEMENT", raising=False)

        backend = ClaudeBackend(spec=_spec(), ctx=_CtxStub())
        backend._record_tool_scope(backend._build_options())

        assert fake.events[0]["isolation_class"] == "unknown"
