"""post-meeting の実行内容を選ぶ inline チェックボックス gate（#2038）。

Ctrl+C で listen を抜けた直後、候補を縦に並べ ``↑↓`` / ``jk`` で移動し ``Space`` でトグル、
``Enter`` で確定する。既定は「議事録を作成」「通知先に投稿」にチェック済みなので、通常運用は
**Enter を押すだけ**で終わる（#567 の受入設計にあった gate UX を、番号入力から実装し直した）。

``inline=True`` で走らせるため alt screen へ飛ばない（post-meeting を通常コンソールに出す
``commands/shepherd/post_meeting.py`` の設計意図を壊さない）。``inline_no_clear=True`` を併せて
使えば確定後もチェック結果が端末に残り、何を選んだのかが後から読める。

「何もせず終了」は排他項目である。チェックすると他が全て外れ、他をチェックすると自動で外れる。
``q`` / ``Ctrl+C`` も同じ結末（空集合）だが、``GateOutcome.reason`` にどれで抜けたかが残る
（中止を ``unknown`` に丸めない。AGENTS.md「観測性の原則」）。

**行は ``SelectionList`` ではなく自前で描く。** 理由は 2 つある。第一に、textual の
``SelectionList`` はチェック状態を**色**で表す（選択・非選択とも同じ ``▐X▌`` グリフを出し、
非選択時は前景色を背景に沈めるだけ）ので、色を落とした端末では全項目がチェック済みに見える。
第二に、その ``▐``（U+2590）``▌``（U+258C）は cp932 に無く、ja-JP Windows で ``?`` へ退避される
（#1996 / #2009 が数え上げたのと同じ事故）。``[x]`` / ``[ ]`` / ``>`` は ASCII なのでどちらも起きない。
"""

from __future__ import annotations

from dataclasses import dataclass

from textual import constants
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.widgets import Static

#: 「何もせず終了」行の value。step 名と衝突しないよう dunder で囲う。
ABORT_VALUE = "__abort__"

ABORT_LABEL = "何もせず終了"

HINT = "会議後処理: 何を実行しますか？（↑↓ / jk 移動・Space 選択・Enter 確定・q 中止）"

#: 区切り線。``―``（U+2015）は console_encoding.DASH と同じ綴りで、cp932 でも書ける
#: （下位層から commands/ を import しないため定数は共有せず綴りだけ揃える。#2009）。
_SEPARATOR = "―" * 13


@dataclass(frozen=True)
class GateOutcome:
    """gate の結末。``steps`` が空でも **なぜ空なのか** を ``reason`` で区別する。"""

    steps: frozenset[str]
    reason: str


class PostMeetingGateApp(App[GateOutcome]):
    """会議後処理の一括 multi-select（#567 の受入設計 → #2038 で実装）。

    ``ListenApp`` と同じく kitty keyboard protocol を無効化する（#1885）。gate は日本語入力を
    受けないが、同じ端末・同じ driver を使う以上ここだけ有効にする理由がない。

    ``enter`` を ``priority=True`` で握るのは、textual の既定で ``enter`` が「選択」系 action に
    割り当てられている widget を将来置いたときに確定が奪われないようにするため。
    """

    CSS = """
    Screen { height: auto; }
    /* inline の既定 border（``tall``）は ▔ U+2594 / ▁ U+2581 で描かれる。どちらも cp932 に
       無く、ja-JP Windows では seam の退避で ``?`` の帯になる（#1996 / #2009 と同じ事故）。
       余白としてしか効いていないので落とす。 */
    Screen:inline { border-top: none; border-bottom: none; }
    #gate { height: auto; }
    """

    BINDINGS = [
        Binding("enter", "submit", "確定", priority=True),
        # ctrl+q は textual 既定の action_quit（戻り値なしで終了する）なので、こちらへ寄せる。
        Binding("q,ctrl+q", "abort", "中止", priority=True),
        Binding("ctrl+c", "interrupt", "中止", priority=True),
        Binding("down,j", "move(1)", "下へ", show=False),
        Binding("up,k", "move(-1)", "上へ", show=False),
        # IME がオンのまま gate に入ると Space は全角スペース（U+3000）で届き、textual はそれを
        # ``ideographic_space`` と呼ぶ。listen のチャットで日本語を打った直後はこの状態になる（#2387）。
        Binding("space,ideographic_space", "toggle", "選択", show=False),
    ]

    def __init__(self, *, available: list[str], labels: dict[str, str], defaults: frozenset[str]) -> None:
        # import 済みの Final を意図的に上書きする（理由は ListenApp の docstring）。
        constants.DISABLE_KITTY_KEY = True  # pyright: ignore[reportConstantRedefinition]
        super().__init__()
        self._labels = {**labels, ABORT_VALUE: ABORT_LABEL}
        self._rows = [*available, ABORT_VALUE]
        self._checked = {step for step in available if step in defaults}
        self._cursor = 0

    @property
    def checked(self) -> frozenset[str]:
        """現在チェックされている行（テストと排他ロジックの観測点）。"""
        return frozenset(self._checked)

    def compose(self) -> ComposeResult:
        # markup=False は必須: Rich / textual のマークアップ正規表現は ``[x]`` を小文字始まりの
        # タグとして食い、チェック印を**黙って消す**（#2009 が ``[skip]`` で踏んだのと同じ罠）。
        yield Static(self._render(), id="gate", markup=False)

    def on_mount(self) -> None:
        self.refresh_rows()

    def refresh_rows(self) -> None:
        self.query_one("#gate", Static).update(self._render())

    def _render(self) -> str:
        lines = [HINT, ""]
        for index, value in enumerate(self._rows):
            if value == ABORT_VALUE:
                lines.append(f"  {_SEPARATOR}")
            cursor = ">" if index == self._cursor else " "
            mark = "x" if value in self._checked else " "
            lines.append(f"{cursor} [{mark}] {self._labels[value]}")
        return "\n".join(lines)

    def action_move(self, delta: int) -> None:
        self._cursor = (self._cursor + delta) % len(self._rows)
        self.refresh_rows()

    def action_toggle(self) -> None:
        """カーソル行をトグルし、「何もせず終了」の排他を保つ。"""
        value = self._rows[self._cursor]
        if value in self._checked:
            self._checked.discard(value)
        elif value == ABORT_VALUE:
            self._checked = {ABORT_VALUE}
        else:
            self._checked.discard(ABORT_VALUE)
            self._checked.add(value)
        self.refresh_rows()

    def action_submit(self) -> None:
        steps = frozenset(self._checked - {ABORT_VALUE})
        self.exit(GateOutcome(steps, "submitted" if steps else "submitted_empty"))

    def action_abort(self) -> None:
        self.exit(GateOutcome(frozenset(), "quit_key"))

    def action_interrupt(self) -> None:
        self.exit(GateOutcome(frozenset(), "interrupt"))
