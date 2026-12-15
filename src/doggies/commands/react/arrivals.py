"""メンションの届き方（#177）。見に行く時を決めるのはここだけで、watch と Desktop は何分ごとかを知らない。

:class:`Arrivals` の形で差し替える。今の実装は :class:`Polling` の 1 つ: 始めてすぐと、その後は
:data:`INTERVAL` 秒ごとに見に行く。見に行って失敗した回が続く間は、間隔を倍に延ばす（:data:`LONGEST` 秒まで）。
「今すぐ見に行く」（:meth:`Arrivals.nudge`）が来れば、待たずに見に行く。

すぐ届く方式（Slack の Socket Mode など）に替えるときも、ここに別の実装を足す。取りこぼさないため、届いた知らせは
「見に行く時」としてだけ使い、中身は同じ受け取りの操作で取りに行く形を第一の候補にする。
"""

from __future__ import annotations

import threading
from typing import Protocol

#: 見に行く間隔（秒）。
INTERVAL = 60.0
#: 失敗が続いたときの間隔の上限（秒）。
LONGEST = 15 * 60.0


class Arrivals(Protocol):
    """見に行く時を知らせる。``wait`` 以外は、ほかのスレッドから呼ばれる。"""

    def wait(self) -> bool:
        """見に行く時まで待つ。終わるなら偽。"""
        ...

    def settled(self, ok: bool) -> None:
        """見に行った結果。失敗なら次の間隔を延ばしてよい。"""
        ...

    def nudge(self) -> None:
        """待たずに見に行く。"""
        ...

    def close(self) -> None:
        """待つのをやめ、:meth:`wait` に偽を返させる。"""
        ...


class Polling:
    """一定の間隔で見に行く。"""

    def __init__(self, interval: float = INTERVAL, longest: float = LONGEST) -> None:
        self._interval = interval
        self._longest = longest
        self._failures = 0
        self._first = True
        self._closed = False
        self._woken = threading.Event()

    @property
    def delay(self) -> float:
        """次に見に行くまでの秒数。"""
        return min(self._interval * 2 ** min(self._failures, 10), self._longest)

    def wait(self) -> bool:
        if not self._first and not self._closed:
            self._woken.wait(self.delay)
        self._first = False
        self._woken.clear()
        return not self._closed

    def settled(self, ok: bool) -> None:
        self._failures = 0 if ok else self._failures + 1

    def nudge(self) -> None:
        self._woken.set()

    def close(self) -> None:
        self._closed = True
        self._woken.set()
