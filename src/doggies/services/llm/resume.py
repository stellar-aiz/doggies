"""Provider-neutral access to a local conversation's resumable state."""

from doggies.services.llm.backend import claude_resume, codex_resume

_BACKENDS = {"claude": claude_resume, "codex": codex_resume}


def capture(backend: str, session_id: str) -> dict[str, str] | None:
    return _BACKENDS[backend].capture(session_id)


def restore(backend: str, session_id: str, payload: dict[str, str]) -> None:
    _BACKENDS[backend].restore(session_id, payload)
