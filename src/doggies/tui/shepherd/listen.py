"""2×2 4-pane TUI for shepherd listen/join — textual 版（#1352 のレイアウトを #1353 で移行）。

構成は 2 層:

- ``ListenTUI`` — **状態コンテナ**。event dispatch（``commands/shepherd/event_handlers.py``）が
  呼ぶ表示 API（``set_*`` / ``add_*``）と、ペインごとの renderable builder を持つ。
  textual を知らないため、``--json``（画面なし）でも従来どおり
  無害に更新され続け、単体テストも UI 起動なしで書ける。
- ``ListenApp`` — textual App。ペインを widget として構成し、250ms ごとに
  ``ListenTUI`` の状態を再描画する（旧 Rich ``Live(refresh_per_second=4)`` と同周期）。
  チャット入力（``Input``）だけが interactive で、submit はホストが渡した
  inbound queue へ流れる（#1353）。

レイアウト比率（#1352 意思決定 #2/#6/#7。端末サイズに自動追従）:

  - main (1fr)
    - left  (1fr = 幅 1/3): context (3fr) / meta (2fr)
    - right (2fr = 幅 2/3): transcript (1fr = 上部 1/3) / shepherd activity (2fr)
                             / chat 入力行（固定高・下部）
  - footer (1 行, Ctrl+C hint)

Ctrl+C: textual は端末を raw mode にするため SIGINT は tty から届かない。
``ListenApp`` の priority binding が Ctrl+C キーを受け、``os.kill(SIGINT)`` で
**本物のシグナルとして再送出**する。これにより既存の signal handler 経路
（1 回目 = graceful stop / 2 回目 = worker kill エスカレーション）が無改造で生きる
（textual は SIGINT の loop handler を奪わないことを確認済み）。
"""

from __future__ import annotations

import os
import signal
import time
from collections.abc import Awaitable, Callable, Iterable
from datetime import datetime
from typing import TYPE_CHECKING, Literal

from rich.console import Group, RenderableType
from rich.table import Table
from rich.text import Text
from textual import constants
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Input, Static

from doggies.domain.shepherd.events import AudioInputState, audio_source_label
from doggies.domain.shepherd.types import PreMeetingResult

if TYPE_CHECKING:
    import asyncio

CHAT_PLACEHOLDER = "シェパードに質問（Enter で送信）"

# 入力状態の表示語彙。Desktop（shepherd-pane.tsx の「会議の状態」）と同じ語に揃える（#2569）。
_AUDIO_STATE_LABELS = {
    "waiting": ("入力待ち", "dim"),
    "active": ("入力あり", "green"),
    "silent": ("無信号", "yellow"),
    "failed": ("取得失敗", "bold red"),
    # マイクに音があるのに PC 音声が届かない（``RemoteAudioMissing``、#45）。
    "missing": ("届いていません", "bold yellow"),
}
_AUDIO_WAITING = _AUDIO_STATE_LABELS["waiting"]
_AUDIO_STALLED = ("入力が途切れています", "bold yellow")
# 最後の報告からこの秒数を超えたら「途切れ」とみなす（Desktop と同じ 5 秒）。
AUDIO_STALL_AFTER_S = 5.0


# 両方の音源が無音の警告を固定領域に置くときの鍵（#345）。
_INPUTS_SILENT_KEY = "audio_inputs_silent"


