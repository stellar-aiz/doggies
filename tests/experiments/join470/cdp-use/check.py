"""共通判定の対象外を独立検査。ルートから PYTHONPATH=src:tests/experiments/join470 で実行する。"""

import asyncio
import base64
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import adapter
from run import ROOT, Scenario, origin


class Checks(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.log = self.enterContext(adapter.RunLog(cwd=self.work, dog="shepherd", run_kind="test"))
        html = (ROOT / "meeting.html").read_bytes()
        child = self.enterContext(origin(html, "child", []))
        self.url = self.enterContext(origin(html.replace(b"CHILD_ORIGIN", child.encode()), "main", []))
        self.audio = asyncio.Queue()
        self.sink = adapter.browser._WebRTCAudioSink(self.audio, on_started=lambda _: None)

    def events(self):
        return [json.loads(line) for line in self.log.events_path.read_text().splitlines()]

    def assert_clean(self):
        self.assertEqual([p.name for p in self.work.iterdir()], [".doggies"])

    async def test_routing(self):
        """2 セッションで主・子を交互に送信。応答先の取り違えは未解決か二重解決になる。"""
        async with adapter.launch(self.work, self.log) as (client, process), asyncio.TaskGroup() as tasks:
            register = client.register.Runtime
            scenario = Scenario("main")
            with patch.object(register, "bindingCalled", wraps=register.bindingCalled) as subscribe:
                page = adapter.Page(client, scenario, self.sink)
                tasks.create_task(page.respond())
                await page.open(self.url)
                first, second = page.frames
                await page.open(self.url)
                third, fourth = page.frames
                self.assertNotEqual(first.session, third.session)
                self.assertNotEqual(first.context, second.context)
                for i, frame in enumerate([first, fourth, third, second]):
                    await asyncio.wait_for(frame.evaluate(f"() => window.__shepherdAudioChunk('AA{i}A')"), 2)
                page.inbox.put_nowait(None)
                subscribe.assert_called_once()
                self.assertEqual(scenario.attempts, 4)
                self.assertEqual(
                    [self.audio.get_nowait() for _ in range(4)], [base64.b64decode(f"AA{i}A") for i in range(4)]
                )
        self.assertIsNotNone(process.returncode)
        self.assert_clean()

    async def test_restore(self):
        for provider in ("teams", "google_meet"):
            async with adapter.launch(self.work, self.log) as (client, _), asyncio.TaskGroup() as tasks:
                page = adapter.Page(client, Scenario("main"), self.sink)
                tasks.create_task(page.respond())
                # 架空の保存状態を空のプロファイルに取り込む。
                await client.send.Storage.setCookies({"cookies": [{"name": "login", "value": "fake", "url": self.url}]})
                await page.open(f"{self.url}/?provider={provider}")
                main = page.frames[0]
                self.assertEqual(await main.evaluate("() => document.cookie"), "login=fake")
                for name in ("camera", "microphone"):
                    result = await main.evaluate(
                        f"async () => (await navigator.permissions.query({{name:'{name}'}})).state"
                    )
                    self.assertEqual(result, "granted")
                self.assertEqual(await adapter.join(main, provider), "joined")
                page.inbox.put_nowait(None)
            self.assert_clean()

    async def test_profile(self):
        """通常利用を模した別プロファイルの Cookie と専用領域の分離、キャンセル時の削除。"""
        other = Path(self.enterContext(tempfile.TemporaryDirectory()))
        async with adapter.launch(other, self.log) as (normal, _):
            await normal.send.Storage.setCookies({"cookies": [{"name": "sample", "value": "mock", "url": self.url}]})
            with self.assertRaises(asyncio.CancelledError):
                async with adapter.launch(self.work, self.log) as (client, process):
                    args = (await client.send.Browser.getBrowserCommandLine())["arguments"]
                    profiles = [Path(arg.split("=", 1)[1]) for arg in args if arg.startswith("--user-data-dir=")]
                    self.assertEqual(len(profiles), 1)
                    self.assertEqual(profiles[0].parent, self.work.resolve())
                    self.assertEqual((await client.send.Storage.getCookies())["cookies"], [])
                    raise asyncio.CancelledError
            self.assertIsNotNone(process.returncode)
            self.assert_clean()
            self.assertEqual((await normal.send.Storage.getCookies())["cookies"][0]["value"], "mock")

    async def test_launch_failure(self):
        with patch.dict(os.environ, JOIN470_BROWSER=str(self.work / "missing")):
            with self.assertRaises(FileNotFoundError):
                async with adapter.launch(self.work, self.log):
                    self.fail("起動失敗を検出できません")
        self.assertEqual(self.events()[-1]["stage"], "起動")
        self.assert_clean()

    async def test_disconnect(self):
        with self.assertRaises(ConnectionError):
            async with adapter.launch(self.work, self.log) as (client, process):
                page = adapter.Page(client, Scenario("main"), self.sink)
                worker = asyncio.create_task(page.respond())
                try:
                    await page.open(self.url)
                    main = page.frames[0]
                    pending = asyncio.create_task(main.evaluate("() => new Promise(() => {window.pending = true})"))
                    await main.wait("window.pending")
                    process.kill()
                    await asyncio.wait_for(pending, 3)
                finally:
                    page.inbox.put_nowait(None)
                    await worker
        self.assertEqual(self.events()[-1]["stage"], "操作")
        self.assertIsNotNone(process.returncode)
        self.assert_clean()


if __name__ == "__main__":
    unittest.main()
