"""Edge のページ操作。実ブラウザーでも外部の会議には接続しない。"""

import asyncio
import os
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import quote

import pytest

from doggies.commands.shepherd import browser, join_lifecycle
from doggies.commands.shepherd.edge_page import EdgePage


async def test_goto_ignores_unrelated_documents_and_tracks_main_url():
    client = Mock()
    page = EdgePage(client, "session", list)
    callbacks = client.register.Page
    navigated = callbacks.frameNavigated.call_args.args[0]
    loaded = callbacks.lifecycleEvent.call_args.args[0]
    within = callbacks.navigatedWithinDocument.call_args.args[0]

    async def send(method, params, session_id):
        assert session_id == "session"
        if method == "Page.navigate":
            navigated({"frame": {"id": "main", "url": params["url"]}}, session_id)
            navigated({"frame": {"id": "sub", "parentId": "main", "url": "child"}}, session_id)
            event = {"name": "DOMContentLoaded", "frameId": "main", "loaderId": "new"}
            loaded(dict(event, loaderId="old"), session_id)
            loaded(dict(event, frameId="sub"), session_id)
            loaded(event, "other")
            return {"loaderId": "new"}
        return {}

    client.send_raw = send
    with pytest.raises(TimeoutError):
        await page.goto("about:blank", wait_until="domcontentloaded", timeout=20)
    assert page.url == "about:blank"
    within({"frameId": "main", "url": "about:blank#ready"}, "session")
    assert page.url == "about:blank#ready"


async def test_click_retries_during_redirect_and_waits_for_enabled():
    client = Mock()
    client.send_raw = AsyncMock(
        side_effect=[
            RuntimeError("Execution context was destroyed"),
            {"result": {"value": False}},
            {"result": {"value": {"x": 10, "y": 20}}},
            {},
            {},
        ]
    )
    page = EdgePage(client, "session", list)
    await page.locator('button:has-text("Join now")').first.click(timeout=2000)
    events = [call.args[1] for call in client.send_raw.call_args_list if call.args[0] == "Input.dispatchMouseEvent"]
    assert [event["type"] for event in events] == ["mousePressed", "mouseReleased"]
    assert all((event["x"], event["y"]) == (10, 20) for event in events)


async def test_race_cancels_waits_and_does_not_treat_js_failure_as_visible():
    client = Mock()
    client.send_raw = AsyncMock(
        side_effect=[
            {"exceptionDetails": {"text": "例外"}},
            {"result": {"value": False}},
            {"result": {"value": True}},
        ]
    )
    page = EdgePage(client, "session", list)
    markers = {"error": ".error", "missing": ".missing", "joined": ".joined"}
    assert await join_lifecycle._race_markers(page, markers, timeout_ms=500) == "joined"
    assert client.send_raw.await_count == 3


async def test_sessions_on_local_document(tmp_path, monkeypatch):
    """端末の Edge または検証用に指定した Chromium 互換の実行ファイルで参加処理を通す。"""
    if not os.environ.get("DOGGIES_TEST_EDGE"):
        pytest.importorskip("cdp_use")
    from doggies.commands.shepherd.edge_cdp import edge_context

    if path := os.environ.get("DOGGIES_TEST_EDGE"):
        executable = Path(path)
    else:
        try:
            executable = browser._edge_executable()
        except browser.JoinDependencyUnavailable:
            pytest.skip("検証用ブラウザーがありません")
    monkeypatch.setattr(browser, "uses_system_edge", lambda: True)
    monkeypatch.setattr(join_lifecycle, "current_runlog", Mock())
    html = """<meta charset=utf-8><input placeholder="Name" value="old">
        <input type=checkbox data-tid="toggle-mute" aria-label="Turn off microphone" checked>
        <input type=radio aria-label="Computer audio" hidden>
        <button disabled onclick="setTimeout(()=>document.querySelector('#hangup-button').hidden=false,400)">
          <span>Join now</span></button>
        <script>setTimeout(()=>document.querySelector("button").disabled=false,250)</script>
        <div>You're in the lobby</div><div>Asking to join</div>
        <div data-tid="ckeditor" contenteditable="true"
          onkeydown="if(event.key==='Enter'){event.preventDefault();window.chat=this.innerText;this.innerText=''}"
          onpaste="event.preventDefault();this.innerHTML=event.clipboardData.getData('text/html')">old</div>
        <textarea aria-label="メッセージを送信"
          onkeydown="if(event.key==='Enter'){event.preventDefault();window.chat=this.value;this.value=''}"></textarea>
        <button id="hangup-button" aria-label="Leave call" hidden
          onclick="window.left=(window.left||0)+1">Leave</button>"""
    url = "data:text/html," + quote(html)
    # 実物の Edge の起動を含む。並列で回すと 20 秒を超えることがある（#576）。
    async with asyncio.timeout(60), edge_context(executable, ["--headless=new"], None, None) as (_, page):
        state = tmp_path / "state.json"
        state.write_text("{}")
        teams = browser.TeamsSession(url, display_name="Bot", consent_message="開始")
        meet = browser.GoogleMeetSession(url, storage_state=state, consent_message="開始")
        for session, message in [(teams, "送信テスト"), (meet, "送信テスト2")]:
            joined = Mock()
            await session._join_page(page, joined)
            joined.assert_called_once_with()
            assert page.url == url
            assert not await page.locator("input[type=checkbox]").evaluate("el => el.checked")
            assert await page.evaluate("() => window.chat") == "開始"
            if session is teams:
                assert await page.locator("input").evaluate("el => el.value") == "Bot"
                assert await page.locator("input[type=radio]").evaluate("el => el.checked")
                await teams.post_chat("代替", html="<b>装飾</b>")
                assert await page.evaluate("() => window.chat") == "装飾"
            await session.post_chat(message)
            assert await page.evaluate("() => window.chat") == message
            await page.locator("#hangup-button").evaluate("el => el.hidden = true")
            with patch.object(browser, "current_runlog"):
                await session._leave_meeting(page)
            assert await page.evaluate("() => window.left") == 1
        shot = tmp_path / "shot.png"
        await page.screenshot(path=str(shot))
        assert shot.read_bytes().startswith(b"\x89PNG")
        assert "hangup-button" in await page.content()
