"""#474 専用。ループバック上の模擬会議を単一ページで操作する。"""

import ast
import asyncio
import base64
import json
import os
import tempfile
from contextlib import asynccontextmanager
from importlib import import_module
from pathlib import Path
from urllib.parse import urlsplit

# 候補専用の依存はこのアダプターをロードするときだけ解決する。
connect = import_module("websockets.asyncio.client").connect
ConnectionClosed = import_module("websockets.exceptions").ConnectionClosed


def audio_script():
    # 本体の依存を持ち込まず、基準と同じ収音・再送処理を使う。
    path = Path(__file__).resolve().parents[4] / "src/doggies/commands/shepherd/browser.py"
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "_WEBRTC_JS" for t in node.targets):
            return ast.literal_eval(node.value)
    raise ValueError("収音処理がありません")


BRIDGE = """
(() => {
    let serial = 0;
    const pending = new Map();
    window.__shepherdAudioEvent = window.sendEvent;
    window.__shepherdAudioChunk = data => new Promise((resolve, reject) => {
        const id = ++serial;
        pending.set(id, {resolve, reject});
        window.sendAudio(JSON.stringify({id, data}));
    });
    window.finishAudio = (id, ok) => {
        const p = pending.get(id);
        pending.delete(id);
        if (ok) p.resolve();
        else p.reject(new Error("受理失敗"));
    };
})();
"""


class CDP:
    def __init__(self, socket):
        self.socket = socket
        self.serial = 0
        self.pending = {}
        self.handlers = {}
        self.closed = False

    async def call(self, method, session="", **params):
        if self.closed:
            raise ConnectionError("接続断")
        self.serial += 1
        key = session, self.serial
        message: dict = dict(id=self.serial, method=method, params=params)
        if session:
            message["sessionId"] = session
        future = self.pending[key] = asyncio.get_running_loop().create_future()
        try:
            async with asyncio.timeout(10):
                await self.socket.send(json.dumps(message))
                return await future
        finally:
            self.pending.pop(key, None)

    async def read(self):
        try:
            async for raw in self.socket:
                obj = json.loads(raw)
                session = obj.get("sessionId", "")
                if "id" in obj:
                    future = self.pending.get((session, obj["id"]))
                    if future and not future.done():
                        if "error" in obj:
                            future.set_exception(RuntimeError(obj["error"]["message"]))
                        else:
                            future.set_result(obj["result"])
                elif session in self.handlers:
                    self.handlers[session](obj["method"], obj["params"])
        except ConnectionClosed:
            pass
        finally:
            self.closed = True
            for future in self.pending.values():
                if not future.done():
                    future.set_exception(ConnectionError("接続断"))


async def endpoint(process, profile):
    port_file = profile / "DevToolsActivePort"
    async with asyncio.timeout(10):
        while process.returncode is None:
            if port_file.exists():
                lines = port_file.read_text().splitlines()
                if len(lines) >= 2:
                    return f"ws://127.0.0.1:{int(lines[0])}{lines[1]}"
            await asyncio.sleep(0.03)
    raise RuntimeError("起動直後に終了")


