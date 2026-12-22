"""join_lifecycle.py の回帰テスト群 (#689)。

検証する不変則:
- _race_markers: 最初に visible になった marker の key を返す（Promise.race 相当）。
- net > budget 不変則 (A4): session._JOIN_CONFIRM_TIMEOUT_S > JOINER_JOIN_BUDGET_S。
- emit_join_phase: RunLog に join_phase イベントが platform / phase / elapsed_ms 付きで記録される。
"""

from __future__ import annotations

from pathlib import Path

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

# playwright は browser extra でのみ入る任意依存。未インストール環境では skip。
PWTimeout = pytest.importorskip("playwright.async_api").TimeoutError

from doggies.commands.shepherd.join_lifecycle import (  # noqa: E402
    JOINER_JOIN_BUDGET_S,
    confirm_join,
    emit_join_phase,
    fail_prejoin,
    redact_meeting_url,
    save_dom_evidence,
    _race_markers,
)
from doggies.domain.shepherd import session as session_mod  # noqa: E402


# ---------------------------------------------------------------------------
# redact_meeting_url: 会議 URL から passcode 相当のクエリ値を落とす純関数 (#2237)
# ---------------------------------------------------------------------------


class TestRedactMeetingUrl:
    def test_teams_meet_url_redacts_p(self):
        """Teams の招待 URL ``/meet/<code>?p=<passcode>`` は ``p=`` の値だけ落ちる。 # [LOGIC] AC-1"""
        assert (
            redact_meeting_url("https://teams.microsoft.com/meet/123?p=SECRET")
            == "https://teams.microsoft.com/meet/123?p=<redacted>"
        )

    def test_teams_light_meetings_url_redacts_p_and_coords(self):
        """直行 URL は ``p=`` と ``coords=``（base64 JSON。招待 URL と passcode を丸ごと持つ
        #2230）の両方を落とす。``coords`` は decode / re-encode せず値ごと置換する。 # [LOGIC] AC-1"""
        url = "https://teams.microsoft.com/light-meetings/launch?p=SECRET&coords=eyJwYXNzY29kZSI6IlNFQ1JFVCJ9"
        assert (
            redact_meeting_url(url)
            == "https://teams.microsoft.com/light-meetings/launch?p=<redacted>&coords=<redacted>"
        )

    def test_pwd_query_is_redacted(self):
        """``pwd=`` でパスコードを運ぶ URL（対応外の URL を断るときにも記録に載る）は値だけ落ちる。 # [LOGIC] AC-1"""
        assert redact_meeting_url("https://example.com/j/123?pwd=SECRET") == "https://example.com/j/123?pwd=<redacted>"

    def test_google_meet_url_is_unchanged(self):
        """passcode 相当のクエリを持たない URL（Google Meet 等）は不変で返す。 # [LOGIC] AC-1"""
        url = "https://meet.google.com/abc-defg-hij"
        assert redact_meeting_url(url) == url

    def test_none_stays_none(self):
        """``None`` は ``None`` のまま返す（呼び元の分岐を増やさない）。 # [LOGIC] AC-1"""
        assert redact_meeting_url(None) is None

    def test_every_url_truncation_redacts_first(self):
        """会議 URL を切り詰めて表示する箇所は必ず redact を通す。 # [LOGIC] AC-5

        wire・TUI・`_listen` の 3 箇所が同じ不変則を持つ。1 箇所でも素の URL を切り詰めると
        「先頭 n 文字に passcode が収まる URL」で漏れる。将来 4 箇所目が増えても落ちるよう、
        行単位の機械検査にする（#2237 意思決定 7）。
        """
        import re

        pkg = Path(__file__).resolve().parents[2] / "src" / "doggies" / "commands" / "shepherd"
        # `<なにか>.url[:50]` / `config.join_url[:60]` のような「URL を切り詰める」式
        truncation = re.compile(r"(?<![\w.])(?:[\w.]*\b(?:join_url|url))\[:\d+\]")
        offenders: list[str] = []
        for path in sorted(pkg.glob("*.py")):
            for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if truncation.search(line) and "redact_meeting_url" not in line:
                    offenders.append(f"{path.name}:{lineno}: {line.strip()}")
        assert not offenders, "URL の切り詰めは redact_meeting_url を通してから行う:\n" + "\n".join(offenders)

    def test_other_query_params_are_preserved(self):
        """``p`` / ``pwd`` / ``coords`` 以外のクエリはそのまま残る（診断に要る情報は落とさない）。

        # [LOGIC] AC-1
        """
        url = "https://teams.microsoft.com/light-meetings/launch?p=SECRET&anon=true&lightExperience=true"
        assert redact_meeting_url(url) == (
            "https://teams.microsoft.com/light-meetings/launch?p=<redacted>&anon=true&lightExperience=true"
        )


