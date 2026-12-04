"""``domain/common/stamp`` — 犬をまたぐ時刻刻印の書式（#1876）。

書式が 1 箇所に閉じていることが本 module の存在理由なので、値そのものに加えて
shepherd の ``session_stamp`` が同じ変換を通ることも固定する。
"""

from datetime import datetime

from doggies.domain.common.stamp import folder_stamp
from doggies.domain.shepherd.types import session_stamp


class TestFolderStamp:
    def test_formats_to_minute_precision(self):
        assert folder_stamp(datetime(2026, 8, 26, 9, 30, 45)) == "20260826_0930"

    def test_zero_pads(self):
        assert folder_stamp(datetime(2026, 1, 2, 3, 4)) == "20260102_0304"

    def test_shepherd_session_stamp_shares_the_format(self):
        """shepherd 側の変換が同じ書式を通ること（重複定義に戻していない）。"""
        assert session_stamp("20260826-093045") == folder_stamp(datetime(2026, 8, 26, 9, 30, 45))

    def test_shepherd_session_stamp_rejects_unexpected_shape(self):
        assert session_stamp("2026-08-26") is None