@asynccontextmanager
async def browser(work, log):
    stage = "起動"
    try:
        with tempfile.TemporaryDirectory(dir=work, prefix="profile-") as directory:
            executable = os.getenv("JOIN470_BROWSER") or "msedge"
            process = await asyncio.create_subprocess_exec(
                executable,
                "--headless=new",
                "--enable-automation",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-background-networking",
                "--use-fake-device-for-media-stream",
                "--remote-debugging-port=0",
                f"--user-data-dir={Path(directory).resolve()}",
                "about:blank",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                ws = await endpoint(process, Path(directory))
                stage = "接続"
                async with connect(ws, proxy=None, close_timeout=1, max_size=4_000_000) as socket:
                    cdp = CDP(socket)
                    reader = asyncio.create_task(cdp.read())
                    try:
                        stage = "操作"
                        yield cdp
                    finally:
                        if not cdp.closed:
                            try:
                                await asyncio.wait_for(cdp.call("Browser.close"), 2)
                            except (ConnectionError, ConnectionClosed, TimeoutError):
                                pass
                        await socket.close()
                        await reader
            finally:
                if process.returncode is None:
                    try:
                        process.terminate()
                    except ProcessLookupError:
                        pass
                    try:
                        await asyncio.wait_for(process.wait(), 3)
                    except TimeoutError:
                        process.kill()
                        await process.wait()
                log.append("専用プロセス終了")
    except BaseException as error:
        cause = error
        while isinstance(cause, BaseExceptionGroup):
            cause = cause.exceptions[0]
        log.append(f"{stage}失敗 {type(cause).__name__}")
        raise


class Page:
    def __init__(self, cdp, session, scenario, tasks, log):
        self.cdp = cdp
        self.session = session
        self.tasks = tasks
        self.log = log
        self.contexts = {}
        self.audio = bytearray()
        self.incomplete = False
        self.deliver = scenario.wrap(self.accept)
        cdp.handlers[session] = self.event

    async def accept(self, payload):
        self.audio.extend(b"".join(base64.b64decode(piece, validate=True) for piece in payload.split("|")))

    def event(self, method, params):
        if method == "Runtime.executionContextCreated":
            context = params["context"]
            aux = context["auxData"]
            if aux["isDefault"]:
                self.contexts[context["id"]] = aux["frameId"]
        elif method == "Runtime.executionContextDestroyed":
            self.contexts.pop(params["executionContextId"], None)
        elif method == "Runtime.executionContextsCleared":
            self.contexts.clear()
        elif method == "Runtime.bindingCalled":
            payload = json.loads(params["payload"])
            if params["name"] == "sendAudio":
                # 受信ループ自身で応答を待つと、回収処理と相互待ちになる。
                self.tasks.create_task(self.reply(params["executionContextId"], payload))
            elif payload["event"] in ("audio_hook_error", "audio_hook_recovered"):
                self.log.append(payload["event"])

    async def reply(self, context, payload):
        try:
            await self.deliver(payload["data"])
            ok = True
        except (ValueError, RuntimeError):
            ok = False
        if context in self.contexts:
            await self.evaluate(context, f"finishAudio({int(payload['id'])}, {json.dumps(ok)})")

    async def call(self, method, **params):
        return await self.cdp.call(method, self.session, **params)

    async def evaluate(self, context, expression):
        result = await self.call(
            "Runtime.evaluate", contextId=context, expression=expression, awaitPromise=True, returnByValue=True
        )
        if "exceptionDetails" in result:
            raise RuntimeError(result["exceptionDetails"]["text"])
        return result["result"].get("value")

    async def frames(self, path):
        async with asyncio.timeout(6):
            while True:
                tree = (await self.call("Page.getFrameTree"))["frameTree"]
                contexts = {frame: ctx for ctx, frame in self.contexts.items()}
                for child in tree.get("childFrames", []):
                    frame = child["frame"]
                    if frame.get("name") != "speaker" or urlsplit(frame["url"]).path != path:
                        continue
                    main = contexts.get(tree["frame"]["id"])
                    speaker = contexts.get(frame["id"])
                    if main and speaker and await self.evaluate(speaker, "typeof window.feed === 'function'"):
                        self.main, self.child = main, speaker
                        return
                await asyncio.sleep(0.02)

    async def open(self, url):
        origin = urlsplit(url)
        if origin.scheme != "http" or origin.netloc != f"127.0.0.1:{origin.port}":
            raise ValueError("模擬会議専用です")
        site = f"http://127.0.0.1:{origin.port}"
        await self.cdp.call("Browser.grantPermissions", origin=site, permissions=["audioCapture", "videoCapture"])
        await self.call("Page.enable")
        await self.call("Runtime.enable")
        for name in ("sendAudio", "sendEvent"):
            await self.call("Runtime.addBinding", name=name)
        state = f'if (location.origin === {json.dumps(site)}) localStorage.setItem("login","synthetic");'
        await self.call("Network.setCookies", cookies=[dict(url=site, name="login", value="synthetic")])
        await self.call("Page.addScriptToEvaluateOnNewDocument", source=state + BRIDGE + audio_script())
        await self.call("Page.navigate", url=url)
        await self.frames("/first")
        restored = await self.evaluate(
            self.main,
            """document.cookie === "login=synthetic"
            && localStorage.getItem("login") === "synthetic" """,
        )
        permissions = await self.evaluate(
            self.main,
            """Promise.all(['camera','microphone'].map(
            async name => (await navigator.permissions.query({name})).state))""",
        )
        if not restored or permissions != ["granted", "granted"]:
            raise RuntimeError("状態復元または権限付与に失敗")
        self.log.extend(["状態復元", "権限確認"])

    async def join(self, provider, scenario):
        if provider == "teams":
            await self.evaluate(
                self.main,
                """
                document.querySelector("input").value = "模擬";
                document.querySelector('[data-tid="toggle-mute"]').click();
                document.querySelector('[data-tid="prejoin-join-button"]').click();
                document.querySelector('input[type=radio]').click();
            """,
            )
        else:
            await self.evaluate(self.main, """document.querySelector('[aria-label="マイクをオフにする"]').click()""")
        await self.evaluate(
            self.main,
            """[...document.querySelectorAll("main button")]
            .find(b => b.textContent === "今すぐ参加").click()""",
        )
        async with asyncio.timeout(5):
            while True:
                text = await self.evaluate(self.main, 'document.querySelector("main").textContent')
                if text == "退出":
                    return ["joined"]
                if "拒否されました" in text:
                    return ["declined"]
                if scenario.cancel_on_lobby and text in ("ロビーにいます", "参加をリクエストしています"):
                    return ["lobby", "cancel"]
                await asyncio.sleep(0.05)

    async def feed(self, role, ids):
        await self.evaluate(self.main if role == "main" else self.child, f"window.feed({json.dumps(ids)})")

    async def navigate(self, path):
        await self.flush(self.child)
        url = await self.evaluate(self.child, "location.origin")
        await self.call("Page.navigate", frameId=self.contexts[self.child], url=url + path)
        await self.frames(path)

    async def flush(self, context):
        status = await self.evaluate(context, "window.__shepherdAudioFlush()")
        if status["unsent_seconds"] or status["dropped_seconds"]:
            self.incomplete = True
            self.log.append("audio_recording_incomplete")

    async def exercise(self, provider, scenario, url):
        await self.open(url)
        events = await self.join(provider, scenario)
        if events == ["joined"]:
            await scenario.play(self.feed, self.navigate)
            await self.flush(self.main)
            await self.flush(self.child)
            if not self.audio and not self.incomplete:
                self.log.append("無音")
            if await self.evaluate(
                self.main,
                """document.querySelector('main button').click();
                document.querySelector('main').textContent === '退出済み'""",
            ):
                events.append("left")
        return events


async def run(provider, scenario, url, work):
    log = []
    page = None
    try:
        async with browser(work, log) as cdp:
            version = (await cdp.call("Browser.getVersion"))["product"]
            target = await cdp.call("Target.createTarget", url="about:blank")
            session = await cdp.call("Target.attachToTarget", **target, flatten=True)
            async with asyncio.TaskGroup() as tasks:
                page = Page(cdp, session["sessionId"], scenario, tasks, log)
                events = await page.exercise(provider, scenario, url)
        return dict(
            events=events,
            browser=version,
            incomplete=page.incomplete,
            reported="audio_recording_incomplete" in log,
            recovered="audio_hook_recovered" in log,
            diagnostics=log,
        )
    finally:
        (work / "diagnostics.txt").write_text("\n".join(log), encoding="utf-8")
        with (work / "audio.f32").open("xb") as audio:
            if page is not None:
                audio.write(page.audio)