# ---------------------------------------------------------------------------
# _FakePage: page.locator(sel).first.wait_for(state=, timeout=) を per-selector
# で制御できる最小モック。
# ---------------------------------------------------------------------------


class _FakePage:
    """per-selector wait_for を AsyncMock で制御できる最小 page モック。"""

    def __init__(self, selector_waits: dict[str, AsyncMock]) -> None:
        # selector → first.wait_for AsyncMock の対応表。
        self._selector_waits = selector_waits

    def locator(self, selector: str):
        am = self._selector_waits.get(selector)
        if am is None:
            # 未登録 selector は即 PWTimeout を返す
            am = AsyncMock(side_effect=PWTimeout("unknown selector"))
        wrapper = MagicMock()
        wrapper.first = MagicMock()
        wrapper.first.wait_for = am
        return wrapper


# ---------------------------------------------------------------------------
# _race_markers テスト群 (items 1a / 1b / 1c)
# ---------------------------------------------------------------------------


class TestRaceMarkers:
    async def test_quick_winner_beats_slow_loser(self):
        """一方が速く、他方が遅く timeout する → 速い方の key を返す。 # [LOGIC]"""

        # wait_for は state= / timeout= を kwargs で受けるため **kwargs で受け取る。
        async def _fast(**kwargs):
            await asyncio.sleep(0)

        async def _slow(**kwargs):
            await asyncio.sleep(0.02)
            raise PWTimeout("slow timeout")

        page = _FakePage(
            {
                "sel_fast": AsyncMock(side_effect=_fast),
                "sel_slow": AsyncMock(side_effect=_slow),
            }
        )

        result = await _race_markers(
            page,
            {"fast": "sel_fast", "slow": "sel_slow"},
            timeout_ms=5000,
        )
        assert result == "fast"

    async def test_all_timeout_returns_none(self):
        """全 marker が PWTimeout → None を返す。 # [LOGIC]"""

        async def _timeout(**kwargs):
            raise PWTimeout("always times out")

        page = _FakePage(
            {
                "sel_a": AsyncMock(side_effect=_timeout),
                "sel_b": AsyncMock(side_effect=_timeout),
            }
        )

        result = await _race_markers(
            page,
            {"a": "sel_a", "b": "sel_b"},
            timeout_ms=100,
        )
        assert result is None

    async def test_losing_tasks_are_cancelled_no_pending_warning(self):
        """敗者 task はキャンセルされ、asyncio の "pending task" 警告が出ない。 # [LOGIC]

        slow_started フラグと cancelled_event で「起動されてキャンセルされた」を確認する。
        """
        slow_started = False
        cancelled_event = asyncio.Event()

        async def _fast(**kwargs):
            await asyncio.sleep(0)

        async def _slow_with_tracking(**kwargs):
            nonlocal slow_started
            slow_started = True
            try:
                await asyncio.sleep(10.0)  # winner が先に決まるはずなので長い sleep
            except asyncio.CancelledError:
                cancelled_event.set()
                raise

        page = _FakePage(
            {
                "sel_fast": AsyncMock(side_effect=_fast),
                "sel_slow": AsyncMock(side_effect=_slow_with_tracking),
            }
        )

        result = await _race_markers(
            page,
            {"fast": "sel_fast", "slow": "sel_slow"},
            timeout_ms=5000,
        )
        assert result == "fast"
        # slow task は起動され、キャンセルが到達している。
        assert slow_started
        assert cancelled_event.is_set()


# ---------------------------------------------------------------------------
# net > budget 不変則 (item 2)
# ---------------------------------------------------------------------------


def test_join_confirm_timeout_greater_than_budget():
    """session._JOIN_CONFIRM_TIMEOUT_S > join_lifecycle.JOINER_JOIN_BUDGET_S を固定。 # [LOGIC]

    joiner 内部予算 90s を session net 120s が上回る設計的不変則 (A4 回帰)。
    """
    assert session_mod._JOIN_CONFIRM_TIMEOUT_S > JOINER_JOIN_BUDGET_S


# ---------------------------------------------------------------------------
# emit_join_phase: RunLog への join_phase 記録 (item 7 前半)
# ---------------------------------------------------------------------------


