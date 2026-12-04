"""``doggies project bind list / approve / revoke`` — ``plugins.*.bind`` の承認の口（#2442）。

承認は turn の外で取る（意思決定 3）。``list`` は判定（``bind_consent.resolve``）をそのまま出し、desktop と
対話 TUI はこれで「未承認」を知る。``approve`` の承認は ``commands/approval``（``--yes`` か端末の y/N。#2659）。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import click
from rich.console import Console

from doggies.commands.approval import ApprovalRefused, obtain_approval
from doggies.commands.jsonl_wire import write_utf8_line
from doggies.services import bind_consent
from doggies.services.jsonl_envelope import envelope

console = Console(file=sys.stderr, highlight=False)


def _emit(event: str, payload: dict[str, Any], *, level: str = "info") -> None:
    write_utf8_line(sys.stdout, json.dumps(envelope(event, payload, level=level), ensure_ascii=False))


def _project(dir: str) -> Path:
    path = Path(dir).resolve()
    if not path.is_dir():
        raise click.ClickException(f"directory not found: {dir}")
    return path


def run_list(dir: str, *, json_output: bool) -> int:
    project = _project(dir)
    resolution = bind_consent.resolve(project)
    payload = {"project_dir": str(project), **resolution.to_dict()}
    if json_output:
        _emit("binds_listed", payload)
        return 0
    console.print(f"project: {project}")
    for p in resolution.opened:
        console.print(f"  [green]opened[/]   {p}")
    for p in resolution.pending:
        console.print(f"  [yellow]pending[/]  {p}（承認: doggies project bind approve {project} {p}）")
    for r in resolution.refused:
        console.print(f"  [red]refused[/]  {r['path']}（{r['reason']}）")
    for w in resolution.warnings:
        console.print(f"  [yellow]warning[/]  {w}")
    if not (resolution.opened or resolution.pending or resolution.refused):
        console.print("  （bind の提案はありません）")
    return 0


def run_approve(dir: str, path: str, *, yes: bool = False) -> int:
    project = _project(dir)
    # 承認画面は click の stderr へ（rich の console は import 時の stderr を掴むので、desktop や test の
    # 差し替えた stderr に届かない）。
    click.echo(bind_consent.approval_text(project, path), err=True)
    try:
        approved_by = obtain_approval("承認しますか?", yes=yes)
    except ApprovalRefused as exc:
        _emit("bind_refused", {"project_dir": str(project), "path": path, "reason": exc.reason}, level="warning")
        click.echo(exc.message, err=True)
        return 2
    reason, warnings = bind_consent.approve(project, path)
    if reason is not None:
        console.print(f"[red]承認できません: {reason}[/]")
        _emit("bind_refused", {"project_dir": str(project), "path": path, "reason": reason}, level="warning")
        return 1
    for w in warnings:
        console.print(f"[yellow]warning: {bind_consent.describe_warning(w)}[/]")
    console.print(f"[green]承認しました: {path}[/]")
    _emit(
        "bind_approved",
        {"project_dir": str(project), "path": path, "warnings": warnings, "approved_by": approved_by},
    )
    return 0


def run_revoke(dir: str, path: str) -> int:
    project = _project(dir)
    removed = bind_consent.revoke(project, path)
    if not removed:
        console.print(f"[yellow]承認はありませんでした: {path}[/]")
        _emit("bind_refused", {"project_dir": str(project), "path": path, "reason": "not_approved"}, level="warning")
        return 1
    console.print(f"[green]承認を取り消しました: {path}[/]")
    _emit("bind_revoked", {"project_dir": str(project), "path": path})
    return 0
