"""Doberman lock path; OS lock implementation is shared."""

from pathlib import Path
from doggies.commands.session_lock import (
    SessionBusy as SessionBusy,
    SessionLock as SessionLock,
    SessionLockError as SessionLockError,
    pinned_directory as pinned_directory,
    acquire_context_lock as acquire_context_lock,
)
from doggies.commands import session_lock as _shared

# 共有の ``commands/session_lock``（``SessionLock*``・``validate_session_key``）は Shepherd の会議のロックと共有する。
# 置き場の ``session-locks/`` は保存先なので、会話の名前を chat にした後も変えない（#3461）。
# Windows では会話・提案・context・Patrol のロックを project の中ではなく利用者の端末内の領域に置く
# （#204。``session_lock._SESSION_KINDS``）。ここは Windows 以外の置き場。
LOCK_RELDIR = Path(".doggies/chat/doberman/session-locks")


def acquire_chat_lock(project_dir: Path, chat_key: str) -> SessionLock:
    return _shared.acquire_session_lock(project_dir, chat_key, dog="doberman")


def validate_chat_key(value: object) -> str:
    return _shared.validate_session_key(value)
