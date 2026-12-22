"""利用者が指定した1用途の提案・採否・再構築。巡回時は合意済みの範囲だけを更新する。"""

from __future__ import annotations

import sqlite3
from hashlib import sha256
from pathlib import Path

import click

from doggies.commands import approval
from doggies.commands.doberman import index_candidates, index_refresh, records, tagging
from doggies.commands.index import database, files
from doggies.commands.session_lock import SessionBusy, SessionLockError
from doggies.domain.doberman.personal_index import Invalid, Plan, text
from doggies.services import confinement
from doggies.services.runlog import RunLog

_MESSAGES = {
    **tagging.REASON_TEXT,
    "writer_conflict": "書き手が異なるか未登録です。旧端末の停止と版を確認し、index claim で引き継いでください。",
    "invalid_scope": "巡回対象のフォルダを指定し、各範囲に原本を含めてください。",
    "unconfirmed_source": "原本の移動・未同期・削除を確認できません。巡回後に再試行するか、対象を再指定してください。",
    "invalid_sources": "対象を --source で1〜32件指定してください。",
    "unsupported_source": "UTF-8 の md・txt・csv または xlsx を指定してください。",
    "legacy_guide": "旧手順は query で参照のみ。目的と --source を指定し別名で提案してください。",
    "correction_conflict": "訂正条件と抽出結果を確認し、手順書と原本を照合してください。",
    "sql_denied": "提案が許可された操作を超えました。新しい表への作成と投入だけを提案してください。",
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


def _instructions(guide: bytes | None, rebuild: bool) -> tuple[Plan | None, str]:
    if guide and guide.startswith(b"<!-- doggies:index:3 -->"):
        plan = Plan.restore(guide)
        return plan, plan.notes(guide)
    if rebuild:
        raise Invalid("legacy_guide" if guide and b"doggies:index:2" in guide else "invalid_guide")
    if guide:
        click.echo("既存の手順を末尾に保存します。既存表は残し、新しい名前を使用します。")
    return None, guide.decode() if guide else ""


def _check_names(replace: bool, previous: Plan | None, plan: Plan, names: set[str]) -> None:
    if replace and (not previous or previous.fixed() != plan.fixed() or not plan.catalog.keys() <= names):
        raise Invalid("name_conflict")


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
        previous, notes = _instructions(guide, rebuild)
        fixed = previous if rebuild else None
        plan, inserts, example = index_refresh.propose(
            project,
            backend,
            log,
            fixed.purpose if fixed else text(purpose),
            tuple(fixed.digests) if fixed else paths,
            fixed.scope if fixed else scope,
            fixed,
            notes,
            rebuild=rebuild,
        )
        replace = bool(names & plan.catalog.keys())
        _check_names(replace, previous, plan, names)
        click.echo(
            database.encode(
                {
                    "目的": plan.purpose,
                    "回答例": example,
                    "抽出": plan.rule,
                    "対象と版": plan.digests,
                    "巡回範囲": plan.scope,
                    "定義": plan.ddl,
                    "用途と出典": plan.catalog,
                    "投入": inserts,
                    "追記": notes,
                }
            )
        )
        if guide and not rebuild:
            approval.obtain_approval("現在の更新手順を切り替えますか？ 追記と別名の既存表は残します。", yes=False)
        if replace:
            click.echo("表示した表の全行を再抽出した内容で置き換えます。")
        approval.obtain_approval("この範囲と定義を採用して公開しますか？", yes=False)
        new = index_refresh.publish(project, owner, version, guide, plan, notes, inserts, replace=replace)
        click.echo(f"公開しました。版 {new}。doggies index schema で定義を確認できます。")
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
