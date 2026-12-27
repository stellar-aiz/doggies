"""専用 Edge の接続・収音契約。実機試験は DOGGIES_TEST_EDGE の実行ファイルだけを使う。"""

import asyncio
import json
import os
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from doggies.commands.shepherd.browser import _chromium_args
from doggies.services.runlog import RunLog
from tests.experiments.join470.run import origin

pytest.importorskip("cdp_use")

from doggies.commands.shepherd import edge_cdp as edge  # noqa: E402


@pytest.fixture
def executable():
    if not (path := os.environ.get("DOGGIES_TEST_EDGE")):
        pytest.skip("実機試験用ブラウザの指定なし")
    return Path(path)


async def test_start_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(edge.tempfile, "tempdir", str(tmp_path))
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as log:
        with pytest.raises(FileNotFoundError):
            async with edge.edge_context(tmp_path / "missing", [], None, None):
                pytest.fail("起動失敗を見逃しました")
        records = [json.loads(line)["payload"] for line in log.events_path.read_text(encoding="utf-8").splitlines()]
        assert any(e.get("phase") == "launch" and e.get("error_type") == "FileNotFoundError" for e in records)
        assert not list(tmp_path.glob("shepherd-edge-*"))


async def test_endpoint(tmp_path):
    port = tmp_path / "DevToolsActivePort"
    port.write_text("9000\n/devtools/browser/" + "a" * 36)
    process = Mock(returncode=None)
    assert await edge._endpoint(tmp_path, process) == "ws://127.0.0.1:9000/devtools/browser/" + "a" * 36
    with pytest.raises(ConnectionError):
        await edge._endpoint(tmp_path, Mock(returncode=1))


async def test_fallback_kills_only_owned_process():
    process = Mock(wait=AsyncMock(side_effect=[TimeoutError, 0]))
    await edge._shutdown(None, process)
    process.kill.assert_called_once_with()
    assert process.wait.await_count == 2


async def test_reply_loss_does_not_repeat_acceptance():
    client = edge.CDPClient("ws://127.0.0.1")
    context = edge._Context(client, "target", "session")
    sink = AsyncMock()
    await context.expose_function("__shepherdAudioChunk", sink)
    frame = AsyncMock()
    frame.evaluate.side_effect = [ConnectionError, None]
    context.documents["session", 5] = frame
    worker = asyncio.create_task(context.respond())
    try:
        for number in [1, 2]:
            context._receive(
                {
                    "name": "__shepherdSend",
                    "executionContextId": 5,
                    "payload": json.dumps(["__shepherdAudioChunk", number, str(number)]),
                },
                "session",
            )
        async with asyncio.timeout(1):
            while frame.evaluate.await_count < 2:
                await asyncio.sleep(0)
        assert [call.args for call in sink.await_args_list] == [("1",), ("2",)]
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)


_ARGS = [
    *_chromium_args(None),
    "--mute-audio",
    "--lang=ja-JP",
    "--window-size=1280,800",
    "--headless=new",
    "--site-per-process",
    "--enable-automation",
]


async def test_storage_permissions_profile_and_cancel(executable, tmp_path, caplog):
    caplog.set_level("DEBUG")
    with origin(b"<body></body>", "main", []) as url:
        state = tmp_path / "state.json"
        state.write_text(
            json.dumps(
                {
                    "cookies": [
                        {"domain": "127.0.0.1", "path": "/", "name": "test", "value": "private_cookie", "expires": -1}
                    ],
                    "origins": [{"origin": url, "localStorage": [{"name": "test", "value": "private_storage"}]}],
                }
            )
        )
        async with edge.edge_context(executable, _ARGS, None, None) as (other, other_page):
            await other_page.goto(url, wait_until="domcontentloaded", timeout=5000)

            # 本番と同じく会議ごとに停止要求の宛先を分ける。
            async def second_meeting():
                nonlocal profile
                async with edge.edge_context(executable, _ARGS, state, None) as (context, page):
                    assert other.client.url != context.client.url
                    args = (await context.client.send.Browser.getBrowserCommandLine())["arguments"]
                    (profile,) = [Path(arg.split("=", 1)[1]) for arg in args if arg.startswith("--user-data-dir=")]
                    assert profile.name.startswith("shepherd-edge-")
                    assert "--remote-debugging-port=0" in args and "--no-sandbox" not in args
                    await context.grant_permissions(["camera", "microphone"], origin=url)
                    await page.goto(url, wait_until="domcontentloaded", timeout=5000)
                    assert await page.evaluate("() => document.cookie") == "test=private_cookie"
                    assert await page.evaluate("() => localStorage.test") == "private_storage"
                    for name in ("camera", "microphone"):
                        assert (
                            await page.evaluate(
                                f"async () => (await navigator.permissions.query({{name:'{name}'}})).state"
                            )
                            == "granted"
                        )
                    assert await other_page.evaluate("() => document.cookie") == ""
                    raise asyncio.CancelledError("会議の停止")

            profile: Path | None = None
            with pytest.raises(asyncio.CancelledError, match="会議の停止"):
                await asyncio.create_task(second_meeting())
            assert profile is not None and not profile.exists()
            assert all(c["name"] != "test" for c in (await other.client.send.Storage.getCookies())["cookies"])
    assert "private_cookie" not in caplog.text and "private_storage" not in caplog.text