def test_emit_join_phase_records_event(tmp_path):
    """emit_join_phase が RunLog の event_sync に join_phase イベントを記録する。 # [LOGIC]"""
    from doggies.services.runlog import RunLog

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        emit_join_phase("teams", "post_click", 1234)
        events_text = runlog.events_path.read_text(encoding="utf-8")

    assert '"join_phase"' in events_text
    assert '"platform": "teams"' in events_text
    assert '"phase": "post_click"' in events_text
    assert '"elapsed_ms": 1234' in events_text


# ---------------------------------------------------------------------------
# confirm_join: joined marker が勝った場合と負けた場合 (item 7 後半)
# ---------------------------------------------------------------------------


async def test_confirm_join_winner_calls_on_joined(tmp_path):
    """joined marker が勝った → bot_joined が記録され on_joined が呼ばれる。 # [LOGIC]"""
    from doggies.services.runlog import RunLog

    on_joined_called = []

    # joined marker がすぐ visible になる page
    page = _FakePage({"toolbar": AsyncMock(return_value=None)})
    page.screenshot = AsyncMock()

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        await confirm_join(
            page,
            provider="teams",
            joined_markers={"toolbar": "toolbar"},
            on_joined=lambda: on_joined_called.append(True),
            ceiling_ms=5000,
        )
        events_text = runlog.events_path.read_text(encoding="utf-8")

    assert on_joined_called, "on_joined は呼ばれるべき"
    assert '"bot_joined"' in events_text


async def test_confirm_join_no_winner_raises_join_failed(tmp_path):
    """全 marker が timeout → JoinFailed(phase='post_click') が raise される。 # [LOGIC]"""
    from doggies.domain.shepherd.ports import JoinFailed
    from doggies.services.runlog import RunLog

    on_joined_called = []

    async def _timeout():
        raise PWTimeout("never visible")

    page = _FakePage({"toolbar": AsyncMock(side_effect=_timeout)})
    page.screenshot = AsyncMock()
    page.content = AsyncMock(return_value="<html/>")

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        with pytest.raises(JoinFailed) as exc_info:
            await confirm_join(
                page,
                provider="teams",
                joined_markers={"toolbar": "toolbar"},
                on_joined=lambda: on_joined_called.append(True),
                ceiling_ms=100,
            )
        events_text = runlog.events_path.read_text(encoding="utf-8")

    assert exc_info.value.phase == "post_click"
    assert not on_joined_called, "on_joined は呼ばれてはならない"
    assert '"join_failed"' in events_text


# ---------------------------------------------------------------------------
# save_dom_evidence / save_join_evidence / fail_prejoin: png + DOM HTML (#882)
# ---------------------------------------------------------------------------


async def test_save_dom_evidence_writes_png_and_html(tmp_path):
    """screenshot を撮り、DOM HTML を実ファイルに書く（png+html）。 # [LOGIC]"""
    from doggies.services.runlog import RunLog

    page = MagicMock()
    page.screenshot = AsyncMock()
    page.content = AsyncMock(return_value="<html>snapshot</html>")

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        shot = await save_dom_evidence(page, prefix="teams-chat-failure")

    assert page.screenshot.await_count == 1
    assert page.screenshot.call_args.kwargs["path"].endswith(".png")
    assert "teams-chat-failure" in shot and shot.endswith(".png")
    html_files = list(runlog.dir.glob("teams-chat-failure-*.html"))
    assert len(html_files) == 1
    assert html_files[0].read_text() == "<html>snapshot</html>"


async def test_save_dom_evidence_returns_empty_without_runlog():
    """RunLog 文脈が無ければ何もせず空文字を返す（chat 診断の None 文脈耐性）。 # [LOGIC]"""
    page = MagicMock()
    page.screenshot = AsyncMock()
    page.content = AsyncMock(return_value="x")

    assert await save_dom_evidence(page, prefix="x") == ""
    assert page.screenshot.await_count == 0


async def test_save_dom_evidence_suppresses_screenshot_error(tmp_path):
    """screenshot が失敗しても例外を投げず、HTML は書ける。 # [LOGIC]"""
    from doggies.services.runlog import RunLog

    page = MagicMock()
    page.screenshot = AsyncMock(side_effect=RuntimeError("boom"))
    page.content = AsyncMock(return_value="<html>ok</html>")

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        shot = await save_dom_evidence(page, prefix="teams-chat-failure")  # 例外を投げない

    assert shot.endswith(".png")
    html_files = list(runlog.dir.glob("teams-chat-failure-*.html"))
    assert len(html_files) == 1 and html_files[0].read_text() == "<html>ok</html>"


