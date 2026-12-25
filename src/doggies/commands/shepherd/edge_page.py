"""Windows 配布版の会議ページ。既存の参加処理が使う主文書の操作だけを CDP に写す。

セレクターと判定は browser / join_lifecycle が所有する。収音は主文書以外にも
またがるため、そちらで管理する実行コンテキスト一覧を frames で公開する。
"""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any


class EdgePage:
    def __init__(self, client, session_id: str, frames: Callable[[], list[Any]]) -> None:
        self._client = client
        self._session_id = session_id
        self._frames = frames
        self.url = "about:blank"
        self._main_id = ""
        self._loaded = asyncio.Event()
        self._loaded_id = ""
        client.register.Page.frameNavigated(self._navigated)
        client.register.Page.navigatedWithinDocument(self._within_document)
        client.register.Page.lifecycleEvent(self._lifecycle)

    @property
    def frames(self):
        return self._frames()

    def _navigated(self, event, session_id) -> None:
        frame = event["frame"]
        if session_id == self._session_id and not frame.get("parentId"):
            self._main_id = frame["id"]
            self.url = frame["url"] + frame.get("urlFragment", "")

    def _within_document(self, event, session_id) -> None:
        if session_id == self._session_id and event["frameId"] == self._main_id:
            self.url = event["url"]

    def _lifecycle(self, event, session_id) -> None:
        if session_id == self._session_id and event["name"] == "DOMContentLoaded" and event["frameId"] == self._main_id:
            self._loaded_id = event["loaderId"]
            self._loaded.set()

    async def _send(self, method: str, **params) -> dict[str, Any]:
        return await self._client.send_raw(method, params, session_id=self._session_id)

    async def goto(self, url: str, *, wait_until: str, timeout: int) -> None:
        if wait_until != "domcontentloaded":
            raise ValueError("DOMContentLoaded だけを待機できます")
        async with asyncio.timeout(timeout / 1000):
            await self._send("Page.setLifecycleEventsEnabled", enabled=True)
            nav = await self._send("Page.navigate", url=url)
            if nav.get("errorText"):
                raise RuntimeError(f"会議ページへの移動に失敗しました ({nav['errorText']})")
            # 同一文書内の遷移では loaderId がない。応答より先に届いたイベントも拾う。
            while nav.get("loaderId") and nav["loaderId"] != self._loaded_id:
                self._loaded.clear()
                await self._loaded.wait()

    async def evaluate(self, function: str):
        response = await self._send(
            "Runtime.evaluate", expression=f"({function})()", returnByValue=True, awaitPromise=True, userGesture=True
        )
        if "exceptionDetails" in response:
            # JS 例外の内容には会議の情報が含まれうる。
            raise RuntimeError("会議ページの JavaScript 評価に失敗しました")
        return response["result"].get("value")

    def locator(self, selector: str) -> _Locator:
        return _Locator(self, selector)

    async def screenshot(self, *, path: str) -> None:
        result = await self._send("Page.captureScreenshot", format="png")
        Path(path).write_bytes(base64.b64decode(result["data"]))

    async def content(self) -> str:
        return await self.evaluate("() => document.documentElement.outerHTML")


# text=/…/i は表示待ちだけに使う。非表示のテンプレートをロビーと誤認しないよう
# 描画された本文を読む。:has-text と通常の CSS の混在時も文書順で先頭を選ぶ。
_FIND = r"""
selector => {
    if (selector.startsWith('text=/')) {
        const pattern = new RegExp(selector.slice(6, -2), 'i');
        return document.body && pattern.test(document.body.innerText) ? document.body : null;
    }
    if (!selector.includes(':has-text(')) return document.querySelector(selector);
    const parts = selector.split(/,\s*/).map(part => {
        const m = part.match(/^button:has-text\("(.+)"\)$/);
        return m ? ['button', m[1].toLowerCase()] : [part, ''];
    });
    return Array.from(document.querySelectorAll(parts.map(p => p[0]).join(','))).find(
        el => parts.some(([css, text]) => el.matches(css) &&
            (!text || el.textContent.replace(/\s+/g, ' ').toLowerCase().includes(text)))
    );
}
"""

# 待機と操作の間で再描画が起きても古い要素を使わないよう、毎回同一評価内で解決する。
_ACTION = """
(el, action) => {
    if (!el) return false;
    if (action === 'attached') return true;
    if (action === 'force') { el.click(); return true; }
    if (!el.checkVisibility({visibilityProperty: true})) return false;
    if (action !== 'visible') el.scrollIntoView({block:'center', inline:'nearest', behavior:'instant'});
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height) return false;
    if (action === 'visible' || action === 'scroll') return true;
    if (el.matches(':disabled') || el.closest('[aria-disabled="true"]')) return false;
    if (action === 'click') {
        const x = r.x + r.width / 2, y = r.y + r.height / 2;
        return el.contains(document.elementFromPoint(x, y)) && {x, y};
    }
    if (action === 'fill' && (el.readOnly || !(el.select || el.isContentEditable))) return false;
    el.focus();
    if (document.activeElement !== el) return false;
    if (action === 'fill') {
        if (el.select) el.select();
        else getSelection().selectAllChildren(el);
    }
    return true;
}
"""


class _Locator:
    def __init__(self, page: EdgePage, selector: str) -> None:
        self._page = page
        self._element = f"({_FIND})({json.dumps(selector)})"

    @property
    def first(self) -> _Locator:
        return self

    async def _wait(self, action: str, timeout: int):
        async with asyncio.timeout(timeout / 1000):
            while True:
                try:
                    result = await self._page.evaluate(f"() => ({_ACTION})({self._element}, {json.dumps(action)})")
                except RuntimeError as exc:
                    # ランチャーからのリダイレクト中は主文書が一時的に消える。
                    if "context was destroyed" not in str(exc) and "Cannot find context" not in str(exc):
                        raise
                else:
                    if result:
                        return result
                await asyncio.sleep(0.1)

    async def wait_for(self, *, state: str, timeout: int) -> None:
        if state not in ("attached", "visible"):
            raise ValueError("要素の出現または表示だけを待機できます")
        await self._wait(state, timeout)

    async def scroll_into_view_if_needed(self, *, timeout: int) -> None:
        await self._wait("scroll", timeout)

    async def evaluate(self, function: str, arg=None):
        return await self._page.evaluate(f"() => ({function})({self._element}, {json.dumps(arg)})")

    async def inner_text(self) -> str:
        return await self.evaluate("el => el.innerText")

    async def click(self, *, timeout: int = 30_000, force: bool = False) -> None:
        # 退出時だけ、非表示のツールバーの座標で他の要素を押さずに直接発火する。
        if force:
            await self._wait("force", timeout)
            return
        point = await self._wait("click", timeout)
        for kind in ("mousePressed", "mouseReleased"):
            await self._page._send("Input.dispatchMouseEvent", type=kind, button="left", clickCount=1, **point)

    async def fill(self, text: str) -> None:
        await self._wait("fill", 30_000)
        await self._page._send("Input.insertText", text=text)

    async def press(self, key: str) -> None:
        if key != "Enter":
            raise ValueError("チャットの Enter だけを送信できます")
        await self._wait("focus", 30_000)
        for kind in ("keyDown", "keyUp"):
            await self._page._send(
                "Input.dispatchKeyEvent",
                type=kind,
                key=key,
                code=key,
                windowsVirtualKeyCode=13,
                text="\r" if kind == "keyDown" else "",
            )
