"""TeamsSession / ZoomSession の Meeting Chat 送信ロジックのテスト (#597)。

検証する不変則:
- パネルが既に開いている状態で送信するとき、トグル（chat-button）を**押さない**
  （押すとパネルが閉じて以降の送信が落ちるため）。
- パネルが閉じている状態ではトグルを押して開いてから送信する。
- 送信が確定しない（composer が空に戻らない / PWTimeout）場合は最低 1 回リトライし、
  それでも送れなければ例外を送出する（呼び出し側が soft-fail で
  ``meeting_chat_post_failed`` を記録できるようにする）。
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

# playwright は `browser` extra でのみ入る任意依存。未インストール環境（base+dev のみの
# CI / pre-push hook）ではモジュールごと skip する。browser.py 自身も playwright を関数内
# import に閉じており、_send_chat は実行時に playwright を必要とするため。
PWTimeout = pytest.importorskip("playwright.async_api").TimeoutError

from doggies.commands.shepherd import chat_diagnostics  # noqa: E402
from doggies.commands.shepherd.browser import GoogleMeetSession, TeamsSession, ZoomSession  # noqa: E402


class _FakeLocator:
    """Playwright Locator の最小モック。"""

    def __init__(self) -> None:
        self.wait_for = AsyncMock()
        self.click = AsyncMock()
        self.fill = AsyncMock()
        self.press = AsyncMock()
        self.scroll_into_view_if_needed = AsyncMock()
        # 既定では composer は空（= 送信成功とみなす）。
        self.evaluate = AsyncMock(return_value="")


class _FakeSurface:
    """page / frame の最小モック。selector で chat-input と chat-button を出し分ける。"""

    def __init__(self, chat_input: _FakeLocator, chat_btn: _FakeLocator, send_btn: _FakeLocator | None = None) -> None:
        self._chat_input = chat_input
        self._chat_btn = chat_btn
        self._send_btn = send_btn or _FakeLocator()
        self.keyboard = MagicMock()
        self.keyboard.press = AsyncMock()
        # 診断ダンプ (_dump_chat_diagnostics) 用の最小サーフェス (#601)。
        self.url = "https://app.zoom.us/wc/1/join"
        self.evaluate = AsyncMock(return_value={"inputs": [], "buttons": []})
        self.screenshot = AsyncMock()

    def locator(self, selector: str):
        wrapper = MagicMock()
        if "chat-input" in selector or "contenteditable" in selector or "textarea" in selector:
            wrapper.first = self._chat_input
        elif "send" in selector.lower() or "送信" in selector:  # 送信ボタン (#768)
            wrapper.first = self._send_btn
        else:
            wrapper.first = self._chat_btn
        return wrapper


# ---------------------------------------------------------------------------
# TeamsSession
# ---------------------------------------------------------------------------


async def test_teams_send_does_not_click_toggle_when_panel_open():
    """パネル開状態（chat_input が即可視）ではトグルを押さない (#597)。

    かつ Enter は composer locator に直接送る（``page.keyboard`` ではない）。
    パネルが既に開いていてトグルを押さない 2 件目以降でも、フォーカス状態に依存せず
    composer 上で Enter が発火するようにするため (#669)。
    """
    chat_input, chat_btn = _FakeLocator(), _FakeLocator()
    page = _FakeSurface(chat_input, chat_btn)

    await TeamsSession("https://teams.microsoft.com/x")._send_chat(page, "hello")

    chat_btn.click.assert_not_called()  # トグル誤クリックしない
    chat_input.fill.assert_awaited_once_with("hello")
    chat_input.press.assert_awaited_once_with("Enter")  # composer に直接送る (#669)
    page.keyboard.press.assert_not_called()  # フォーカス依存の keyboard.press は使わない


async def test_teams_second_send_succeeds_with_panel_already_open():
    """1 件目成功後、パネル開・トグル未click のまま 2 件目も送信できる (#669)。

    同一 session で 2 回送信する。両方ともパネルは開いたままトグルを押さず、
    composer は Enter 後に空に戻る（``_composer_cleared`` が True）。2 件目も例外なく
    送信され、Enter は毎回 composer locator に直接送られることを検証する。
    """
    session = TeamsSession("https://teams.microsoft.com/x")

    for text in ("first", "second"):
        chat_input, chat_btn = _FakeLocator(), _FakeLocator()
        page = _FakeSurface(chat_input, chat_btn)
        await session._send_chat(page, text)
        chat_btn.click.assert_not_called()
        chat_input.fill.assert_awaited_once_with(text)
        chat_input.press.assert_awaited_once_with("Enter")


async def test_teams_send_clicks_toggle_when_panel_closed():
    """パネル閉状態（最初の wait_for が PWTimeout）ではトグルを押して開く。"""
    chat_input, chat_btn = _FakeLocator(), _FakeLocator()
    # 1 回目（panel-open 判定）は不可視で PWTimeout、トグル後の 2 回目で可視になる。
    chat_input.wait_for.side_effect = [PWTimeout("not visible"), None]
    page = _FakeSurface(chat_input, chat_btn)

    await TeamsSession("https://teams.microsoft.com/x")._send_chat(page, "hello")

    chat_btn.click.assert_awaited_once()
    chat_input.fill.assert_awaited_once_with("hello")


async def test_teams_send_retries_then_raises_on_persistent_failure():
    """送信が落ち続けたら 2 回試行して例外を送出する（soft-fail は呼び出し側の責務）。"""
    chat_input, chat_btn = _FakeLocator(), _FakeLocator()
    chat_input.fill.side_effect = PWTimeout("fill timed out")
    page = _FakeSurface(chat_input, chat_btn)

    with pytest.raises(PWTimeout):
        await TeamsSession("https://teams.microsoft.com/x")._send_chat(page, "hello")

    assert chat_input.fill.await_count == 2  # 1 回リトライしている


async def test_teams_send_retries_when_composer_not_cleared(monkeypatch):
    """Enter 後も composer が空にならなければリトライし、解消しなければ例外を送出する。"""
    import doggies.commands.shepherd.browser as browser_mod

    monkeypatch.setattr(browser_mod.asyncio, "sleep", AsyncMock())  # ポーリング待ちを潰す
    chat_input, chat_btn = _FakeLocator(), _FakeLocator()
    chat_input.evaluate = AsyncMock(return_value="まだ残っているテキスト")  # 常に未送信
    page = _FakeSurface(chat_input, chat_btn)

    with pytest.raises(RuntimeError):
        await TeamsSession("https://teams.microsoft.com/x")._send_chat(page, "hello")

    assert chat_input.fill.await_count == 2


async def test_teams_send_falls_back_to_send_button_when_enter_does_not_submit(monkeypatch):
    """rich-HTML paste 後に Enter で submit されない (#768) とき、送信ボタンを明示
    クリックして送信を確定させる。クリック後に composer が空に戻れば成功扱いで、
    リトライせず 1 回で抜ける。"""
    import doggies.commands.shepherd.browser as browser_mod

    monkeypatch.setattr(browser_mod.asyncio, "sleep", AsyncMock())  # ポーリング待ちを潰す
    chat_input, chat_btn, send_btn = _FakeLocator(), _FakeLocator(), _FakeLocator()
    chat_input.inner_text = AsyncMock(return_value="hello")  # _paste_html 成功（非空）
    # evaluate: paste(1) → _composer_cleared#1 は 10 poll とも非空(False) → 送信ボタン後 #2 で空(True)。
    chat_input.evaluate = AsyncMock(side_effect=["pasted"] + ["x"] * 10 + [""])
    page = _FakeSurface(chat_input, chat_btn, send_btn)

    await TeamsSession("https://teams.microsoft.com/x")._send_chat(page, "hello", "<p>hello</p>")

    send_btn.click.assert_awaited_once()  # Enter 不発時に送信ボタンへ fallback (#768)
    chat_btn.click.assert_not_called()  # チャットトグルは触らない
    assert chat_input.fill.await_count == 0  # paste 経路なので fill しない


async def test_teams_fallback_emits_degraded_canary(monkeypatch, tmp_path):
    """Enter 不発を送信ボタンで救済できたとき、primary 経路 drift のカナリアとして
    ``meeting_chat_send_degraded`` を記録する（#772）。全崩壊（#768）前に気付くため。"""
    import doggies.commands.shepherd.browser as browser_mod

    monkeypatch.setattr(browser_mod.asyncio, "sleep", AsyncMock())
    chat_input, chat_btn, send_btn = _FakeLocator(), _FakeLocator(), _FakeLocator()
    # Enter 後は未送信(10 poll 非空)、送信ボタン後に空 → fallback で確定。
    chat_input.evaluate = AsyncMock(side_effect=["x"] * 10 + [""])
    page = _FakeSurface(chat_input, chat_btn, send_btn)

    events: list[tuple[str, dict]] = []

    class _FakeRunLog:
        dir = tmp_path

        def ensure_dir(self) -> None: ...

        def event_sync(self, event: str, **payload) -> None:
            events.append((event, payload))

    monkeypatch.setattr(chat_diagnostics, "current_runlog", lambda: _FakeRunLog())

    await TeamsSession("https://teams.microsoft.com/x")._send_chat(page, "hello")

    send_btn.click.assert_awaited_once()
    assert [e for e, _ in events] == ["meeting_chat_send_degraded"]


async def test_teams_send_unconfirmed_dumps_send_diagnostics(monkeypatch, tmp_path):
    """送信が確定しないまま 2 回失敗したら、現行 DOM の composer / 送信ボタン候補を
    ``meeting_chat_send_unconfirmed`` として残す（#772 自己改善の観測点）。

    次の再発時に live 実機調査なしで RunLog から新 selector を確定できるよう、
    送信ボタン候補の実属性（data-tid / aria-label 等）を記録する。"""
    import doggies.commands.shepherd.browser as browser_mod

    monkeypatch.setattr(browser_mod.asyncio, "sleep", AsyncMock())
    snapshot = {
        "composers": [{"tag": "div", "dataTid": "ckeditor", "role": "textbox"}],
        "sendButtons": [{"tag": "button", "dataTid": "sendMessageCommandButton", "ariaLabel": "送信"}],
    }
    chat_input, chat_btn, send_btn = _FakeLocator(), _FakeLocator(), _FakeLocator()
    chat_input.evaluate = AsyncMock(return_value="まだ残っているテキスト")  # 常に未送信
    page = _FakeSurface(chat_input, chat_btn, send_btn)
    page.evaluate = AsyncMock(return_value=snapshot)  # _dump_send_diagnostics の DOM 採取

    events: list[tuple[str, dict]] = []

    class _FakeRunLog:
        dir = tmp_path

        def ensure_dir(self) -> None: ...

        def event_sync(self, event: str, **payload) -> None:
            events.append((event, payload))

    monkeypatch.setattr(chat_diagnostics, "current_runlog", lambda: _FakeRunLog())

    with pytest.raises(RuntimeError):
        await TeamsSession("https://teams.microsoft.com/x")._send_chat(page, "hello")

    recorded = [(e, p) for e, p in events if e == "meeting_chat_send_unconfirmed"]
    assert len(recorded) == 1, "送信未確定イベントが 1 回記録される"
    _, payload = recorded[0]
    assert payload["reason"] == "not_cleared"
    assert payload["send_button_candidates"] == snapshot["sendButtons"]
    assert payload["composer_candidates"] == snapshot["composers"]


# ---------------------------------------------------------------------------
# ZoomSession（同一の堅牢化を適用 #597）
# ---------------------------------------------------------------------------


async def test_zoom_send_does_not_click_toggle_when_panel_open():
    """Zoom もパネル開状態ではトグルを押さない (#597)。

    かつ Enter は composer locator に直接送る（``page.keyboard`` ではない）。
    パネルが既に開いていてトグルを押さない 2 件目以降でも、フォーカス状態に依存せず
    composer 上で Enter が発火するようにするため (#672)。
    """
    chat_input, chat_btn = _FakeLocator(), _FakeLocator()
    frame = _FakeSurface(chat_input, chat_btn)
    page = _FakeSurface(_FakeLocator(), _FakeLocator())  # keyboard 提供用

    await ZoomSession("https://zoom.us/wc/1/join")._send_chat(page, frame, "hello")

    chat_btn.click.assert_not_called()
    chat_input.fill.assert_awaited_once_with("hello")
    chat_input.press.assert_awaited_once_with("Enter")  # composer に直接送る (#672)
    page.keyboard.press.assert_not_called()  # フォーカス依存の keyboard.press は使わない


async def test_zoom_send_retries_then_raises_on_persistent_failure():
    chat_input, chat_btn = _FakeLocator(), _FakeLocator()
    chat_input.fill.side_effect = PWTimeout("fill timed out")
    frame = _FakeSurface(chat_input, chat_btn)
    page = _FakeSurface(_FakeLocator(), _FakeLocator())

    with pytest.raises(PWTimeout):
        await ZoomSession("https://zoom.us/wc/1/join")._send_chat(page, frame, "hello")

    assert chat_input.fill.await_count == 2


async def test_zoom_dumps_diagnostics_when_composer_never_found(monkeypatch, tmp_path):
    """composer を掴めず timeout したら実 DOM 候補を RunLog に残す (#601)。

    次の実機 run で正しい composer selector を確定できるよう、frame 内の入力候補要素と
    toolbar ボタンの aria-label を ``meeting_chat_composer_not_found`` として記録する。
    診断採取は best-effort で、元の PWTimeout は必ず伝播する。
    """
    candidates = {
        "inputs": [{"tag": "textarea", "id": "chatInput", "ariaLabel": "Type message here"}],
        "buttons": ["open the chat panel", "mute my microphone"],
    }
    chat_input, chat_btn = _FakeLocator(), _FakeLocator()
    # panel-open 判定も click 後の待ちも不可視のまま（= composer selector 不一致を再現）。
    chat_input.wait_for.side_effect = PWTimeout("composer never visible")
    frame = _FakeSurface(chat_input, chat_btn)
    frame.url = "https://zoom.us/wc/82612345678/join?pwd=SECRETPW"
    frame.evaluate = AsyncMock(return_value=candidates)
    page = _FakeSurface(_FakeLocator(), _FakeLocator())

    events: list[tuple[str, dict]] = []

    class _FakeRunLog:
        dir = tmp_path

        def ensure_dir(self) -> None:
            pass

        def event_sync(self, event: str, **payload) -> None:
            events.append((event, payload))

    monkeypatch.setattr(chat_diagnostics, "current_runlog", lambda: _FakeRunLog())

    with pytest.raises(PWTimeout):
        await ZoomSession("https://zoom.us/wc/1/join")._send_chat(page, frame, "hello")

    recorded = [(e, p) for e, p in events if e == "meeting_chat_composer_not_found"]
    assert len(recorded) == 1, "composer 未検出イベントが 1 回記録される"
    _, payload = recorded[0]
    assert payload["input_candidates"] == candidates["inputs"]
    assert payload["toolbar_buttons"] == candidates["buttons"]
    # frame.url は Zoom の web client URL（`/wc/<id>/join?pwd=<passcode>`）なので、
    # RunLog には passcode を伏せた形で載る (#2237 AC-2/AC-6)。
    assert payload["frame_url"] == "https://zoom.us/wc/82612345678/join?pwd=<redacted>"
    assert "SECRETPW" not in payload["frame_url"]


# ---------------------------------------------------------------------------
# _joined_session: join/leave 所有権の不変則 (#688)
#
# host(WebRTC) 経路が _join_page 直呼びで明示退出を踏み外し幽霊参加者を残していた
# のを、参加と退出を 1 つの context manager に集約して構造的に防ぐ。全 capture 経路
# （Teams/Zoom .join / WebRTCBrowserCapture.stream）がこれを通る。
# ---------------------------------------------------------------------------


def _fake_joiner() -> MagicMock:
    """_joined_session が要求する最小の joiner（_join_page / _leave_meeting / _page）。"""
    joiner = MagicMock()
    joiner._join_page = AsyncMock()
    joiner._leave_meeting = AsyncMock()
    joiner._page = object()
    return joiner


async def test_joined_session_leaves_on_normal_exit():
    """正常に抜けたとき会議から明示退出し、_page を解放する (#688)。"""
    from doggies.commands.shepherd.browser import _joined_session

    joiner = _fake_joiner()
    page, cb = MagicMock(), MagicMock()

    async with _joined_session(joiner, page, on_joined=cb):
        pass

    joiner._join_page.assert_awaited_once_with(page, on_joined=cb)
    joiner._leave_meeting.assert_awaited_once_with(page)
    assert joiner._page is None


async def test_joined_session_leaves_when_body_raises():
    """context body が例外を送出しても退出は必ず走る（停止＝task cancel 経路の代理）(#688)。"""
    from doggies.commands.shepherd.browser import _joined_session

    joiner = _fake_joiner()
    page = MagicMock()

    with pytest.raises(RuntimeError):
        async with _joined_session(joiner, page):
            raise RuntimeError("stopped")

    joiner._leave_meeting.assert_awaited_once_with(page)
    assert joiner._page is None


async def test_joined_session_leaves_when_join_fails():
    """_join_page が失敗（例外送出）しても退出を best-effort で試みる (#688)。"""
    from doggies.commands.shepherd.browser import _joined_session

    joiner = _fake_joiner()
    joiner._join_page = AsyncMock(side_effect=RuntimeError("join failed"))
    page = MagicMock()

    with pytest.raises(RuntimeError):
        async with _joined_session(joiner, page):
            pass

    joiner._leave_meeting.assert_awaited_once_with(page)


# ---------------------------------------------------------------------------
# chat 送信失敗診断は screenshot だけでなく DOM HTML も残す (#882)
# ---------------------------------------------------------------------------


async def test_teams_send_diagnostics_saves_dom_html(tmp_path):
    """``dump_teams_send_diagnostics`` が teams-chat-failure-*.html を保存すること。 # [LOGIC]"""
    from doggies.services.runlog import RunLog

    page = MagicMock()
    page.url = "https://teams.microsoft.com/x"
    page.evaluate = AsyncMock(return_value={"composers": [], "sendButtons": []})
    page.screenshot = AsyncMock()
    page.content = AsyncMock(return_value="<html>teams chat dom</html>")

    # 実 RunLog 文脈にすることで chat_diagnostics / save_dom_evidence 双方の current_runlog が解決。
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        await chat_diagnostics.dump_teams_send_diagnostics(page, "not_cleared")

    html_files = list(runlog.dir.glob("teams-chat-failure-*.html"))
    assert len(html_files) == 1
    assert html_files[0].read_text() == "<html>teams chat dom</html>"


async def test_zoom_send_diagnostics_saves_dom_html(tmp_path):
    """``dump_zoom_chat_diagnostics`` が zoom-chat-failure-*.html を保存すること。 # [LOGIC]"""
    from doggies.services.runlog import RunLog

    page = MagicMock()
    page.screenshot = AsyncMock()
    page.content = AsyncMock(return_value="<html>zoom chat dom</html>")
    frame = MagicMock()
    frame.url = "https://zoom.us/wc/x"
    frame.evaluate = AsyncMock(return_value={"inputs": [], "buttons": []})

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        await chat_diagnostics.dump_zoom_chat_diagnostics(page, frame)

    html_files = list(runlog.dir.glob("zoom-chat-failure-*.html"))
    assert len(html_files) == 1
    assert html_files[0].read_text() == "<html>zoom chat dom</html>"


# --------------------------------------------------------------------------- #
# _browser_context: ブラウザ本体欠落を terminal 化する (#925)
#
# playwright パッケージが uv sync で先に進み、対応 revision のブラウザが未DL のとき
# chromium.launch() が生 "Executable doesn't exist ... playwright install" で落ちる。
# これを AudioSourceUnavailable（取得導線付き）に変換し、session の terminal 経路へ載せる
# ことで、無言 completed + 「参加確定タイムアウト」誤誘導 + 無駄 retry を防ぐ（observability）。
# --------------------------------------------------------------------------- #


class _FakePlaywright:
    """``async with async_playwright() as pw`` の最小モック。``pw.chromium.launch`` を差し替える。"""

    def __init__(self, launch: AsyncMock) -> None:
        self._pw = MagicMock()
        self._pw.chromium.launch = launch

    async def __aenter__(self):
        return self._pw

    async def __aexit__(self, *exc):
        return False


async def test_browser_context_missing_browser_raises_audio_source_unavailable(monkeypatch):
    """ブラウザ本体欠落は取得導線付き AudioSourceUnavailable になり、無言死しない (#925)。"""
    import playwright.async_api as pw_api

    from doggies.commands.shepherd.browser import _browser_context
    from doggies.domain.shepherd.ports import AudioSourceUnavailable

    launch = AsyncMock(
        side_effect=Exception(
            "BrowserType.launch: Executable doesn't exist at "
            "/Users/x/Library/Caches/ms-playwright/chromium_headless_shell-1228/chrome-headless-shell\n"
            "Please run the following command to download new browsers: playwright install"
        )
    )
    monkeypatch.setattr(pw_api, "async_playwright", lambda: _FakePlaywright(launch))

    with pytest.raises(AudioSourceUnavailable, match="playwright install chromium"):
        async with _browser_context():
            pass


async def test_browser_context_other_launch_error_propagates(monkeypatch):
    """ブラウザ欠落以外の launch エラーは AudioSourceUnavailable に化けさせず素通しする (#925)。"""
    import playwright.async_api as pw_api

    from doggies.commands.shepherd.browser import _browser_context

    launch = AsyncMock(side_effect=RuntimeError("some transient launch glitch"))
    monkeypatch.setattr(pw_api, "async_playwright", lambda: _FakePlaywright(launch))

    with pytest.raises(RuntimeError, match="transient launch glitch"):
        async with _browser_context():
            pass


class TestGoogleMeetSignedInGate:
    """GoogleMeetSession の signed-in config ゲート (#1066 AC-2)。

    storage_state 未設定/不在なら匿名 fallback せず AudioSourceUnavailable で terminal に落とす。
    有効な storage_state があればゲートを通す。resolve_meeting_joiner は meet.google.com を
    GoogleMeetSession にディスパッチする。
    """

    def test_resolve_dispatches_google_meet(self, monkeypatch):
        from doggies.commands.shepherd.browser import GoogleMeetSession, resolve_meeting_joiner

        monkeypatch.delenv("GOOGLE_MEET_STORAGE_STATE_PATH", raising=False)
        joiner = resolve_meeting_joiner("https://meet.google.com/abc-defg-hij")
        assert isinstance(joiner, GoogleMeetSession)
        assert joiner._storage_state is None

    def test_gate_raises_without_storage_state(self, monkeypatch):
        from doggies.commands.shepherd.browser import GoogleMeetSession
        from doggies.domain.shepherd.ports import AudioSourceUnavailable

        monkeypatch.delenv("GOOGLE_MEET_STORAGE_STATE_PATH", raising=False)
        joiner = GoogleMeetSession("https://meet.google.com/x")
        with pytest.raises(AudioSourceUnavailable, match="doggies connector setup"):
            joiner._require_signed_in()

    def test_gate_raises_when_file_missing(self, tmp_path):
        from doggies.commands.shepherd.browser import GoogleMeetSession
        from doggies.domain.shepherd.ports import AudioSourceUnavailable

        joiner = GoogleMeetSession("https://meet.google.com/x", storage_state=tmp_path / "nope.json")
        with pytest.raises(AudioSourceUnavailable):
            joiner._require_signed_in()

    def test_gate_passes_with_valid_storage_state(self, tmp_path):
        from doggies.commands.shepherd.browser import GoogleMeetSession

        state = tmp_path / "state.json"
        state.write_text("{}")
        joiner = GoogleMeetSession("https://meet.google.com/x", storage_state=state)
        joiner._require_signed_in()  # 例外を送出しない


# ---------------------------------------------------------------------------
# #1965 — Teams の表示名検証規則（英文字・数字・スペース・- ' . _ @ のみ）
# ---------------------------------------------------------------------------


class TestTeamsDisplayName:
    def test_default_display_name_satisfies_teams_rule(self):
        """既定の表示名は Teams の規則をそのまま満たす（正規化で変わらない）。 # [LOGIC]"""
        from doggies.commands.shepherd.browser import _DEFAULT_DISPLAY_NAME, teams_display_name

        assert _DEFAULT_DISPLAY_NAME == "Shepherd - Stellar AIz"
        assert teams_display_name(_DEFAULT_DISPLAY_NAME) == _DEFAULT_DISPLAY_NAME

    def test_legacy_default_is_sanitized(self):
        """旧既定 ``Shepherd (ステラアイズ)`` は括弧と日本語が落ちる（4 run 全滅の原因 #1965）。 # [LOGIC]"""
        from doggies.commands.shepherd.browser import teams_display_name

        assert teams_display_name("Shepherd (ステラアイズ)") == "Shepherd"

    def test_allowed_symbols_are_kept_and_whitespace_collapsed(self):
        """許可記号 - ' . _ @ は残し、連続空白は 1 つに畳む。 # [LOGIC]"""
        from doggies.commands.shepherd.browser import teams_display_name

        assert teams_display_name("  O'Brien-Jr._ v2 @ai  【bot】 ") == "O'Brien-Jr._ v2 @ai bot"

    def test_all_disallowed_falls_back_to_default(self):
        """全部落ちて空になったら既定名に戻す（空名で参加ボタンが disabled になるのを防ぐ）。 # [LOGIC]"""
        from doggies.commands.shepherd.browser import _DEFAULT_DISPLAY_NAME, teams_display_name

        assert teams_display_name("ステラアイズ（）") == _DEFAULT_DISPLAY_NAME

    def test_all_joiners_share_ascii_default(self):
        """Teams / Zoom / Google Meet の既定表示名がすべて規則を満たす ASCII 既定に揃う。 # [LOGIC]"""
        import inspect

        from doggies.commands.shepherd import browser as b

        for cls in (b.TeamsSession, b.ZoomSession, b.GoogleMeetSession):
            assert inspect.signature(cls.__init__).parameters["display_name"].default == b._DEFAULT_DISPLAY_NAME, cls


# ---------------------------------------------------------------------------
# #2231 — TeamsSession._join_page の click 前区間が evidence / phase / race を残す
#
# 2026-08〜09 の 4 run が「race 後の name_input 待ちの PWTimeout」で全滅しながら、
# screenshot も DOM も最終 URL も race の勝者も RunLog に残らず、reason="unknown" /
# phase=null に丸められていた。以下はその 4 点が残ることの回帰テスト。
# ---------------------------------------------------------------------------


class _FakeTeamsLocator:
    """Teams の prejoin 操作に必要な Locator メソッドだけを持つモック。"""

    def __init__(self, wait_for: AsyncMock) -> None:
        self.wait_for = wait_for
        self.click = AsyncMock()
        self.fill = AsyncMock()
        self.evaluate = AsyncMock(return_value=False)
        self.element_handle = AsyncMock(return_value=object())


class _FakeTeamsPage:
    """selector → wait_for を差し替えられる page モック（未登録 selector は即 PWTimeout）。

    locator は selector ごとにキャッシュするので、テストから ``.click`` の呼ばれ方を
    assert できる。
    """

    def __init__(self, waits: dict[str, AsyncMock], *, url: str) -> None:
        self.url = url
        self._waits = waits
        self._locators: dict[str, _FakeTeamsLocator] = {}
        self.goto = AsyncMock()
        self.screenshot = AsyncMock()
        self.content = AsyncMock(return_value="<html>teams launcher</html>")
        self.evaluate = AsyncMock(return_value={})

    def locator(self, selector: str):
        loc = self._locators.get(selector)
        if loc is None:
            wait = self._waits.get(selector)
            if wait is None:

                async def _never(**kwargs):
                    raise PWTimeout(f"never visible: {selector[:40]}")

                wait = AsyncMock(side_effect=_never)
            loc = _FakeTeamsLocator(wait)
            self._locators[selector] = loc
        wrapper = MagicMock()
        wrapper.first = loc
        return wrapper


async def _slow_timeout(**kwargs):
    """race の敗者役。勝者が先に決まるよう一拍置いてから PWTimeout。"""
    import asyncio

    await asyncio.sleep(0.01)
    raise PWTimeout("timed out")


async def _immediate(**kwargs):
    """race の勝者役。即 visible。"""


def _teams_page(
    *,
    winner: str | None,
    name_input_visible: bool,
    url: str,
    direct_prejoin_visible: bool = True,
) -> _FakeTeamsPage:
    """Teams の prejoin 到達を fake page で再現する。

    名前欄の wait は経路によって最大 3 回来るので、実物と同じ条件で出し分ける (#2230):

    - 直行 URL の待ち（``timeout=_TEAMS_DIRECT_PREJOIN_TIMEOUT_MS``）→ ``direct_prejoin_visible``
    - launcher 経路の race → ``winner`` が ``continue_browser`` なら続行 click まで出ない
    - 続行 click 後の待ち → ``name_input_visible``
    """
    from doggies.commands.shepherd.browser import _TEAMS_DIRECT_PREJOIN_TIMEOUT_MS
    from doggies.commands.shepherd.join_lifecycle import (
        _TEAMS_JOINED_MARKERS,
        _TEAMS_PREJOIN_MARKERS,
    )

    continue_sel = _TEAMS_PREJOIN_MARKERS["continue_browser"]
    waits: dict[str, AsyncMock] = {
        continue_sel: AsyncMock(side_effect=_immediate if winner == "continue_browser" else _slow_timeout)
    }
    page: _FakeTeamsPage

    async def _name_input_wait(**kwargs):
        if kwargs.get("timeout") == _TEAMS_DIRECT_PREJOIN_TIMEOUT_MS:
            if direct_prejoin_visible and name_input_visible:
                return
            raise PWTimeout("direct light-meetings: prejoin absent")
        # launcher 経路。続行ボタンが勝つ想定のときは、click されるまで名前欄を出さない。
        if winner == "continue_browser" and page.locator(continue_sel).first.click.await_count == 0:
            await _slow_timeout(**kwargs)
        await (_immediate if name_input_visible else _slow_timeout)(**kwargs)

    waits[_TEAMS_PREJOIN_MARKERS["name_input"]] = AsyncMock(side_effect=_name_input_wait)
    if name_input_visible:
        waits['[data-tid="prejoin-join-button"], button:has-text("今すぐ参加"), button:has-text("Join now")'] = (
            AsyncMock(side_effect=_immediate)
        )
        waits[_TEAMS_JOINED_MARKERS["toolbar"]] = AsyncMock(side_effect=_immediate)
    page = _FakeTeamsPage(waits, url=url)
    return page


def _events(runlog) -> list[dict]:
    import json

    return [json.loads(line) for line in runlog.events_path.read_text().splitlines() if line.strip()]


def _event(runlog, name: str) -> dict:
    hits = [e for e in _events(runlog) if e.get("event") == name]
    assert len(hits) == 1, f"{name} は 1 件であるべき: {[e.get('event') for e in _events(runlog)]}"
    return hits[0]


async def test_join_page_pre_click_timeout_leaves_evidence_and_phase(tmp_path):
    """race 後に名前欄が出ない → JoinFailed(pre_click) + evidence + url が残る。 # [LOGIC] AC-1"""
    from doggies.domain.shepherd.ports import JoinFailed
    from doggies.services.runlog import RunLog

    stall_url = (
        "https://teams.microsoft.com/dl/launcher/launcher.html?launchAgent=join_launcher_web&lightExperience=true"
    )
    page = _teams_page(winner="continue_browser", name_input_visible=False, url=stall_url, direct_prejoin_visible=False)

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        with pytest.raises(JoinFailed) as exc_info:
            await TeamsSession("https://teams.microsoft.com/meet/1?p=x")._join_page(page)
        failed = _event(runlog, "join_failed")
        evidence_dir = runlog.dir

    exc = exc_info.value
    assert exc.phase == "pre_click", "click 前の失敗は冪等 ＝ retry 可のまま分類される"
    assert exc.reason == "unknown"
    assert exc.detail.startswith("TimeoutError:"), exc.detail

    payload = failed["payload"]
    assert payload["phase"] == "pre_click"
    assert payload["reason"] == "unknown"
    assert payload["detail"].startswith("TimeoutError:")
    assert payload["url"] == stall_url, "止まった段（launcher 2 段目）が URL で読める"
    assert payload["evidence"].endswith(".png") and "teams-pre-click-failure" in payload["evidence"]
    # screenshot は Playwright 側がファイルを書く（モックなので実体は出ない）。撮影要求と
    # DOM ダンプの実ファイルの両方が残ることを見る。
    page.screenshot.assert_awaited_once_with(path=payload["evidence"])
    assert len(list(evidence_dir.glob("teams-pre-click-failure-*.html"))) == 1


def test_pre_click_join_failed_classifies_as_pre_click_not_null():
    """#2231 の JoinFailed は audio_source_not_ready.phase を null でなく pre_click にする。 # [LOGIC] AC-1"""
    import asyncio
    from unittest.mock import MagicMock as _MagicMock

    from doggies.domain.shepherd.ports import JoinFailed
    from doggies.domain.shepherd.session import _classify_capture_failure

    task = _MagicMock(spec=asyncio.Task)
    task.exception.return_value = JoinFailed("unknown", "TimeoutError: boom", phase="pre_click")

    assert _classify_capture_failure(task, timed_out=False) == ("unknown", "TimeoutError: boom", "pre_click")


async def test_join_page_emits_prejoin_race_winner(tmp_path):
    """race の勝者 / 経過時間 / URL が prejoin_race_resolved として残る。 # [LOGIC] AC-2"""
    from doggies.domain.shepherd.ports import JoinFailed
    from doggies.services.runlog import RunLog

    url = "https://teams.microsoft.com/dl/launcher/launcher.html?type=meet&directDl=true"
    page = _teams_page(winner="continue_browser", name_input_visible=False, url=url, direct_prejoin_visible=False)

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        with pytest.raises(JoinFailed):
            await TeamsSession("https://teams.microsoft.com/meet/1?p=x")._join_page(page)
        race = _event(runlog, "prejoin_race_resolved")

    assert race["payload"]["winner"] == "continue_browser"
    assert race["payload"]["url"] == url
    assert isinstance(race["payload"]["elapsed_ms"], int)
    assert race["payload"]["platform"] == "teams"


async def test_join_page_race_without_winner_keeps_fail_prejoin(tmp_path):
    """勝者なしは従来の fail_prejoin 経路のまま（winner=null も記録する）。 # [LOGIC] AC-2"""
    from doggies.domain.shepherd.ports import JoinFailed
    from doggies.services.runlog import RunLog

    page = _teams_page(
        winner=None,
        name_input_visible=False,
        url="https://teams.microsoft.com/v2/?meetingjoin=true",
        direct_prejoin_visible=False,
    )

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        with pytest.raises(JoinFailed) as exc_info:
            await TeamsSession("https://teams.microsoft.com/meet/1?p=x")._join_page(page)
        race = _event(runlog, "prejoin_race_resolved")
        failed = _event(runlog, "join_failed")
        evidence_dir = runlog.dir

    assert race["payload"]["winner"] is None
    assert exc_info.value.detail == "prejoin markers absent", "fail_prejoin の分類は変えない"
    assert failed["payload"]["phase"] == "pre_click"
    assert len(list(evidence_dir.glob("teams-prejoin-failure-*.html"))) == 1


async def test_join_page_success_path_unchanged(tmp_path, monkeypatch):
    """名前欄が出る成功経路は join_phase(prejoin) → bot_joined のまま回帰しない。 # [LOGIC] AC-3"""
    from doggies.services.runlog import RunLog

    page = _teams_page(
        winner=None,
        name_input_visible=True,
        url="https://teams.microsoft.com/light-meetings/launch?x=1",
        direct_prejoin_visible=False,
    )
    monkeypatch.setattr(TeamsSession, "_send_chat", AsyncMock())
    joined: list[bool] = []

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        await TeamsSession("https://teams.microsoft.com/meet/1?p=x")._join_page(
            page, on_joined=lambda: joined.append(True)
        )
        names = [e.get("event") for e in _events(runlog)]
        prejoin = [e for e in _events(runlog) if e.get("event") == "join_phase" and e["payload"]["phase"] == "prejoin"]

    assert joined == [True]
    assert prejoin, "prejoin の join_phase は従来どおり出る"
    assert "bot_joined" in names
    assert "join_failed" not in names


# ---------------------------------------------------------------------------
# #2230 — light-meetings 直行で Teams launcher の 3 段 redirect を飛ばす
#
# `/meet/<code>?p=<passcode>` の匿名 join は launcher → v2 → launcher(2 段目) →
# light-meetings の redirect を経て prejoin に着くが、2026-08 以降その途中で 30 秒
# navigation が止まる間欠障害を 5 attempt 踏んでいる。最終到達点を自分で組み立てる。
# ---------------------------------------------------------------------------

_MEET_URL = "https://teams.microsoft.com/meet/123456789012345?p=TESTPASSCODE"


class TestToLightMeetingsUrl:
    def test_meet_url_builds_direct_launch_url(self):
        """/meet/<code>?p=<p> → light-meetings/launch?… を組み立てる。 # [LOGIC] AC-1"""
        import base64
        import json
        from urllib.parse import parse_qs, urlsplit

        built = TeamsSession._to_light_meetings_url(_MEET_URL)

        assert built is not None
        parts = urlsplit(built)
        assert parts.netloc == "teams.microsoft.com"
        assert parts.path == "/light-meetings/launch"
        q = parse_qs(parts.query)
        assert q["p"] == ["TESTPASSCODE"]
        assert q["anon"] == ["true"]
        assert q["lightExperience"] == ["true"]
        assert q["agent"] == ["web"]
        assert q["launchAgent"] == ["join_launcher_web"]
        coords = json.loads(base64.b64decode(q["coords"][0]))
        assert coords == {
            "meetingUrl": _MEET_URL,
            "meetingCode": "123456789012345",
            "passcode": "TESTPASSCODE",
        }

    def test_correlation_and_deeplink_ids_are_fresh_uuids(self):
        """correlationId / deeplinkId は uuid4 を都度生成する。 # [LOGIC] AC-1"""
        import uuid
        from urllib.parse import parse_qs, urlsplit

        first = parse_qs(urlsplit(TeamsSession._to_light_meetings_url(_MEET_URL) or "").query)
        second = parse_qs(urlsplit(TeamsSession._to_light_meetings_url(_MEET_URL) or "").query)

        for key in ("correlationId", "deeplinkId"):
            assert uuid.UUID(first[key][0]).version == 4
            assert first[key] != second[key], f"{key} は run ごとに変わる"

    @pytest.mark.parametrize(
        "url",
        [
            "https://teams.microsoft.com/l/meetup-join/19%3ameeting_abc%40thread.v2/0?context=%7B%7D",
            "https://teams.live.com/meet/123456789012345?p=TESTPASSCODE",
            "https://teams.microsoft.com/meet/123456789012345",  # passcode 無し
            "https://teams.microsoft.com/v2/?meetingjoin=true",
        ],
    )
    def test_unsupported_forms_return_none(self, url):
        """coords の形が未確認な URL 形式は None（従来の launcher 経路に委ねる）。 # [LOGIC] AC-1"""
        assert TeamsSession._to_light_meetings_url(url) is None


async def test_join_page_direct_url_skips_race_and_continue_click(tmp_path, monkeypatch):
    """直行 URL で名前欄が出たら race も続行 click もせず prejoin へ進む。 # [LOGIC] AC-2"""
    from doggies.commands.shepherd import browser as b
    from doggies.commands.shepherd.join_lifecycle import _TEAMS_PREJOIN_MARKERS
    from doggies.services.runlog import RunLog

    page = _teams_page(winner=None, name_input_visible=True, url="https://teams.microsoft.com/light-meetings/launch")
    monkeypatch.setattr(TeamsSession, "_send_chat", AsyncMock())
    raced: list[object] = []
    monkeypatch.setattr(b, "_race_markers", AsyncMock(side_effect=lambda *a, **k: raced.append(a)))
    joined: list[bool] = []

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        await TeamsSession(_MEET_URL)._join_page(page, on_joined=lambda: joined.append(True))
        direct = _event(runlog, "join_direct_url")
        names = [e.get("event") for e in _events(runlog)]

    assert raced == [], "直行で名前欄が出たら _race_markers は呼ばれない"
    assert page.goto.await_count == 1, "元 URL への goto は起きない"
    goto_url = page.goto.await_args_list[0].args[0]
    assert goto_url.startswith("https://teams.microsoft.com/light-meetings/launch?")
    assert page.locator(_TEAMS_PREJOIN_MARKERS["continue_browser"]).first.click.await_count == 0
    assert direct["payload"]["reason"] == "prejoin_visible"
    # RunLog に載る url は passcode（p= / coords=）を redact 済み (#2237)。
    from doggies.commands.shepherd.join_lifecycle import redact_meeting_url

    assert direct["payload"]["url"] == redact_meeting_url(goto_url)
    assert "p=<redacted>" in direct["payload"]["url"] and "coords=<redacted>" in direct["payload"]["url"]
    assert "prejoin_race_resolved" not in names
    assert "bot_joined" in names and joined == [True]


async def test_join_page_falls_back_to_launcher_when_direct_prejoin_absent(tmp_path, monkeypatch):
    """直行で名前欄が出なければ元 URL → race → 続行 click の従来経路へ落ちる。 # [LOGIC] AC-3"""
    from doggies.commands.shepherd.join_lifecycle import _TEAMS_PREJOIN_MARKERS
    from doggies.services.runlog import RunLog

    page = _teams_page(
        winner="continue_browser",
        name_input_visible=True,
        url="https://teams.microsoft.com/dl/launcher/launcher.html?type=meet",
        direct_prejoin_visible=False,
    )
    monkeypatch.setattr(TeamsSession, "_send_chat", AsyncMock())

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        await TeamsSession(_MEET_URL)._join_page(page)
        direct = _event(runlog, "join_direct_url")
        race = _event(runlog, "prejoin_race_resolved")
        names = [e.get("event") for e in _events(runlog)]

    assert direct["payload"]["reason"] == "fallback_prejoin_absent"
    assert direct["payload"]["url"].startswith("https://teams.microsoft.com/light-meetings/launch?")
    goto_urls = [c.args[0] for c in page.goto.await_args_list]
    assert len(goto_urls) == 2 and goto_urls[1] == _MEET_URL, "2 回目は元の招待 URL"
    assert race["payload"]["winner"] == "continue_browser"
    assert page.locator(_TEAMS_PREJOIN_MARKERS["continue_browser"]).first.click.await_count == 1
    assert "bot_joined" in names


async def test_join_page_unsupported_url_records_fallback_reason(tmp_path, monkeypatch):
    """直行 URL を組み立てられない招待 URL は理由付きで launcher 経路に落ちる。 # [LOGIC] AC-3"""
    from doggies.services.runlog import RunLog

    meetup_join = "https://teams.microsoft.com/l/meetup-join/19%3ameeting_abc%40thread.v2/0?context=%7B%7D"
    page = _teams_page(
        winner="continue_browser",
        name_input_visible=True,
        url="https://teams.microsoft.com/dl/launcher/launcher.html?type=meet",
    )
    monkeypatch.setattr(TeamsSession, "_send_chat", AsyncMock())

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        await TeamsSession(meetup_join)._join_page(page)
        direct = _event(runlog, "join_direct_url")

    assert direct["payload"]["reason"] == "fallback_unsupported_url"
    assert direct["payload"]["url"] is None
    assert page.goto.await_count == 1 and page.goto.await_args_list[0].args[0] == meetup_join


def test_join_budget_covers_direct_plus_launcher_prejoin():
    """prejoin 予算 = 直行 10s + launcher race 30s を JOINER_JOIN_BUDGET_S が織り込む。 # [LOGIC] AC-5"""
    from doggies.commands.shepherd.browser import _TEAMS_DIRECT_PREJOIN_TIMEOUT_MS
    from doggies.commands.shepherd.join_lifecycle import (
        _POSTCLICK_RACE_CEILING_MS,
        _PREJOIN_RACE_CEILING_MS,
        JOINER_JOIN_BUDGET_S,
    )
    from doggies.domain.shepherd import session as session_mod

    worst_case_s = (_TEAMS_DIRECT_PREJOIN_TIMEOUT_MS + _PREJOIN_RACE_CEILING_MS + _POSTCLICK_RACE_CEILING_MS) / 1_000
    assert JOINER_JOIN_BUDGET_S >= worst_case_s
    assert session_mod._JOIN_CONFIRM_TIMEOUT_S > JOINER_JOIN_BUDGET_S, "net > budget (#689 A4)"


# ---------------------------------------------------------------------------
# #2236 — ZoomSession / GoogleMeetSession の click 前区間にも #2231/#2233（Teams）と
# 同じ evidence / phase / race 観測点を展開する
# ---------------------------------------------------------------------------


_ZOOM_URL = "https://zoom.us/j/123456789?pwd=SECRET"
_GOOGLE_MEET_URL = "https://meet.google.com/abc-defg-hij"


def _zoom_page(*, join_btn_visible: bool, url: str) -> _FakeTeamsPage:
    """Zoom の prejoin race を fake page で再現する（``_FakeTeamsPage`` を再利用。#2236）。

    race は常に ``name_input`` を勝たせる（``join_browser`` 勝ちの経路はこの PR が対象と
    する click 前の bare 例外 / race 観測点のテストでは使わないため、winner は固定値にして
    ダミー分岐を作らない）。
    """
    from doggies.commands.shepherd.join_lifecycle import _ZOOM_JOINED_MARKERS, _ZOOM_PREJOIN_MARKERS

    waits: dict[str, AsyncMock] = {
        _ZOOM_PREJOIN_MARKERS["join_browser"]: AsyncMock(side_effect=_slow_timeout),
        _ZOOM_PREJOIN_MARKERS["name_input"]: AsyncMock(side_effect=_immediate),
    }
    join_btn_sel = 'button#joinBtn, button:has-text("参加"), button:has-text("Join")'
    if join_btn_visible:
        waits[join_btn_sel] = AsyncMock(side_effect=_immediate)
        waits[_ZOOM_JOINED_MARKERS["mic"]] = AsyncMock(side_effect=_immediate)
    return _FakeTeamsPage(waits, url=url)


def _google_meet_page(*, url: str) -> _FakeTeamsPage:
    """Google Meet の prejoin race を fake page で再現する（``_FakeTeamsPage`` を再利用。#2236）。

    join_button / toolbar は常に visible にする（このテストの対象は「race に勝ってから」の
    経路であり、marker 不在の fail_prejoin 経路は本 PR が変えていない既存挙動）。
    """
    from doggies.commands.shepherd.join_lifecycle import _GOOGLE_MEET_JOINED_MARKERS, _GOOGLE_MEET_PREJOIN_MARKERS

    waits: dict[str, AsyncMock] = {
        _GOOGLE_MEET_PREJOIN_MARKERS["join_button"]: AsyncMock(side_effect=_immediate),
        _GOOGLE_MEET_JOINED_MARKERS["toolbar"]: AsyncMock(side_effect=_immediate),
    }
    return _FakeTeamsPage(waits, url=url)


async def test_zoom_join_page_splits_pre_click_and_post_click(monkeypatch):
    """_join_page は _prejoin_and_click（try で包む）と _post_click（try の外）に分かれる。 # [LOGIC] AC-1"""
    prejoin = AsyncMock()
    post_click = AsyncMock(side_effect=RuntimeError("post-click boom"))
    monkeypatch.setattr(ZoomSession, "_prejoin_and_click", prejoin)
    monkeypatch.setattr(ZoomSession, "_post_click", post_click)
    page = MagicMock()
    cb = lambda: None  # noqa: E731

    with pytest.raises(RuntimeError, match="post-click boom"):
        await ZoomSession(_ZOOM_URL)._join_page(page, on_joined=cb)

    prejoin.assert_awaited_once_with(page)
    post_click.assert_awaited_once_with(page, cb)


async def test_google_meet_join_page_splits_pre_click_and_post_click(monkeypatch):
    """同上。Google Meet でも post_click の bare 例外は pre_click 変換を受けず素通しする。 # [LOGIC] AC-1"""
    prejoin = AsyncMock()
    post_click = AsyncMock(side_effect=RuntimeError("post-click boom"))
    monkeypatch.setattr(GoogleMeetSession, "_prejoin_and_click", prejoin)
    monkeypatch.setattr(GoogleMeetSession, "_post_click", post_click)
    page = MagicMock()
    cb = lambda: None  # noqa: E731

    with pytest.raises(RuntimeError, match="post-click boom"):
        await GoogleMeetSession(_GOOGLE_MEET_URL)._join_page(page, on_joined=cb)

    prejoin.assert_awaited_once_with(page)
    post_click.assert_awaited_once_with(page, cb)


async def test_teams_join_page_propagates_audio_source_unavailable(monkeypatch):
    """Teams も AudioSourceUnavailable は pre_click 変換を経ずに素通しする

    (#2236 で Google Meet と揃える。Teams に現状この経路は無いが storage_state 導入時の
    保険)。 # [LOGIC] AC-1
    """
    from doggies.domain.shepherd.ports import AudioSourceUnavailable

    monkeypatch.setattr(TeamsSession, "_prejoin_and_click", AsyncMock(side_effect=AudioSourceUnavailable("boom")))

    with pytest.raises(AudioSourceUnavailable):
        await TeamsSession("https://teams.microsoft.com/meet/1?p=x")._join_page(MagicMock())


async def test_zoom_join_page_pre_click_timeout_leaves_evidence_and_phase(tmp_path):
    """race 後に Join click ボタンが出ない → JoinFailed(pre_click) + evidence + url + race が残る。

    # [LOGIC] AC-2
    """
    from doggies.domain.shepherd.ports import JoinFailed
    from doggies.services.runlog import RunLog

    url = "https://app.zoom.us/wc/123456789/join?pwd=SECRET"
    page = _zoom_page(join_btn_visible=False, url=url)

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        with pytest.raises(JoinFailed) as exc_info:
            await ZoomSession(_ZOOM_URL)._join_page(page)
        failed = _event(runlog, "join_failed")
        race = _event(runlog, "prejoin_race_resolved")
        evidence_dir = runlog.dir

    exc = exc_info.value
    assert exc.phase == "pre_click", "click 前の失敗は冪等 ＝ retry 可のまま分類される"
    assert exc.reason == "unknown"
    assert exc.detail.startswith("TimeoutError:")

    payload = failed["payload"]
    assert payload["phase"] == "pre_click"
    assert payload["platform"] == "zoom"
    # RunLog に載る url は pwd= を redact 済み (#2237)。
    assert payload["url"] == "https://app.zoom.us/wc/123456789/join?pwd=<redacted>"
    assert payload["evidence"].endswith(".png") and "zoom-pre-click-failure" in payload["evidence"]
    assert len(list(evidence_dir.glob("zoom-pre-click-failure-*.html"))) == 1

    assert race["payload"]["winner"] == "name_input"
    assert race["payload"]["platform"] == "zoom"
    assert isinstance(race["payload"]["elapsed_ms"], int)


async def test_zoom_join_page_success_path_calls_post_click_and_emits_race(tmp_path, monkeypatch):
    """成功経路（race 決着 → post_click 呼び出し）は回帰しない。prejoin_race_resolved も残る。

    # [LOGIC] AC-4
    """
    from doggies.services.runlog import RunLog

    url = "https://app.zoom.us/wc/123456789/join?pwd=SECRET"
    page = _zoom_page(join_btn_visible=True, url=url)
    post_click = AsyncMock()
    monkeypatch.setattr(ZoomSession, "_post_click", post_click)
    cb = lambda: None  # noqa: E731

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        await ZoomSession(_ZOOM_URL)._join_page(page, on_joined=cb)
        race = _event(runlog, "prejoin_race_resolved")
        names = [e.get("event") for e in _events(runlog)]

    post_click.assert_awaited_once_with(page, cb)
    assert "join_failed" not in names
    assert race["payload"]["winner"] == "name_input"
    assert race["payload"]["platform"] == "zoom"


async def test_google_meet_join_page_pre_click_bare_exception_leaves_evidence_and_phase(tmp_path):
    """click 前区間の bare 例外（navigation 失敗等）→ JoinFailed(pre_click) + evidence + url。

    # [LOGIC] AC-3
    """
    from doggies.commands.shepherd.browser import GoogleMeetSession
    from doggies.domain.shepherd.ports import JoinFailed
    from doggies.services.runlog import RunLog

    state = tmp_path / "state.json"
    state.write_text("{}")
    page = _google_meet_page(url=_GOOGLE_MEET_URL)
    page.goto = AsyncMock(side_effect=RuntimeError("navigation crashed"))
    joiner = GoogleMeetSession(_GOOGLE_MEET_URL, storage_state=state)

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        with pytest.raises(JoinFailed) as exc_info:
            await joiner._join_page(page)
        failed = _event(runlog, "join_failed")
        evidence_dir = runlog.dir

    exc = exc_info.value
    assert exc.phase == "pre_click"
    assert exc.reason == "unknown"
    assert exc.detail.startswith("RuntimeError:")

    payload = failed["payload"]
    assert payload["phase"] == "pre_click"
    assert payload["platform"] == "google_meet"
    assert payload["url"] == _GOOGLE_MEET_URL
    assert payload["evidence"].endswith(".png") and "google_meet-pre-click-failure" in payload["evidence"]
    assert len(list(evidence_dir.glob("google_meet-pre-click-failure-*.html"))) == 1


async def test_google_meet_join_page_propagates_audio_source_unavailable(tmp_path):
    """_require_signed_in の AudioSourceUnavailable は JoinFailed に化けず素通しする（grill 決定 #1）。

    # [LOGIC] AC-3
    """
    from doggies.commands.shepherd.browser import GoogleMeetSession
    from doggies.domain.shepherd.ports import AudioSourceUnavailable
    from doggies.services.runlog import RunLog

    joiner = GoogleMeetSession(_GOOGLE_MEET_URL, storage_state=tmp_path / "missing.json")

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        with pytest.raises(AudioSourceUnavailable):
            await joiner._join_page(MagicMock())
        # config ゲートは evidence 採取や join_failed emit を一切経由しない
        # （events.jsonl 自体が作られない）。pre_click 変換を経由していないことの確認。
        names = [e.get("event") for e in _events(runlog)] if runlog.events_path.exists() else []

    assert "join_failed" not in names, "config ゲートは pre_click 変換を経由しない"


async def test_google_meet_join_page_success_path_calls_post_click_and_emits_race(tmp_path, monkeypatch):
    """成功経路（race 決着 → post_click 呼び出し）は回帰しない。prejoin_race_resolved も残る。

    # [LOGIC] AC-4
    """
    from doggies.commands.shepherd.browser import GoogleMeetSession
    from doggies.services.runlog import RunLog

    state = tmp_path / "state.json"
    state.write_text("{}")
    page = _google_meet_page(url=_GOOGLE_MEET_URL)
    post_click = AsyncMock()
    monkeypatch.setattr(GoogleMeetSession, "_post_click", post_click)
    joiner = GoogleMeetSession(_GOOGLE_MEET_URL, storage_state=state)
    cb = lambda: None  # noqa: E731

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        await joiner._join_page(page, on_joined=cb)
        race = _event(runlog, "prejoin_race_resolved")
        names = [e.get("event") for e in _events(runlog)]

    post_click.assert_awaited_once_with(page, cb)
    assert "join_failed" not in names
    assert race["payload"]["winner"] == "join_button"
    assert race["payload"]["platform"] == "google_meet"


# ---------------------------------------------------------------------------
# 入室の同意の投稿（#3185）。会議中の助言を外しても、参加を知らせる投稿は会議チャットに残る。
# ---------------------------------------------------------------------------


def _patch_confirm_join(monkeypatch) -> AsyncMock:
    """参加確定のゲートを即成功にする（ブラウザの DOM を持たないため）。"""
    from doggies.commands.shepherd import browser

    confirm = AsyncMock()
    monkeypatch.setattr(browser, "confirm_join", confirm)
    return confirm


async def test_teams_join_posts_consent_message_to_meeting_chat(monkeypatch):
    """Teams: 参加が確定したら、同意の文を会議チャットへ 1 回投稿する。 # [LOGIC]"""
    from doggies.commands.shepherd.browser import _CONSENT_MESSAGE

    _patch_confirm_join(monkeypatch)
    send = AsyncMock()
    monkeypatch.setattr(TeamsSession, "_send_chat", send)
    page = _FakeTeamsPage({}, url=_MEET_URL)  # 音声ダイアログは出ない（PWTimeout で読み飛ばす）

    await TeamsSession(_MEET_URL)._post_click(page, None)

    send.assert_awaited_once_with(page, _CONSENT_MESSAGE)


async def test_zoom_post_click_posts_consent_message(monkeypatch):
    """Zoom: 参加確定とミュートの後に、同意の文を会議チャットへ 1 回投稿する。 # [LOGIC]"""
    from doggies.commands.shepherd.browser import _CONSENT_MESSAGE

    _patch_confirm_join(monkeypatch)
    frame = object()
    monkeypatch.setattr(ZoomSession, "_controls_frame", AsyncMock(return_value=frame))
    monkeypatch.setattr(ZoomSession, "_mute_mic", AsyncMock())
    send = AsyncMock()
    monkeypatch.setattr(ZoomSession, "_send_chat", send)
    page = MagicMock()

    await ZoomSession(_ZOOM_URL)._post_click(page, None)

    send.assert_awaited_once_with(page, frame, _CONSENT_MESSAGE)


async def test_google_meet_post_click_posts_consent_message(monkeypatch, tmp_path):
    """Google Meet: 参加が確定したら、同意の文を会議チャットへ 1 回投稿する。 # [LOGIC]"""
    from doggies.commands.shepherd.browser import _CONSENT_MESSAGE

    _patch_confirm_join(monkeypatch)
    send = AsyncMock()
    monkeypatch.setattr(GoogleMeetSession, "_send_chat", send)
    state = tmp_path / "state.json"
    state.write_text("{}")
    page = MagicMock()

    await GoogleMeetSession(_GOOGLE_MEET_URL, storage_state=state)._post_click(page, None)

    send.assert_awaited_once_with(page, _CONSENT_MESSAGE)


@pytest.mark.parametrize("provider", ["teams", "zoom", "google_meet"])
async def test_consent_post_failure_does_not_fail_the_join(monkeypatch, tmp_path, provider):
    """同意の投稿はベストエフォート: 送れなくても参加は続く（例外を外へ出さない）。 # [LOGIC]"""
    _patch_confirm_join(monkeypatch)
    boom = AsyncMock(side_effect=RuntimeError("chat composer not found"))
    if provider == "teams":
        monkeypatch.setattr(TeamsSession, "_send_chat", boom)
        joiner, page = TeamsSession(_MEET_URL), _FakeTeamsPage({}, url=_MEET_URL)
    elif provider == "zoom":
        monkeypatch.setattr(ZoomSession, "_controls_frame", AsyncMock(return_value=object()))
        monkeypatch.setattr(ZoomSession, "_mute_mic", AsyncMock())
        monkeypatch.setattr(ZoomSession, "_send_chat", boom)
        joiner, page = ZoomSession(_ZOOM_URL), MagicMock()
    else:
        state = tmp_path / "state.json"
        state.write_text("{}")
        monkeypatch.setattr(GoogleMeetSession, "_send_chat", boom)
        joiner, page = GoogleMeetSession(_GOOGLE_MEET_URL, storage_state=state), MagicMock()

    await joiner._post_click(page, None)

    boom.assert_awaited_once()
    assert joiner._page is page  # 参加中として扱われ、以降の投稿（無音退出の予告など）も受け付ける
