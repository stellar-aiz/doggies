"""Claude's session transcript, without its configuration or credentials."""

from doggies.services.llm.backend import resume_files as files


def capture(value: str) -> dict[str, str] | None:
    sid = files.session_id(value)
    root = files.home("CLAUDE_CONFIG_DIR")
    if root is None:
        return None
    transcript = files.find(root / "projects", f"{sid}.jsonl")
    return files.export(root, transcript) if transcript else None


def restore(value: str, payload: dict[str, str]) -> None:
    sid = files.session_id(value)
    root = files.home("CLAUDE_CONFIG_DIR")
    if root is None:
        raise ValueError("provider_home_unavailable")
    if not payload.get("path", "").startswith("projects/"):
        raise ValueError("unsafe_provider_transcript_path")
    local = files.find(root / "projects", f"{sid}.jsonl")
    files.restore(root, local, payload, expected_name=f"{sid}.jsonl")