async def test_cross_process_child_navigation_and_rejection(executable):
    with origin(b"<script>window.early = !!window.installed</script>", "child", []) as child:
        html = f'<iframe src="{child.replace("127.0.0.1", "localhost")}/first"></iframe>'
        with origin(html.encode(), "main", []) as url:
            async with edge.edge_context(executable, _ARGS, None, None) as (context, page):
                sink = AsyncMock(side_effect=[ValueError, None, None])
                await context.expose_function("__shepherdAudioChunk", sink)
                await context.add_init_script("window.installed = true")
                await page.goto(url, wait_until="domcontentloaded", timeout=5000)
                async with asyncio.timeout(5):
                    while len(page.frames) != 2 or not await page.frames[1].evaluate("() => window.installed"):
                        await asyncio.sleep(0.02)
                    main, first = page.frames
                    assert first.session_id != main.session_id
                    assert await first.evaluate("() => window.early")
                    send = "data => window.__shepherdAudioChunk(data).then(() => true, () => false)"
                    assert not await first.evaluate(send, "1")
                    assert await first.evaluate(send, "1")
                    await first.evaluate("() => {setTimeout(() => location.assign('/second'), 0)}")
                    while len(page.frames) != 2 or page.frames[1] is first:
                        await asyncio.sleep(0.02)
                    assert await page.frames[1].evaluate(send, "2")
                    assert sink.await_count == 3


async def test_disconnect_interrupts_stop_wait(executable):
    with pytest.raises(ConnectionError):
        async with asyncio.timeout(5):
            async with edge.edge_context(executable, _ARGS, None, None) as (context, _):
                await context.client.send.Target.closeTarget({"targetId": context.target})
                await asyncio.Event().wait()


async def test_disconnect_during_evaluate(executable):
    with pytest.raises(ConnectionError):
        async with asyncio.timeout(8):
            async with edge.edge_context(executable, _ARGS, None, None) as (context, page):
                pending = asyncio.create_task(page.evaluate("() => new Promise(() => { window.waiting = true; })"))
                try:
                    while not await page.evaluate("() => window.waiting"):
                        await asyncio.sleep(0.01)
                    await context.client.send.Browser.close()
                    await pending
                finally:
                    pending.cancel()
                    await asyncio.gather(pending, return_exceptions=True)


async def test_edge_stays_connected_after_startup(executable):
    # 起動直後は正常に操作できても、プロファイルの初期化中に落ちる回帰を検出する。
    async with edge.edge_context(executable, _ARGS, None, None) as (_, page):
        await asyncio.sleep(30)
        assert await page.evaluate("() => document.readyState") == "complete"


async def test_compat_layer_removed_only_for_edge(monkeypatch, tmp_path):
    monkeypatch.setenv("__COMPAT_LAYER", "Installer")
    monkeypatch.setenv("SHEPHERD_TEST_ENV", "保持")
    launch = AsyncMock(side_effect=FileNotFoundError)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as log:
        with pytest.raises(FileNotFoundError):
            async with edge.edge_context(tmp_path / "missing", [], None, None):
                pytest.fail("起動失敗を見逃しました")
        env = launch.call_args.kwargs.get("env", os.environ)
        assert env.get("__COMPAT_LAYER") is None
        assert env["SHEPHERD_TEST_ENV"] == "保持"
        assert os.environ["__COMPAT_LAYER"] == "Installer"
        events = log.events_path.read_text(encoding="utf-8")
        assert "compat_layer_removed" in events and "Installer" not in events


