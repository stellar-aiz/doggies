"""post-meeting のチェックボックス gate（#2038）— Pilot でキーを送って結末を検証する。

`docs/history/20260729_desktop-ui-uat-evidence.md` のとおり合成入力は実端末の WKWebView には届かないが、
CLI の textual App は ``run_test()`` の Pilot が実キーイベントを流せる。ここでは「何を押すと
何が返るか」を機械検証し、inline 描画（直前の console 出力を消さないこと）だけを人手に残す。
"""

from __future__ import annotations

from doggies.tui.shepherd.post_meeting_gate import ABORT_VALUE, GateOutcome, PostMeetingGateApp

LABELS = {"minutes": "議事録を作成", "slack": "Slack に投稿", "pdf": "PDF 版も作成"}
DEFAULTS = frozenset({"minutes", "slack"})


def _app(available: list[str] | None = None) -> PostMeetingGateApp:
    return PostMeetingGateApp(
        available=available or ["minutes", "slack", "pdf"],
        labels=LABELS,
        defaults=DEFAULTS,
    )


def _outcome(app: PostMeetingGateApp) -> GateOutcome:
    """``run_test()`` を抜けた後の結末。App は必ず ``exit(GateOutcome)`` で終わる。"""
    assert app.return_value is not None
    return app.return_value


def _screen(app: PostMeetingGateApp) -> list[str]:
    """実際に端末へ出る視覚行（compositor の合成結果）。

    textual に「見えている文字列を取る」public API が無いため private へ触る（``test_listen.py``
    と同じ手口）。textual の内部が変わればここが落ちるので、そのときは両方まとめて直す。
    """
    return [strip.text.rstrip() for strip in app.screen._compositor.render_strips()]


class TestInitialState:
    async def test_defaults_are_minutes_and_slack(self):
        """AC-1: 議事録 / Slack がチェック済み、PDF と「何もせず終了」は未チェック。"""
        app = _app()
        async with app.run_test(size=(80, 12)):
            assert app.checked == DEFAULTS
            rows = [line for line in _screen(app) if "] " in line]

        assert rows == [
            "> [x] 議事録を作成",
            "  [x] Slack に投稿",
            "  [ ] PDF 版も作成",
            "  [ ] 何もせず終了",
        ]

    async def test_checkbox_is_ascii(self):
        """チェック印は色ではなく ``[x]`` / ``[ ]`` で表す（色を落とした端末でも読める）。"""
        app = _app()
        async with app.run_test(size=(80, 12)):
            body = "\n".join(_screen(app))

        assert "[x]" in body and "[ ]" in body
        body.encode("cp932")  # ja-JP Windows でも書ける（#1996 / #2009）

    async def test_slack_disabled_hides_slack_row_only(self):
        """AC-10 / AC-18: Slack 無効でも PDF 行は残る。"""
        app = _app(["minutes", "pdf"])
        async with app.run_test(size=(80, 12)):
            rows = [line for line in _screen(app) if "] " in line]

        assert rows == ["> [x] 議事録を作成", "  [ ] PDF 版も作成", "  [ ] 何もせず終了"]


class TestSubmit:
    async def test_enter_only_runs_defaults(self):
        """AC-2: 起動直後の Enter だけで「議事録 + Slack」に着地する。"""
        app = _app()
        async with app.run_test(size=(80, 12)) as pilot:
            await pilot.press("enter")

        assert _outcome(app).steps == DEFAULTS
        assert _outcome(app).reason == "submitted"

    async def test_arrow_keys_and_jk_are_equivalent(self):
        """AC-3: ↑↓ と jk がどちらも同じ行へ届く。"""
        for keys in (("down", "down", "space"), ("j", "j", "space")):
            app = _app()
            async with app.run_test(size=(80, 12)) as pilot:
                await pilot.press(*keys, "enter")

            assert _outcome(app).steps == frozenset({"minutes", "slack", "pdf"})

    async def test_space_unchecks(self):
        app = _app()
        async with app.run_test(size=(80, 12)) as pilot:
            await pilot.press("space", "enter")  # 先頭（議事録）を外す

        assert _outcome(app).steps == frozenset({"slack"})

    async def test_ideographic_space_toggles_like_space(self):
        """IME がオンのまま gate に入ると Space は全角スペース（U+3000）で届く（#2387）。"""
        app = _app()
        async with app.run_test(size=(80, 12)) as pilot:
            await pilot.press("ideographic_space", "j", "j", "ideographic_space", "enter")

        assert _outcome(app).steps == frozenset({"slack", "pdf"})

    async def test_cursor_wraps_around(self):
        """k を先頭で押すと末尾（何もせず終了）へ回り込む。"""
        app = _app()
        async with app.run_test(size=(80, 12)) as pilot:
            await pilot.press("k", "space")

            assert app.checked == frozenset({ABORT_VALUE})


class TestAbortIsExclusive:
    async def test_checking_abort_clears_everything_else(self):
        """AC-4 前半: 「何もせず終了」を選ぶと他が全て外れる。"""
        app = _app()
        async with app.run_test(size=(80, 12)) as pilot:
            await pilot.press("j", "j", "j", "space")

            assert app.checked == frozenset({ABORT_VALUE})

    async def test_checking_a_step_clears_abort(self):
        """AC-4 後半: 他をチェックすると「何もせず終了」が自動で外れる。"""
        app = _app()
        async with app.run_test(size=(80, 12)) as pilot:
            await pilot.press("j", "j", "j", "space")  # 何もせず終了 ON
            await pilot.press("k", "k", "k", "space")  # 議事録 ON

            assert app.checked == frozenset({"minutes"})

    async def test_submit_with_abort_returns_empty(self):
        """AC-5: 「何もせず終了」で Enter → 空集合（理由も残る）。"""
        app = _app()
        async with app.run_test(size=(80, 12)) as pilot:
            await pilot.press("j", "j", "j", "space", "enter")

        assert _outcome(app).steps == frozenset()
        assert _outcome(app).reason == "submitted_empty"

    async def test_unchecking_everything_also_returns_empty(self):
        app = _app()
        async with app.run_test(size=(80, 12)) as pilot:
            await pilot.press("space", "j", "space", "enter")

        assert _outcome(app).steps == frozenset()
        assert _outcome(app).reason == "submitted_empty"


class TestEscapeHatches:
    async def test_q_aborts_without_enter(self):
        """AC-6: q は Enter を押さずに中止する。"""
        app = _app()
        async with app.run_test(size=(80, 12)) as pilot:
            await pilot.press("j", "space", "q")

        assert _outcome(app).steps == frozenset()
        assert _outcome(app).reason == "quit_key"

    async def test_ctrl_c_aborts(self):
        """AC-7: Ctrl+C も同じ結末だが理由は区別できる。"""
        app = _app()
        async with app.run_test(size=(80, 12)) as pilot:
            await pilot.press("ctrl+c")

        assert _outcome(app).steps == frozenset()
        assert _outcome(app).reason == "interrupt"
