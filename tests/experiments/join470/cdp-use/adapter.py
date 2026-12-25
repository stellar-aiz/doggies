"""#476 模擬会議専用。収音フック・一括受信・退出前回収は現行のものを使う。"""

import asyncio
import json
import os
import tempfile
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from urllib.parse import urlsplit

from cdp_use import CDPClient  # pyright: ignore[reportMissingImports]  # 候補専用環境だけで導入

from doggies.commands.shepherd import browser
from doggies.services.runlog import RunLog

# 文書ごとの応答待ち。CDP の binding 自体には返り値がない。
BRIDGE = """
(() => {
    let id = 0;
    const pending = new Map();
    window.__reply = (key, ok) => {
        const [resolve, reject] = pending.get(key);
        pending.delete(key);
        if (ok) resolve();
        else reject(new Error("受信失敗"));
    };
    window.__shepherdAudioChunk = data => new Promise((resolve, reject) => {
        pending.set(++id, [resolve, reject]);
        window.bridge(JSON.stringify(["chunk", id, data]));
    });
    window.__shepherdAudioEvent = data => window.bridge(JSON.stringify(["event", 0, data]));
    addEventListener("load", () => window.bridge(JSON.stringify([
        "ready", 0, [window === top ? "main" : window.name, location.pathname]
    ])), {once: true});
})();
"""


async def endpoint(profile, process):
    port_file = profile / "DevToolsActivePort"
    async with asyncio.timeout(10):
        while process.returncode is None:
            if port_file.exists():
                lines = port_file.read_text().splitlines()
                if len(lines) == 2:
                    return f"ws://127.0.0.1:{int(lines[0])}{lines[1]}"
            await asyncio.sleep(0.03)
    raise RuntimeError("起動中に終了")


