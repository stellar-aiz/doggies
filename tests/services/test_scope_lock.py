"""プロセスの生存判定（``process_alive``）。

作業スコープの排他ロック（#1955）は #2915 で撤去した。残るのは Shepherd の会議チャットが使う
生存判定だけで、``services/scope_lock`` の公開関数もこれ 1 つに限る。
"""

from __future__ import annotations

import os

from doggies.services import scope_lock
from doggies.services.scope_lock import process_alive

# 存在しない pid は「十分大きく、テスト中に割り当てられない」値を使う（PID_MAX 超え。macOS/Linux とも 99999 が上限）。
DEAD_PID = 4_000_001


class TestProcessAlive:
    def test_self_is_alive(self):
        assert process_alive(os.getpid()) is True

    def test_absent_pid_is_dead(self):
        assert process_alive(DEAD_PID) is False

    def test_non_positive_pid_is_dead(self):
        assert process_alive(0) is False
        assert process_alive(-1) is False


def test_lock_mechanism_is_gone():
    """#2915 AC-5: ロック部分は残っておらず、公開関数は ``process_alive`` だけ。"""
    public = {
        name
        for name, value in vars(scope_lock).items()
        if callable(value) and not name.startswith("_") and getattr(value, "__module__", None) == scope_lock.__name__
    }
    assert public == {"process_alive"}
