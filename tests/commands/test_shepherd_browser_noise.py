"""ブラウザクローズ後の Playwright teardown ノイズ抑制のテスト (#807)。

検証する不変則:
- ``_is_playwright_teardown_noise`` は TargetClosedError（クラス名一致）と
  driver 切断の plain Exception（メッセージ一致）を true、通常の例外を false にする。
- ``_silence_playwright_teardown_noise`` を入れた loop は、teardown ノイズを
  握り潰し、それ以外の例外は前段ハンドラへ委譲する。
- 多重 install しても前段（=自分自身）を二重ラップしない。

playwright 非依存（純 asyncio + 関数内 import の browser.py）なので、base+dev のみの
CI / pre-push hook でも実行される。
"""

from __future__ import annotations

import asyncio

from doggies.commands.shepherd import browser


class TargetClosedError(Exception):
    """Playwright の TargetClosedError をクラス名だけ模したダミー。判定は名前一致のため。"""


def test_is_playwright_teardown_noise_matches_target_closed_by_name() -> None:
    # メッセージは署名に含まれない文言にして、クラス名一致のみで true になることを示す。
    exc = TargetClosedError("page.evaluate: ...")
    assert browser._is_playwright_teardown_noise(exc) is True


def test_is_playwright_teardown_noise_matches_driver_closed_message() -> None:
    exc = Exception("Channel.send: Connection closed while reading from the driver")
    assert browser._is_playwright_teardown_noise(exc) is True


def test_is_playwright_teardown_noise_ignores_real_errors() -> None:
    assert browser._is_playwright_teardown_noise(ValueError("real bug")) is False


def test_silence_swallows_noise_and_delegates_real_errors() -> None:
    loop = asyncio.new_event_loop()
    try:
        seen: list[dict] = []
        loop.set_exception_handler(lambda _loop, ctx: seen.append(ctx))
        browser._silence_playwright_teardown_noise(loop)

        # teardown ノイズ: 前段ハンドラに届かない（握り潰される）。
        loop.call_exception_handler(
            {
                "message": "Task exception was never retrieved",
                "exception": TargetClosedError("Target page, context or browser has been closed"),
            }
        )
        loop.call_exception_handler(
            {
                "message": "Future exception was never retrieved",
                "exception": Exception("Channel.send: Connection closed while reading from the driver"),
            }
        )
        assert seen == []

        # 本物の例外: 前段ハンドラへ委譲される。
        real = ValueError("real bug")
        loop.call_exception_handler({"message": "boom", "exception": real})
        assert len(seen) == 1
        assert seen[0]["exception"] is real
    finally:
        loop.close()


def test_silence_is_idempotent() -> None:
    loop = asyncio.new_event_loop()
    try:
        browser._silence_playwright_teardown_noise(loop)
        first = loop.get_exception_handler()
        browser._silence_playwright_teardown_noise(loop)
        # 2 回目は no-op（同じハンドラのまま。二重ラップしない）。
        assert loop.get_exception_handler() is first
    finally:
        loop.close()
