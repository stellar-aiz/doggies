"""``shepherd join`` の会議 URL 清掃（#871）のテスト。

serve の mention dispatch（``handle_event`` / 二重 join ガード / 同時 join 上限）を検証していた
テスト群は、対象コードごと #1440 で削除した（常駐デーモン廃止 #1217 により到達不能）。
実 Teams / 実 Slack を要する入室・文字起こしは [MANUAL] 扱い（Issue の検証方針）。
"""

from __future__ import annotations

from doggies.commands.shepherd import join as J


# ---------------------------------------------------------------------------
# [LOGIC] sanitize_meeting_url — 貼り付け混入物の除去（#871）
# ---------------------------------------------------------------------------


class TestSanitizeMeetingUrl:
    def test_truncates_at_first_control_char(self):
        # ESC 自体は制御文字だが後続 ``[27;2;13`` は印字可能。最初の制御文字以降を切り捨てる。
        url = "https://teams.microsoft.com/meet/1234567890123?p=TESTPASS\x1b[27;2;13"
        assert J.sanitize_meeting_url(url) == "https://teams.microsoft.com/meet/1234567890123?p=TESTPASS"

    def test_strips_surrounding_whitespace_and_trailing_newline(self):
        assert (
            J.sanitize_meeting_url("  https://teams.microsoft.com/meet/x?p=AAAA\n")
            == "https://teams.microsoft.com/meet/x?p=AAAA"
        )

    def test_leaves_clean_url_unchanged(self):
        url = "https://teams.microsoft.com/meet/1234567890123?p=TESTPASS"
        assert J.sanitize_meeting_url(url) == url


# ---------------------------------------------------------------------------
# [LOGIC] #1440: serve dispatch 由来の公開 API が消えている（再導入の回帰防止）
# ---------------------------------------------------------------------------


def test_serve_dispatch_surface_is_gone():
    """``handle_event`` / 停止 API / 同時 join レジストリを再導入していないこと。

    常駐デーモンは #1217 で廃止済み。到達不能な dispatch 経路を復活させると、
    #1438 のようなリファクタで「この経路も検証すべきか」の判断コストが再発する。
    """
    for removed in ("handle_event", "stop_join", "stop_all_joins", "_active_joins", "extract_meeting_url"):
        assert not hasattr(J, removed), f"{removed} は #1440 で削除済み"
    assert J.__all__ == ["sanitize_meeting_url"]
