"""``{犬} chat`` を端末で開いたときの会話の画面（#2193 / #3420 / #3424）。

犬を問わない。犬の呼び名（会話ログの見出しと入力欄の案内）と枠の題は ``ChatTUI`` が受け取る。

構成は ``tui/shepherd/listen.py`` と同じ 2 層:

- ``ChatTUI`` — **状態コンテナ**。会話ログ・タイトル・会話の鍵の表示・実行中かどうかを持ち、
  renderable を組み立てる。textual を知らないので、合成イベントを流して
  ``Console(record=True)`` でオフライン描画できる。
- ``ChatApp`` — textual App。会話ログ + 状態行 + 入力行を並べ、250ms ごとに ``ChatTUI`` を
  再描画する。ターンの実行・停止・終了は host（``commands/conversation_screen.py``）が渡す
  callable に委ね、App 自身は commands を import しない。

キー:

- Enter — 入力を送る（ターン実行中は ``/exit`` 以外を送らず案内だけ出す）
- Ctrl+J — 改行を入れる。複数行の貼り付けは改行を保ったまま入る（``Input`` は 1 行目以外を
  捨てるので ``TextArea`` を使う）
- ``/exit`` / Ctrl+D — 終了（host が子に close を送り終了を待つ）
- Ctrl+C — ターン実行中なら停止。raw mode では SIGINT にならずキーとして届くので priority
  binding で受ける
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime

from rich.console import Group, RenderableType
from rich.markdown import Markdown
from rich.text import Text
from textual import constants, events
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.message import Message
from textual.widgets import Static, TextArea

EXIT_COMMAND = "/exit"
INPUT_HINT = "（Enter で送信 / Ctrl+J で改行 / /exit か Ctrl+D で終了）"
BUSY_PLACEHOLDER = "応答を待っています（Ctrl+C で停止）"
BUSY_NOTICE = "応答を待っている間は送れません（Ctrl+C で停止 / /exit で終了）"
IDLE_INTERRUPT_NOTICE = "実行中のターンはありません。終了は /exit か Ctrl+D です"


@dataclass(frozen=True)
class _Entry:
    """会話ログの 1 行（``kind`` が見出しと色を決める）。"""

    kind: str  # user / assistant / tool / warning / error / notice
    text: str
    at: str
    # 本文を text 以外の形で描くときの renderable（応答の Markdown）。追加時に 1 度だけ作り、
    # 250ms ごとの再描画で過去の応答を解析し直さない。
    body: RenderableType | None = None


_LABELS: dict[str, tuple[str, str]] = {
    "user": ("あなた", "bold cyan"),
    "assistant": ("", "bold green"),  # 見出しは犬の呼び名（``ChatTUI.assistant_name``）
    "tool": ("tool", "dim"),
    "warning": ("警告", "yellow"),
    "error": ("エラー", "bold red"),
    "notice": ("お知らせ", "magenta"),
}


class ChatTUI:
    """``{犬} chat`` の会話の画面の表示状態（textual 非依存）。

    ``assistant_name`` は応答の見出しと案内に出す犬の呼び名（例「ハスキー」）、``title`` は枠の題。
    """

    MAX_ENTRIES = 2000  # bound memory。表示は VerticalScroll が全量を仮想領域に載せる

    def __init__(self, project_name: str, *, assistant_name: str, title: str) -> None:
        self.project_name = project_name
        self.assistant_name = assistant_name
        self.frame_title = title
        self.title: str | None = None
        self.chat_key: str | None = None
        self.starting = False
        self.finished = False
        self.busy = False
        self._activity: str | None = None
        self._entries: list[_Entry] = []
        # 表示状態が変わるたびに増える。App は変化が無い tick の再描画を飛ばす。
        self.version = 0

    # -------- 状態 API（host の wire dispatch が呼ぶ） --------

    def _append(self, kind: str, text: str, body: RenderableType | None = None) -> None:
        self.version += 1
        self._entries.append(_Entry(kind=kind, text=text, at=datetime.now().strftime("%H:%M"), body=body))
        if len(self._entries) > self.MAX_ENTRIES:
            self._entries = self._entries[-self.MAX_ENTRIES :]

    def add_user(self, text: str) -> None:
        self._append("user", text)

    def add_reply(self, text: str) -> None:
        # 犬の応答は Markdown で書かれることが多いので解釈して描く（見出し・表・コード等）。
        self._append("assistant", text, body=Markdown(text))

    def add_error(self, text: str) -> None:
        self._append("error", text)

    def add_warning(self, text: str) -> None:
        self._append("warning", text)

    def add_notice(self, text: str) -> None:
        self._append("notice", text)

    def add_tool_activity(self, tool: str, hint: str | None) -> None:
        summary = f"{tool} {hint}".rstrip() if hint else tool
        self._activity = summary
        self._append("tool", summary)

    def set_title(self, title: str) -> None:
        self.version += 1
        self.title = title

    def set_chat_key(self, chat_key: str | None) -> None:
        self.version += 1
        self.chat_key = chat_key

    def set_starting(self, starting: bool) -> None:
        self.version += 1
        self.starting = starting

    def finish(self) -> None:
        self.version += 1
        self.finished = True

    def set_busy(self, busy: bool) -> None:
        self.version += 1
        self.busy = busy
        if not busy:
            self._activity = None

    # -------- renderable builders --------

    def render_log(self) -> RenderableType:
        if not self._entries:
            return Text(f"{self.assistant_name}に依頼を入力してください。", style="dim")
        blocks: list[RenderableType] = []
        for entry in self._entries:
            label, style = _LABELS.get(entry.kind, (entry.kind, ""))
            if entry.kind == "assistant":
                label = self.assistant_name
            if entry.kind == "tool":
                line = Text(overflow="ellipsis", no_wrap=True)
                line.append(f"{entry.at}  [{label}] {entry.text}", style="dim")
                blocks.append(line)
                continue
            blocks.append(Text.assemble((f"{entry.at}  ", "dim"), (label, style)))
            if entry.body is not None:
                blocks.append(entry.body)
            else:
                blocks.append(Text(entry.text, style="red" if entry.kind == "error" else ""))
            blocks.append(Text(""))
        return Group(*blocks)

    def render_status(self) -> RenderableType:
        status = Text(overflow="ellipsis", no_wrap=True)
        status.append(self.project_name, style="bold cyan")
        if self.title:
            status.append(f"  {self.title}", style="bold")
        if self.starting:
            status.append("  起動中", style="yellow")
        elif self.busy:
            doing = f"実行中: {self._activity}" if self._activity else "実行中..."
            status.append(f"  {doing}", style="yellow")
        chat = self.chat_key or "(新しい会話)"
        status.append(f"  会話: {chat}", style="dim")
        return status

    def render(self) -> RenderableType:
        """オフライン描画用に状態行 + 会話ログを 1 つにまとめる（``Console(record=True)`` の入口）。"""
        return Group(self.render_status(), Text(""), self.render_log())


class PromptInput(TextArea):
    """複数行を受ける入力欄。Enter で送信し、改行は Ctrl+J で入れる。

    ``Input`` は貼り付けの 1 行目しか残さない（``Input._on_paste`` が ``splitlines()[0]``）ため、
    改行を保つ ``TextArea`` を使う。Shift+Enter は kitty key protocol を切っている（#1885）と
    多くの端末で Enter と区別できないので、改行キーにしない。
    """

    class Submitted(Message):
        def __init__(self, prompt: PromptInput, value: str) -> None:
            super().__init__()
            self.prompt = prompt
            self.value = value

    async def _on_key(self, event: events.Key) -> None:
        if event.key == "enter":
            event.stop()
            event.prevent_default()
            self.post_message(self.Submitted(self, self.text))
            return
        if event.key == "ctrl+j":
            # binding（action）にすると、同じ読み取りで届いた後続の文字より後に処理され改行位置がずれる。
            # 打鍵と同じくキー処理の中で入れる。
            event.stop()
            event.prevent_default()
            start, end = self.selection
            self.replace("\n", start, end, maintain_selection_offset=False)
            return
        await super()._on_key(event)


class ChatApp(App[None]):
    """``{犬} chat`` の会話の画面の textual App。

    ``on_submit`` はターンを 1 回実行する coroutine（完了まで次の依頼は送れない）、``on_stop`` は実行中
    ターンの停止、``on_exit`` は終了前の後始末（実行中なら kill）を host が渡す。

    ``DISABLE_KITTY_KEY`` の上書きは ``ListenApp`` と同じ IME 対策（#1885）。
    """

    CSS = """
    #log { height: 1fr; border: round cyan; padding: 0 1; }
    #log-body { height: auto; min-height: 100%; }
    #status { height: 1; padding: 0 1; }
    #prompt { height: auto; max-height: 12; border: round #666666; }
    """

    BINDINGS = [
        Binding("ctrl+c", "interrupt", "stop", show=False, priority=True),
        # 入力欄の delete_right（ctrl+d）より優先して終了に使う（#2193 の合意）。
        Binding("ctrl+d", "quit_chat", "exit", show=False, priority=True),
    ]

    def __init__(
        self,
        tui: ChatTUI,
        *,
        on_submit: Callable[[str], Awaitable[None]],
        on_stop: Callable[[], None],
        on_exit: Callable[[str], Awaitable[None]],
        on_start: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        constants.DISABLE_KITTY_KEY = True  # pyright: ignore[reportConstantRedefinition]
        super().__init__()
        self._tui = tui
        self._on_start = on_start
        self._on_submit = on_submit
        self._on_stop = on_stop
        self._on_exit = on_exit
        self._exiting = False
        self._rendered_version = -1
        self._placeholder = f"{tui.assistant_name}に依頼{INPUT_HINT}"

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="log"):
            yield Static(id="log-body")
        yield Static(id="status")
        yield PromptInput(placeholder=self._placeholder, id="prompt")

    def on_mount(self) -> None:
        self.query_one("#log").border_title = self._tui.frame_title
        self._log_scroll = self.query_one("#log", VerticalScroll)
        self._log_body = self.query_one("#log-body", Static)
        self._status = self.query_one("#status", Static)
        self._input = self.query_one("#prompt", PromptInput)
        self._input.focus()
        self.set_interval(0.25, self._sync)
        self._sync()
        if self._on_start is not None:
            self.run_worker(self._on_start(), group="chat")

    def _sync(self) -> None:
        if self._tui.finished and not self._exiting:
            self.exit()
            return
        if self._tui.version == self._rendered_version:
            return
        self._rendered_version = self._tui.version
        if self._log_scroll.is_vertical_scroll_end:
            self._log_scroll.anchor()
        self._log_body.update(self._tui.render_log())
        self._status.update(self._tui.render_status())
        # 入力欄自体は無効にしない: ターン実行中でも ``/exit`` は受け付ける（#2193 AC-14）。
        self._input.placeholder = BUSY_PLACEHOLDER if self._tui.busy else self._placeholder

    def _start_turn(self, text: str) -> None:
        # busy は host が send 内で立てるが、worker 起動前の二重送信を防ぐためここでも立てる。
        self._tui.set_busy(True)
        self.run_worker(self._on_submit(text), exclusive=True, group="turn")

    def on_prompt_input_submitted(self, event: PromptInput.Submitted) -> None:
        text = event.value.strip()
        event.prompt.clear()
        if not text:
            return
        if text == EXIT_COMMAND:
            self.run_worker(self._quit("exit_command"), group="exit")
            return
        if self._tui.busy:
            self._tui.add_notice(BUSY_NOTICE)
        else:
            self._start_turn(text)
        self._sync()

    def action_interrupt(self) -> None:
        if self._tui.busy:
            self._on_stop()
        else:
            # stellar:debt(scope) 待機中の Ctrl+C は案内だけ（Issue 規定なし）。upgrade: 2 回押しで終了等の要望時
            self._tui.add_notice(IDLE_INTERRUPT_NOTICE)
        self._sync()

    def action_quit_chat(self) -> None:
        self.run_worker(self._quit("ctrl_d"), group="exit")

    async def _quit(self, via: str) -> None:
        if self._exiting:
            return
        self._exiting = True
        await self._on_exit(via)
        self.exit()
