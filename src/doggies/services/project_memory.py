"""Project-shared Markdown memory (#2527).

The model owns content and consent; this service owns scoped operations and
optimistic concurrency. Only callers using this service participate in locking:
arbitrary shell commands, editors and cross-machine file synchronization do not.
The existing project confinement remains the security boundary.

Reads never create directories. Writes compare the version returned by read and
replace the file while holding an OS lock (released even on process death).
Locking covers only the short storage operation, never model deliberation.
Updates and deletions do not retain recovery copies. RunLog records operation
metadata, never old bodies. This does not erase source documents, existing
conversation/tool transcripts, or external backups.
"""

from __future__ import annotations

import hashlib
import base64
import binascii
import json
import os
import stat
import tempfile
import time
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Iterator

import yaml

from doggies import paths
from doggies.services.runlog import current_runlog

MEMORY_DIR = Path(".doggies/memories")
LEGACY_MEMORY_DIR = Path("0_KeyContext/memory")
INTENTS = ("user_update", "expired", "superseded", "duplicate")
# Non-dog callers named in RunLog. Dog calls record no origin (#3079).
ORIGINS = ("desktop",)
MISSING = "missing"
MAX_BYTES = 128 * 1024
RESULT_BYTES = 16 * 1024
PAGE_SIZE = 20
MAX_PAGE_SIZE = 40
MAX_QUERY_CHARS = 256
MAX_DESCRIPTION_CHARS = 240
MAX_HEADER_BYTES = 2048


def _normalized(value: str) -> str:
    return unicodedata.normalize("NFKC", value).casefold()


def _description(data: bytes) -> tuple[str, str | None]:
    """Read only a small optional header. An invalid header remains searchable body text."""
    if not data.startswith(b"---\n"):
        return "", None
    end = data.find(b"\n---\n", 4)
    if end < 0:
        return "", "unterminated_frontmatter"
    if end > MAX_HEADER_BYTES:
        return "", "header_too_large"
    try:
        header = yaml.safe_load(data[4:end].decode("utf-8"))
        if header is None:
            header = {}
        if not isinstance(header, dict):
            return "", "invalid_mapping"
        value = header.get("description", "")
        if not isinstance(value, str):
            return "", "invalid_description_type"
        if len(value) > MAX_DESCRIPTION_CHARS:
            return "", "description_too_long"
        return value, None
    except (yaml.YAMLError, UnicodeError, ValueError):
        return "", "invalid_yaml"


def _summary(data: bytes) -> str:
    """Label for a memory without description: the first non-empty body line (#3079)."""
    text = data.decode("utf-8")
    if text.startswith("---\n") and (end := text.find("\n---\n", 4)) >= 0:
        text = text[end + 5 :]
    line = next((line.strip().lstrip("#").strip() for line in text.splitlines() if line.strip()), "")
    return line[:MAX_DESCRIPTION_CHARS]


def _preserves_existing_metadata(before: bytes | None, after: bytes) -> bool:
    """A body edit may change description, but may not silently erase unknown keys."""
    if before is None or not before.startswith(b"---\n"):
        return True

    def header(data: bytes) -> tuple[dict | None, bytes | None]:
        if not data.startswith(b"---\n"):
            return None, None
        end = data.find(b"\n---\n", 4)
        if end < 0:
            return None, None
        raw = data[4:end]
        if len(raw) > MAX_HEADER_BYTES:
            return None, raw
        try:
            parsed = yaml.safe_load(raw.decode("utf-8"))
            return (parsed if isinstance(parsed, dict) else {} if parsed is None else None), raw
        except (yaml.YAMLError, UnicodeError, ValueError):
            return None, raw

    old, old_raw = header(before)
    new, new_raw = header(after)
    if old is None:
        return new_raw == old_raw
    return new is not None and all(new.get(key) == value for key, value in old.items() if key != "description")


