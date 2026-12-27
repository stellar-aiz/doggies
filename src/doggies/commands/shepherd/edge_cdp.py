"""Windows 配布版 Join の専用 Edge。接続先は今回作ったプロファイルだけから得る。"""

import asyncio
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from contextvars import ContextVar
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from cdp_use import CDPClient  # pyright: ignore[reportMissingImports]  # Windows 版限定の依存

from doggies.services.runlog import current_runlog

from .edge_page import EdgePage

# CDP の通信ログには接続先・認証情報・会議本文が含まれる。Join のタスクだけ抑制する。
_private = ContextVar("edge_cdp", default=False)


def _public_record(record: logging.LogRecord) -> bool:
    return not _private.get()


for _name in ("cdp_use.client", "websockets.client"):
    logging.getLogger(_name).addFilter(_public_record)


def _record(
    phase: str, error: BaseException | None = None, *, level: str = "info", target_type: str | None = None
) -> None:
    if log := current_runlog():
        fields = {"error_type": type(error).__name__} if error is not None else {}
        if target_type is not None:
            fields["target_type"] = target_type
        log.event_sync("edge_cdp", stage="listen", level=level, phase=phase, **fields)


async def _endpoint(profile: Path, process: asyncio.subprocess.Process) -> str:
    async with asyncio.timeout(12):
        while process.returncode is None:
            # Edge が作成直後でまだ書き込み中の場合は次の周回で読み直す。
            with suppress(FileNotFoundError, PermissionError):
                lines = (profile / "DevToolsActivePort").read_text(encoding="ascii").splitlines()
                if len(lines) == 2 and re.fullmatch(r"/devtools/browser/[a-fA-F0-9-]{36}", lines[1]):
                    port = int(lines[0])
                    if 0 < port < 65536:
                        return f"ws://127.0.0.1:{port}{lines[1]}"
            await asyncio.sleep(0.05)
    raise ConnectionError("制御ポートの準備中に Edge が終了しました")


async def _shutdown(client: CDPClient | None, process: asyncio.subprocess.Process) -> None:
    try:
        if client and client.ws:
            with suppress(Exception):
                await asyncio.wait_for(client.send.Browser.close(), 2)
            with suppress(Exception):
                await asyncio.wait_for(client.stop(), 2)
    finally:
        try:
            await asyncio.wait_for(process.wait(), 3)
        except TimeoutError as error:
            _record("close", error, level="warning")
            with suppress(ProcessLookupError):
                process.kill()
            await process.wait()
        _record("close")


@asynccontextmanager
async def _profile():
    profile = Path(tempfile.mkdtemp(prefix="shepherd-edge-")).resolve()
    try:
        # 未初期化の Default に Preferences だけを書くと Windows の Edge が起動後に
        # 異常終了するため、空のディレクトリを渡して初期化を Edge に任せる。
        yield profile
    finally:
        # Windows では親プロセスの終了後もしばらく子がファイルを開いていることがある。
        for attempt in range(11):
            try:
                shutil.rmtree(profile)
                _record("cleanup")
                break
            except OSError as error:
                if attempt == 10:
                    _record("cleanup", error, level="error")
                    raise
                await asyncio.sleep(0.1)


