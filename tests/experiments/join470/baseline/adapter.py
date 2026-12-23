"""現行の参加・収音コードを、実会議への接続やチャット投稿なしで動かす。"""

import asyncio
import json
from unittest.mock import AsyncMock

from doggies.commands.shepherd import browser as b
from doggies.domain.shepherd.ports import JoinFailed
from doggies.services.runlog import RunLog


async def exercise(session, page, scenario, events):
    async def feed(role, ids):
        frame = page.main_frame if role == "main" else page.frame(name="speaker")
        if role == "child":
            await frame.wait_for_load_state()
        await frame.evaluate("ids => window.feed(ids)", ids)

    async def navigate(path):
        frame = page.frame(name="speaker")
        await frame.goto(frame.url.replace("/first", path))

    async with b._joined_session(session, page, on_joined=lambda: events.append("joined")):
        await scenario.play(feed, navigate)
        complete = await b._flush_webrtc_audio(page)
    if await page.locator("main").text_content() == "退出済み":
        events.append("left")
    return complete


def make_session(provider, url, work, progress):
    state = None
    if provider == "teams":
        session = b.TeamsSession(url, on_progress=progress)
        # 模擬サーバーへ直行し、外部の会議 URL を生成させない。
        session._to_light_meetings_url = lambda invite_url: invite_url
    else:
        state = work / "state.json"
        state.write_text('{"cookies":[],"origins":[]}', encoding="utf-8")
        session = b.GoogleMeetSession(url, on_progress=progress, storage_state=state)
    session._send_chat = AsyncMock()
    return session, state


async def run(provider, scenario, url, work):
    events = []
    queue = asyncio.Queue()
    sink = b._WebRTCAudioSink(queue, on_started=lambda _: None)

    def progress(phase):
        if phase == "lobby" and scenario.cancel_on_lobby:
            events.append("lobby")
            task.cancel()

    session, state = make_session(provider, url, work, progress)
    with RunLog(cwd=work, dog="shepherd", run_kind="test") as log:
        async with b._browser_context(storage_state=state) as (context, page):
            await context.expose_function("__shepherdAudioChunk", scenario.wrap(sink.on_chunk))
            await context.expose_function("__shepherdAudioEvent", sink.on_event)
            await context.add_init_script(b._WEBRTC_JS)
            result = {
                "events": events,
                "browser": context.browser.version,
                "channel": "msedge" if b.uses_system_edge() else "chromium",
            }
            task = asyncio.create_task(exercise(session, page, scenario, events))
            try:
                complete = await task
            except JoinFailed as err:
                events.append(err.reason)
            except asyncio.CancelledError:
                current = asyncio.current_task()
                if current is None or current.cancelling():
                    raise
                events.append("cancel")
            else:
                names = [
                    json.loads(line)["event"]
                    for line in (log.dir / "events.jsonl").read_text(encoding="utf-8").splitlines()
                ]
                result.update(
                    incomplete=not complete,
                    recovered="audio_hook_recovered" in names,
                    reported="audio_recording_incomplete" in names,
                )
    with (work / "audio.f32").open("xb") as output:
        while not queue.empty():
            output.write(queue.get_nowait())
    return result