def _cursor(offset: int, fingerprint: str) -> str:
    data = json.dumps([offset, fingerprint], separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _offset(cursor: str, fingerprint: str) -> int:
    if not cursor:
        return 0
    if len(cursor) > 256:
        raise MemoryOperationError("invalid_cursor")
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        value = json.loads(raw)
    except (ValueError, UnicodeError, binascii.Error) as exc:
        raise MemoryOperationError("invalid_cursor") from exc
    if not isinstance(value, list) or len(value) != 2 or type(value[0]) is not int or value[0] < 0:
        raise MemoryOperationError("invalid_cursor")
    if value[1] != fingerprint:
        raise MemoryOperationError("memory_changed_restart_search")
    return value[0]


class MemoryOperationError(ValueError):
    """A rejected memory operation, with a stable diagnostic reason."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


def _version(data: bytes | None) -> str:
    return MISSING if data is None else hashlib.sha256(data).hexdigest()


def _is_link(path: Path) -> bool:
    """リンクか。調べられなければリンクとして扱う（``paths.is_link``。#3302）。"""
    return paths.is_link(path)


def _raise_os_error(error: OSError) -> None:
    raise error


def _safe_path(project: Path, relative: Path) -> Path:
    """Reject symlinks at every component, including dangling links."""
    target = project
    for part in relative.parts:
        target = target / part
        if _is_link(target):
            raise MemoryOperationError("symlink_rejected")
    if not target.resolve().is_relative_to(project):
        raise MemoryOperationError("path_outside_memory")
    return target


@contextmanager
def _locked(project: Path) -> Iterator[None]:
    """One persistent lock inode per project, no stale-file deletion race."""
    with exclusive_lock(_safe_path(project, Path(".doggies/locks/project-memory.lock"))):
        yield


@contextmanager
def exclusive_lock(path: Path) -> Iterator[None]:
    """Non-blocking OS lock on ``path`` (kept, never deleted); ``busy`` if another process holds it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and (not path.is_file() or path.stat().st_nlink > 1):
        raise MemoryOperationError("invalid_file_type")
    with path.open("a+b") as stream:
        if os.name == "nt":
            import msvcrt

            # msvcrt locks one byte from the current file position.
            if path.stat().st_size == 0:
                stream.write(b"\0")
                stream.flush()
            stream.seek(0)
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise MemoryOperationError("busy") from exc
            try:
                yield
            finally:
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            try:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise MemoryOperationError("busy") from exc
            try:
                yield
            finally:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def require_current_layout(project: Path) -> None:
    """Read-only preflight: never silently ignore an existing legacy store."""
    legacy = _safe_path(project, LEGACY_MEMORY_DIR)
    if legacy.exists():
        log = current_runlog()
        if log is not None:
            log.event_sync("memory_operation", command="preflight", ok=False, reason="migration_required")
        raise MemoryOperationError("migration_required")


def _validate_migration_tree(legacy: Path) -> None:
    """Reject indirect and special entries before moving any file."""
    for parent, dirs, names in os.walk(legacy, followlinks=False, onerror=_raise_os_error):
        for name in dirs + names:
            entry = Path(parent) / name
            if _is_link(entry):
                raise MemoryOperationError("symlink_rejected")
            mode = entry.stat()
            if not stat.S_ISDIR(mode.st_mode) and (not stat.S_ISREG(mode.st_mode) or mode.st_nlink > 1):
                raise MemoryOperationError("invalid_file_type")


def migrate(project: Path) -> dict:
    """Host preparation, with old dogs/editors stopped; no copy or merge.

    Only the explicit host CLI calls this. Cooperating writers share the lock;
    old running models and external editors must be stopped by the operator.
    Rename preserves bytes and is atomic on the same filesystem. EXDEV fails
    without a copy/delete fallback. Read operations never call this function.
    """
    project = project.resolve()
    stage = "inspect"
    result: dict = {"ok": True, "changed": False}
    try:
        legacy = _safe_path(project, LEGACY_MEMORY_DIR)
        target = _safe_path(project, MEMORY_DIR)
        if not project.is_dir():
            raise MemoryOperationError("invalid_project")
        if not legacy.exists():
            if target.exists() and not target.is_dir():
                raise MemoryOperationError("invalid_file_type")
            result["state"] = "current" if target.exists() else "empty"
        else:
            stage = "lock"
            with _locked(project):
                legacy = _safe_path(project, LEGACY_MEMORY_DIR)
                target = _safe_path(project, MEMORY_DIR)
                stage = "validate"
                if target.exists():
                    raise MemoryOperationError("migration_conflict")
                if not legacy.is_dir():
                    raise MemoryOperationError("invalid_file_type")
                _validate_migration_tree(legacy)
                stage = "rename"
                legacy.rename(target)
                result.update(changed=True, state="migrated")
    except (MemoryOperationError, OSError) as exc:
        result.update(ok=False, reason=exc.reason if isinstance(exc, MemoryOperationError) else type(exc).__name__)
    result["stage"] = stage if not result["ok"] else "complete"
    log = current_runlog()
    if log is not None:
        log.event_sync("memory_operation", command="migrate", **result)
    return result


class ProjectMemory:
    """Storage bound by the host to one project and a read/write capability.

    ``path`` is always relative to memories/, never a project path. The version is
    storage metadata returned by read, not a required header in the Markdown.
    """

    def __init__(self, project: Path, *, writable: bool = False, origin: str | None = None) -> None:
        if origin is not None and origin not in ORIGINS:
            raise ValueError("invalid_origin")
        self.project = project.resolve()
        self.writable = writable
        # Bound by the host like writable, never by model-controlled operation arguments.
        self.origin = origin

    def _path(self, raw: str) -> Path:
        relative = PurePosixPath(raw)
        if (
            not raw
            or "\\" in raw
            or relative.is_absolute()
            or any(part in (".", "..", "") for part in raw.split("/"))
            or ":" in raw
            or relative.suffix != ".md"
        ):
            raise MemoryOperationError("path_outside_memory")
        return _safe_path(self.project, MEMORY_DIR / str(relative))

    @staticmethod
    def _read(path: Path, limit: int = MAX_BYTES) -> bytes | None:
        try:
            mode = path.stat()
            if not stat.S_ISREG(mode.st_mode) or mode.st_nlink > 1:
                raise MemoryOperationError("invalid_file_type")
            with path.open("rb") as stream:
                data = stream.read(limit + 1)
        except FileNotFoundError:
            return None
        if len(data) > limit:
            raise MemoryOperationError("file_too_large")
        return data

    def operate(
        self,
        command: str,
        *,
        path: str = "",
        expected: str = "",
        text: str = "",
        intent: str = "user_update",
        query: str = "",
        cursor: str = "",
        limit: int = PAGE_SIZE,
        detail: bool = False,
    ) -> dict:
        """Read or update current memory; no recovery history is retained.

        ``detail`` makes list also return ``entries`` (path, description, updated_at)
        for the user's management view.
        """
        started = time.monotonic()
        metadata = {"origin": self.origin} if self.origin else {}
        try:
            require_current_layout(self.project)
            if intent not in INTENTS:
                raise MemoryOperationError("invalid_intent")
            if type(limit) is not int or not 1 <= limit <= MAX_PAGE_SIZE:
                raise MemoryOperationError("invalid_limit")
            if type(detail) is not bool:
                raise MemoryOperationError("invalid_detail")
            result = self._operate(
                command,
                path=path,
                expected=expected,
                text=text,
                query=query,
                cursor=cursor,
                limit=limit,
                detail=detail,
            )
        except (MemoryOperationError, OSError, UnicodeError, ValueError) as exc:
            result = self._error(exc)
        if command in ("list", "search"):
            result["elapsed_ms"] = round((time.monotonic() - started) * 1000, 2)
            if result["ok"]:
                for _ in range(3):
                    result["returned_bytes"] = len(json.dumps(result, ensure_ascii=False).encode("utf-8"))
        return self._report(command, path, result, intent=intent if intent in INTENTS else None, **metadata)

    @staticmethod
    def _error(exc: Exception) -> dict:
        reason = exc.reason if isinstance(exc, MemoryOperationError) else type(exc).__name__
        return {"ok": False, "reason": reason}

    def _report(self, command: str, path: str, result: dict, **metadata) -> dict:
        try:
            self._path(path)
        except (MemoryOperationError, OSError, ValueError):
            pass
        else:
            result["path"] = path
        log = current_runlog()
        if log is not None:
            # Allowlist metadata: never copy memory bodies or rejected raw paths.
            fields = (
                "path",
                "ok",
                "reason",
                "version",
                "before_version",
                "changed",
                "stage",
                "scanned_count",
                "scanned_bytes",
                "matched_count",
                "returned_count",
                "returned_bytes",
                "invalid_metadata_count",
                "invalid_metadata_reasons",
                "omitted_count",
                "elapsed_ms",
                "scan_complete",
            )
            log.event_sync("memory_operation", command=command, **{key: result.get(key) for key in fields}, **metadata)
        return result

    def _paths(self) -> list[str]:
        root = _safe_path(self.project, MEMORY_DIR)
        try:
            mode = root.stat()
        except FileNotFoundError:
            return []
        if not stat.S_ISDIR(mode.st_mode):
            raise MemoryOperationError("invalid_file_type")
        files = []
        for parent, dirs, names in os.walk(root, followlinks=False, onerror=_raise_os_error):
            dirs[:] = sorted(d for d in dirs if not _is_link(Path(parent) / d))
            for name in sorted(names):
                entry = Path(parent) / name
                if entry.suffix == ".md" and not _is_link(entry):
                    files.append(entry.relative_to(root).as_posix())
        return sorted(files)

    @staticmethod
    def _page(items: list, fingerprint: str, cursor: str, limit: int, key: str, scanned: int) -> dict:
        start = _offset(cursor, fingerprint)
        if start > len(items):
            raise MemoryOperationError("invalid_cursor")
        chosen = []
        end = start
        while end < len(items) and len(chosen) < limit:
            candidate = [*chosen, items[end]]
            next_cursor = _cursor(end + 1, fingerprint) if end + 1 < len(items) else None
            response = {
                "ok": True,
                key: candidate,
                "next_cursor": next_cursor,
                "matched_count": len(items),
                "scanned_count": scanned,
                "scan_complete": True,
                "omitted_count": len(items) - end - 1,
            }
            if len(json.dumps(response, ensure_ascii=False).encode("utf-8")) > RESULT_BYTES - 512:
                if not chosen:
                    raise MemoryOperationError("entry_too_large")
                break
            chosen = candidate
            end += 1
        result = {
            "ok": True,
            key: chosen,
            "next_cursor": _cursor(end, fingerprint) if end < len(items) else None,
            "matched_count": len(items),
            "scanned_count": scanned,
            "scan_complete": True,
            "omitted_count": len(items) - end,
            "returned_count": len(chosen),
        }
        result["returned_bytes"] = len(json.dumps(result, ensure_ascii=False).encode("utf-8"))
        return result

    def _list(self, *, cursor: str, limit: int, detail: bool) -> dict:
        files = self._paths()
        fingerprint = hashlib.sha256("\0".join(files).encode()).hexdigest()
        if not detail:
            return self._page(files, fingerprint, cursor, limit, "files", len(files))
        # stellar:debt(perf) Reads every memory to build one page; assumes tens of memories. upgrade: read only the page
        return self._page([self._entry(path) for path in files], fingerprint, cursor, limit, "entries", len(files))

    def _entry(self, path: str) -> dict:
        """One management-view row (#3079), never the body. An unreadable memory fails the list."""
        target = self._path(path)
        data = self._read(target)
        if data is None:
            raise MemoryOperationError("memory_changed_restart_search")
        # A file hand-edited on Windows may use CRLF; the label should still come from its header.
        data = data.replace(b"\r\n", b"\n")
        description, _ = _description(data)
        updated = datetime.fromtimestamp(target.stat().st_mtime, timezone.utc)
        return {
            "path": path,
            "description": description or _summary(data),
            "updated_at": updated.isoformat(timespec="seconds"),
        }

    def _search(self, *, query: str, cursor: str, limit: int) -> dict:
        if not isinstance(query, str) or not 0 < len(query) <= MAX_QUERY_CHARS:
            raise MemoryOperationError("invalid_query")
        terms = tuple(dict.fromkeys(_normalized(query).split()))
        if not terms or len(terms) > 8:
            raise MemoryOperationError("invalid_query")
        files = self._paths()
        snapshot = hashlib.sha256(_normalized(query).encode())
        matches = []
        scanned_bytes = 0
        invalid_count = 0
        invalid_reasons: dict[str, int] = {}
        for index, path in enumerate(files):
            try:
                data = self._read(self._path(path))
                if data is None:
                    raise MemoryOperationError("memory_changed_restart_search")
                body = data.decode("utf-8")
            except (MemoryOperationError, OSError, UnicodeError) as exc:
                return {
                    **self._error(exc),
                    "scanned_count": index,
                    "scanned_bytes": scanned_bytes,
                    "scan_complete": False,
                    "invalid_metadata_count": invalid_count,
                    "invalid_metadata_reasons": invalid_reasons,
                    "next_action": "fix read failure and restart search",
                }
            snapshot.update(path.encode() + b"\0" + hashlib.sha256(data).digest())
            scanned_bytes += len(data)
            description, invalid = _description(data)
            if invalid is not None:
                invalid_count += 1
                invalid_reasons[invalid] = invalid_reasons.get(invalid, 0) + 1
            path_text, description_text, body_text = map(_normalized, (path, description, body))
            if not all(term in path_text or term in description_text or term in body_text for term in terms):
                continue
            score = sum(4 if term in path_text else 2 if term in description_text else 1 for term in terms)
            location = (
                "path"
                if any(term in path_text for term in terms)
                else ("description" if any(term in description_text for term in terms) else "body")
            )
            snippet = next(
                (line.strip()[:160] for line in body.splitlines() if any(term in _normalized(line) for term in terms)),
                "",
            )
            matches.append(
                (score, path, {"path": path, "description": description, "match": location, "snippet": snippet})
            )
        matches.sort(key=lambda item: (-item[0], item[1]))
        fingerprint = snapshot.hexdigest()
        result = self._page([item[2] for item in matches], fingerprint, cursor, limit, "results", len(files))
        result["invalid_metadata_count"] = invalid_count
        result["scanned_bytes"] = scanned_bytes
        result["invalid_metadata_reasons"] = invalid_reasons
        result["next_action"] = (
            "read relevant path; use next_cursor for more results"
            if result["next_cursor"]
            else "read relevant path or refine query"
        )
        result["returned_bytes"] = len(json.dumps(result, ensure_ascii=False).encode("utf-8"))
        return result

    def _operate(
        self,
        command: str,
        *,
        path: str,
        expected: str,
        text: str,
        query: str,
        cursor: str,
        limit: int,
        detail: bool,
    ) -> dict:
        if command == "list":
            return self._list(cursor=cursor, limit=limit, detail=detail)
        if command == "search":
            return self._search(query=query, cursor=cursor, limit=limit)
        if command not in ("read", "write", "delete"):
            raise MemoryOperationError("invalid_command")
        target = self._path(path)
        if command == "read":
            data = self._read(target)
            return {
                "ok": True,
                "path": path,
                "version": _version(data),
                "text": "" if data is None else data.decode("utf-8"),
            }
        return self._update(command, path=path, expected=expected, text=text)

    def _update(self, command: str, *, path: str, expected: str, text: str) -> dict:
        if not self.writable:
            raise MemoryOperationError("read_only")
        if not expected:
            raise MemoryOperationError("expected_version_required")
        data = text.encode("utf-8") if command == "write" else None
        if data is not None and len(data) > MAX_BYTES:
            raise MemoryOperationError("file_too_large")
        with _locked(self.project):
            return self._replace(path, expected, data)

    def _replace(self, path: str, expected: str, data: bytes | None) -> dict:
        """Caller holds project lock. Compare versions before changing current memory."""
        target = self._path(path)
        before = self._read(target)
        version = _version(before)
        result = {"ok": True, "before_version": version, "version": version, "changed": False}
        if version != expected:
            return {**result, "ok": False, "reason": "conflict"}
        if data is not None and not _preserves_existing_metadata(before, data):
            return {**result, "ok": False, "reason": "metadata_preservation_required"}
        if before == data:
            return result
        try:
            result["stage"] = "active"
            if data is None:
                target.unlink()
            else:
                self._atomic_write(target, data)
        except (MemoryOperationError, OSError, UnicodeError) as exc:
            return {**result, **self._error(exc)}
        return {**result, "stage": "complete", "version": _version(data), "changed": True}

    @staticmethod
    def _atomic_write(target: Path, data: bytes) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=".memory-", dir=target.parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, target)
            temporary = ""
        finally:
            if temporary:
                Path(temporary).unlink(missing_ok=True)


SENSITIVE_RULE = (
    "人事センシティブ情報は自発的に残さない。離任・退職・異動、個人の評価・処遇・懲戒・人間関係など"
    "本人の立場や評判に影響する内容は、議事録の整理・自発的な追加・自動の整理では書かず、提案もしない。"
    "明示的に「覚えて」と頼まれたときだけ保存する（一般の更新案への「全部反映」は除く）。"
    "既存の人事情報を整理名目で書き足さない（削除はよい）。人物名を含むだけの内容は対象外。"
)


def usage(*, writable: bool) -> str:
    """共有メモリの操作の仕方。どの provider にもこの 1 つの文を渡す（#3678）。

    何を残すかの判断は stage が持つ。書き込める stage で同じでなければならない
    人事情報の扱いだけは、書き込み用の説明に持つ（#3683）。
    """
    text = (
        "共有メモリ。過去の前提が必要ならsearchで語を探し、関連候補をreadで全文確認する。"
        "list/searchは最大40件ずつ。next_cursorがあれば次ページ、変更検出時は最初から探す。"
        "pathは.doggies/memories/からの相対.mdパス。"
    )
    if writable:
        text += (
            "更新はwrite（全文）/deleteだけで行う。expectedはreadで得たversion（新規はmissing）。"
            "intentは合意済みの追加・訂正ならuser_update、根拠のある整理ならexpired/superseded/duplicate。"
            "conflict/busyは再読して先行変更を保つ案に直し、意味が変われば再提案する。"
            "統合・移動は保存の成功後に元を消す。失敗を成功扱いしない。"
        ) + SENSITIVE_RULE
    return text


def tool_schema(*, writable: bool) -> dict:
    """共有メモリの道具の入力の形。どの provider の道具もこの 1 つから作る（#3682）。"""
    properties: dict = {
        "command": {"type": "string", "enum": ["list", "search", "read"] + (["write", "delete"] if writable else [])},
        "path": {"type": "string"},
        "query": {"type": "string", "maxLength": 256},
        "cursor": {"type": "string"},
        "limit": {"type": "integer", "minimum": 1, "maximum": 40},
    }
    if writable:
        properties |= {
            "expected": {"type": "string"},
            "text": {"type": "string"},
            "intent": {"type": "string", "enum": list(INTENTS)},
        }
    return {"type": "object", "properties": properties, "required": ["command"], "additionalProperties": False}


def discovery(project: Path) -> str:
    """Constant-size search instructions; never enumerate or inject memory contents."""
    require_current_layout(project.resolve())
    root = _safe_path(project.resolve(), MEMORY_DIR)
    if not root.exists():
        return ""
    if not root.is_dir():
        raise MemoryOperationError("invalid_file_type")
    if next(root.iterdir(), None) is None:
        return ""
    return (
        "# 共有メモリ（.doggies/memories/）\n"
        "過去の判断・定義が必要なら memory search で対象・別名・時期を探し、関連本文だけ最新版を read する。"
        "検索結果の抜粋から事実を確定しない。作業中に新たな手掛かりや矛盾が出たら再検索する。"
        "自己完結した依頼では探索を省略する。"
    )