async def test_save_join_evidence_keeps_join_naming(tmp_path):
    """save_dom_evidence で {provider}-join-failure 命名の png+html を残す（回帰）。 # [LOGIC]"""
    from doggies.services.runlog import RunLog

    page = MagicMock()
    page.screenshot = AsyncMock()
    page.content = AsyncMock(return_value="<html/>")

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        shot = await save_dom_evidence(page, prefix="teams-join-failure")

    assert "teams-join-failure" in shot and shot.endswith(".png")
    assert len(list(runlog.dir.glob("teams-join-failure-*.html"))) == 1


async def test_fail_prejoin_saves_evidence_and_returns_joinfailed(tmp_path):
    """fail_prejoin は evidence(png+html) を残し JoinFailed(pre_click) を返す。 # [LOGIC]"""
    from doggies.domain.shepherd.ports import JoinFailed
    from doggies.services.runlog import RunLog

    page = MagicMock()
    page.screenshot = AsyncMock()
    page.content = AsyncMock(return_value="<html/>")

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        exc = await fail_prejoin(page, provider="teams")

    assert isinstance(exc, JoinFailed)
    assert exc.phase == "pre_click" and exc.reason == "unknown"
    assert page.screenshot.await_count == 1
    assert len(list(runlog.dir.glob("teams-prejoin-failure-*.html"))) == 1


# ---------------------------------------------------------------------------
# #664 — confirm_join: terminal probe / lobby / 回帰
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("reason", ["declined", "removed", "ended", "meeting_not_found"])
async def test_confirm_join_terminal_reasons(tmp_path, reason):
    """joined 不在 + 各 terminal DOM → 対応 reason で JoinFailed(post_click)。 # [LOGIC] AC#2"""
    from doggies.domain.shepherd.ports import JoinFailed
    from doggies.services.runlog import RunLog

    async def _timeout(**kwargs):
        raise PWTimeout("never")

    async def _found(**kwargs):
        pass

    page = _FakePage(
        {
            "toolbar": AsyncMock(side_effect=_timeout),
            f"sel_{reason}": AsyncMock(side_effect=_found),
        }
    )
    page.screenshot = AsyncMock()
    page.content = AsyncMock(return_value="<html/>")

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
        with pytest.raises(JoinFailed) as exc_info:
            await confirm_join(
                page,
                provider="teams",
                joined_markers={"toolbar": "toolbar"},
                terminal_markers={reason: f"sel_{reason}"},
                on_joined=None,
                ceiling_ms=100,
            )

    assert exc_info.value.reason == reason
    assert exc_info.value.phase == "post_click"


async def test_confirm_join_lobby_then_admit(tmp_path):
    """lobby marker 先勝ち → admit（joined 出現）で on_joined が呼ばれる。 # [LOGIC] AC#3a"""
    from doggies.services.runlog import RunLog

    on_joined_called = []

    async def _timeout(**kwargs):
        raise PWTimeout("no toolbar yet")

    async def _lobby_visible(**kwargs):
        pass  # lobby がすぐ見える

    async def _toolbar_visible(**kwargs):
        pass  # admit 後に toolbar が見える

    # Phase 1 race: toolbar=timeout, lobby_waiting=visible → lobby wins
    # Phase 2 (admit race): toolbar=visible
    toolbar_call_count = [0]

    async def _toolbar_side_effect(**kwargs):
        toolbar_call_count[0] += 1
        if toolbar_call_count[0] == 1:
            raise PWTimeout("not yet in phase 1")
        # phase 2 で呼ばれたら即 OK

    page = _FakePage(
        {
            "toolbar": AsyncMock(side_effect=_toolbar_side_effect),
            "lobby_waiting": AsyncMock(side_effect=_lobby_visible),
        }
    )
    page.screenshot = AsyncMock()
    page.content = AsyncMock(return_value="<html/>")

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
        await confirm_join(
            page,
            provider="teams",
            joined_markers={"toolbar": "toolbar"},
            lobby_markers={"lobby_waiting": "lobby_waiting"},
            on_joined=lambda: on_joined_called.append(True),
            ceiling_ms=200,
        )

    assert on_joined_called, "admit 後に on_joined が呼ばれるべき"


