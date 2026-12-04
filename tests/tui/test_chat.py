"""Tests for tui/chat.py — ChatTUI のオフライン描画と ChatApp のキー操作（#2193）。

画面は犬を問わない共通の部品（#3424。旧 ``tui/husky/chat.py``）。ここでは Husky の呼び名と枠の題で確かめる。
"""

from __future__ import annotations

from rich.console import Console

from doggies.commands.conversation_screen import dispatch_wire
from doggies.commands.husky.interactive import HUSKY
from doggies.tui.chat import (
    BUSY_NOTICE,
    IDLE_INTERRUPT_NOTICE,
    ChatApp,
    ChatTUI,
    PromptInput,
)


def husky_tui(project_name: str) -> ChatTUI:
    return ChatTUI(project_name, assistant_name=HUSKY.assistant_name, title=HUSKY.title)


def _envelope(event: str, payload: dict, level: str = "info") -> dict:
    return {"ts": "2026-09-17T10:00:00.000", "level": level, "stage": None, "event": event, "payload": payload}


def render_sample_conversation(width: int = 100) -> Console:
    """AC-7 の合成会話を ChatTUI に流し、記録付き Console に描画して返す（証跡の SVG もこれを使う）。"""
    tui = husky_tui("acme-project")
    tui.add_user("市場規模の推移をまとめて")
    for record in (
        _envelope("chat_titled", {"run_id": "R1", "title": "市場規模の推移"}),
        _envelope(
            "preflight_warning",
            {"key": "k", "skill": "pptx", "impact": "資料化ツールが見つかりません。", "remedy": "husky setup を実行"},
            level="warning",
        ),
        _envelope("tool_activity", {"tool": "Read", "input_hint": "2_Data/INDEX.md"}),
        _envelope(
            "turn_completed",
            {"session_id": "S1", "text": "市場は年率 4% で拡大しています。", "continuation_ready": True},
        ),
    ):
        dispatch_wire(tui, record)
    tui.set_chat_key("S1")
    console = Console(record=True, width=width, force_terminal=True, color_system="truecolor")
    console.print(tui.render())
    return console


class TestOfflineRender:
    """AC-7: 合成イベントがタイトル・警告・tool 進捗・応答本文として描画される。"""

    def test_synthetic_events_render_into_svg(self):
        console = render_sample_conversation()
        text = console.export_text(clear=False)
        for expected in (
            "市場規模の推移",
            "資料化ツールが見つかりません。",
            "Read 2_Data/INDEX.md",
            "市場は年率 4% で拡大しています。",
        ):
            assert expected in text
        svg = console.export_svg(title="husky chat")
        assert svg.startswith("<svg")
        assert "Read" in svg and "INDEX.md" in svg

    def test_busy_status_shows_current_tool(self):
        tui = husky_tui("p")
        tui.set_busy(True)
        dispatch_wire(tui, _envelope("tool_activity", {"tool": "Bash", "input_hint": "ls"}))
        console = Console(record=True, width=80)
        console.print(tui.render_status())
        assert "実行中: Bash ls" in console.export_text()
        tui.set_busy(False)
        console = Console(record=True, width=80)
        console.print(tui.render_status())
        assert "実行中" not in console.export_text()

    def test_error_event_is_shown(self):
        tui = husky_tui("p")
        dispatch_wire(tui, _envelope("error", {"message": "backend exploded"}, level="error"))
        assert [(e.kind, e.text) for e in tui._entries] == [("error", "backend exploded")]


class _HostSpy:
    def __init__(self, tui: ChatTUI, *, hold_turn: bool = False) -> None:
        import asyncio

        self.tui = tui
        self.submitted: list[str] = []
        self.stops = 0
        self.exits: list[str] = []
        self.release = asyncio.Event()
        if not hold_turn:
            self.release.set()

    async def on_submit(self, text: str) -> None:
        self.submitted.append(text)
        self.tui.set_busy(True)
        await self.release.wait()
        self.tui.set_busy(False)

    def on_stop(self) -> None:
        self.stops += 1

    async def on_exit(self, via: str) -> None:
        self.exits.append(via)
        self.release.set()

    def app(self) -> ChatApp:
        return ChatApp(self.tui, on_submit=self.on_submit, on_stop=self.on_stop, on_exit=self.on_exit)


class TestMarkdownReply:
    def test_assistant_reply_is_rendered_as_markdown(self):
        tui = husky_tui("p")
        tui.add_user("**これは生のまま**")
        tui.add_reply(
            "# 見出し\n\n- **太字**の項目\n\n| 列A | 列B |\n|---|---|\n| 1 | 2 |\n\n```python\nprint('x')\n```"
        )
        console = Console(record=True, width=80)
        console.print(tui.render())
        text = console.export_text()
        # 応答側は記法が解釈され、記号が消える
        assert "見出し" in text and "# 見出し" not in text
        assert "太字の項目" in text
        assert "列A" in text and "|---|" not in text
        assert "print('x')" in text and "```" not in text
        # ユーザー入力は解釈しない（打ったとおりに見せる）
        assert "**これは生のまま**" in text


