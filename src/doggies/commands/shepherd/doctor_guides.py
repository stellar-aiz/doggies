"""Read-only access to the bundled guides selected by Shepherd doctor."""

from __future__ import annotations

import re
import sys
from pathlib import Path

from doggies.assets import DOCTOR_DIR
from doggies.services.llm.ports import ExternalTool, InProcessTool

SERVER = "shepherd_doctor"
READ_GUIDE = "read_guide"
GUIDE_ID = r"(?:shepherd|shared)/[a-z0-9-]+\.md"
DESCRIPTION = "診断の索引にある節 ID を指定し、その手引きの本文を読みます。"
SCHEMA = {
    "type": "object",
    "properties": {"guide_id": {"type": "string"}},
    "required": ["guide_id"],
    "additionalProperties": False,
}


class GuideReader:
    def __init__(self, guide_ids: set[str], *, root: Path = DOCTOR_DIR) -> None:
        self._ids = frozenset(guide_ids)
        self._root = root.resolve()
        self.delivered: dict[str, None] = {}

    def read(self, guide_id: object) -> str:
        if not isinstance(guide_id, str) or not re.fullmatch(GUIDE_ID, guide_id) or guide_id not in self._ids:
            raise ValueError("索引にある節 ID を指定してください。")
        path = self._root / guide_id
        try:
            if path.resolve(strict=True) != path or not path.is_file():
                raise ValueError("診断の手引きが利用できません。")
            body = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise ValueError("診断の手引きが利用できません。") from exc
        if not body.strip():
            raise ValueError("診断の手引きが空です。")
        return body

    def record_delivery(self, name: str, result: dict) -> None:
        guide_id = result.get("guide_id")
        if name == READ_GUIDE and isinstance(guide_id, str) and guide_id in self._ids:
            self.delivered[guide_id] = None

    def in_process_tool(self) -> InProcessTool:
        async def handle(args: dict) -> dict:
            guide_id = args.get("guide_id")
            try:
                body = self.read(guide_id)
            except ValueError as exc:
                return {"isError": True, "content": [{"type": "text", "text": str(exc)}]}
            self.record_delivery(READ_GUIDE, {"guide_id": guide_id})
            return {"content": [{"type": "text", "text": body}]}

        return InProcessTool(SERVER, READ_GUIDE, DESCRIPTION, SCHEMA, handle)

    def external_tool(self, project: Path) -> ExternalTool:
        prefix = (
            ("tool", "shepherd-doctor-guides-mcp")
            if getattr(sys, "frozen", False)
            else ("-I", "-m", "doggies.commands.shepherd.doctor_guides")
        )
        return ExternalTool(
            name=SERVER,
            command=sys.executable,
            args=(*prefix, *sorted(self._ids)),
            cwd=str(project),
            enabled_tools=(READ_GUIDE,),
            read_only=True,
            on_success=self.record_delivery,
        )


def main(guide_ids: tuple[str, ...]) -> None:
    from mcp.server.fastmcp import FastMCP
    from mcp.types import CallToolResult, TextContent, ToolAnnotations

    reader = GuideReader(set(guide_ids))
    server = FastMCP(SERVER)

    @server.tool(name=READ_GUIDE, description=DESCRIPTION, annotations=ToolAnnotations(readOnlyHint=True))
    def serve_guide(guide_id: str):
        body = reader.read(guide_id)
        return CallToolResult(
            content=[TextContent(type="text", text=body)],
            structuredContent={"guide_id": guide_id},
        )

    server.run()


if __name__ == "__main__":
    main(tuple(sys.argv[1:]))
