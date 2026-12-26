"""檻の子 1 つに渡す session tmp の、起動前の準備から後始末まで（Issue #540）。

3 つの enforcement は session tmp を自分の流儀で作り（置き場と名前は enforcement 固有）、ここへ渡す。
「残った RunLog の作業分を引き取ってから消す」という順序は :meth:`SessionTmp.close` だけが持つ。
"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from doggies.services import runlog_recovery


def _remove(path: Path) -> None:
    shutil.rmtree(path, ignore_errors=True)


@dataclass(frozen=True)
class SessionTmp:
    """``open`` と ``close`` はファイル操作で待つので、event loop からは ``asyncio.to_thread`` で呼ぶ。"""

    project: Path
    path: Path
    #: 会話に紐づく session tmp は残す。次のターンの ``--resume`` がここの session state を読む（#1662）。
    keep: bool = False
    #: 消し方。Windows は長いパスに対応した消し方を渡す。
    remove: Callable[[Path], None] = _remove

    def open(self) -> dict[str, str]:
        """子を起動する直前に呼ぶ。前に残った作業分を回収し、子に重ねる env を返す。"""
        return runlog_recovery.open_session(self.project, self.path)

    def close(self) -> None:
        """子が終わった後（または起動に失敗した後）に呼ぶ。作業分を引き取り、単発の session tmp なら消す。

        資格情報（``.credentials.json`` 等）を含むので、引き取れなくても消す（#1552）。
        """
        runlog_recovery.close_session(self.project, self.path)
        if not self.keep:
            self.remove(self.path)
