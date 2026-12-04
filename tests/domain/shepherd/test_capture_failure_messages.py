"""ready に至らなかった理由の文言が経路（join / listen）ごとに分かれていること（#552 AC-A5）。

listen 経路は join 用語彙を流用していたため、8 秒で即死したケースまで
「音声ソースの準備がタイムアウトしました」と表示していた。
"""

from __future__ import annotations

from doggies.domain.shepherd.session import (
    _JOIN_FAILURE_MESSAGES,
    _LISTEN_DEFAULT_FAILURE_MESSAGE,
    _capture_failure_message,
)


def test_listen_ended_does_not_claim_a_timeout():
    message = _capture_failure_message("ended", is_join=False)
    assert "タイムアウト" not in message
    assert "終了" in message


def test_listen_unknown_still_reports_a_timeout():
    """本当に timeout した場合（``unknown``）の文言は変えない。"""
    assert _capture_failure_message("unknown", is_join=False) == _LISTEN_DEFAULT_FAILURE_MESSAGE
    assert "タイムアウト" in _LISTEN_DEFAULT_FAILURE_MESSAGE


def test_join_messages_are_unchanged():
    for reason, expected in _JOIN_FAILURE_MESSAGES.items():
        assert _capture_failure_message(reason, is_join=True) == expected


def test_stt_engine_died_never_claims_a_timeout():
    """STT 死は両経路とも専用文言で、既定の「タイムアウト」に落ちない (#2241 AC-3)。"""
    for is_join in (True, False):
        message = _capture_failure_message("stt_engine_died", is_join=is_join)
        assert "タイムアウト" not in message
        assert message != _LISTEN_DEFAULT_FAILURE_MESSAGE
        assert "音声認識エンジン" in message
