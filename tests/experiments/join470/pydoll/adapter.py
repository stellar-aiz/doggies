"""#475 専用。共通実行器の単一プロセス・逐次実行中だけ接続先を差し替える。"""

import os
import re
import sys
from contextlib import asynccontextmanager
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from baseline import adapter as baseline

# ルートの依存には含めない。候補を指定したときだけ読み込む。
commands = import_module("pydoll.commands")
async_api = import_module("pydoll.playwright.async_api")
RuntimeEvent = import_module("pydoll.protocol.runtime.events").RuntimeEvent


class BrowserMismatch(RuntimeError):
    """指定したブラウザを確認できなかった。"""


@asynccontextmanager
async def launch(*, executable_path=None, channel=None):
    with TemporaryDirectory(prefix="join475-") as profile:
        async with async_api.async_playwright() as pw:
            browser = await pw.chromium.launch(
                executable_path=executable_path,
                channel=channel,
                chromium_sandbox=True,
                args=[
                    *baseline.b._chromium_args(None, profile),
                    "--disable-background-networking",
                    "--enable-automation",
                ],
            )
            reply = await browser.chrome.execute_command(commands.BrowserCommands.get_browser_command_line())
            args = reply["result"]["arguments"]
            if [arg for arg in args if arg.startswith("--user-data-dir=")] != [f"--user-data-dir={profile}"]:
                raise RuntimeError("専用プロファイルを確認できません")
            if executable_path and not Path(executable_path).samefile(args[0]):
                raise RuntimeError("指定と異なるブラウザです")
            if channel == "msedge" and Path(args[0]).stem.lower() not in ("msedge", "microsoft edge", "microsoft-edge"):
                product = (await browser.chrome.get_version())["product"]
                raise BrowserMismatch(f"Edge 選択失敗（{product}）")
            yield browser, Path(profile)


def compatible_locator(locator, selector):
    """参加ボタンの単純な選択肢だけを変換する。"""
    if ":has-text(" not in selector:
        return locator(selector)
    result = None
    for part in selector.split(", "):
        match = re.fullmatch(r'button:has-text\("([^"]+)"\)', part)
        item = locator("button").filter(has_text=match[1]) if match else locator(part)
        result = item if result is None else result.or_(item)
    return result


@asynccontextmanager
async def browser_context(*, storage_state):
    executable = os.environ.get("JOIN475_BROWSER")
    if not executable:
        raise InterruptedError("JOIN475_BROWSER に検証用ブラウザを明示してください")
    async with launch(executable_path=executable) as (browser, profile):
        context = await browser.new_context(
            storage_state=storage_state, permissions=["microphone", "camera"], downloads_path=profile / "downloads"
        )
        await context.add_init_script(baseline.b._STEALTH_SCRIPT)
        page = await context.new_page()
        locator = page.locator
        page.locator = lambda selector: compatible_locator(locator, selector)
        # 子の既定の実行環境だけを追う。隔離された環境には模擬音源と収音フックがない。
        worlds = {}

        def created(event):
            execution = event["params"]["context"]
            data = execution.get("auxData", {})
            if data.get("isDefault"):
                worlds[data["frameId"]] = execution["id"]

        def attached(frame):
            if frame is page.main_frame:
                return

            async def document_id():
                world = worlds[await frame._frame_id_value()]
                response = await page.tab.execute_command(
                    commands.RuntimeCommands.evaluate("document", context_id=world)
                )
                document = response["result"]["result"].get("objectId")
                if not document:
                    raise RuntimeError("子フレームの文書を取得できません")
                return document

            frame._document_id = document_id

        await page.tab.on(RuntimeEvent.EXECUTION_CONTEXT_CREATED, created)
        page.on("framenavigated", attached)
        yield context, page


async def run(provider, scenario, url, work):
    # Teams が関数内で参照する TimeoutError も互換 API の型に合わせる。
    with (
        patch.dict(sys.modules, {"playwright.async_api": async_api}),
        patch.object(baseline.b, "_browser_context", browser_context),
    ):
        result = await baseline.run(provider, scenario, url, work)
    result["channel"] = "実行ファイル指定"
    if "joined" in result["events"] and not (work / "audio.f32").stat().st_size:
        result["diagnosis"] = "回収不能" if result["incomplete"] else "入室後の音声未受信"
    return result
