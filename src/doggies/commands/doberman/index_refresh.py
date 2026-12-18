"""巡回ロックを離れてから本人の合意済みの用途だけを更新する。"""

from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
from pathlib import Path

from doggies.commands.doberman import index_proposal, maintenance
from doggies.commands.index import database, files, freshness
from doggies.domain.doberman.personal_index import Invalid, Plan, TABLE, VIEW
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


def _hash(rows) -> str:
    return sha256(database.encode(sorted(rows)).encode()).hexdigest()


def publish(
    project: Path,
    owner: str,
    plan: Plan,
    version: str,
    rows: list,
    previous,
    guide: bytes | None,
    *,
    rebuild: bool = False,
    stamps: dict | None = None,
    image: bytes | None = None,
) -> str:
    request = plan.request(version, rows, previous=previous)
    if len(database.encode(request).encode()) > database.MAX_BYTES:
        raise Invalid("input_limit")
    signature = _hash([list(row.values()) for row in rows]) if plan.scope else None
    publication = files.Publication(
        guide,
        guide if rebuild and guide is not None else plan.guide(version, previous),
        plan.digests,
        plan.scope,
        stamps,
        signature,
        image,
    )
    return files.apply(project, owner, request, publication=publication)


def _relocate(project: Path, plan: Plan, versions: dict, digests: dict) -> Plan:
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
    rows = [
        {k: moves.get(v, v) if k in ("source", "book") else v for k, v in row.items()} for row in plan.proposal["rows"]
    ]
    return replace(
        plan, digests={moves.get(p, p): h for p, h in plan.digests.items()}, proposal={**plan.proposal, "rows": rows}
    )


def _extract(project: Path, backend: str, log: RunLog, plan: Plan, sources: dict, digests: dict) -> Plan:
    if plan.digests == digests:
        return plan
    old_rows = plan.proposal["rows"]
    for row in old_rows:
        if (book := row.get("book")) and plan.digests[book] != digests[book]:
            raise Invalid("unrecoverable")
    prompt = database.encode(
        {
            "目的": plan.purpose,
            "資料": sources,
            "固定定義": plan.proposal["definition"],
            "固定条件": plan.proposal["rule"],
            "前回": old_rows,
        }
    ).encode()
    proposal = index_proposal.propose(project, backend, prompt, log)
    if any(proposal.get(k) != plan.proposal[k] for k in ("rule", "definition")):
        raise Invalid("name_conflict")
    updated = replace(plan, proposal=proposal, digests=digests)
    _ = updated.definition

    # 旧議事録を新しい試算に結び直したり、変更のない行を黙って削除したりしない。
    def fixed(rows):
        return sorted(
            database.encode(row)
            for row in rows
            if row["source"] in plan.digests
            and (row.get("book") or plan.digests[row["source"]] == digests.get(row["source"]))
        )

    if fixed(old_rows) != fixed(proposal["rows"]):
        raise Invalid("unconfirmed_link")
    return updated


def _verify(image: bytes, owner: str, plan: Plan, state: dict) -> tuple[str, dict]:
    snapshot = database.read(image, owner, "schema")
    if any(snapshot["schema"].get(k) != v for k, v in plan.definition.schema().items()):
        raise Invalid("name_conflict")
    if _hash(database.read(image, owner, "query", f"SELECT * FROM {TABLE}")["rows"]) != state["rows_hash"]:
        raise Invalid("name_conflict")
    version = snapshot["version"]
    versions = database.source_versions(image, owner, TABLE, version)
    if plan.digests != {p: v[0] for p, v in versions.items()}:
        raise Invalid("name_conflict")
    return version, versions


def refresh(project: Path, backend: str, log: RunLog) -> str:
    if confinement.is_confined():
        raise Invalid("host_only")
    owner = files.owner_name()
    image = files.published(project, owner)
    if image is None:
        return "manual"
    states = database.tracking(image, owner)
    state = states.get(TABLE, {})
    guide = files.read_guide(project, owner)
    if not guide and state.get("scope"):
        raise Invalid("name_conflict")
    if not guide or not state.get("scope"):
        if guide and TABLE in states and Plan.restore(guide).scope:
            raise Invalid("name_conflict")
        return "manual"
    if state["approved"] != sha256(guide).hexdigest() or states.get(VIEW) != state:
        raise Invalid("name_conflict")
    plan = Plan.restore(guide)
    validate_scope(plan)
    canonical = (
        plan.guide("", None)
        if not plan.replaces
        else plan.guide(plan.replaces["version"], plan.published_definition(plan.replaces["version"]))
    )
    if list(plan.scope) != state["scope"] or canonical != guide:
        raise Invalid("name_conflict")
    diff = freshness.compare(state, freshness.load(project))
    if diff.incomplete or (diff.missing and not diff.pending):
        raise Invalid("unconfirmed_source")
    if not diff.pending:
        return "unchanged"
    version, versions = _verify(image, owner, plan, state)
    sources, digests = index_proposal.collect(project, tuple(sorted(diff.current)))
    moved = _relocate(project, plan, versions, digests)
    updated = _extract(project, backend, log, moved, sources, digests)
    rows = updated.evidence(sources)
    publish(project, owner, updated, version, rows, plan.definition, guide, stamps=diff.current, image=image)
    return "published"


def automatic(project: Path, backend: str, log: RunLog) -> None:
    try:
        outcome = refresh(project, backend, log)
    except Exception as exc:  # 個人の公開失敗で案件の巡回結果は変えない。
        reason = str(exc) if isinstance(exc, (Invalid, database.Refused)) else type(exc).__name__
        log.event_sync("index_finished", stage="index", outcome="refused", reason=reason)
    else:
        log.event_sync("index_finished", stage="index", outcome=outcome, reason=None)
