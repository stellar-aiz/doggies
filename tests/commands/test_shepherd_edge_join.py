"""配布版の経路で共通の模擬会議を駆動する。実会議への接続・チャット送信はしない。"""

import asyncio
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from doggies.commands.shepherd import browser as b
from doggies.domain.shepherd.ports import JoinFailed
from doggies.services.runlog import RunLog
from tests.experiments.join470 import run
from tests.experiments.join470.baseline.adapter import make_session


async def _play(page, scenario):
    async def find(path, previous=None):
        async with asyncio.timeout(6):
            while True:
                for frame in page.frames:
                    if frame is previous:
                        continue
                    if await frame.evaluate("p => location.pathname === p && typeof window.feed === 'function'", path):
                        return frame
                await asyncio.sleep(0.03)

    child = await find("/first")

    async def feed(role, ids):
        frame = await find("/") if role == "main" else child
        await frame.evaluate("ids => window.feed(ids)", ids)

    async def navigate(path):
        nonlocal child
        await child.evaluate("p => {setTimeout(() => location.assign(p), 0)}", path)
        child = await find(path, previous=child)

    await scenario.play(feed, navigate)


async def _measure(provider, scenario, url, work):
    events = []
    audio = asyncio.Queue()
    sink = b._WebRTCAudioSink(audio, on_started=lambda _: None)

    def progress(phase):
        if phase == "lobby" and scenario.cancel_on_lobby:
            events.append("lobby")
            task.cancel()

    session, state = make_session(provider, url, work, progress)
    result: dict = {"events": events}
    with RunLog(cwd=work, dog="shepherd", run_kind="test") as log:
        async with b._browser_context(storage_state=state) as (context, page):
            await context.expose_function("__shepherdAudioChunk", scenario.wrap(sink.on_chunk))
            await context.expose_function("__shepherdAudioEvent", sink.on_event)
            await context.add_init_script(b._WEBRTC_JS)

            async def meeting():
                async with b._joined_session(session, page, on_joined=lambda: events.append("joined")):
                    await _play(page, scenario)
                    complete = await b._flush_webrtc_audio(page)
                if await page.evaluate("() => document.querySelector('main').textContent === '退出済み'"):
                    events.append("left")
                return complete

            task = asyncio.create_task(meeting())
            try:
                complete = await task
            except JoinFailed as error:
                events.append(error.reason)
            except asyncio.CancelledError:
                if events != ["lobby"]:
                    raise
                events.append("cancel")
            else:
                names = {json.loads(line)["event"] for line in log.events_path.read_text(encoding="utf-8").splitlines()}
                result.update(
                    incomplete=not complete,
                    recovered="audio_hook_recovered" in names,
                    reported="audio_recording_incomplete" in names,
                )
    with (work / "audio.f32").open("xb") as output:
        while not audio.empty():
            output.write(audio.get_nowait())
    return result


@pytest.mark.skipif(not os.environ.get("DOGGIES_TEST_EDGE"), reason="検証用のブラウザ未指定")
@pytest.mark.parametrize("provider", ["teams", "google_meet"])
@pytest.mark.parametrize("case", run.CASES)
async def test_edge_join(monkeypatch, tmp_path, provider, case):
    monkeypatch.setattr(b, "uses_system_edge", lambda: True)
    monkeypatch.setattr(b, "_edge_executable", lambda: Path(os.environ["DOGGIES_TEST_EDGE"]))
    monkeypatch.setitem(sys.modules, "playwright.async_api", None)
    row = await run.measure(
        SimpleNamespace(run=_measure), provider, case, (run.ROOT / "meeting.html").read_bytes(), tmp_path
    )
    assert row["status"] == "成功", row["reasons"]