async def test_confirm_join_lobby_ceiling_exceeded(tmp_path):
    """lobby 先勝ち + admit ceiling 超過 → JoinFailed(lobby_waiting, post_click)。 # [LOGIC] AC#3b"""
    from doggies.domain.shepherd.ports import JoinFailed
    from doggies.services.runlog import RunLog
    from doggies.commands.shepherd import join_lifecycle as lc_mod
    import unittest.mock

    async def _timeout(**kwargs):
        raise PWTimeout("never")

    async def _lobby_visible(**kwargs):
        pass

    page = _FakePage(
        {
            "toolbar": AsyncMock(side_effect=_timeout),
            "lobby_waiting": AsyncMock(side_effect=_lobby_visible),
        }
    )
    page.screenshot = AsyncMock()
    page.content = AsyncMock(return_value="<html/>")

    with unittest.mock.patch.object(lc_mod, "_LOBBY_ADMIT_CEILING_MS", 50):
        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
            with pytest.raises(JoinFailed) as exc_info:
                await confirm_join(
                    page,
                    provider="teams",
                    joined_markers={"toolbar": "toolbar"},
                    lobby_markers={"lobby_waiting": "lobby_waiting"},
                    on_joined=None,
                    ceiling_ms=200,
                )

    assert exc_info.value.reason == "lobby_waiting"
    assert exc_info.value.phase == "post_click"


async def test_confirm_join_unknown_when_no_terminal_match(tmp_path):
    """joined も terminal も出ない → unknown で JoinFailed(post_click)（回帰）。 # [LOGIC] AC#4"""
    from doggies.domain.shepherd.ports import JoinFailed
    from doggies.services.runlog import RunLog

    async def _timeout(**kwargs):
        raise PWTimeout("never")

    page = _FakePage(
        {
            "toolbar": AsyncMock(side_effect=_timeout),
            "sel_declined": AsyncMock(side_effect=_timeout),
        }
    )
    page.screenshot = AsyncMock()
    page.content = AsyncMock(return_value="<html/>")

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
        with pytest.raises(JoinFailed) as exc_info:
            await confirm_join(
                page,
                provider="teams",
                joined_markers={"toolbar": "toolbar"},
                terminal_markers={"declined": "sel_declined"},
                on_joined=None,
                ceiling_ms=100,
            )

    assert exc_info.value.reason == "unknown"
    assert exc_info.value.phase == "post_click"


# ---------------------------------------------------------------------------
# #664 — fail_prejoin: terminal_markers で pre_click blocking page を分類
# ---------------------------------------------------------------------------


async def test_fail_prejoin_classifies_blocking_page(tmp_path):
    """fail_prejoin + terminal_markers → blocking page を marker の key で分類する。 # [LOGIC] AC#1"""
    from doggies.domain.shepherd.ports import JoinFailed
    from doggies.services.runlog import RunLog

    async def _found(**kwargs):
        pass

    page = _FakePage({"sel_not_found": AsyncMock(side_effect=_found)})
    page.screenshot = AsyncMock()
    page.content = AsyncMock(return_value="<html>not found</html>")

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
        exc = await fail_prejoin(
            page,
            provider="google_meet",
            terminal_markers={"meeting_not_found": "sel_not_found"},
        )

    assert isinstance(exc, JoinFailed)
    assert exc.reason == "meeting_not_found"
    assert exc.phase == "pre_click"
    assert "blocking page" in exc.detail


async def test_fail_prejoin_unknown_when_no_terminal_match(tmp_path):
    """fail_prejoin + terminal_markers で何も hit しない → unknown（回帰）。 # [LOGIC]"""
    from doggies.services.runlog import RunLog

    async def _timeout(**kwargs):
        raise PWTimeout("never")

    page = _FakePage({"sel_signin": AsyncMock(side_effect=_timeout)})
    page.screenshot = AsyncMock()
    page.content = AsyncMock(return_value="<html/>")

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
        exc = await fail_prejoin(
            page,
            provider="teams",
            terminal_markers={"declined": "sel_signin"},
        )

    assert exc.reason == "unknown"
    assert exc.phase == "pre_click"