@asynccontextmanager
async def launch(work, log):
    stage = "起動"
    try:
        with tempfile.TemporaryDirectory(dir=work) as profile:
            process = await asyncio.create_subprocess_exec(
                os.environ["JOIN470_BROWSER"],
                "--headless",
                "--enable-automation",
                "--remote-debugging-port=0",
                f"--user-data-dir={Path(profile).resolve()}",
                "--no-first-run",
                "--disable-background-networking",
                "--use-fake-device-for-media-stream",
                "about:blank",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                address = await endpoint(Path(profile), process)
                stage = "接続"
                async with CDPClient(address) as client:
                    stage = "操作"
                    log.event_sync("接続完了", stage=stage)
                    try:
                        yield client, process
                    finally:
                        if process.returncode is None:
                            with suppress(Exception):
                                await asyncio.wait_for(client.send.Browser.close(), 2)
            finally:
                try:
                    await asyncio.wait_for(process.wait(), 3)
                except TimeoutError:
                    with suppress(ProcessLookupError):
                        process.kill()
                    await process.wait()
    except (Exception, asyncio.CancelledError) as error:
        log.event_sync("試験失敗", stage=stage, level="error", reason=type(error).__name__)
        raise


class Frame:
    def __init__(self, client, session, context):
        self.client = client
        self.session = session
        self.context = context

    async def evaluate(self, function):
        result = await self.client.send.Runtime.evaluate(
            {"expression": f"({function})()", "contextId": self.context, "awaitPromise": True, "returnByValue": True},
            session_id=self.session,
        )
        if "exceptionDetails" in result:
            raise RuntimeError("ページ内の操作に失敗")
        return result["result"].get("value")

    async def wait(self, expression):
        async with asyncio.timeout(5):
            while not (value := await self.evaluate(f"() => ({expression})")):
                await asyncio.sleep(0.03)
            return value


class Page:
    def __init__(self, client, scenario, sink):
        self.client = client
        self.accept = scenario.wrap(sink.on_chunk)
        self.report = sink.on_event
        self.inbox = asyncio.Queue()
        self.loaded = asyncio.Queue()
        self.frames = []
        # cdp-use はハンドラの完了まで次の応答を読まない。ここでは受信だけを行う。
        client.register.Runtime.bindingCalled(self.receive)

    def receive(self, event, session):
        if event["name"] == "bridge":
            frame = Frame(self.client, session, event["executionContextId"])
            self.inbox.put_nowait((frame, event["payload"]))

    async def respond(self):
        while item := await self.inbox.get():
            frame, payload = item
            kind, key, data = json.loads(payload)
            if kind == "ready":
                self.loaded.put_nowait((*data, frame))
            elif kind == "event":
                await self.report(data)
            elif kind == "chunk":
                try:
                    await self.accept(data)
                except Exception:
                    ok = False
                else:
                    ok = True
                await frame.evaluate(f"() => window.__reply({int(key)}, {json.dumps(ok)})")

    async def open(self, url):
        origin = urlsplit(url)
        if origin.scheme != "http" or origin.hostname != "127.0.0.1":
            raise ValueError("模擬会議専用")
        send = self.client.send
        target = await send.Target.createTarget({"url": "about:blank"})
        attached = await send.Target.attachToTarget({"targetId": target["targetId"], "flatten": True})
        session = attached["sessionId"]
        await send.Browser.grantPermissions(
            {"origin": f"http://{origin.netloc}", "permissions": ["audioCapture", "videoCapture"]}
        )
        await send.Runtime.enable(session_id=session)
        await send.Runtime.addBinding({"name": "bridge"}, session_id=session)
        await send.Page.enable(session_id=session)
        await send.Page.addScriptToEvaluateOnNewDocument({"source": BRIDGE + browser._WEBRTC_JS}, session_id=session)
        await send.Page.navigate({"url": url}, session_id=session)
        documents = {}
        for _ in range(2):
            role, _, frame = await asyncio.wait_for(self.loaded.get(), 5)
            documents[role] = frame
        self.frames = [documents["main"], documents["speaker"]]

    async def feed(self, role, ids):
        await self.frames[0 if role == "main" else 1].evaluate(f"() => window.feed({json.dumps(ids)})")

    async def navigate(self, path):
        await self.frames[1].evaluate(f"() => location.assign({json.dumps(path)})")
        role, loaded_path, frame = await asyncio.wait_for(self.loaded.get(), 5)
        if role != "speaker" or loaded_path != path:
            raise RuntimeError("遷移先が不一致")
        self.frames[1] = frame


async def join(main, provider):
    if provider == "teams":
        await main.wait("!!document.querySelector('[data-tid=prejoin-display-name-input]')")
        await main.evaluate("""() => {
            document.querySelector('input').value = 'Bot';
            document.querySelector('[data-tid=toggle-mute]').click();
            document.querySelector('[data-tid=prejoin-join-button]').click();
        }""")
        await main.wait("!!document.querySelector('input[type=radio]')")
        await main.evaluate("() => document.querySelector('input[type=radio]').click()")
    else:
        await main.wait("!!document.querySelector('[aria-label^=マイク]')")
        await main.evaluate("() => document.querySelector('[aria-label^=マイク]').click()")
    await main.wait("Array.from(document.querySelectorAll('button')).some(b => b.textContent === '今すぐ参加')")
    await main.evaluate(
        "() => Array.from(document.querySelectorAll('button')).find(b => b.textContent === '今すぐ参加').click()"
    )
    return await main.wait("""document.querySelector('#hangup-button,[aria-label=退出]') ? 'joined'
        : document.body.innerText.includes('拒否') ? 'declined'
        : /ロビー|参加をリクエスト/.test(document.body.innerText) ? 'lobby' : null""")


async def exercise(page, provider, scenario, log) -> dict:
    main = page.frames[0]
    status = await join(main, provider)
    if status == "declined":
        return {"events": [status]}
    if status == "lobby" and scenario.cancel_on_lobby:
        return {"events": [status, "cancel"]}
    if status != "joined":
        raise RuntimeError("入室未確定")
    log.event_sync("入室完了", stage="収音")
    await scenario.play(page.feed, page.navigate)
    complete = await browser._flush_webrtc_audio(page)
    await main.evaluate("() => document.querySelector('#hangup-button,[aria-label=退出]').click()")
    await main.wait("document.querySelector('main').textContent === '退出済み'")
    names = [json.loads(line)["event"] for line in log.events_path.read_text(encoding="utf-8").splitlines()]
    return {
        "events": ["joined", "left"],
        "incomplete": not complete,
        "reported": "audio_recording_incomplete" in names,
        "recovered": "audio_hook_recovered" in names,
    }


async def run(provider, scenario, url, work):
    audio = asyncio.Queue()
    sink = browser._WebRTCAudioSink(audio, on_started=lambda _: None)
    with RunLog(cwd=work, dog="shepherd", run_kind="test") as log:
        async with launch(work, log) as (client, _), asyncio.TaskGroup() as tasks:
            page = Page(client, scenario, sink)
            tasks.create_task(page.respond())
            try:
                await page.open(url)
                result = await exercise(page, provider, scenario, log)
                if result["events"][0] == "joined" and audio.empty() and not result["incomplete"]:
                    log.event_sync("無音", stage="収音")
                result["browser"] = (await client.send.Browser.getVersion())["product"]
            finally:
                page.inbox.put_nowait(None)
    with (work / "audio.f32").open("xb") as output:
        while not audio.empty():
            output.write(audio.get_nowait())
    return result
