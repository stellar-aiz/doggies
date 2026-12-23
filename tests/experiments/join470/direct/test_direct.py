"""共通の模擬会議に含まれない配送・障害・後始末の試験。"""

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.experiments.join470 import run


@unittest.skipUnless(os.getenv("JOIN470_BROWSER"), "専用の検証環境でブラウザを指定してください")
class DirectTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.adapter = run.load("direct")
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)

    async def test_reverse(self):
        sent = asyncio.Queue()
        events = []

        class Socket:
            async def send(self, data):
                await sent.put(json.loads(data))

            async def __aiter__(self):
                first, second = await sent.get(), await sent.get()
                yield json.dumps(dict(id=first["id"], sessionId="b", result="誤配送"))
                yield json.dumps(dict(method="通知", sessionId="b", params={}))
                for packet in (second, first):
                    yield json.dumps(dict(id=packet["id"], sessionId=packet["sessionId"], result=packet["method"]))

        cdp = self.adapter.CDP(Socket())
        cdp.handlers = {"a": lambda *_: events.append("a"), "b": lambda *_: events.append("b")}
        async with asyncio.timeout(1):
            results = await asyncio.gather(cdp.call("第一", "a"), cdp.call("第二", "b"), cdp.read())
        self.assertEqual(results, ["第一", "第二", None])
        self.assertEqual(events, ["b"])
        self.assertFalse(cdp.pending)

    async def test_start_failure(self):
        with patch.dict(os.environ, JOIN470_BROWSER=str(self.work / "missing")), self.assertRaises(FileNotFoundError):
            await self.adapter.run("teams", run.Scenario("silent"), "", self.work)
        self.assertIn("起動失敗", (self.work / "diagnostics.txt").read_text(encoding="utf-8"))
        self.assertFalse(list(self.work.glob("profile-*")))

    async def test_disconnect_during_navigation(self):
        log = []
        html = (run.ROOT / "meeting.html").read_bytes()
        with (
            run.origin(html, "child", []) as child,
            run.origin(html.replace(b"CHILD_ORIGIN", child.encode()), "main", []) as site,
            self.assertRaises(ConnectionError),
        ):
            async with self.adapter.browser(self.work, log) as cdp:
                flags = (await cdp.call("Browser.getBrowserCommandLine"))["arguments"]
                profiles = [Path(f.split("=", 1)[1]) for f in flags if f.startswith("--user-data-dir=")]
                self.assertEqual(profiles, [p.resolve() for p in self.work.glob("profile-*")])
                self.assertEqual(len(profiles), 1)
                target = await cdp.call("Target.createTarget", url="about:blank")
                session = await cdp.call("Target.attachToTarget", **target, flatten=True)
                async with asyncio.TaskGroup() as tasks:
                    page = self.adapter.Page(cdp, session["sessionId"], run.Scenario("silent"), tasks, log)
                    await page.open(site + "/?provider=teams")
                paused = asyncio.Event()

                def event(method, params):
                    if method == "Fetch.requestPaused":
                        paused.set()
                    page.event(method, params)

                cdp.handlers[page.session] = event
                await page.call("Fetch.enable", patterns=[{"urlPattern": child + "/second"}])
                async with asyncio.timeout(4):
                    navigating = asyncio.create_task(page.navigate("/second"))
                    await paused.wait()
                    self.assertFalse(navigating.done())
                    await cdp.socket.close()
                    with self.assertRaises(ConnectionError):
                        await navigating
                    await cdp.call("Browser.getVersion")
        self.assertFalse(cdp.pending)
        self.assertIn("操作失敗 ConnectionError", log)
        self.assertIn("専用プロセス終了", log)
        self.assertFalse(list(self.work.glob("profile-*")))
