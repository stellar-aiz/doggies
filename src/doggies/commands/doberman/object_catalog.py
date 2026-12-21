"""巡回で確定したタグを本人の全件目録に反映する。子ではなく親が一度だけ公開する。"""

import json
from pathlib import Path

from doggies.commands.doberman import data_scan, data_tags, maintenance, minutes_tags, routine_tags, tags, work_tags
from doggies.commands.index import database, files, freshness, shared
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


def fingerprint(project: Path, log: RunLog) -> str | None:
    try:
        owner = files.owner_name()
        return database.published_digest(files.published(project, owner), owner)
    except shared.READ_ERRORS as exc:
        log.event_sync(
            "object_catalog", stage="patrol", level="warning", outcome="held", reason=shared.failure_reason(exc)
        )
        return None


def catch_up(project: Path, log: RunLog) -> None:
    """他端末が済ませた確認を再利用するとき、同じタグが届いている場合だけ本人の目録を更新する。"""
    observation = freshness.load(project)
    observed = observation.get("object_digest")
    if not observation.get("ready") or not observed:
        log.event_sync("object_catalog", stage="patrol", level="warning", outcome="held", reason="unconfirmed_source")
    elif observed != fingerprint(project, log):
        refresh(project, log, observed=observed)


def refresh(project: Path, log: RunLog, targets: tuple[str, ...] = (), *, observed: str | None = None) -> bool:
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
        current = files.refresh_objects(project, version, rows, kinds=scope, observed=observed)
    except shared.READ_ERRORS as exc:
        reason = shared.failure_reason(exc)
        log.event_sync("object_catalog", stage="patrol", level="error", outcome="refused", reason=reason)
        log.mark_failed("object_catalog_failed", cause=reason)
        return False
    log.event_sync(
        "object_catalog", stage="patrol", outcome="unchanged" if version == current else "published", listed=len(rows)
    )
    return True


_PAGE_SIZE = 50


def _fields(target: str, props: str) -> dict[str, str]:
    kind = tags.object_types().get(target)
    assert kind is not None
    values = json.loads(props)
    if not isinstance(values, dict):
        raise database.Refused("invalid_object")
    result = {}
    for prop in kind.properties:
        if prop.name in values:
            value = values[prop.name]
            result[prop.label] = "、".join(value) if isinstance(value, list) else str(value)
    return result


def browse(project: Path, target: str | None, page: int) -> dict:
    """整備パネルで開いた種別だけを50件ずつ表示する。初回は件数だけ。"""
    with RunLog(cwd=project, dog="doberman", run_kind="object-list") as log:
        try:
            with shared.object_reader(project) as db:
                counts = dict(db.execute("SELECT type,count(*) FROM _objects GROUP BY type"))
                offset = page * _PAGE_SIZE
                items = []
                if target:
                    items = [
                        {"id": key, "path": path, "fields": _fields(target, props)}
                        for key, path, props in db.execute(
                            "SELECT id,path,properties FROM _objects WHERE type=? "
                            "ORDER BY properties ->> '$.date' DESC,path,id LIMIT ? OFFSET ?",
                            (target, _PAGE_SIZE, offset),
                        )
                    ]
                log.event_sync(
                    "object_find", stage="patrol", target=target, count=len(items) if target else sum(counts.values())
                )
                return {"counts": counts, "items": items, "reason": None, "offset": offset}
        except shared.READ_ERRORS as exc:
            reason = shared.failure_reason(exc)
            log.event_sync("object_find", stage="patrol", level="warning", target=target, reason=reason)
            return {"counts": {}, "items": [], "reason": reason, "offset": 0}
