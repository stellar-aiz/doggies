"""利用者が指定した1用途の提案・採否・再構築。通常の巡回・対話からは起動しない。"""

from __future__ import annotations

import sqlite3
from hashlib import sha256
from pathlib import Path

import click

from doggies.commands import approval
from doggies.commands.doberman import index_proposal, records, tagging
from doggies.commands.index import database, files
from doggies.commands.session_lock import SessionBusy, SessionLockError
from doggies.domain.doberman.personal_index import DEFINITIONS, Invalid, Plan, TABLE, VIEW, text
from doggies.services import confinement
from doggies.services.runlog import RunLog

_MESSAGES = {
    **tagging.REASON_TEXT,
    "invalid_sources": "対象を --source で1〜32件指定してください。",
    "unsupported_source": "UTF-8 の md・txt・csv または xlsx を指定してください。",
    "invalid_location": "根拠の位置が原本にありません。",
    "unconfirmed_link": "試算を使った記載を確認できません。対応は未確認です。",
    "unrecoverable": "指定した版の原本がなく、復元できません。",
    "invalid_guide": "再構築の宣言を読み取れません。手順書を確認してください。",
    "source_changed": "抽出後に原本が変わりました。提案からやり直してください。",
    "version_conflict": "提案後に手順か公開版が変わりました。読み直してください。",
    "invalid_purpose": "目的と --source を指定するか、--rebuild を使用してください。",
    "input_limit": "入力が上限を超えました。対象を絞ってください。",
    "ai_limit": "AI の利用量が上限を超えました。対象を絞ってください。",
    "approval_unavailable": "端末で提案を確認してください。",
    "name_conflict": "既存の表や手順との対応を確認できません。上書きしません。",
}


def _catalog(image: bytes | None, owner: str, guide: bytes | None) -> tuple[str, set[str]]:
    if image is None:
        return "missing", set()
    catalog = database.read(image, owner, "catalog")
    expected = database.read(image, owner, "query", "SELECT maintenance_sha256 FROM _meta")["rows"][0][0]
    pending = expected != (sha256(guide).hexdigest() if guide is not None else None)
    if pending:
        click.echo("手順書の変更が未反映です。旧版を最新として扱わないでください。")
    for name, description, _, _ in catalog["rows"]:
        click.echo(database.encode({"表またはビュー": name, "用途": description}))
    return catalog["version"], {row[0] for row in catalog["rows"]}


def _restore(project: Path, guide: bytes | None) -> tuple[Plan, dict]:
    if guide is None:
        raise Invalid("invalid_guide")
    plan = Plan.restore(guide)
    try:
        sources, digests = index_proposal.collect(project, tuple(plan.digests))
    except database.Refused as exc:
        if str(exc) == "source_missing":
            raise Invalid("unrecoverable") from exc
        raise
    if digests != plan.digests:
        raise Invalid("unrecoverable")
    return plan, sources


def _design(project: Path, purpose: str, paths: tuple[str, ...], backend: str, log: RunLog) -> tuple[Plan, dict]:
    purpose = text(purpose)
    sources, digests = index_proposal.collect(project, paths)
    prompt = database.encode({"目的": purpose, "資料": sources}).encode()
    proposal = index_proposal.propose(project, backend, prompt, log)
    return Plan(purpose, digests, proposal), sources


def _confirm(plan: Plan, rows: list[tuple[str, ...]], guide: bytes | None, *, replace: bool, rebuild: bool) -> None:
    click.echo(f"目的　{plan.purpose}\n回答例　{plan.proposal['example']}\n抽出　{plan.proposal['rule']}")
    click.echo("対象と版　" + database.encode(plan.digests))
    for path, pos, label, unit, value, _, book, cell, amount, _ in rows:
        click.echo(database.encode([path, pos, label, unit, value, book, cell, amount]))
    if replace:
        click.echo(f"{TABLE} と {VIEW} を作り直します。表の手修正は原本や共有メモリにも残してください。")
    if guide is not None and not rebuild:
        click.echo("現在の手順書を置き換えます。手修正を保つには見送り、--rebuild を使ってください。")
        click.echo(database.encode(guide.decode()))
        approval.obtain_approval("現在の手順書を新しい定義で置き換えますか？", yes=False)
    if rebuild:
        click.echo("追記はそのまま残します。再構築に適用するのは手順書の宣言部分です。")
    approval.obtain_approval("この範囲と定義を採用して公開しますか？", yes=False)


def _can_replace(image: bytes | None, owner: str, names: set[str], guide: bytes | None) -> bool:
    if not {TABLE, VIEW} & names:
        return False
    schema = database.read(image, owner, "schema")["schema"]
    if guide is None or any(schema.get(name) != ddl for name, ddl in DEFINITIONS.items()):
        raise Invalid("name_conflict")
    Plan.restore(guide)
    return True


def _execute(
    project: Path, purpose: str | None, paths: tuple[str, ...], rebuild: bool, backend: str, log: RunLog
) -> str:
    if confinement.is_confined():
        raise Invalid("host_only")
    owner = files.owner_name()
    guide = files.read_guide(project, owner)
    image = files.published(project, owner)
    version, names = _catalog(image, owner, guide)
    if names and not rebuild:
        click.echo("既存の用途で足りる場合は doggies index schema と query で参照できます。")
        if not paths:
            return "catalog"
        approval.obtain_approval("不足分について新しい提案を受け取りますか？", yes=False)
    replace = _can_replace(image, owner, names, guide)

    if rebuild:
        plan, sources = _restore(project, guide)
    else:
        if not purpose:
            raise Invalid("invalid_purpose")
        plan, sources = _design(project, purpose, paths, backend, log)
    rows = plan.evidence(sources)
    log.event_sync(
        "index_proposed",
        stage="index",
        sources=len(sources),
        rows=len(rows),
        input_bytes=len(database.encode(sources).encode()),
    )
    _confirm(plan, rows, guide, replace=replace, rebuild=rebuild)
    request = plan.request(version, rows, replace=replace)
    if len(database.encode(request).encode()) > database.MAX_BYTES:
        raise Invalid("input_limit")
    publication = files.Publication(guide, guide if rebuild and guide is not None else plan.guide(), plan.digests)
    new = files.apply(project, owner, request, publication=publication)
    click.echo(f"公開しました。版 {new}。doggies index schema {TABLE} で定義を確認できます。")
    return "published"


def run(purpose: str | None, paths: tuple[str, ...], rebuild: bool, backend: str) -> None:
    project = Path.cwd()
    with RunLog(cwd=project, dog="doberman", run_kind="index") as log:
        reason = None
        try:
            outcome = _execute(project, purpose, paths, rebuild, backend, log)
        except approval.ApprovalRefused as exc:
            outcome = exc.reason
            if outcome == "declined":
                click.echo("見送りました。")
            else:
                reason = outcome
        except (Invalid, database.Refused) as exc:
            reason = str(exc)
        except SessionBusy:
            reason = "busy"
        except (SessionLockError, records.JournalError):
            reason = "unsafe_path"
        except (OSError, sqlite3.Error, ValueError, TypeError, click.ClickException) as exc:
            reason = "index_failed"
            log.event_sync(
                "index_error", stage="index", error_type=type(exc).__name__, errno=getattr(exc, "errno", None)
            )
        if reason:
            outcome = "refused"
            log.mark_failed(reason)
        log.event_sync("index_finished", stage="index", outcome=outcome, reason=reason)
    if reason:
        raise click.ClickException(f"{_MESSAGES.get(reason, '索引を公開できませんでした。')}（{reason}）")
