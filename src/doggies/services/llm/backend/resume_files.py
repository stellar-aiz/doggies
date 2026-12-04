"""Provider-local transcript files used by Husky handoff.

Only the file identified by the provider session id is eligible. Credentials
and other files in a provider's configuration home are never exported.
"""

from __future__ import annotations

import base64
import os
import uuid
from pathlib import Path, PurePosixPath

from doggies.paths import is_link


def session_id(value: str) -> str:
    parsed = uuid.UUID(value)
    if str(parsed) != value.lower():
        raise ValueError("invalid_provider_session_id")
    return str(parsed)


def home(variable: str) -> Path | None:
    value = os.environ.get(variable)
    return Path(value).resolve() if value else None


def find(root: Path, pattern: str) -> Path | None:
    if not root.is_dir():
        return None
    matches = [p for p in root.rglob(pattern) if p.is_file() and not is_link(p)]
    if len(matches) > 1:
        raise ValueError("multiple_provider_transcripts")
    if not matches:
        return None
    path = matches[0]
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("unsafe_provider_transcript")
    return path


def export(root: Path, file: Path) -> dict[str, str]:
    return {"path": file.relative_to(root).as_posix(), "content": base64.b64encode(file.read_bytes()).decode("ascii")}


def restore(root: Path, local: Path | None, payload: dict[str, str], *, expected_name: str) -> None:
    relative = PurePosixPath(payload["path"])
    if relative.is_absolute() or not relative.parts or any(p in (".", "..") for p in relative.parts):
        raise ValueError("unsafe_provider_transcript_path")
    if not relative.name.endswith(expected_name):
        raise ValueError("provider_transcript_identity_mismatch")
    data = base64.b64decode(payload["content"], validate=True)
    target = local or root.joinpath(*relative.parts)
    if not target.resolve().is_relative_to(root.resolve()):
        raise ValueError("unsafe_provider_transcript_path")
    if local is not None:
        existing = local.read_bytes()
        if existing == data:
            return
        if existing.startswith(data):
            return
        if not data.startswith(existing):
            raise ValueError("provider_transcript_conflict")
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(".tmp-" + uuid.uuid4().hex[:12])
    try:
        with temp.open("xb") as stream:
            stream.write(data)
        os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)
