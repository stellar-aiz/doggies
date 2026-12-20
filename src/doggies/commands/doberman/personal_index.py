"""利用者が指定した1用途の提案・採否・再構築。巡回時は合意済みの範囲だけを更新する。"""

from __future__ import annotations

import sqlite3
from hashlib import sha256
from pathlib import Path

import click

from doggies.commands import approval
from doggies.commands.doberman import index_candidates, index_proposal, index_refresh, records, tagging
from doggies.commands.index import database, files
from doggies.commands.session_lock import SessionBusy, SessionLockError
from doggies.domain.doberman.personal_index import Definition, Invalid, Plan, TABLE, VIEW, text
from doggies.services import confinement
from doggies.services.runlog import RunLog

_MESSAGES = {
    **tagging.REASON_TEXT,
    "writer_conflict": "書き手が異なるか未登録です。旧端末の停止と版を確認し、index claim で引き継いでください。",
    "invalid_scope": "巡回対象のフォルダを指定し、各範囲に原本を含めてください。",
    "unconfirmed_source": "原本の移動・未同期・削除を確認できません。巡回後に再試行するか、対象を再指定してください。",
    "invalid_sources": "対象を --source で1〜32件指定してください。",
    "unsupported_source": "UTF-8 の md・txt・csv または xlsx を指定してください。",
    "invalid_location": "根拠の位置が原本にないか、提案のキーが重複しています。",
    "unconfirmed_link": "原文にファイルまたは指定セルの使用が明記されていません。対応は未確認です。",
    "invalid_proposal": "提案の定義または根拠が不正です。用途と原本を確認してください。",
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
        if plan.scope and "book" not in plan.definition.names:
            # 差分追加を重ねた用途は原本ごとに指定位置だけを復元する。
            positions: dict = {path: set() for path in plan.digests}
            for row in plan.proposal["rows"]:
                if row["source"] not in positions:
                    raise Invalid("invalid_location")
                positions[row["source"]].add(row["position"])
            sources, digests = {}, {}
            for path, selected in positions.items():
                values, hashes = index_proposal.collect(project, (path,))
                digests.update(hashes)
                sources[path] = {k: v for k, v in values[path].items() if k in selected}
        else:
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


def _confirm(plan: Plan, rows: list[dict[str, str]], guide: bytes | None, *, replace: bool, rebuild: bool) -> None:
    click.echo(f"目的　{plan.purpose}\n回答例　{plan.proposal['example']}\n抽出　{plan.proposal['rule']}")
    click.echo("対象と版　" + database.encode(plan.digests))
    click.echo(plan.scope_text())
    click.echo(plan.definition.describe())
    for row in rows:
        click.echo(database.encode(row))
    if replace:
        click.echo(f"{TABLE} と {VIEW} を作り直します。表の手修正は原本や共有メモリにも残してください。")
    if guide is not None and not rebuild:
        click.echo("現在の手順書を置き換えます。手修正を保つには見送り、--rebuild を使ってください。")
        click.echo(database.encode(guide.decode()))
        approval.obtain_approval("現在の手順書を新しい定義で置き換えますか？", yes=False)
    if rebuild:
        click.echo("追記はそのまま残します。再構築に適用するのは手順書の宣言部分です。")
    approval.obtain_approval("この範囲と定義を採用して公開しますか？", yes=False)


def _can_replace(image: bytes | None, owner: str, names: set[str], guide: bytes | None) -> Definition | None:
    if not {TABLE, VIEW} & names:
        return None
    snapshot = database.read(image, owner, "schema")
    if guide is None:
        raise Invalid("name_conflict")
    previous = Plan.restore(guide).published_definition(snapshot["version"])
    if any(snapshot["schema"].get(name) != ddl for name, ddl in previous.schema().items()):
        raise Invalid("name_conflict")
    return previous


def _execute(
    project: Path,
    purpose: str | None,
    paths: tuple[str, ...],
    rebuild: bool,
    backend: str,
    log: RunLog,
    scope: tuple[str, ...],
) -> str:
    if confinement.is_confined():
        raise Invalid("host_only")
    owner = files.owner_name()
    guide = files.read_guide(project, owner)
    image = files.published(project, owner)
    version, names = _catalog(image, owner, guide)

    def build(purpose: str | None) -> str:
        if names and not rebuild:
            click.echo("既存の用途で足りる場合は doggies index schema と query で参照できます。")
            if not paths:
                return "catalog"
            approval.obtain_approval("不足分について新しい提案を受け取りますか？", yes=False)
        previous = _can_replace(image, owner, names, guide)

        if rebuild:
            plan, sources = _restore(project, guide)
        else:
            if not purpose:
                raise Invalid("invalid_purpose")
            plan, sources = _design(project, purpose, paths, backend, log)
            plan = Plan(plan.purpose, plan.digests, plan.proposal, scope=scope)
        index_refresh.validate_scope(plan)
        rows = plan.evidence(sources)
        log.event_sync(
            "index_proposed",
            stage="index",
            sources=len(sources),
            rows=len(rows),
            input_bytes=len(database.encode(sources).encode()),
        )
        _confirm(plan, rows, guide, replace=previous is not None, rebuild=rebuild)
        new = index_refresh.publish(project, owner, plan, version, rows, previous, guide, rebuild=rebuild)
        click.echo(f"公開しました。版 {new}。doggies index schema {TABLE} で定義を確認できます。")
        return "published"

    if purpose is None and not rebuild:
        decision = index_candidates.review(project, owner, log, build if paths else None)
        if decision is not None:
            return decision
        if names:
            return "catalog"
    return build(purpose)


def run(
    purpose: str | None,
    paths: tuple[str, ...],
    rebuild: bool,
    backend: str,
    scope: tuple[str, ...] = (),
    refresh: bool = False,
) -> None:
    project = Path.cwd()
    with RunLog(cwd=project, dog="doberman", run_kind="index") as log:
        reason = None
        try:
            if refresh:
                outcome = index_refresh.refresh(project, backend, log)
                click.echo(
                    {
                        "manual": "自動更新の範囲が未設定です。",
                        "published": "公開しました。",
                        "unchanged": "変更はありません。",
                    }[outcome]
                )
            else:
                outcome = _execute(project, purpose, paths, rebuild, backend, log, scope)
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
