"""W3C WebDriver の最小の呼び出し（#3454）。desktop の画面を操作する driver。

desktop の開発用ビルドに埋め込んだ窓口（`tauri-plugin-wdio-webdriver`、feature `webdriver`）を、標準ライブラリの
HTTP だけで呼ぶ（selenium などの依存を足さない）。窓口は画面の中に注入した JavaScript で操作するので、OS から
合成の入力を送らない（前面の別アプリに入力が漏れない）。

通信は ``Transport``（method, path, body → 応答の JSON）に切り出し、単体試験では偽物に差し替える。
"""

from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

#: W3C WebDriver が要素を返すときの鍵（仕様で決まった固定の文字列）
ELEMENT_KEY = "element-6066-11e4-a52e-4f735466cecf"

Transport = Callable[[str, str, "dict[str, Any] | None"], "dict[str, Any]"]
T = TypeVar("T")


class WebDriverError(Exception):
    """窓口がエラーを返した（W3C の ``error`` と ``message`` を持つ）。"""


def http_transport(base_url: str, *, timeout: float = 60.0) -> Transport:
    """``base_url``（例 ``http://127.0.0.1:4445``）の窓口へ JSON を送る ``Transport``。"""

    def send(method: str, path: str, body: dict[str, Any] | None) -> dict[str, Any]:
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(
            base_url + path, data=data, method=method, headers={"Content-Type": "application/json"}
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 — 127.0.0.1 の窓口だけを呼ぶ
                return json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as exc:  # W3C はエラーも JSON の本文で返す
            raw = exc.read()
            try:
                return json.loads(raw or b"{}")
            except ValueError:
                return {"value": {"error": f"http {exc.code}", "message": raw.decode("utf-8", "replace")[:400]}}

    return send


def status(transport: Transport) -> dict[str, Any]:
    """窓口の状態（``ready`` が真なら操作を受け付ける）。"""
    return transport("GET", "/status", None).get("value") or {}


class Session:
    """1 つの WebDriver のセッション。:meth:`start` で始め、:meth:`close` で終える。"""

    def __init__(self, transport: Transport, session_id: str) -> None:
        self._transport = transport
        self.id = session_id

    @classmethod
    def start(cls, transport: Transport) -> Session:
        value = _value(transport("POST", "/session", {"capabilities": {"alwaysMatch": {}}}))
        return cls(transport, value["sessionId"])

    def close(self) -> None:
        self._call("DELETE", "")

    def _call(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        return _value(self._transport(method, f"/session/{self.id}{path}", body))

    def find_all(self, xpath: str) -> list[str]:
        """XPath に合う要素の id。無ければ空。"""
        found = self._call("POST", "/elements", {"using": "xpath", "value": xpath}) or []
        return [element[ELEMENT_KEY] for element in found]

    def click(self, element: str) -> None:
        self._call("POST", f"/element/{element}/click", {})

    def attribute(self, element: str, name: str) -> str | None:
        return self._call("GET", f"/element/{element}/attribute/{name}")

    def execute(self, script: str, *args: Any) -> Any:
        """画面の中で JavaScript を実行し、``return`` した値を返す。"""
        return self._call("POST", "/execute/sync", {"script": script, "args": list(args)})

    def screenshot(self, path: Path) -> Path:
        """画面全体を PNG で ``path`` に保存する。"""
        path.write_bytes(base64.b64decode(self._call("GET", "/screenshot")))
        return path

    def wait_for(self, check: Callable[[], T], *, what: str, timeout: float = 10.0, interval: float = 0.25) -> T:
        """``check()`` が真を返すまで待ち、その値を返す。``timeout`` 秒で成り立たなければ ``TimeoutError``。"""
        deadline = time.monotonic() + timeout
        while True:
            found = check()
            if found:
                return found
            if time.monotonic() >= deadline:
                raise TimeoutError(f"{what}が {timeout} 秒以内に成り立たなかった")
            time.sleep(interval)


def _value(response: dict[str, Any]) -> Any:
    value = response.get("value")
    if isinstance(value, dict) and "error" in value:
        raise WebDriverError(f"{value.get('error')}: {value.get('message', '')}".strip())
    return value