@pytest.mark.parametrize("layer", ["DetectorsAppHealth", "Installer"])
async def test_compat_layer_edge_lifecycle(executable, monkeypatch, layer):
    with monkeypatch.context() as patch:
        patch.setenv("__COMPAT_LAYER", layer)
        async with edge.edge_context(executable, _ARGS, None, None) as (context, page):
            args = (await context.client.send.Browser.getBrowserCommandLine())["arguments"]
            (profile,) = [Path(arg.split("=", 1)[1]) for arg in args if arg.startswith("--user-data-dir=")]
            assert await page.evaluate("() => document.readyState") == "complete"
            assert os.environ["__COMPAT_LAYER"] == layer
    assert not profile.exists()
    if os.name == "nt":
        # 付け替わった PID も検出する。ほかのブラウザの引数は出力しない。
        probe = await asyncio.create_subprocess_exec(
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "$ErrorActionPreference='Stop'; "
            "$edges=Get-CimInstance Win32_Process -Filter \"Name='msedge.exe'\"; "
            "if ($edges | Where-Object { $_.CommandLine -like ('*'+$env:TEST_PROFILE+'*') }) { exit 1 }",
            env={**os.environ, "TEST_PROFILE": profile.name},
        )
        assert await asyncio.wait_for(probe.wait(), 20) == 0


@pytest.mark.parametrize("source", ["url", "blob"])
async def test_worker_replies_after_auto_attach(executable, source):
    script = "self.onmessage = e => self.postMessage(e.data + 1)"
    with origin(b"<body></body>", "main", [], worker=script.encode()) as url:
        async with edge.edge_context(executable, _ARGS, None, None) as (_, page):
            await page.goto(url, wait_until="domcontentloaded", timeout=5000)
            async with asyncio.timeout(5):
                assert (
                    await page.evaluate(
                        f"""async () => {{
                        const url = {json.dumps(source)} === 'url' ? '/worker.js' :
                            URL.createObjectURL(new Blob([{json.dumps(script)}], {{type: 'text/javascript'}}));
                        const worker = new Worker(url);
                        try {{
                            return await new Promise((resolve, reject) => {{
                                worker.onmessage = e => resolve(e.data);
                                worker.onerror = reject;
                                worker.postMessage(41);
                            }});
                        }} finally {{
                            worker.terminate();
                            URL.revokeObjectURL(url);
                        }}
                    }}"""
                    )
                    == 42
                )


async def test_audio_worklet_processes_samples_after_auto_attach(executable):
    # モジュールの取得だけでなく、音声処理スレッドで実際にサンプルを生成できることを確認する。
    processor = b"""
        registerProcessor('probe', class extends AudioWorkletProcessor {
            process(inputs, outputs) {
                outputs[0][0].fill(0.25);
                return true;
            }
        });
    """
    with origin(b"<body></body>", "main", [], worker=processor) as url:
        async with edge.edge_context(executable, _ARGS, None, None) as (_, page):
            await page.goto(url, wait_until="domcontentloaded", timeout=5000)
            async with asyncio.timeout(5):
                samples = await page.evaluate("""async () => {
                    const audio = new OfflineAudioContext(1, 256, 48000);
                    await audio.audioWorklet.addModule('/worker.js');
                    const node = new AudioWorkletNode(audio, 'probe');
                    node.connect(audio.destination);
                    const buffer = await audio.startRendering();
                    return Array.from(buffer.getChannelData(0));
                }""")
            assert samples == [0.25] * 256


async def test_only_paused_non_frame_targets_are_resumed():
    client = Mock()
    resume = AsyncMock()
    client.send.Runtime.runIfWaitingForDebugger = resume
    context = edge._Context(client, "target", "session")
    for sid, paused in [("running", False), ("paused", True)]:
        context._attached({"targetInfo": {"type": "other"}, "sessionId": sid, "waitingForDebugger": paused}, "session")
    task = asyncio.create_task(context.attach_children())
    try:
        async with asyncio.timeout(1):
            while not resume.await_count:
                await asyncio.sleep(0)
        resume.assert_awaited_once_with(session_id="paused")
        client.send.Page.enable.assert_not_called()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