class ListenTUI:
    """Mutable state container for the listen TUI（表示 API は #1352 と同一）。"""

    # 比率は grill 意思決定（#1352 決定 #2/#6/#7）の初期値。ListenApp の CSS が消費する。
    LEFT_RATIO = 1  # 左カラム（context + meta）= 幅 1/3
    RIGHT_RATIO = 2  # 右カラム（transcript + activity）= 幅 2/3
    CONTEXT_RATIO = 3  # 左カラム内 context : meta = 3 : 2
    META_RATIO = 2
    TRANSCRIPT_RATIO = 1  # 右カラム内 transcript : activity = 1 : 2（transcript が上部 1/3）
    ACTIVITY_RATIO = 2
    FOOTER_HEIGHT = 1
    MAX_TRANSCRIPT_LINES = 500  # bound memory; 表示は widget 高でクロップ
    MAX_ACTIVITY_LINES = 1000  # activity は全量描画してスクロールするので scrollback 深度（#1444）
    _RAW_MAX_LINES = 5
    _CHAT_REPLY_MAX_LINES = 8

    def __init__(self, project_name: str, session_ts: str, *, clock: Callable[[], float] = time.monotonic) -> None:
        self.project_name = project_name
        self.session_ts = session_ts
        self._meta_fields: dict[str, str] = {}
        self._status_lines: list[Text] = []
        self._pre_meeting: RenderableType | None = None
        self._pre_meeting_loaded: bool = False
        self._transcript_lines: list[Text] = []
        self._activity_lines: list[Text] = []
        self._activity_placeholder = "waiting for speech..."
        self._thinking = False
        self._meta_fixed = self._build_meta_fixed()
        # Transcript ヘッダ（#2569）: 音源ごとの入力状態。会議中は録音だけ（#3185）。
        self._clock = clock
        self._started = False
        self._audio_sources: list[str] = ["onsite", "remote"]
        self._audio_inputs: dict[str, tuple[AudioInputState | Literal["missing"], float, float | None]] = {}
        self._audio_targets: dict[str, str] = {}
        self.audio_selection: dict[str, str] = {}
        # 音源の取得失敗（#2570）。status 行は後続に押し出されるため、meta の固定領域に会議終了まで残す。
        self._audio_failures: dict[str, str] = {}
        # 開始時の注意（#1751: 古い Swift バイナリ等）。失敗と同じく固定領域に会議終了まで残す。
        self._pinned_warnings: dict[str, str] = {}

    # -------- renderable builders（meta / transcript は ListenApp が widget 高を渡して呼ぶ） --------

    def render_context(self) -> RenderableType:
        if self._pre_meeting_loaded and self._pre_meeting is not None:
            return self._pre_meeting
        return Text("loading...", style="dim")

    def _build_meta_fixed(self) -> list[Text]:
        fixed: list[Text] = [
            Text.assemble((self.project_name, "bold cyan"), "  ", (self.session_ts, "dim")),
        ]
        for key, value in self._meta_fields.items():
            fixed.append(Text.assemble((f"{key}: ", "dim"), value))
        return fixed

    def render_meta(self, height: int | None = None) -> RenderableType:
        """固定フィールドを常時表示し、残り高さに status 行を bottom-anchor する（#1352 AC-2）。"""
        failures = [
            # 1 行に収める（折り返すと固定領域の行数計算が崩れ、status 行と理由の末尾が押し出される）。
            Text(
                f"{audio_source_label(source)}を取得できていません: {reason}",
                style="bold red",
                overflow="ellipsis",
                no_wrap=True,
            )
            for source, reason in self._audio_failures.items()
        ]
        warnings = [
            Text(message, style="bold yellow", overflow="ellipsis", no_wrap=True)
            for message in self._pinned_warnings.values()
        ]
        pinned = [*self._meta_fixed, *failures, *warnings]
        max_h = height if height is not None else len(pinned) + len(self._status_lines)
        fixed = pinned[: max(1, max_h)]
        remaining = max_h - len(fixed)
        tail = self._status_lines[-remaining:] if remaining > 0 else []
        return Group(*fixed, *tail)

    def render_transcript(self, height: int | None = None) -> RenderableType:
        """取得先があるときは音源ごとに行を分け、残り高さに transcript 行を下詰めする（#2569）。"""
        header = self._transcript_header()
        body = _bottom_anchored(
            self._transcript_lines,
            None if height is None else height - 1 - header.plain.count("\n"),
            placeholder=self._transcript_placeholder(),
        )
        return Group(header, body)

    def _transcript_placeholder(self) -> str:
        if not self._started:
            return "(待機中...)"
        return "録音中。会議後に全文を文字起こしします"

    def _transcript_header(self) -> Text:
        header = Text(overflow="ellipsis", no_wrap=True)
        now = self._clock()
        for i, source in enumerate(self._audio_sources):
            label, style = _AUDIO_WAITING
            if source in self._audio_inputs:
                state, at, peak = self._audio_inputs[source]
                label, style = _AUDIO_STATE_LABELS[state]
                # 取得失敗は終端状態なので「途切れ」に変えない（Desktop と同じ）。届いていない間は報告も
                # 来ないので、同じく変えない（#45）。
                if state not in ("failed", "missing") and now - at > AUDIO_STALL_AFTER_S:
                    label, style = _AUDIO_STALLED
                elif peak is not None and state in ("active", "silent"):
                    label += f" ({peak:.3g})"
            if i:
                header.append("\n" if self._audio_targets else "   ")
            header.append(f"{audio_source_label(source)}: ", style="dim")
            header.append(label, style=style)
            if source in self.audio_selection:
                header.append(" 固定", style="dim")
            if target := self._audio_targets.get(source):
                header.append(" " + (target if len(target) <= 16 else target[:15] + "…"), style="dim")
        return header

    def render_activity(self, height: int | None = None) -> RenderableType:
        """activity 履歴を返す。

        ``ListenApp`` は #1444 以降 *height* を渡さない（``VerticalScroll`` が buffer
        全量を仮想領域に載せ、視覚行単位でスクロールするため）。引数は ``--json`` /
        offline レンダリングの呼び口を壊さないために残している。
        """
        # transient な thinking 行を重ねるときだけコピーする（250ms ごとに呼ばれる）。
        display = (
            [*self._activity_lines, Text("thinking...", style="yellow")] if self._thinking else self._activity_lines
        )
        return _bottom_anchored(display, height, placeholder=self._activity_placeholder)

    # -------- meta pane（① 実行メタデータ・常設） --------

    def set_meta(self, fields: dict[str, str]) -> None:
        """実行パラメータ（cwd / backend / models / options）を左下 meta ペインに常設表示する。

        起動時に一度呼ばれ、以後 pre-meeting 到着等で上書きされない（#1352 AC-2）。
        """
        self._meta_fields = dict(fields)
        self._meta_fixed = self._build_meta_fixed()

    def append_status(self, line: str, style: str = "dim") -> None:
        """接続進捗などの status 行を meta ペイン下部（bottom-anchored）へ流す。"""
        self._status_lines.append(Text(line, style=style))

    # -------- context pane（② プロジェクトコンテキスト） --------

    def set_pre_meeting(self, result: PreMeetingResult) -> None:
        self._pre_meeting = _render_pre_meeting(result)
        self._pre_meeting_loaded = True

    def set_pre_meeting_error(self, error: str) -> None:
        self._pre_meeting = Text(f"error: {error}", style="red", overflow="ellipsis", no_wrap=False)
        self._pre_meeting_loaded = True

    # -------- transcript pane（③ 文字起こし） --------

    def set_started(self) -> None:
        """録音が始まった（``SessionStarted``）。transcript 欄の案内を「録音中」に変える。"""
        self._started = True

    def set_audio_sources(self, sources: Iterable[str]) -> None:
        """入力状態を表示する音源（listen = onsite/remote、join = meeting）。未報告の音源は「入力待ち」。"""
        self._audio_sources = list(sources)

    def set_audio_selection(self, source: str, device_id: str | None) -> None:
        if device_id is None:
            self.audio_selection.pop(source, None)
        else:
            self.audio_selection[source] = device_id
        self._audio_targets.pop(source, None)
        self.set_audio_input(source, "waiting")

    def set_audio_target(self, source: str, label: str) -> None:
        # 変更前の音量を新しい機器の状態として示さない。
        self._audio_inputs.pop(source, None)
        self._audio_targets[source] = " ".join(label.split())
        self.append_status(f"{audio_source_label(source)}の収音: {self._audio_targets[source]}")

    def set_audio_input(self, source: str, state: AudioInputState, peak: float | None = None) -> None:
        """原音フレームから観測した入力状態（``AudioInputStatus``）。信号の有無であり認識成功ではない。"""
        if source not in self._audio_sources:
            self._audio_sources.append(source)
        if state != "failed":
            self._audio_failures.pop(source, None)
        self._audio_inputs[source] = (state, self._clock(), peak)
        if state == "active":
            self._pinned_warnings.pop(_INPUTS_SILENT_KEY, None)  # 音が戻ったら無音の警告を下げる（#345）

    def set_audio_inputs_silent(self, message: str) -> None:
        """マイクにも PC 音声にも音が続けて無い（``AudioInputsSilent``、#345）。status 行は後続に押し出される
        ので固定領域に常設し、どちらかの音源が ``active`` になったら消す。"""
        self.pin_warning(_INPUTS_SILENT_KEY, message)

    def set_audio_missing(self, source: str, message: str) -> None:
        """PC 音声が届いていない（``RemoteAudioMissing``、#45）。status 行は後続に押し出されるので、
        入力状態ヘッダも「届いていません」にする。次の ``set_audio_input`` が上書きするまで残る。
        取得失敗は終端状態なので、その後に届いても書き換えず、案内も出さない（理由は常設済み）。"""
        if self._audio_inputs.get(source, ("", 0.0, None))[0] == "failed":
            return
        if source not in self._audio_sources:
            self._audio_sources.append(source)
        self._audio_inputs[source] = ("missing", self._clock(), None)
        self.append_status(message, style="yellow")

    def pin_warning(self, key: str, message: str) -> None:
        """開始時の注意を meta の固定領域に黄色で常設する。同じ ``key`` は上書き（#1751）。"""
        self._pinned_warnings[key] = " ".join(message.split())

    def set_audio_failure(self, source: str, reason: str) -> None:
        """音源の取得失敗（``AudioCaptureFailed``）を赤で常設し、入力状態ヘッダも「取得失敗」にする。"""
        self._audio_failures[source] = " ".join(reason.split())
        self.set_audio_input(source, "failed")

    def add_transcript(self, line: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        # Collapse ALL whitespace runs (spaces, tabs, newlines, full-width space)
        # to a single space. str.split() with no args splits on any whitespace
        # and drops empty strings, which handles both internal padding like
        # "やっぱり     これって" and leading/trailing/inter-line whitespace.
        # Single visual row via overflow="ellipsis" + no_wrap=True.
        # The saved transcript file preserves the original text.
        display_line = " ".join(line.split())
        text = Text(overflow="ellipsis", no_wrap=True)
        text.append(f"{ts}  ", style="dim")
        if display_line.startswith("[remote] "):
            text.append(display_line, style="magenta")
        else:
            text.append(display_line)
        self._transcript_lines.append(text)
        if len(self._transcript_lines) > self.MAX_TRANSCRIPT_LINES:
            self._transcript_lines = self._transcript_lines[-self.MAX_TRANSCRIPT_LINES :]

    # -------- activity pane（④ シェパードの活動・履歴 append 型） --------

    def _append_activity(self, *lines: Text) -> None:
        self._activity_lines.extend(lines)
        if len(self._activity_lines) > self.MAX_ACTIVITY_LINES:
            self._activity_lines = self._activity_lines[-self.MAX_ACTIVITY_LINES :]

    @staticmethod
    def _now() -> str:
        return datetime.now().strftime("%H:%M")

    def set_thinking(self) -> None:
        """turn 開始。履歴には積まず、最下部の transient 行として表示する。"""
        self._thinking = True

    def set_raw(self, text: str, label: str) -> None:
        """生テキスト（議事録要約）を先頭数行だけ履歴に積む。"""
        self._thinking = False
        lines = [Text.assemble((f"{self._now()} ", "dim"), (f"({label})", "dim"))]
        lines.extend(Text(row, style="dim") for row in _head_lines(text, self._RAW_MAX_LINES))
        self._append_activity(*lines)

    def set_error(self, msg: str) -> None:
        self._thinking = False
        self._append_activity(Text.assemble((f"{self._now()} ", "dim"), (f"[NG] {msg}", "red")))

    # -------- backyard chat（#1353。会話ログは activity 履歴に混ぜる = 意思決定 #4） --------

    def add_chat_question(self, text: str) -> None:
        """バックヤードチャットへのユーザ質問 echo を activity 履歴に ``[CHAT]`` 行（1 行・ellipsis）で積む。"""
        line = Text(overflow="ellipsis", no_wrap=True)
        line.append(f"{self._now()} ", style="dim")
        line.append(f"[CHAT] > {' '.join(text.split())}", style="cyan")
        self._append_activity(line)

    def add_chat_reply(self, text: str) -> None:
        """シェパードのチャット応答（先頭 ``_CHAT_REPLY_MAX_LINES`` 行）を積み、thinking を畳む。"""
        self._thinking = False
        lines = [Text.assemble((f"{self._now()} ", "dim"), ("[CHAT] <", "cyan"))]
        lines.extend(Text(row) for row in _head_lines(text, self._CHAT_REPLY_MAX_LINES))
        self._append_activity(*lines)

    def add_chat_notice(self, text: str) -> None:
        """チャットが使えない経路（broker / quiet）での submit に対する案内行。"""
        self._append_activity(Text.assemble((f"{self._now()} ", "dim"), (f"[CHAT] {text}", "dim italic")))


def _head_lines(text: str, limit: int) -> list[str]:
    """マルチライン文字列の先頭 *limit* 行を返す（maxsplit で分割自体を打ち切る）。"""
    return text.split("\n", limit)[:limit]


def _bottom_anchored(lines: list[Text], height: int | None, *, placeholder: str) -> RenderableType:
    """末尾 *height* 行だけを返す（最新行を下端に固定する #1352 の表示規則）。"""
    if not lines:
        return Text(placeholder, style="dim")
    visible = lines if height is None else lines[-max(1, height) :]
    return Group(*visible)


def _hanging(marker: str, body: str, *, marker_style: str = "", body_style: str = "") -> Table:
    """マーカー列＋本文列の 2 列 grid（hanging indent）。

    schema の字数上限（80〜100 字）は 1/3 幅の context ペインで必ず折り返すが、
    空白を含まない CJK は 1 単語として扱われるため、``Text("  - {項目}")`` の 1 本だと
    マーカーだけが単独行に取り残されて続きがカラム 0 へ落ちる（#1442）。マーカーを
    固定幅の別列に出すことで、折返しの継続行が本文開始位置に揃う。
    """
    grid = Table.grid(expand=True)
    grid.add_column(width=len(marker), no_wrap=True)
    grid.add_column(ratio=1, overflow="fold")
    grid.add_row(Text(marker, style=marker_style), Text(body, style=body_style))
    return grid


def _bullet_lines(items: list[str]) -> list[Table]:
    """schema で minItems: 1 が強制されているので空リストは想定しない。"""
    return [_hanging("  - ", s, marker_style="dim", body_style="dim") for s in items]


def _render_pre_meeting(result: PreMeetingResult) -> RenderableType:
    """``PreMeetingResult`` を context ペイン用の Renderable に整形する。

    schema 順序に揃え、suggested_agenda × position_to_agenda は Q/A ペアで描画する。
    各行は ``_hanging`` の 2 列 grid（hanging indent）で、セクション間は空行で区切る。
    schema validation 失敗時は raw 応答を 1 行目 ``(invalid_response)`` で
    プレフィクスして dim で表示する soft-fail。
    """
    if result.context is None:
        raw = (result.invalid_response or "").strip() or "(empty)"
        return Text.assemble(
            ("(invalid_response)\n", "red"),
            (raw, "dim"),
            overflow="ellipsis",
            no_wrap=False,
        )
    ctx = result.context
    blocks: list[RenderableType] = [
        _hanging("Question: ", ctx.root_question, marker_style="bold cyan"),
        Text(""),
        Text("Hypothesis:", style="bold cyan"),
        *_bullet_lines(ctx.day_one_hypothesis),
        Text(""),
        Text("Decisions:", style="bold cyan"),
        *_bullet_lines(ctx.recent_decisions),
        Text(""),
        Text("Agenda & Position:", style="bold cyan"),
    ]
    for i, (q, p) in enumerate(zip(ctx.suggested_agenda, ctx.position_to_agenda, strict=False), 1):
        blocks.append(_hanging(f"  {i}. Q: ", q, marker_style="bold"))
        blocks.append(_hanging("     A: ", p.position, marker_style="bold"))
        for r in p.reasons:
            blocks.append(_hanging("        ∵ ", r, marker_style="dim italic", body_style="dim italic"))
    return Group(*blocks)


class ListenApp(App[None]):
    """listen TUI の textual App（#1353 フェーズ 1）。

    ``ListenTUI`` の状態を 250ms ごとに各ペイン widget へ流し込む（旧 Live と同周期）。
    interactive なのはチャット入力（``Input``）だけで、submit はホストが注入した
    ``chat_inbound`` queue へ流れる（None の場合＝broker / quiet 経路では案内行を出すだけ）。

    Ghostty などは kitty keyboard protocol の associated text 要求に対し、IME 確定文字列を
    CSI-u で返す。textual の parser は 32 文字を超える escape を literal key として再発行するため、
    日本語入力が化ける（#1885）。``DISABLE_KITTY_KEY`` は import 時評価の ``Final`` なので
    環境変数の後付けではなくモジュール属性を直接変更する。driver は application mode 開始時に
    同属性を参照するため、この App の生成時点で無効化すれば要求送信前に間に合う。
    """

    # 比率は ListenTUI の定数と一致させる（fr 単位 = 端末サイズに自動追従）。
    CSS = """
    #main { layout: horizontal; height: 1fr; }
    #left { width: 1fr; }
    #right { width: 2fr; }
    #context { height: 3fr; border: round cyan; padding: 0 1; }
    /* min-height で「内容が短いうちは上詰め」を保つ（#1457。Context は pre-meeting 時に
       1 度だけ確定し会議中に追記されないため、Activity と異なり anchor（新着追従）は無い）。 */
    #context-body { height: auto; min-height: 100%; }
    #meta { height: 2fr; border: round #666666; padding: 0 1; }
    #transcript { height: 1fr; border: round #666666; padding: 0 1; }
    #shepherd { height: 2fr; border: round cyan; padding: 0 1; }
    /* min-height で「内容が短いうちは上詰め」を保つ（anchor は内容がペインを超えてから効く）。 */
    #shepherd-body { height: auto; min-height: 100%; }
    #chat { border: round #666666; }
    #footer { height: 1; color: #888888; }
    """

    BINDINGS = [
        # raw mode では Ctrl+C は SIGINT にならずキーとして届く。本物の SIGINT に変換して
        # 既存の停止経路（graceful stop / 2 回目 kill エスカレーション）へそのまま流す。
        Binding("ctrl+c", "interrupt", "stop", show=False, priority=True),
        # フォーカスは常に chat Input が持つので、activity ペインの scroll binding
        # （VerticalScroll 自前の pageup/pagedown）は発火しない。Input は pageup/pagedown を
        # bind していないためキーは App まで素直にバブリングする（#1444）。
        Binding("f6", "choose_audio", "音源選択", show=False),
        Binding("pageup", "activity_page_up", "scroll activity up", show=False),
        Binding("pagedown", "activity_page_down", "scroll activity down", show=False),
    ]

    def __init__(
        self,
        tui: ListenTUI,
        *,
        chat_inbound: asyncio.Queue[str] | None = None,
        chat_disabled_hint: str | None = None,
    ) -> None:
        # import 済みの Final を意図的に上書きする。理由と安全なタイミングは class docstring を参照。
        constants.DISABLE_KITTY_KEY = True  # pyright: ignore[reportConstantRedefinition]
        super().__init__()
        self._tui = tui
        self._chat_inbound = chat_inbound
        self._chat_disabled_hint = chat_disabled_hint
        self._audio_controls: tuple[Callable[[], Awaitable[dict]], Callable[[str, str | None], None]] | None = None

    def enable_audio_selection(
        self, inspect: Callable[[], Awaitable[dict]], select: Callable[[str, str | None], None]
    ) -> None:
        self._audio_controls = (inspect, select)

    async def action_choose_audio(self) -> None:
        if not self._audio_controls or len(self.screen_stack) > 1:
            return
        from doggies.tui.shepherd.audio_check import AudioPicker

        inspect, select = self._audio_controls
        result = await inspect()

        def apply(choice: tuple[str, str | None] | None) -> None:
            if choice:
                select(*choice)

        self.push_screen(AudioPicker(result, self._tui.audio_selection), apply)

    def compose(self) -> ComposeResult:
        with Horizontal(id="main"):
            with Vertical(id="left"):
                # context は buffer 全量を仮想領域に載せ、スクロール可能にする（#1457）。
                # id は枠であるコンテナ側に付け、内側 Static は本文だけを持つ（#shepherd と同型）。
                with VerticalScroll(id="context"):
                    yield Static(id="context-body")
                yield Static(id="meta")
            with Vertical(id="right"):
                yield Static(id="transcript")
                # activity は buffer 全量を仮想領域に載せ、スクロール可能にする（#1444）。
                # id は枠であるコンテナ側に付け、内側 Static は本文だけを持つ。
                with VerticalScroll(id="shepherd"):
                    yield Static(id="shepherd-body")
                yield Input(
                    placeholder=(self._chat_disabled_hint or CHAT_PLACEHOLDER),
                    id="chat",
                )
        yield Static(id="footer")

    def on_mount(self) -> None:
        for widget_id, title in (
            ("context", "Context"),
            ("meta", "Meta"),
            ("transcript", "Transcript"),
            ("shepherd", "Shepherd Activity"),
            # backyard chat = 自分にしか見えない（会議参加者に見える meeting chat と区別する）。
            ("chat", "Backyard Chat (only visible to you)"),
        ):
            self.query_one(f"#{widget_id}").border_title = title
        footer = "F6 音源選択　Ctrl+C 終了" if self._audio_controls else "Ctrl+C to stop"
        self.query_one("#footer", Static).update(Text(footer, style="dim", justify="right"))
        self.query_one("#chat", Input).focus()
        # widget は compose 後不変なので、250ms ごとのセレクタ解決を避けて一度だけ引く。
        self._context_pane = self.query_one("#context-body", Static)
        self._activity_scroll = self.query_one("#shepherd", VerticalScroll)
        self._activity_body = self.query_one("#shepherd-body", Static)
        self._height_synced_panes = (
            (self.query_one("#meta", Static), self._tui.render_meta),
            (self.query_one("#transcript", Static), self._tui.render_transcript),
        )
        self.set_interval(0.25, self._sync)
        self._sync()

    def _sync(self) -> None:
        self._context_pane.update(self._tui.render_context())
        for widget, builder in self._height_synced_panes:
            height = widget.content_size.height
            widget.update(builder(height if height > 0 else None))
        self._sync_activity()

    def _sync_activity(self) -> None:
        """activity を crop せず全量描画する。下端追従は textual の anchor に委ねる（#1444）。

        anchor は「下端に居る間は新着に追従し、ユーザーが上へスクロール（キー / ホイール /
        スクロールバー）したら解除」を compositor 側＝virtual size 確定後に担保するので、
        update 直後の stale な ``max_scroll_y`` を掴まずに済む。ただし解除の復帰判定
        （``_check_anchor``）は ``watch_scroll_y`` 経由でしか走らず、*下端でさらに下方向へ*
        操作すると scroll_y が動かないまま解除状態が残る。下端に居るなら張り直す。
        """
        if self._activity_scroll.is_vertical_scroll_end:
            self._activity_scroll.anchor()
        self._activity_body.update(self._tui.render_activity())

    def action_interrupt(self) -> None:
        os.kill(os.getpid(), signal.SIGINT)

    def action_activity_page_up(self) -> None:
        self._activity_scroll.scroll_page_up(animate=False)

    def action_activity_page_down(self) -> None:
        self._activity_scroll.scroll_page_down(animate=False)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        text = event.value.strip()
        event.input.value = ""
        if not text:
            return
        if self._chat_inbound is None:
            # hint は _resolve_chat_channel が chat 無効経路（broker / quiet）で必ず与える。
            if self._chat_disabled_hint:
                self._tui.add_chat_notice(self._chat_disabled_hint)
        else:
            # echo（``[CHAT] >``）は domain が ChatMessage event として emit する（二重表示しない）。
            self._chat_inbound.put_nowait(text)
        self._sync()
