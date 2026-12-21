"""検索と更新で同じ巡回観測を使う。ここでは原本を開かない。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from doggies.commands import pinned_files
from doggies.commands.doberman import records
from doggies.commands.session_lock import SessionLockError

DIRECTORY = Path(".doggies/doberman")
CHECK = "patrol-check.json"
OBSERVATION = "index-observation.json"


def load(project: Path) -> dict:
    try:
        data = pinned_files.read_document(project, DIRECTORY, OBSERVATION)
        if data and isinstance(data.get("checked_at"), str) and isinstance(data.get("files"), dict):
            check = pinned_files.read_document(project, DIRECTORY, CHECK) or {}
            if check and not check.get("observation_id"):
                return {}
            if data.get("observation_id") == check.get("observation_id"):
                return data
    except (ValueError, OSError, SessionLockError, records.JournalError):
        pass
    return {}


def ranges(scope: tuple[str, ...], paths: dict) -> dict[str, set[str]]:
    return {folder: {PurePosixPath(p).suffix.lower() for p in paths if p.startswith(folder + "/")} for folder in scope}


def matches(path: str, folders: dict[str, set[str]]) -> bool:
    item = PurePosixPath(path)
    return (
        not any(part.startswith(".") for part in item.parts)
        and item.name not in ("TAG.md", "INDEX.md", "ALL_INDEX.md", "MAINTENANCE.md")
        and not item.name.startswith("~$")
        and any(path.startswith(folder + "/") and item.suffix.lower() in kinds for folder, kinds in folders.items())
    )


@dataclass(frozen=True)
class Difference:
    current: dict
    pending: list[str]
    missing: list[str]
    incomplete: bool

    def describe(self, when: str | None, updated: str) -> dict:
        status = "stale" if self.pending else "unknown" if self.incomplete or self.missing else "fresh"
        return dict(
            freshness=status, checked_at=when, updated_at=updated, pending=self.pending, unconfirmed=self.missing
        )


def compare(state: dict, observation: dict) -> Difference:
    before = state.get("stamps", {})
    folders = ranges(state.get("scope", ()), before)
    current = {}
    incomplete = not before
    files = observation.get("files", {})
    if not folders:
        files = {path: files[path] for path in before if path in files}
    for path, stamp in files.items():
        if path in before or matches(path, folders):
            if isinstance(stamp, list) and len(stamp) == 3 and all(type(v) is int for v in stamp):
                current[path] = stamp
            else:
                incomplete = True
        elif stamp == [-1] and any(path.startswith(f + "/") or (f + "/").startswith(path + "/") for f in folders):
            incomplete = True
        elif (
            path.startswith("3_Work/")
            and path.endswith("/TAG.md")
            and any(
                (path.removesuffix("TAG.md")).startswith(f + "/") or (f + "/").startswith(path.removesuffix("TAG.md"))
                for f in folders
            )
        ):
            incomplete = True
    pending = sorted(p for p, stamp in current.items() if before.get(p) != stamp)
    return Difference(current, pending, sorted(before.keys() - current.keys()), incomplete)


def describe(project: Path, states: dict, *, remote: bool = False, observation: dict | None = None) -> dict:
    if observation is None:
        observation = load(project)
    result = {}
    for name, state in states.items():
        diff = compare(state, observation)
        if remote:
            # モード・更新時刻だけの違いは他端末での変更を示すとは限らない。
            before = state.get("stamps", {})
            pending = [p for p in diff.pending if p not in before or diff.current[p][1] != before[p][1]]
            uncertain = sorted(set(diff.pending) - set(pending))
            diff = Difference(diff.current, pending, diff.missing + uncertain, diff.incomplete)
        result[name] = diff.describe(observation.get("checked_at"), state["updated_at"])
    return result