@asynccontextmanager
async def _launch(executable: Path, args: list[str]):
    phase = "launch"
    token = _private.set(True)
    try:
        async with _profile() as profile:
            # Windows が親に付けた互換設定を継承すると Edge が再起動し、監視対象の PID が変わる。
            env = os.environ.copy()
            if env.pop("__COMPAT_LAYER", None) is not None:
                _record("compat_layer_removed")
            process = await asyncio.create_subprocess_exec(
                str(executable),
                *args,
                f"--user-data-dir={profile}",
                "--remote-debugging-port=0",
                "--remote-debugging-address=127.0.0.1",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-background-mode",
                "--disable-background-networking",
                "about:blank",
                # Ctrl+C はホスト側で停止要求に変換し、末尾の回収後に Edge を閉じる。
                env=env,
                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            client = None
            try:
                _record(phase)
                phase = "connect"
                client = CDPClient(await _endpoint(profile, process))
                await asyncio.wait_for(client.start(), 10)
                _record(phase)
                phase = ""
                yield client
            finally:
                await _shutdown(client, process)
    except Exception as error:
        if phase:
            _record(phase, error, level="error")
        raise
    finally:
        _private.reset(token)


async def _new_tab(client: CDPClient) -> tuple[str, str]:
    target = (await client.send.Target.createTarget({"url": "about:blank"}))["targetId"]
    result = await client.send.Target.attachToTarget({"targetId": target, "flatten": True})
    return target, result["sessionId"]


async def _restore_origins(client: CDPClient, origins: list[dict]) -> None:
    """保存元ごとに空の文書で一度だけ復元。外部アクセスや他 origin への秘密の注入を避ける。"""
    target, session = await _new_tab(client)
    requests = asyncio.Queue()
    client.register.Fetch.requestPaused(
        lambda event, sid: (
            requests.put_nowait(event) if sid == session and event["resourceType"] == "Document" else None
        )
    )
    page = EdgePage(client, session, lambda: [])
    await client.send.Page.enable(session_id=session)
    await client.send.Fetch.enable(session_id=session)
    try:
        for entry in origins:
            origin = entry["origin"]
            url = urlsplit(origin)
            if url.scheme not in {"http", "https"} or not url.hostname or origin != f"{url.scheme}://{url.netloc}":
                raise ValueError("保存元が不正です")
            async with asyncio.TaskGroup() as tasks:
                # navigate の応答だけでは旧文書が残りうる。復元先の文書の読み込みを待つ。
                tasks.create_task(page.goto(origin, wait_until="domcontentloaded", timeout=5000))
                request = await requests.get()
                await client.send.Fetch.fulfillRequest(
                    {
                        "requestId": request["requestId"],
                        "responseCode": 200,
                        "responseHeaders": [{"name": "Content-Type", "value": "text/html"}],
                        "body": "IA==",
                    },
                    session_id=session,
                )
            expression = (
                f"location.origin === {json.dumps(origin)} && (() => {{"
                f"for (const item of {json.dumps(entry['localStorage'])}) localStorage.setItem(item.name,item.value);"
                "return true;})()"
            )
            result = await client.send.Runtime.evaluate({"expression": expression}, session_id=session)
            if result["result"].get("value") is not True:
                raise ValueError("ローカルストレージを復元できません")
    finally:
        await client.send.Target.closeTarget({"targetId": target})


async def _restore(client: CDPClient, path: Path) -> None:
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        cookies = state.get("cookies", [])
        for cookie in cookies:
            if cookie.get("expires") == -1:
                cookie.pop("expires")
            if isinstance(key := cookie.get("partitionKey"), str):
                cookie["partitionKey"] = {"topLevelSite": key, "hasCrossSiteAncestor": True}
        if cookies:
            await client.send.Storage.setCookies({"cookies": cookies})
        if origins := [entry for entry in state.get("origins", []) if entry.get("localStorage")]:
            await _restore_origins(client, origins)
        _record("storage")
    except Exception as error:
        _record("storage", error, level="error")
        raise ValueError(f"会議用の保存状態を復元できません（{type(error).__name__}）") from None


# binding の戻り値を Promise に変換する。呼び出し番号の有効範囲は同一文書だけ。
_BRIDGE = """
(() => {
    let id = 0;
    const pending = new Map();
    window.__shepherdReply = (key, ok) => {
        const reply = pending.get(key);
        if (!reply) return;
        pending.delete(key);
        if (ok) reply.resolve(); else reply.reject(new Error('受信失敗'));
    };
    for (const name of ['__shepherdAudioChunk', '__shepherdAudioEvent']) {
        window[name] = data => new Promise((resolve, reject) => {
            pending.set(++id, {resolve, reject});
            window.__shepherdSend(JSON.stringify([name, id, data]));
        });
    }
})();
"""
_MISSING = object()


class _Frame:
    def __init__(self, client: CDPClient, session: str, context: dict):
        self.client = client
        self.session_id = session
        self.frame_id = context["auxData"]["frameId"]
        self.unique_id = context["uniqueId"]
        self.name = context["name"]
        self.url = context["origin"]

    async def evaluate(self, function: str, arg: Any = _MISSING) -> Any:
        value = "" if arg is _MISSING else json.dumps(arg)
        result = await self.client.send.Runtime.evaluate(
            {
                "expression": f"({function})({value})",
                "uniqueContextId": self.unique_id,
                "awaitPromise": True,
                "returnByValue": True,
            },
            session_id=self.session_id,
        )
        if "exceptionDetails" in result:
            raise RuntimeError("ページ内の操作に失敗しました")
        return result["result"].get("value")


class _Context:
    def __init__(self, client: CDPClient, target: str, session: str):
        self.client = client
        self.target = target
        self.session = session
        self.documents: dict[tuple[str, int], _Frame] = {}
        self.scripts = [_BRIDGE]
        self.callbacks: dict[str, Callable[[str], Awaitable[None]]] = {}
        self.inbox = asyncio.Queue()
        self.closed = asyncio.Event()
        self.children = asyncio.Queue()
        register = client.register
        register.Runtime.executionContextCreated(self._created)
        register.Runtime.executionContextDestroyed(self._destroyed)
        register.Runtime.executionContextsCleared(lambda event, sid: self._clear(sid))
        register.Runtime.bindingCalled(self._receive)
        register.Target.attachedToTarget(self._attached)
        register.Target.detachedFromTarget(self._detached)
        register.Inspector.targetCrashed(lambda event, sid: self.closed.set() if sid == session else None)

    def frames(self) -> list[_Frame]:
        return sorted(self.documents.values(), key=lambda frame: frame.frame_id != self.target)

    def _created(self, event, sid) -> None:
        context = event["context"]
        if context.get("auxData", {}).get("isDefault"):
            self.documents[sid, context["id"]] = _Frame(self.client, sid, context)

    def _destroyed(self, event, sid) -> None:
        self.documents.pop((sid, event["executionContextId"]), None)

    def _clear(self, sid) -> None:
        self.documents = {key: frame for key, frame in self.documents.items() if key[0] != sid}

    def _attached(self, event, sid) -> None:
        kind = event["targetInfo"]["type"]
        if kind == "iframe" or event["waitingForDebugger"]:
            self.children.put_nowait((event["sessionId"], kind))

    def _detached(self, event, sid) -> None:
        self._clear(event["sessionId"])
        if event["sessionId"] == self.session:
            self.closed.set()

    async def install(self, sid: str) -> None:
        send = self.client.send
        await send.Page.enable(session_id=sid)
        await send.Runtime.enable(session_id=sid)
        await send.Runtime.addBinding({"name": "__shepherdSend"}, session_id=sid)
        for source in self.scripts:
            await send.Page.addScriptToEvaluateOnNewDocument({"source": source, "runImmediately": True}, session_id=sid)
        await send.Target.setAutoAttach(
            {
                "autoAttach": True,
                "flatten": True,
                # iframe の最初の処理より先に収音を準備する。種類で絞ると対象外の
                # 処理も停止したまま通知が届かないため、会議ページに関連する通知を受け取る。
                "waitForDebuggerOnStart": True,
            },
            session_id=sid,
        )

    async def attach_children(self) -> None:
        while True:
            sid, kind = await self.children.get()
            phase = "attach" if kind == "iframe" else "resume_child"
            try:
                async with asyncio.timeout(5):
                    if kind == "iframe":
                        await self.install(sid)
                    await self.client.send.Runtime.runIfWaitingForDebugger(session_id=sid)
                _record(phase, target_type=kind)
            except Exception as error:
                _record(phase, error, level="warning", target_type=kind)
                with suppress(Exception):
                    await asyncio.wait_for(self.client.send.Runtime.runIfWaitingForDebugger(session_id=sid), 1)

    async def add_init_script(self, source: str) -> None:
        self.scripts.append(source)
        await self.client.send.Page.addScriptToEvaluateOnNewDocument({"source": source}, session_id=self.session)

    async def grant_permissions(self, permissions: list[str], *, origin: str) -> None:
        if set(permissions) != {"camera", "microphone"}:
            raise ValueError("未対応の権限です")
        await self.client.send.Browser.grantPermissions(
            {"origin": origin, "permissions": ["audioCapture", "videoCapture"]}
        )

    async def expose_function(self, name: str, callback: Callable[[str], Awaitable[None]]) -> None:
        self.callbacks[name] = callback

    def _receive(self, event, sid) -> None:
        # cdp-use はコールバック終了まで次の応答を読まない。受理と返信は別タスクで行う。
        frame = self.documents.get((sid, event["executionContextId"]))
        if frame and event["name"] == "__shepherdSend":
            self.inbox.put_nowait((frame, event["payload"]))

    async def respond(self) -> None:
        while True:
            frame, payload = await self.inbox.get()
            try:
                name, key, data = json.loads(payload)
                if type(key) is not int or not isinstance(data, str):
                    raise ValueError
                callback = self.callbacks[name]
            except (TypeError, ValueError, KeyError) as error:
                _record("receive", error, level="warning")
                continue
            try:
                await callback(data)
                ok = True
            except Exception as error:
                _record("receive", error, level="warning")
                ok = False
            try:
                # 受理済みの音声は返信が失われても Python 側から再投入しない。
                await asyncio.wait_for(frame.evaluate("([id, ok]) => window.__shepherdReply(id, ok)", [key, ok]), 2)
            except Exception as error:
                _record("reply", error, level="warning")


@asynccontextmanager
async def _watch(context: _Context):
    """収音中の stop.wait() も、タブまたは接続の消失で必ず解除する。"""
    owner = asyncio.current_task()
    ws = context.client.ws
    assert owner and ws
    lost = False
    closing = False

    def disconnect(task):
        nonlocal lost
        if not closing and not task.cancelled() and not owner.cancelling() and not lost:
            lost = True
            _record("disconnect", level="error")
            owner.cancel()

    tasks = [
        asyncio.create_task(wait)
        for wait in (ws.wait_closed(), context.closed.wait(), context.respond(), context.attach_children())
    ]
    for task in tasks:
        task.add_done_callback(disconnect)
    try:
        yield
    except asyncio.CancelledError:
        if lost and not owner.uncancel():
            raise ConnectionError("Edge との接続が切れました") from None
        raise
    finally:
        closing = True
        for task in tasks:
            task.remove_done_callback(disconnect)
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@asynccontextmanager
async def edge_context(
    executable: Path, args: list[str], storage_state: Path | None, on_progress: Callable[[str], None] | None
):
    async with _launch(executable, args) as client:
        try:
            async with asyncio.timeout(20):
                if storage_state:
                    await _restore(client, storage_state)
                target, session = await _new_tab(client)
                context = _Context(client, target, session)
                page = EdgePage(client, session, context.frames)
                await context.install(session)
                await client.send.Emulation.setTimezoneOverride({"timezoneId": "Asia/Tokyo"}, session_id=session)
                await client.send.Emulation.setLocaleOverride({"locale": "ja-JP"}, session_id=session)
                await client.send.Emulation.setDeviceMetricsOverride(
                    {"width": 1280, "height": 800, "deviceScaleFactor": 1, "mobile": False}, session_id=session
                )
        except Exception as error:
            _record("controlled", error, level="error")
            raise
        _record("controlled")
        if on_progress:
            on_progress("controlled")
        async with _watch(context):
            yield context, page
