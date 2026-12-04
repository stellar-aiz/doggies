"""Doberman-owned stage inputs for its conversation and isolated digest calls."""

from __future__ import annotations
from pathlib import Path
from doggies.domain.common.ports import EffortLevel, PermissionPolicy, current_effort_hint
from doggies.services.llm.ports import StageSpec
from doggies.services.llm.ports import InProcessTool


class StageContext:
    """StageSpec and optional resume/tools implement the generic StageContext port."""

    def __init__(
        self,
        *,
        cwd: Path,
        spec: StageSpec,
        backend_name: str,
        resume_session_id: str | None,
        requested_session_id: str | None = None,
        mcp_servers: dict[str, object] | None = None,
        codex_mcp_config: dict | None = None,
        custom_tools: list[InProcessTool] | None = None,
        memory_access: str = "none",
        without_execution_environment: bool = False,
    ) -> None:
        self._cwd = cwd
        self._spec = spec
        self._backend_name = backend_name
        self._resume_session_id = resume_session_id
        self._requested_session_id = requested_session_id
        self._mcp_servers = mcp_servers or {}
        self._codex_mcp_config = codex_mcp_config
        self._custom_tools = custom_tools or []
        self._memory_access = memory_access
        self._without_execution_environment = without_execution_environment

    def cwd(self) -> str:
        return str(self._cwd)

    def model_hint(self) -> str | None:
        return None

    def effort_hint(self) -> EffortLevel | None:
        return current_effort_hint()

    def system_prompt(self) -> str:
        return self._spec.system_prompt

    def allowed_tools(self) -> tuple[str, ...]:
        # custom_tools の許可名は backend が custom_tools() から 1 回だけ足す（#3592）。
        return self._spec.allowed_tools

    def permission_policy(self) -> PermissionPolicy:
        return self._spec.permission_policy

    def mcp_servers(self) -> dict[str, object]:
        return dict(self._mcp_servers)

    def codex_mcp_config(self) -> dict | None:
        return self._codex_mcp_config

    def custom_tools(self) -> list[InProcessTool]:
        return self._custom_tools

    def without_execution_environment(self) -> bool:
        return self._without_execution_environment

    def memory_access(self) -> str:
        return self._memory_access

    def extra_args(self) -> dict[str, str | None]:
        return {}

    def resume_session_id(self) -> str | None:
        return self._resume_session_id

    def requested_session_id(self) -> str | None:
        return self._requested_session_id

    def output_schema(self) -> dict | None:
        # 対話応答は自由文。構造化出力は要求しない。
        return None

    def env(self) -> dict[str, str]:
        return {}
