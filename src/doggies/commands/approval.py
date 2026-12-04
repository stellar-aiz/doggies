"""台帳に書く・host で動かす前の利用者の承認（#2659）。

``project bind approve``・``project tool allow``・``doggies tool <plugin>:<name>`` が同じ口を使う。通る経路は名前の
ある 2 つだけ: 端末の y（``tty``）と、呼び手が「確認は取った」と宣言する ``--yes``（``yes``。desktop はダイアログの後に
付けて spawn する）。どちらも無ければ閉じたまま。承認の台帳（``~/.doggies/config/``）は檻に開けないので、檻の中からは
EPERM に化ける前に ``host_only`` で拒む（実保証は sandbox。これは観測性のための早期拒否）。
"""

from __future__ import annotations

import sys

import click

#: ``--yes`` の宣言（3 つの command で同じ）。道具の引数を素通しする command では最初の位置引数より前に置く。
yes_option = click.option(
    "--yes", is_flag=True, default=False, help="聞かずに通す（呼び手が確認済み。desktop がダイアログの後に付ける）。"
)


def stdin_is_tty() -> bool:
    """承認を聞ける端末があるか（test はここを差し替える。CliRunner は ``sys.stdin`` を入れ替えるため）。"""
    return sys.stdin.isatty()


class ApprovalRefused(Exception):
    """承認を取れなかった。``reason`` は RunLog / envelope の語彙、``message`` は人向け（stderr）。"""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message


def obtain_approval(prompt: str, *, yes: bool) -> str:
    """承認の経路（``"yes"`` / ``"tty"``）を返す。取れなければ :class:`ApprovalRefused`
    （``host_only`` / ``approval_unavailable`` / ``declined``）。"""
    # ``cli`` は起動時にこの module を読む（``yes_option``）ので、confinement は使うときにだけ読む。
    from doggies.services import confinement

    if confinement.is_confined():
        raise ApprovalRefused("host_only", "host でだけ承認できます（檻の中からは書きません・動かしません）")
    if yes:
        return "yes"
    if not stdin_is_tty():
        raise ApprovalRefused(
            "approval_unavailable", "承認を取れる端末がありません（確認済みなら --yes を付けてください）"
        )
    try:
        approved = click.confirm(prompt, default=False, err=True)
    except click.Abort:  # prompt での Ctrl-C / EOF も「取りやめ」（RunLog に Abort の例外を残さない）
        approved = False
    if not approved:
        raise ApprovalRefused("declined", "取りやめました")
    return "tty"
