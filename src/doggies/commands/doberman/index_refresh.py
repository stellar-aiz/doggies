"""巡回ロックを離れてから本人の合意済みの用途だけを更新する。"""

from __future__ import annotations

import re
from hashlib import sha256
from pathlib import Path

from doggies.commands.doberman import index_candidates, index_proposal, maintenance
from doggies.commands.index import database, files, freshness
from doggies.domain.doberman.personal_index import Invalid, Plan
from doggies.services import confinement
from doggies.services.runlog import RunLog


def validate_scope(plan: Plan) -> None:
    if not plan.scope:
        return
    folders = freshness.ranges(plan.scope, plan.digests)
    for folder, types in folders.items():
        if not types or not any(
            (folder + "/").startswith(root.as_posix() + "/") for root in maintenance.TARGET_DIRS.values()
        ):
            raise Invalid("invalid_scope")
    if not all(freshness.matches(p, folders) for p in plan.digests):
        raise Invalid("invalid_scope")


def propose(
    project: Path,
    backend: str,
    log: RunLog,
    purpose: str,
    paths: tuple[str, ...],
    scope: tuple[str, ...],
    previous: Plan | None,
    notes: str,
    *,
    rebuild: bool = False,
) -> tuple[Plan, list[str], str]:
    sources, digests = index_proposal.collect(project, paths)
    if rebuild and previous and digests != previous.digests:
        raise Invalid("unrecoverable")
    prompt = {"目的": purpose, "資料": sources, "追記": notes}
    if previous:
        prompt["固定"] = previous.fixed()
        prompt["変更資料"] = [p for p, h in digests.items() if previous.digests.get(p) != h]
    reply = index_proposal.propose(project, backend, database.encode(prompt).encode(), log)
    plan = Plan.parse(purpose, digests, scope, reply)
    if previous and (plan.fixed() != previous.fixed() or (rebuild and plan.catalog != previous.catalog)):
        raise Invalid("name_conflict")
    validate_scope(plan)
    log.event_sync(
        "index_proposed",
        stage="index",
        sources=len(sources),
        statements=len(reply["inserts"]),
        input_bytes=len(database.encode(sources).encode()),
    )
    return plan, reply["inserts"], reply["example"]


def publish(
    project: Path,
    owner: str,
    version: str,
    guide: bytes | None,
    plan: Plan,
    notes: str,
    inserts: list[str],
    *,
    replace: bool,
    **verification,
) -> str:
    request = dict(expected=version, sql=inserts, catalog=plan.catalog)
    if len(database.encode(request).encode()) > database.MAX_BYTES:
        raise Invalid("input_limit")
    checks = tuple(re.findall(r"^```sql\n(.*?)^```[ \t]*$", notes, re.M | re.S))
    if len(checks) != notes.count("```sql"):
        raise Invalid("invalid_guide")
    publication = files.Publication(
        guide,
        plan.guide(notes),
        plan.digests,
        plan.scope,
        design=database.Design(plan.ddl, replace, checks),
        **verification,
    )
    return files.apply(project, owner, request, publication=publication)


def _verify_moves(project: Path, plan: Plan, versions: dict, digests: dict) -> None:
    """ファイル名と版だけではフォルダの同一性を証明できない。タグと一対一の対応も要求する。"""
    moves = {}
    additions = digests.keys() - plan.digests.keys()
    for old in plan.digests.keys() - digests.keys():
        digest, tag = versions[old]
        matches = [
            p
            for p in additions
            if tag
            and Path(p).name == Path(old).name
            and digests[p] == digest
            and files.source_version(project, p)[3] == tag
        ]
        if len(matches) != 1 or matches[0] in moves.values():
            raise Invalid("unconfirmed_source")
        moves[old] = matches[0]
    for path in plan.digests.keys() & digests.keys():
        tag = versions[path][1]
        if tag and files.source_version(project, path)[3] != tag:
            raise Invalid("unconfirmed_source")


def _active(project: Path, owner: str, image: bytes, guide: bytes | None) -> tuple[Plan, bytes, dict] | None:
    states = database.tracking(image, owner)
    approvals = {s["approved"] for s in states.values() if s.get("snapshot") and s.get("scope")}
    if not approvals:
        return None
    if len(approvals) != 1 or not guide:
        raise Invalid("name_conflict")
    approved = approvals.pop()
    if sha256(guide).hexdigest() != approved:
        guide = files.recover_guide(project, owner, image, approved)
    if not guide or sha256(guide).hexdigest() != approved:
        raise Invalid("name_conflict")
    plan = Plan.restore(guide)
    if not plan.scope:
        return None
    validate_scope(plan)
    return plan, guide, _stamps(states, plan, sha256(guide).hexdigest())


def _stamps(states: dict, plan: Plan, approved: str) -> dict:
    stamps = {}
    for name in plan.catalog:
        state = states.get(name, {})
        if state.get("approved") != approved or state.get("scope") != list(plan.scope):
            raise Invalid("name_conflict")
        stamps.update(state["stamps"])
    return stamps


def refresh(project: Path, backend: str, log: RunLog) -> str:
    if confinement.is_confined():
        raise Invalid("host_only")
    owner = files.owner_name()
    image = files.published(project, owner)
    guide = files.read_guide(project, owner)
    if guide and guide.startswith(b"<!-- doggies:index:2 -->"):
        raise Invalid("legacy_guide")
    if image is None:
        return "manual"
    active = _active(project, owner, image, guide)
    if not active:
        return "manual"
    plan, guide, stamps = active
    observation = freshness.load(project)
    diff = freshness.compare(dict(scope=plan.scope, stamps=stamps), observation)
    if not observation.get("ready", True) or diff.incomplete or (diff.missing and not diff.pending):
        raise Invalid("unconfirmed_source")
    if not diff.pending:
        return "unchanged"
    version = database.read(image, owner, "schema")["version"]
    versions = {}
    for name in plan.catalog:
        versions.update(database.source_versions(image, owner, name, version))
    if plan.digests != {p: v[0] for p, v in versions.items()}:
        raise Invalid("name_conflict")
    notes = plan.notes(guide)
    paths = tuple(sorted(diff.current))
    if diff.missing:
        _verify_moves(project, plan, versions, index_proposal.collect(project, paths)[1])
    updated, inserts, _ = propose(project, backend, log, plan.purpose, paths, plan.scope, plan, notes)
    _verify_moves(project, plan, versions, updated.digests)
    publish(
        project,
        owner,
        version,
        guide,
        updated,
        notes,
        inserts,
        replace=True,
        expected_stamps=diff.current,
        expected_image=image,
        versions=versions,
    )
    return "published"


def automatic(project: Path, backend: str, log: RunLog) -> None:
    try:
        outcome = refresh(project, backend, log)
    except Exception as exc:  # 個人の公開失敗で案件の巡回結果は変えない。
        reason = str(exc) if isinstance(exc, (Invalid, database.Refused)) else type(exc).__name__
        log.event_sync("index_finished", stage="index", outcome="refused", reason=reason)
    else:
        log.event_sync("index_finished", stage="index", outcome=outcome, reason=None)
    index_candidates.automatic(project, backend, log)
