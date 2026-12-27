"""会話の題名と改善要件の抽出で共用する実行条件。"""

from pathlib import Path

from doggies.domain.common.ports import EffortLevel, PermissionPolicy, current_effort_hint
from doggies.services.llm.ports import StageSpec


class StructuredChatContext:
    """会話を入力とするツールなしの構造化応答。"""

    def __init__(self, *, cwd: Path, spec: StageSpec, schema: dict) -> None:
        self._cwd = cwd
        self._spec = spec
        self._schema = schema

    def cwd(self) -> str:
        return str(self._cwd)

    def model_hint(self) -> str | None:
        return None

    def effort_hint(self) -> EffortLevel | None:
        return current_effort_hint()

    def system_prompt(self) -> str:
        return self._spec.system_prompt

    def allowed_tools(self) -> tuple[str, ...]:
        return self._spec.allowed_tools

    def permission_policy(self) -> PermissionPolicy:
        return self._spec.permission_policy

    def extra_args(self) -> dict[str, str | None]:
        return {}

    def output_schema(self) -> dict:
        return self._schema

    def env(self) -> dict[str, str]:
        return {}
