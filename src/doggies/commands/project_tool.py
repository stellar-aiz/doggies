"""``doggies project tool allow / revoke / list`` — turn の途中で動かしてよい道具の事前の許可（#2451）。

turn の途中では承認を聞けないので、犬からの依頼は利用者が事前に出した許可だけで判定する。許可は
``(project, <plugin>:<tool>, args の先頭)`` の組（``services/tool_grants``）。``allow`` の承認は
``commands/approval``（``--yes`` か端末の y/N。#2659）で、``bind approve`` と同じ形。
"""

from __future__ import annotations

import click

from doggies.commands.approval import ApprovalRefused, obtain_approval

# 同じ ``project`` group の ``bind`` と同じ口（envelope の 1 行・DIR の検査）。
from doggies.commands.project_bind import _emit, _project
from doggies.services import tool_grants


def _spec(spec: str) -> str:
    if ":" not in spec or spec.startswith(":") or spec.endswith(":"):
        raise click.ClickException(f"道具は <plugin>:<name> の形で指定してください: {spec!r}")
    return spec


def run_list(dir: str, *, json_output: bool) -> int:
    project = _project(dir)
    entries = tool_grants.listing(project)
    if json_output:
        _emit("tool_grants_listed", {"project_dir": str(project), "grants": dict(sorted(entries.items()))})
        return 0
    click.echo(f"project: {project}", err=True)
    if not entries:
        click.echo("  （turn の途中で動かしてよい道具の許可はありません）", err=True)
    for spec, prefixes in sorted(entries.items()):
        for prefix in prefixes:
            click.echo(f"  {tool_grants.describe(spec, prefix)}", err=True)
    return 0


def run_allow(dir: str, spec: str, args: tuple[str, ...], *, yes: bool = False) -> int:
    """``--any-args`` は ARGS の位置で受ける（道具の引数をそのまま通す口なので click のオプションにしない）。"""
    project = _project(dir)
    spec = _spec(spec)
    any_args = tool_grants.ANY_ARGS in args
    prefix = [a for a in args if a != tool_grants.ANY_ARGS]
    if not prefix and not any_args:
        raise click.ClickException(
            f"args の先頭を指定するか、引数を問わないなら {tool_grants.ANY_ARGS} を明示してください"
        )
    if prefix and any_args:
        raise click.ClickException(f"{tool_grants.ANY_ARGS} と args の先頭は同時に指定できません")
    click.echo(
        f"project {project} の犬が turn の途中で、道具 {tool_grants.describe(spec, prefix)} を"
        "あなたに聞かずに host で動かせるようになります（引数の先頭がこれに一致する依頼だけ）。\n"
        "道具は利用者の gh / git / 環境変数をそのまま使います。中身を信頼できるときだけ許可してください。",
        err=True,
    )
    try:
        approved_by = obtain_approval("許可しますか?", yes=yes)
    except ApprovalRefused as exc:
        _emit(
            "tool_grant_refused",
            {"project_dir": str(project), "spec": spec, "prefix": prefix, "reason": exc.reason},
            level="warning",
        )
        click.echo(exc.message, err=True)
        return 2
    added = tool_grants.allow(project, spec, prefix)
    click.echo(("許可しました: " if added else "既に許可済みです: ") + tool_grants.describe(spec, prefix), err=True)
    _emit(
        "tool_granted",
        {"project_dir": str(project), "spec": spec, "prefix": prefix, "added": added, "approved_by": approved_by},
    )
    return 0


def run_revoke(dir: str, spec: str, args: tuple[str, ...], *, all_prefixes: bool) -> int:
    project = _project(dir)
    spec = _spec(spec)
    prefix = None if all_prefixes else list(args)
    removed = tool_grants.revoke(project, spec, prefix)
    if not removed:
        _emit(
            "tool_grant_refused",
            {"project_dir": str(project), "spec": spec, "prefix": prefix, "reason": "not_granted"},
            level="warning",
        )
        click.echo("その許可はありません", err=True)
        return 1
    click.echo(f"許可を取り消しました: {spec}", err=True)
    _emit("tool_grant_revoked", {"project_dir": str(project), "spec": spec, "prefix": prefix})
    return 0