class TestChatApp:
    async def test_submit_sends_a_turn(self):
        spy = _HostSpy(husky_tui("p"))
        app = spy.app()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.press(*"hello")
            await pilot.press("enter")
            await pilot.pause()
        assert spy.submitted == ["hello"]

    async def test_busy_rejects_new_prompt_but_accepts_exit(self):
        tui = husky_tui("p")
        spy = _HostSpy(tui, hold_turn=True)
        app = spy.app()
        async with app.run_test(size=(100, 30)) as pilot:
            app.query_one("#prompt", PromptInput).text = "長い依頼"
            await pilot.press("enter")
            await pilot.pause()
            app.query_one("#prompt", PromptInput).text = "割り込み"
            await pilot.press("enter")
            await pilot.pause()
            assert BUSY_NOTICE in [e.text for e in tui._entries]
            app.query_one("#prompt", PromptInput).text = "/exit"
            await pilot.press("enter")
            await pilot.pause()
        assert spy.submitted == ["長い依頼"]
        assert spy.exits == ["exit_command"]

    async def test_ctrl_c_stops_only_while_busy(self):
        tui = husky_tui("p")
        spy = _HostSpy(tui, hold_turn=True)
        app = spy.app()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.press("ctrl+c")
            await pilot.pause()
            assert spy.stops == 0
            assert IDLE_INTERRUPT_NOTICE in [e.text for e in tui._entries]
            app.query_one("#prompt", PromptInput).text = "依頼"
            await pilot.press("enter")
            await pilot.pause()
            await pilot.press("ctrl+c")
            await pilot.pause()
            assert spy.stops == 1
            spy.release.set()

    async def test_ctrl_d_exits(self):
        spy = _HostSpy(husky_tui("p"))
        app = spy.app()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.press("ctrl+d")
            await pilot.pause()
        assert spy.exits == ["ctrl_d"]
        assert app.return_code == 0

    async def test_multiline_paste_is_sent_whole(self):
        """貼り付けた複数行は 1 行目だけにならず、改行を保ったまま 1 ターンで送られる。"""
        from textual import events

        spy = _HostSpy(husky_tui("p"))
        app = spy.app()
        async with app.run_test(size=(100, 30)) as pilot:
            # 端末の貼り付けは App に届き、フォーカス中の入力欄へ回される（widget へ直接投げると二重に届く）
            app.post_message(events.Paste("1行目\n2行目\n3行目"))
            await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()
        assert spy.submitted == ["1行目\n2行目\n3行目"]

    async def test_ctrl_j_inserts_newline_instead_of_sending(self):
        spy = _HostSpy(husky_tui("p"))
        app = spy.app()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.press(*"a")
            await pilot.press("ctrl+j")
            await pilot.press(*"b")
            await pilot.pause()
            assert spy.submitted == []
            await pilot.press("enter")
            await pilot.pause()
        assert spy.submitted == ["a\nb"]


async def test_mount_starts_chat_before_any_input():
    tui = husky_tui("p")
    spy = _HostSpy(tui)
    started = []

    async def start():
        started.append(True)

    app = ChatApp(tui, on_start=start, on_submit=spy.on_submit, on_stop=spy.on_stop, on_exit=spy.on_exit)
    async with app.run_test() as pilot:
        await pilot.pause()
        assert started == [True]
        assert spy.submitted == []


def test_starting_status_keeps_key_visible_while_prompt_is_queued():
    tui = husky_tui("p")
    tui.set_chat_key("sk1-example")
    tui.set_starting(True)
    tui.set_busy(True)
    assert "起動中" in str(tui.render_status())
    assert "sk1-example" in str(tui.render_status())
    tui.set_starting(False)
    assert "起動中" not in str(tui.render_status())


class TestDogLabels:
    """#3424: 画面は犬を問わない。Husky の見出し・案内・枠の題は移す前と同じ文言で、Doberman は自分の呼び名で出る。"""

    async def test_husky_labels_are_unchanged(self):
        tui = husky_tui("p")
        console = Console(record=True, width=80)
        console.print(tui.render_log())
        assert "ハスキーに依頼を入力してください。" in console.export_text()
        tui.add_reply("了解です")
        console = Console(record=True, width=80)
        console.print(tui.render_log())
        assert "ハスキー" in console.export_text()
        spy = _HostSpy(tui)
        app = spy.app()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            assert app.query_one("#log").border_title == "Husky Chat"
            assert app.query_one("#prompt", PromptInput).placeholder == (
                "ハスキーに依頼（Enter で送信 / Ctrl+J で改行 / /exit か Ctrl+D で終了）"
            )

    async def test_doberman_labels(self):
        tui = ChatTUI("p", assistant_name="ドーベルマン", title="Doberman Chat")
        tui.add_reply("更新案です")
        console = Console(record=True, width=80)
        console.print(tui.render_log())
        assert "ドーベルマン" in console.export_text() and "ハスキー" not in console.export_text()
        spy = _HostSpy(tui)
        app = spy.app()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            assert app.query_one("#log").border_title == "Doberman Chat"
            assert str(app.query_one("#prompt", PromptInput).placeholder).startswith("ドーベルマンに依頼（")
