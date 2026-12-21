"""巡回で確定したタグを本人の全件目録に反映する。子ではなく親が一度だけ公開する。"""

from pathlib import Path

from doggies.commands.doberman import data_scan, data_tags, maintenance, minutes_tags, routine_tags, tags, work_tags
from doggies.commands.index import database, files, shared
from doggies.paths import is_link
from doggies.services import confinement
from doggies.services.runlog import RunLog


def _scan(project: Path, kind: str) -> tags.Found:
    if kind == "routine":
        return routine_tags.scan(project)
    root = project / maintenance.TARGET_DIRS[kind]
    if any(is_link(path) for path in (root, *root.parents) if path.is_relative_to(project) and path != project):
        raise database.Refused("unsafe_path")
    layout = maintenance.read(project, kind)
    if layout.rejection:
        raise database.Refused("maintenance_rejected")
    if kind == "minutes":
        return minutes_tags.scan(project)
    if kind == "work":
        return work_tags.scan(project, layout=layout.classifier, tags_only=True)
    scanned = data_scan.scan(project)
    if not scanned.complete:
        raise database.Refused("unreadable")
    return data_tags.units(project, scanned)


def collect(project: Path, kinds: tuple[str, ...]) -> list[tuple[str, str, dict]]:
    rows = []
    for kind in kinds:
        found = _scan(project, kind)
        if any(item["reason"] == "unreadable" for item in found.unreadable):
            raise database.Refused("unreadable")
        rows.extend((kind, row.path, row.values) for row in tags.rows_of(found))
    return rows


def refresh(project: Path, log: RunLog, targets: tuple[str, ...] = ()) -> bool:
    """初回は全種別、以後は巡回対象を一括更新。未解決の重複があれば前版を保留する。"""
    if confinement.is_confined():
        return True
    try:
        owner = files.owner_name()
        image = files.published(project, owner)
        version, ready = database.object_state(image, owner)
        kinds = targets if ready and targets else ("minutes", "work", "data")
        if "work" in kinds:
            kinds += ("routine",)
        rows = collect(project, kinds)
        if len({values["id"] for _, _, values in rows}) != len(rows):
            log.event_sync("object_catalog", stage="patrol", level="warning", outcome="held", reason="duplicate_id")
            return True
        scope = kinds if ready and targets else ()
        if image and ready and database.matches_objects(image, owner, scope, files.object_rows(rows)):
            log.event_sync("object_catalog", stage="patrol", outcome="unchanged", listed=len(rows))
            return True
        files.refresh_objects(project, version, rows, kinds=scope)
    except shared.READ_ERRORS as exc:
        reason = shared.failure_reason(exc)
        log.event_sync("object_catalog", stage="patrol", level="error", outcome="refused", reason=reason)
        log.mark_failed("object_catalog_failed", cause=reason)
        return False
    log.event_sync("object_catalog", stage="patrol", outcome="published", listed=len(rows))
    return True
