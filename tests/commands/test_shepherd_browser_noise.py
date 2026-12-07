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


# ---------------------------------------------------------------------------
# graceful leave（#556）: _safe_leave は bounded・best-effort
# ---------------------------------------------------------------------------


async def test_safe_leave_calls_leave_fn():
    from doggies.commands.shepherd import browser

    called = {}

    async def fake_leave(page):
        called["page"] = page

    await browser._safe_leave(fake_leave, "PAGE")
    assert called["page"] == "PAGE"


async def test_safe_leave_swallows_errors():
    """退出が失敗してもブラウザ teardown を止めない（例外を伝播しない）。"""
    from doggies.commands.shepherd import browser

    async def boom(page):
        raise RuntimeError("leave button not found")

    await browser._safe_leave(boom, "PAGE")  # 例外が出ないこと


async def test_safe_leave_is_bounded(monkeypatch):
    """退出がハングしても _LEAVE_TIMEOUT で打ち切る。"""
    from doggies.commands.shepherd import browser

    monkeypatch.setattr(browser, "_LEAVE_TIMEOUT", 0.05)

    async def hang(page):
        await asyncio.sleep(10)

    await asyncio.wait_for(browser._safe_leave(hang, "PAGE"), timeout=2)


async def test_safe_leave_completes_despite_cancellation():
    """_safe_leave 自身がキャンセルされても、退出操作は完走する（shield）。

    停止が task cancel として届くという実際の teardown 経路を再現する。
    """
    from doggies.commands.shepherd import browser

    left = asyncio.Event()

    async def slow_leave(page):
        await asyncio.sleep(0.2)
        left.set()

    task = asyncio.ensure_future(browser._safe_leave(slow_leave, "PAGE"))
    await asyncio.sleep(0.05)  # 退出着手後にキャンセル
    task.cancel()
    # _safe_leave は退出を完走させてから正常 return する（自身のキャンセルは握る。
    # キャンセル伝播は呼び出し側 join() の finally 機構が担う）。
    await task
    assert left.is_set()
