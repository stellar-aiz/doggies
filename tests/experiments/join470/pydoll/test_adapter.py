"""候補専用環境で実行する追加試験。通常のテスト収集にはブラウザ依存を持ち込まない。"""

import asyncio
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


@unittest.skipUnless(os.environ.get("JOIN475_BROWSER"), "候補専用環境で実施")
class Checks(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        import run

        cls.adapter = run.load("pydoll")
        cls.origin = staticmethod(run.origin)
        cls.binary = os.environ["JOIN475_BROWSER"]

    async def test_reject_channel_mismatch(self):
        # 3.0.1 で起きる誤選択を検出・拒否できることを確認する。
        with self.assertRaises(self.adapter.BrowserMismatch) as failure:
            async with self.adapter.launch(channel="msedge"):
                self.fail("起動先が変わったため選択条件の再調査が必要")
        print(failure.exception, flush=True)

    @unittest.skipUnless(os.environ.get("JOIN475_EDGE"), "Edge の実行ファイル未指定")
    async def test_edge(self):
        async with self.adapter.launch(executable_path=os.environ["JOIN475_EDGE"]) as (browser, _):
            self.assertIn("Edg/", (await browser.chrome.get_version())["userAgent"])

    async def test_state_and_binding(self):
        async def receive(value):
            await asyncio.sleep(0)
            if not value:
                raise ValueError("模擬失敗")
            return value + 1

        with self.origin(b"<main>test</main>", "main", []) as url:
            state = {
                "cookies": [{"url": url, "name": "user", "value": "test"}],
                "origins": [{"origin": url, "localStorage": [{"name": "login", "value": "test"}]}],
            }
            async with self.adapter.browser_context(storage_state=state) as (context, page):
                await context.grant_permissions(["camera", "microphone"], origin=url)
                await context.expose_function("receive", receive)
                await context.add_init_script("window.before = document.readyState")
                await page.goto(url)
                self.assertEqual(
                    await page.evaluate("() => [document.cookie, localStorage.login, window.before]"),
                    ["user=test", "test", "loading"],
                )
                for name in ("camera", "microphone"):
                    permission = await page.evaluate(
                        "async name => (await navigator.permissions.query({name})).state", name
                    )
                    self.assertEqual(permission, "granted")
                self.assertEqual(await page.evaluate("() => receive(2)"), 3)
                self.assertEqual(await page.evaluate("() => receive(0).catch(e => e.message)"), "模擬失敗")

    async def test_cancel(self):
        async def wait_in_browser():
            async with self.adapter.launch(executable_path=self.binary) as (browser, profile):
                ready.set_result((browser.chrome._browser_process_manager._process, profile))
                await asyncio.Event().wait()

        ready = asyncio.get_running_loop().create_future()
        async with asyncio.TaskGroup() as group:
            task = group.create_task(wait_in_browser())
            process, profile = await asyncio.wait_for(ready, timeout=15)
            task.cancel()
        self.assertIsNotNone(process.poll())
        self.assertFalse(profile.exists())

    async def test_launch_failure(self):
        with TemporaryDirectory() as root, patch("tempfile.tempdir", root):
            with self.assertRaises(self.adapter.async_api.Error):
                async with self.adapter.launch(executable_path=Path(root) / "missing"):
                    self.fail("存在しない実行ファイルで起動")
            self.assertEqual(list(Path(root).glob("join475-*")), [])

    async def test_disconnect(self):
        async with self.adapter.launch(executable_path=self.binary) as (browser, profile):
            page = await browser.new_page(downloads_path=profile / "downloads")
            process = browser.chrome._browser_process_manager._process
            self.assertIsNone(process.poll())
            process.kill()
            await asyncio.to_thread(process.wait, timeout=5)
            async with asyncio.timeout(8):
                with self.assertRaises(self.adapter.async_api.Error):
                    await page.evaluate("() => document.readyState")
        self.assertIsNotNone(process.poll())
        self.assertFalse(profile.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
