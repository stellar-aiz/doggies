"""scenario の状態と、実行全体の終了コード（#3449。決め方は PR #3311 の ``win_probe --suite`` を引き継ぐ）。

状態は 5 つ。

- ``pass``: 合格
- ``fail``: 判定が不合格（Then の ``assert`` が落ちた、``pytest.fail``）
- ``error``: 例外・時間切れ（判定まで進めなかった）
- ``not_run``: 前提が足りず流さなかった（``pytest.skip`` に理由を書く）
- ``unmeasurable``: 流したが判定できなかった（:class:`Unmeasurable` を送出する）

前提が足りずに流さなかった回を合格にしないため、``not_run`` と ``unmeasurable`` は終了コード 2 にする。
pytest の hook に依らない純粋な関数だけを置く（``tests/behavior/`` で単体試験する）。
"""

from __future__ import annotations

from collections.abc import Iterable

import pytest

STATUSES = ("pass", "fail", "error", "not_run", "unmeasurable")


class Unmeasurable(Exception):
    """流したが判定できなかったことを step から伝える。理由を引数に書く。"""


def classify(outcome: str, exc: BaseException | None) -> tuple[str, str | None]:
    """pytest の 1 つの段階（setup / call / teardown）の結果を (状態, 理由) にする。

    ``outcome`` は pytest の ``passed`` / ``failed`` / ``skipped``、``exc`` はその段階で起きた例外（``skipped`` なら
    ``pytest.skip`` の例外で、文字列が理由）。``failed`` のときは ``exc`` の型で分ける。
    """
    if outcome == "passed":
        return "pass", None
    if outcome == "skipped":
        return "not_run", (str(exc) if exc is not None else "") or "理由の記載なし"
    if isinstance(exc, Unmeasurable):
        return "unmeasurable", str(exc) or "理由の記載なし"
    if isinstance(exc, (AssertionError, pytest.fail.Exception)):
        return "fail", str(exc) or f"{type(exc).__name__}（理由の記載なし）"
    if exc is None:
        return "error", "失敗したが例外が渡されなかった"
    return "error", f"{type(exc).__name__}: {exc}"


def exit_code(statuses: Iterable[str]) -> int:
    """0 = すべて pass、1 = fail か error がある、2 = それ以外（前提不足・判定不能・pass が 1 つも無い）。"""
    found = list(statuses)
    if any(s in ("fail", "error") for s in found):
        return 1
    if found and all(s == "pass" for s in found):
        return 0
    return 2
