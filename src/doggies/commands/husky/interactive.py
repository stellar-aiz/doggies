"""``husky chat`` を端末で開いたときの Husky の入口（#2193 / #3420）。

画面と、画面が子を動かす部分は犬を問わない共通の部品（``commands/conversation_screen.py`` と
``tui/chat.py``、#3424）。ここには Husky に固有のこと（入口の検査、未承認フォルダの承認、案内の文言）だけを置く。
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path

import click

from doggies.commands.conversation_screen import ScreenDog, run_screen
from doggies.commands.husky.preflight import validate_entry

HUSKY = ScreenDog(name="husky", assistant_name="ハスキー", title="Husky Chat")


def _terminal_confirm(text: str) -> bool:
    click.echo(text, err=True)
    return click.confirm("承認しますか?", default=False, err=True)


def approve_pending_binds(project_dir: Path, *, confirm: Callable[[str], bool] | None = None) -> list[str]:
    """未承認の bind を 1 つずつ端末で聞き、y なら台帳に書く（#2442）。返り値は承認した path。

    ``confirm`` は test の seam（既定は ``click.confirm``）。非 TTY では聞かず空を返す。
    """
    from doggies.services import bind_consent

    resolution = bind_consent.resolve(project_dir)
    if not resolution.pending:
        return []
    if confirm is None and not sys.stdin.isatty():
        return []
    ask = confirm if confirm is not None else _terminal_confirm
    approved: list[str] = []
    for raw in resolution.pending:
        if not ask(bind_consent.approval_text(project_dir, raw)):
            continue
        reason, warnings = bind_consent.approve(project_dir, raw)
        if reason is not None:
            click.echo(f"承認できません: {raw}（{reason}）", err=True)
            continue
        for w in warnings:
            click.echo(f"warning: {bind_consent.describe_warning(w)}", err=True)
        approved.append(raw)
    return approved


def run_interactive(
    dir: str,
    *,
    backend_name: str,
    chat_key: str | None = None,
    require_existing: bool = False,
    fork_from: str | None = None,
) -> None:
    """bind 承認後に画面と会話を開き、終了時に続きのコマンドを残す。"""
    project_dir = validate_entry(dir, None)
    approve_pending_binds(project_dir)
    run_screen(
        project_dir,
        HUSKY,
        backend_name=backend_name,
        chat_key=chat_key,
        require_existing=require_existing,
        fork_from=fork_from,
    )