# ---------------------------------------------------------------------------
# #1965 — 参加ボタンが disabled のまま enable されない
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fail_join_button_disabled_saves_evidence_and_emits_join_failed(tmp_path):
    """disabled 打ち切りは evidence(png+html) と join_failed(reason=join_button_disabled) を残し、
    JoinFailed(pre_click) を返す（bare TimeoutError で unknown に丸めない #1965）。 # [LOGIC]"""
    import json

    from doggies.commands.shepherd.join_lifecycle import fail_join_button_disabled
    from doggies.domain.shepherd.ports import JoinFailed
    from doggies.services.runlog import RunLog

    page = MagicMock()
    page.screenshot = AsyncMock()
    page.content = AsyncMock(return_value="<html/>")
    detail = '{"alerts": ["名前に使用できるのは、英文字、数字、スペース、および次の記号のみです: - \' . _ @"]}'

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        exc = await fail_join_button_disabled(page, provider="teams", detail=detail)

    assert isinstance(exc, JoinFailed)
    assert exc.reason == "join_button_disabled" and exc.phase == "pre_click" and exc.detail == detail
    assert len(list(runlog.dir.glob("teams-prejoin-disabled-*.html"))) == 1
    events = [json.loads(line) for line in (runlog.dir / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    failed = [e for e in events if e["event"] == "join_failed"]
    assert len(failed) == 1
    assert failed[0]["payload"]["reason"] == "join_button_disabled"
    assert failed[0]["payload"]["detail"] == detail
    assert failed[0]["payload"]["evidence"].endswith(".png")


def test_every_join_failure_reason_has_join_message():
    """JoinFailureReason の全語彙に join 用文言がある（_capture_failure_message の KeyError 防止）。 # [LOGIC]"""
    from typing import get_args

    from doggies.domain.shepherd.ports import JoinFailureReason

    for reason in get_args(JoinFailureReason):
        assert reason in session_mod._JOIN_FAILURE_MESSAGES, reason
    assert "参加ボタン" in session_mod._JOIN_FAILURE_MESSAGES["join_button_disabled"]


async def test_lobby_decline_is_terminal_and_visible(tmp_path, monkeypatch):
    from doggies.commands.shepherd import join_lifecycle as lifecycle
    from doggies.commands.shepherd.browser import WebRTCBrowserCapture
    import io
    import json
    from doggies.commands.shepherd.event_handlers import emit_wire_event
    from doggies.domain.shepherd.ports import JoinFailed
    from doggies.services.runlog import RunLog

    events = []
    capture = WebRTCBrowserCapture("https://teams.microsoft.com/meet/1", on_progress=events.append)
    race = AsyncMock(side_effect=["lobby_waiting", "declined"])
    monkeypatch.setattr(lifecycle, "_race_markers", race)
    monkeypatch.setattr(lifecycle, "save_dom_evidence", AsyncMock(return_value=""))
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        with pytest.raises(JoinFailed) as caught:
            await confirm_join(
                None,
                provider="teams",
                joined_markers={"joined": "button"},
                lobby_markers={"lobby_waiting": "wait"},
                terminal_markers={"declined": "denied"},
                on_progress=capture._progress,
                on_joined=lambda: pytest.fail(),
            )
        log = runlog.events_path.read_text()
    assert caught.value.reason == "declined"
    assert "declined" in race.await_args_list[1].args[1]
    assert events[0].phase == "lobby"
    out = io.StringIO()
    emit_wire_event(events[0], out)
    assert "主催者" in json.loads(out.getvalue())["payload"]["message"]
    assert "join_progress" in log and "declined" in log


async def test_real_lobby_and_decline_markers(tmp_path):
    from playwright.async_api import async_playwright, Error
    from doggies.commands.shepherd import join_lifecycle as lifecycle
    from doggies.domain.shepherd.ports import JoinFailed
    from doggies.services.runlog import RunLog

    async with async_playwright() as pw:
        try:
            browser = await pw.chromium.launch()
        except Error as exc:
            if "Executable doesn't exist" in str(exc):
                pytest.skip("ローカル検証用の Chromium が未導入")
            raise
        page = await browser.new_page()
        await page.set_content("<p>ロビーにいます</p>")
        waiting = asyncio.Event()
        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test"):
            task = asyncio.create_task(
                confirm_join(
                    page,
                    provider="teams",
                    joined_markers=lifecycle._TEAMS_JOINED_MARKERS,
                    lobby_markers=lifecycle._TEAMS_LOBBY_MARKERS,
                    terminal_markers=lifecycle._TEAMS_TERMINAL_MARKERS,
                    on_joined=None,
                    on_progress=lambda _: waiting.set(),
                )
            )
            await asyncio.wait_for(waiting.wait(), 3)
            await page.set_content("<p>Your request to join was denied.</p>")
            with pytest.raises(JoinFailed) as caught:
                await asyncio.wait_for(task, 3)
            assert caught.value.reason == "declined"
        await browser.close()
