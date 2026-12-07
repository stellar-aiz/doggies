"""``commands/shepherd/broadcast.py`` の characterization テスト。

domain（session.py）から移設した「助言・pre-meeting・議事録を Slack / Meeting Chat へ
どう配信するか」を、fake ``EgressChannel`` と fake meeting-chat poster で検証する。``EgressChannel`` は
同期実装を想定し driver が ``asyncio.to_thread`` で逃がすため、sync メソッドの fake で足りる。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from doggies.commands.shepherd.broadcast import ShepherdBroadcast, meeting_platform, mode_value
from doggies.domain.shepherd import events as ev
from doggies.domain.shepherd.types import (
    AgendaPosition,
    ListenSessionConfig,
    PreMeetingContext,
    PreMeetingResult,
)
from doggies.models.settings import Settings, SpecConfig
from doggies.services.runlog import RunLog
from doggies.services.notifications.protocol import Card

from .conftest import read_runlog_events

pytestmark = pytest.mark.asyncio


def _slack_api_error(code: str) -> Exception:
    # consumer には connector が正規化した失敗だけを渡す。
    from doggies.services.notifications.delivery import DeliveryError

    return DeliveryError(code)


class _FakeChannel:
    """``EgressChannel`` の記録用 fake（同期）。post/say/announce/upload の呼び出しを残す。"""

    def __init__(self, *, say_raises: Exception | None = None, upload_raises: Exception | None = None) -> None:
        self.posts: list[str] = []
        self.cards: list[Card] = []  # #409: post_card（スレッド初投稿）の記録
        self.updates: list[tuple[str, Card]] = []  # #409: update_card（実モデル名の反映）の記録
        self.says: list[Card] = []
        self.say_calls: list[tuple[str, bool]] = []  # #2196: (parent, broadcast)
        self.calls: list[str] = []  # #2196: 投稿系メソッドの呼び出し順
        self.announces: list[str] = []
        self.uploads: list[tuple[Path, str, str]] = []
        self._say_raises = say_raises
        self._upload_raises = upload_raises

    def post(self, text: str) -> str:
        self.calls.append("post")
        self.posts.append(text)
        return "1234.5678"

    def post_card(self, card: Card) -> str:
        self.calls.append("post_card")
        self.cards.append(card)
        return "1234.5678"

    def update_card(self, ref: str, card: Card) -> None:
        self.updates.append((ref, card))

    def say(self, parent: str, card: Card, *, broadcast: bool = False) -> str:
        if self._say_raises is not None:
            raise self._say_raises
        self.calls.append("say")
        self.says.append(card)
        self.say_calls.append((parent, broadcast))
        return "9.9"

    def announce(self, parent: str, text: str) -> None:
        self.announces.append(text)

    def upload(self, file_path: Path, comment: str = "", thread_ts: str = "") -> None:
        if self._upload_raises is not None:
            raise self._upload_raises
        self.calls.append("upload")
        self.uploads.append((file_path, comment, thread_ts))


class _FakeChat:
    def __init__(self, *, raises: Exception | None = None) -> None:
        self.calls: list[tuple[str, str | None]] = []
        self._raises = raises

    async def __call__(self, text: str, html: str | None) -> None:
        if self._raises is not None:
            raise self._raises
        self.calls.append((text, html))


def _cfg(**kw) -> ListenSessionConfig:
    base = dict(
        abs_dir=Path("/tmp/proj"),
        session_ts="20260608-120000",
        agent="shepherd",
        backend_name="claude",
    )
    base.update(kw)
    return ListenSessionConfig(**base)  # type: ignore[arg-type]


def _broadcast(
    channel=None, *, post_chat=None, verbose=False, parent="", abs_dir=None, join_url=None
) -> ShepherdBroadcast:
    cfg_kw = {"verbose": verbose}
    if abs_dir is not None:
        cfg_kw["abs_dir"] = abs_dir
    if join_url is not None:
        cfg_kw["join_url"] = join_url
    return ShepherdBroadcast(
        channel=channel,
        config=_cfg(**cfg_kw),
        post_chat=post_chat,
        parent=parent,
    )


class TestOpen:
    async def test_opens_thread_with_container_card(self):
        # #409: 初投稿は plain text ではなく container カード 1 個（中に table + context）。
        ch = _FakeChannel()
        b = _broadcast(ch)
        await b.open()
        assert b.parent_ref == "1234.5678"
        assert ch.posts == []  # plain post は使わない
        assert len(ch.cards) == 1
        card = ch.cards[0]
        assert [blk.kind for blk in card.blocks] == ["container"]
        container = card.blocks[0]
        assert [child.kind for child in container.blocks] == ["table", "context"]
        assert container.label == "proj 20260608_1200"  # フォルダ名 + session_ts
        assert "[議論メモ]" not in container.label
        assert container.collapsed is True  # 既定は畳む（#2196）
        assert card.fallback == "proj 20260608_1200"

    async def test_open_card_carries_models_and_env(self):
        ch = _FakeChannel()
        b = _broadcast(ch)
        await b.open()
        container = ch.cards[0].blocks[0]
        table, context = container.blocks
        assert table.columns == ("phase", "model")
        assert table.rows == (
            ("pre-meeting", "opus"),
            ("post-meeting", "opus"),
        )
        lines = context.text.splitlines()
        assert [line.split(":")[0] for line in lines] == [
            "- *mode*",
            "- *$USER*",
            "- *backend*",
            "- *lang*",
        ]
        assert "- *mode*: listen" in lines
        assert "- *backend*: claude" in lines
        # 第 1 報で落とした 2 項目と、効かなくなった stt（#50）が復活していないこと
        assert "stt" not in context.text
        assert "system_audio" not in context.text
        assert "agent" not in context.text

    async def test_no_channel_is_noop(self):
        b = _broadcast(None)
        await b.open()
        assert b.parent_ref == ""

    async def test_open_failure_is_soft(self):
        class _Boom(_FakeChannel):
            def post_card(self, card: Card) -> str:
                raise RuntimeError("network")

        b = _broadcast(_Boom())
        await b.open()  # 例外を伝播しない
        assert b.parent_ref == ""


class TestMarkAbandoned:
    """#2196: 途中で終わった run の初投稿を「⛔️ 途中中断…」に 1 回だけ書き換える。"""

    @staticmethod
    def _events(runlog) -> list[dict]:
        return read_runlog_events(runlog.dir)

    # AC-3
    async def test_rewrites_initial_post_to_context_line(self, tmp_path):
        from doggies.commands.shepherd.broadcast import ABANDONED_TEXT

        ch = _FakeChannel()
        b = _broadcast(ch, parent="1.1")
        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
            await b.mark_abandoned("gate_submitted_empty")
            events = self._events(runlog)
        assert len(ch.updates) == 1
        ref, card = ch.updates[0]
        assert ref == "1.1"
        assert [(blk.kind, blk.text) for blk in card.blocks] == [("context", ABANDONED_TEXT)]
        assert ABANDONED_TEXT == "⛔️ 途中中断あるいは何もせず終了しました"
        assert card.fallback == ABANDONED_TEXT
        marked = [e for e in events if e["event"] == "slack_thread_marked_abandoned"]
        assert [e["payload"] for e in marked] == [{"reason": "gate_submitted_empty", "thread_ts": "1.1"}]

    # AC-4
    async def test_second_call_is_skipped_as_already_marked(self, tmp_path):
        ch = _FakeChannel()
        b = _broadcast(ch, parent="1.1")
        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
            await b.mark_abandoned("interrupted")
            await b.mark_abandoned("error")
            events = self._events(runlog)
        assert len(ch.updates) == 1
        skipped = [e["payload"] for e in events if e["event"] == "slack_thread_mark_abandoned_skipped"]
        assert skipped == [{"reason": "already_marked", "requested": "error"}]

    # AC-4
    @pytest.mark.parametrize(
        ("channel", "parent", "expected"), [(None, "1.1", "no_channel"), ("fake", "", "no_parent")]
    )
    async def test_noop_without_channel_or_parent(self, tmp_path, channel, parent, expected):
        ch = _FakeChannel() if channel == "fake" else None
        b = _broadcast(ch, parent=parent)
        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
            await b.mark_abandoned("interrupted")  # 例外にならない
            events = self._events(runlog)
        if ch is not None:
            assert ch.updates == []
        skipped = [e["payload"]["reason"] for e in events if e["event"] == "slack_thread_mark_abandoned_skipped"]
        assert skipped == [expected]

    # #2603 AC-1 / AC-2 / AC-3: どの宛先にも届かなかった書き換えは「書き換えた」と記録しない
    @pytest.mark.parametrize(
        ("scenario", "expected"),
        [("unsupported", "unsupported"), ("missing_parent", "missing_parent")],
    )
    async def test_undelivered_rewrite_is_logged_as_skipped(self, tmp_path, scenario, expected):
        from doggies.services.notifications.delivery import Destination, Notifications, single_destination
        from doggies.services.notifications.protocol import UnsupportedOperation

        class _NoUpdate(_FakeChannel):
            def update_card(self, ref: str, card: Card) -> None:
                raise UnsupportedOperation("update_card")

        ch = _NoUpdate() if scenario == "unsupported" else _FakeChannel()
        fake: Any = ch  # 記録用 fake は EgressChannel 全体を実装しない
        _, parent = single_destination(fake, "1.1")  # 参照の封筒は宛先 "default" のぶんだけ
        dest_id = "default" if scenario == "unsupported" else "other"
        b = _broadcast(Notifications((Destination(dest_id, "notification", fake),)), parent=parent)
        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
            await b.mark_abandoned("interrupted")
            events = self._events(runlog)
        names = [e["event"] for e in events]
        assert "slack_thread_marked_abandoned" not in names
        skipped = [e["payload"] for e in events if e["event"] == "slack_thread_mark_abandoned_skipped"]
        assert skipped == [{"reason": expected, "requested": "interrupted"}]
        assert ch.updates == []

    async def test_delivered_rewrite_through_notifications_is_marked(self, tmp_path):
        from doggies.services.notifications.delivery import single_destination

        ch = _FakeChannel()
        fake: Any = ch
        sender, parent = single_destination(fake, "1.1")
        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
            await _broadcast(sender, parent=parent).mark_join_failed("audio_never_ready")
            events = self._events(runlog)
        assert len(ch.updates) == 1
        assert [e["payload"]["reason"] for e in events if e["event"] == "slack_thread_marked_join_failed"] == [
            "audio_never_ready"
        ]
        assert not [e for e in events if e["event"] == "slack_thread_mark_abandoned_skipped"]

    async def test_update_failure_is_soft(self):
        class _Boom(_FakeChannel):
            def update_card(self, ref: str, card: Card) -> None:
                raise RuntimeError("network")

        await _broadcast(_Boom(), parent="1.1").mark_abandoned("error")  # 例外を伝播しない


class TestOnSlackStepSkipped:
    """#2196 AC-11: 「Slack に投稿」未選択は初投稿を書き換えず、スレッドに reply する。"""

    async def test_announces_skip_without_rewriting(self, tmp_path):
        ch = _FakeChannel()
        b = _broadcast(ch, parent="1.1")
        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
            await b.on_slack_step_skipped()
            lines = runlog.events_path.read_text(encoding="utf-8").splitlines()
        assert ch.announces == ["✅ 通知先への投稿はスキップされました"]
        assert ch.updates == []
        skipped = [ln for ln in lines if '"slack_minutes_skipped"' in ln]
        assert len(skipped) == 1 and '"step_not_selected"' in skipped[0]


class TestNoInMeetingAdvice:
    """#3185: 会議中の助言は無くなった。worker の観測 event は Slack にも会議チャットにも出ない。"""

    async def test_pre_meeting_is_never_posted(self):
        ch = _FakeChannel()
        chat = _FakeChat()
        b = _broadcast(ch, post_chat=chat, parent="1.1")
        ctx = PreMeetingContext(
            root_question="RQ",
            day_one_hypothesis=["h1"],
            recent_decisions=["d1"],
            suggested_agenda=["Q1"],
            position_to_agenda=[AgendaPosition(position="P1", reasons=["r1"])],
        )
        await b.handle(ev.PreMeetingLoaded(PreMeetingResult(context=ctx)))
        await b.handle(ev.PreMeetingLoaded(PreMeetingResult(invalid_response="garbage")))
        assert (ch.says, ch.announces, chat.calls) == ([], [], [])

    async def test_broadcast_has_no_advice_entry_point(self):
        b = _broadcast(_FakeChannel())
        assert not hasattr(b, "on_advice")
        assert not hasattr(b, "on_pre_meeting")


_STRUCTURED_SUMMARY = "背景: 前提確認\nトピック: 予算配分\n議論の流れ: 前年比を確認した\n結論: 再試算する"


class TestMinutesSummaryCard:
    """#2196 AC-18: 議論サマリカードの描画（実描画 JSON の並び）。"""

    async def test_structured_card_renders_in_order(self):
        """Block Kit への描画は Slack connector の repo が確かめる（#2495）。ここでは Card の並びと中身。"""
        from doggies.commands.shepherd.broadcast import _minutes_summary_card
        from doggies.domain.shepherd.parsers import parse_minutes_summary

        summary = parse_minutes_summary(_STRUCTURED_SUMMARY)
        assert summary is not None
        card = _minutes_summary_card(summary, "20260608_1200", "20260608_1200_定例")
        blocks = card.blocks
        assert [blk.kind for blk in blocks] == [
            "header",
            "context",
            "section",
            "section",
            "section",
            "section",
            "context",
        ]
        assert blocks[0].text == "📝 議論サマリ"
        assert blocks[1].text == "20260608_1200 · 20260608_1200_定例"
        assert [(blk.label, blk.text) for blk in blocks[2:6]] == [
            ("背景", "前提確認"),
            ("トピック", "予算配分"),
            ("議論の流れ", "前年比を確認した"),
            ("結論", "再試算する"),
        ]
        assert blocks[6].text == "📎 議事録はこのスレッドに添付しています"
        assert card.fallback == "📝 議論サマリ — 20260608_1200_定例"

    async def test_raw_card_omits_empty_section_and_truncates_long_text(self):
        from doggies.commands.shepherd.broadcast import _minutes_summary_card

        empty = _minutes_summary_card("  ", "s", "stem")
        assert [blk.kind for blk in empty.blocks] == ["header", "context", "context"]
        long = _minutes_summary_card("あ" * 5000, "s", "stem")
        (section,) = [blk for blk in long.blocks if blk.kind == "section"]
        assert len(section.text) == 3000 and section.text.endswith("…")


class TestOnMinutes:
    async def test_replies_summary_and_minutes_into_initial_thread(self, tmp_path):
        """#2196 AC-13: 初投稿スレッドへサマリカードを also send to channel で reply し、続けて議事録を添付する。

        チャンネル直下に新しい親投稿（``post`` / ``post_card``）は作らない。
        """
        ch = _FakeChannel()
        b = _broadcast(ch, parent="1.1", abs_dir=tmp_path)
        f = tmp_path / "1_Communication" / "Minutes" / "20260608_topic.md"
        f.parent.mkdir(parents=True)
        f.write_text("# m\n", encoding="utf-8")
        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
            assert await b.on_minutes(f, _STRUCTURED_SUMMARY) is None
            lines = runlog.events_path.read_text(encoding="utf-8").splitlines()
        assert ch.calls == ["say", "upload"]
        assert ch.say_calls == [("1.1", True)]
        assert ch.posts == [] and ch.cards == []
        up_path, comment, up_thread = ch.uploads[0]
        assert (up_path, comment, up_thread) == (f, "📎 議事録", "1.1")
        posted = [json.loads(ln)["payload"] for ln in lines if '"slack_minutes_posted"' in ln]
        # 記録の thread_ts は宛先ごとの参照を包んだ封筒（#2495）。
        assert posted == [
            {
                "file": "20260608_topic.md",
                "thread_ts": 'doggies-notification-v2:{"default": {"c": "", "r": "1.1"}}',
                "reply_broadcast": True,
            }
        ]
        assert not any('"minutes_summary_unstructured"' in ln for ln in lines)

    async def test_without_initial_thread_opens_its_own_thread(self, tmp_path):
        """#2196 AC-14: 初投稿が無い run は従来どおり親を立ててそのスレッドへ添付する（議事録を失わない）。"""
        ch = _FakeChannel()
        b = _broadcast(ch, parent="", abs_dir=tmp_path)
        f = tmp_path / "1_Communication" / "Minutes" / "20260608_np.md"
        f.parent.mkdir(parents=True)
        f.write_text("# m\n", encoding="utf-8")
        assert await b.on_minutes(f, _STRUCTURED_SUMMARY) is None
        assert ch.calls == ["post_card", "upload"]
        assert ch.cards[0].fallback == "📝 議論サマリ — 20260608_np"
        assert ch.uploads[0][2] == "1234.5678"

    async def test_unstructured_summary_still_posts_raw_card(self, tmp_path):
        """#2196 AC-17: 4 欄に読めない要約でも配信は止めず、RunLog には長さだけを残す（本文を載せない）。"""
        ch = _FakeChannel()
        b = _broadcast(ch, parent="1.1", abs_dir=tmp_path)
        f = tmp_path / "1_Communication" / "Minutes" / "20260608_raw.md"
        f.parent.mkdir(parents=True)
        f.write_text("# m\n", encoding="utf-8")
        raw = "1. 旧形式の要約\n2. 番号付き"
        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
            assert await b.on_minutes(f, raw) is None
            lines = runlog.events_path.read_text(encoding="utf-8").splitlines()
        sections = [blk for blk in ch.says[0].blocks if blk.kind == "section"]
        assert [(blk.label, blk.text) for blk in sections] == [("", raw)]
        unstructured = [json.loads(ln) for ln in lines if '"minutes_summary_unstructured"' in ln]
        assert len(unstructured) == 1
        assert unstructured[0]["level"] == "warn"
        assert unstructured[0]["payload"] == {"length": len(raw)}
        assert ch.uploads[0][2] == "1.1"

    async def test_missing_minutes_never_announces_completion(self):
        """#1700 AC-4: 議事録が無いのに「会議後処理完了」を出さない。

        これが本件の losses の一つ — 議事録ゼロで終わった会議が Slack 上では成功に見え、
        再実行の判断を妨げた。呼び出し側の契約では到達しないが、防御的に来ても失敗として返す。
        """
        ch = _FakeChannel()
        b = _broadcast(ch, parent="1.1")
        reason = await b.on_minutes(None, "fallback body")
        assert ch.posts == []
        assert ch.announces == []
        assert ch.uploads == []
        assert reason == "minutes_path_not_resolved"

    async def test_post_failure_falls_back_to_thread(self, tmp_path):
        ch = _FakeChannel(say_raises=RuntimeError("Slack API エラー: invalid_auth"))
        b = _broadcast(ch, parent="1.1", abs_dir=tmp_path)
        f = tmp_path / "1_Communication" / "Minutes" / "20260608_x.md"
        f.parent.mkdir(parents=True)
        f.write_text("# x\n", encoding="utf-8")
        await b.on_minutes(f, "fallback body")
        assert any("会議後処理完了" in a for a in ch.announces)

    async def test_upload_failure_keeps_post(self, tmp_path):
        """添付失敗は soft-fail。親投稿（議事録の告知）自体は壊さない。"""
        ch = _FakeChannel(upload_raises=RuntimeError("upload boom"))
        b = _broadcast(ch, parent="1.1", abs_dir=tmp_path)
        f = tmp_path / "1_Communication" / "Minutes" / "20260608_u.md"
        f.parent.mkdir(parents=True)
        f.write_text("# u\n", encoding="utf-8")
        await b.on_minutes(f, "fallback body")
        assert len(ch.says) == 1  # サマリの reply は残る
        assert ch.uploads == []  # 添付は失敗（記録されない）
        assert ch.announces == []  # post は成功なので fallback announce はしない

    async def test_no_channel_skips(self):
        b = _broadcast(None, parent="1.1")
        await b.on_minutes(Path("/tmp/x.md"), "fb")  # no-op, 例外なし


def _trial_settings() -> Settings:
    return Settings(spec=SpecConfig(mode="trial"))


class TestOnMinutesTrialPdf:
    """#867: トライアル運用では議事録を PDF 化して添付（folder の .md を露出させない）。"""

    async def test_trial_attaches_pdf(self, tmp_path):
        ch = _FakeChannel()
        b = _broadcast(ch, parent="1.1", abs_dir=tmp_path)
        f = tmp_path / "1_Communication" / "Minutes" / "20260626_t.md"
        f.parent.mkdir(parents=True)
        f.write_text(
            "# 会議\n\n## 要点\n\n- **重要**な決定\n\n| # | 概要 |\n|---|---|\n| 1 | やること |\n",
            encoding="utf-8",
        )
        with patch("doggies.commands.shepherd.broadcast.find_org_settings", return_value=_trial_settings()):
            await b.on_minutes(f, "要約")
        assert len(ch.uploads) == 1
        up_path, _comment, _thread = ch.uploads[0]
        assert up_path.suffix == ".pdf" and up_path.exists()
        # サマリカードには議事録 stem が出る（添付は PDF だが本文 stem は md 由来）
        assert ch.says[0].fallback == "📝 議論サマリ — 20260626_t"

    async def test_non_trial_attaches_md(self, tmp_path):
        ch = _FakeChannel()
        b = _broadcast(ch, parent="1.1", abs_dir=tmp_path)
        f = tmp_path / "1_Communication" / "Minutes" / "20260626_n.md"
        f.parent.mkdir(parents=True)
        f.write_text("# m\n", encoding="utf-8")
        with patch("doggies.commands.shepherd.broadcast.find_org_settings", return_value=None):
            await b.on_minutes(f, "fb")
        assert ch.uploads[0][0] == f  # 通常運用は従来どおり .md 添付

    async def test_trial_pdf_failure_falls_back_to_md(self, tmp_path):
        ch = _FakeChannel()
        b = _broadcast(ch, parent="1.1", abs_dir=tmp_path)
        f = tmp_path / "1_Communication" / "Minutes" / "20260626_e.md"
        f.parent.mkdir(parents=True)
        f.write_text("# m\n", encoding="utf-8")
        with (
            patch("doggies.commands.shepherd.broadcast.find_org_settings", return_value=_trial_settings()),
            patch("doggies.services.markdown_pdf.render_minutes_pdf", side_effect=RuntimeError("boom")),
        ):
            await b.on_minutes(f, "fb")
        assert ch.uploads[0][0] == f  # PDF 生成失敗 → md 添付に degrade（soft-fail）


class TestHandle:
    async def test_session_started_opens_the_thread(self):
        ch = _FakeChannel()
        b = _broadcast(ch)
        await b.handle(ev.SessionStarted(project_name="p", session_ts="20260608-120000"))
        assert ch.cards  # open（#409 で post → post_card）

    async def test_ignores_unrelated_events(self):
        ch = _FakeChannel()
        b = _broadcast(ch, parent="1.1")
        await b.handle(ev.TranscriptLine("[onsite] hi"))
        await b.handle(ev.Thinking())
        assert not (ch.posts or ch.says or ch.announces or ch.uploads)


class TestJoinOutcomeSurfacing:
    """#785: TUI が無い経路（``--json``）でも参加確定 / 音声ソース失敗を Slack に出す。"""

    async def test_bot_joined_is_announced(self):
        ch = _FakeChannel()
        b = _broadcast(ch, parent="P1")
        await b.handle(ev.BotJoined(provider="teams"))
        assert any("参加しました" in a and "teams" in a for a in ch.announces)

    async def test_audio_source_failed_is_announced(self):
        ch = _FakeChannel()
        b = _broadcast(ch, parent="P1")
        await b.handle(ev.AudioSourceFailed(error="会議への参加を拒否されました"))
        assert any("準備できませんでした" in a and "拒否" in a for a in ch.announces)

    async def test_failure_without_channel_is_soft_noop(self):
        b = _broadcast(None, parent="P1")
        await b.handle(ev.AudioSourceFailed(error="x"))  # 例外を伝播しないこと


class TestEgressAnchorRouting:
    """#826: join のメンションスレッドへ終端シグナルを announce する。

    egress_anchor（= 通知先の既存スレッド ref）を parent に渡した broadcast が
    正しいスレッドへ announce し、新規スレッドを開設しないことを検証する。
    """

    class _TrackingChannel(_FakeChannel):
        """announce の parent も記録する拡張 fake。"""

        def __init__(self) -> None:
            super().__init__()
            self.announce_calls: list[tuple[str, str]] = []

        def announce(self, parent: str, text: str) -> None:
            self.announce_calls.append((parent, text))
            self.announces.append(text)

    # AC-1
    async def test_audio_source_failed_announces_to_mention_thread(self):
        ch = self._TrackingChannel()
        b = _broadcast(ch, parent="mention_ts_001")
        await b.handle(ev.AudioSourceFailed(error="declined"))
        assert len(ch.announce_calls) == 1
        parent_ref, text = ch.announce_calls[0]
        assert parent_ref == "mention_ts_001"
        assert "準備できませんでした" in text

    # AC-2
    async def test_auto_exit_idle_announces_to_mention_thread(self):
        ch = self._TrackingChannel()
        b = _broadcast(ch, parent="mention_ts_001")
        await b.handle(ev.AutoExitIdle(idle_s=300.0))
        assert len(ch.announce_calls) == 1
        parent_ref, text = ch.announce_calls[0]
        assert parent_ref == "mention_ts_001"
        assert "自動退出" in text or "無音" in text

    # AC-3
    async def test_auto_exit_max_duration_announces_to_mention_thread(self):
        ch = self._TrackingChannel()
        b = _broadcast(ch, parent="mention_ts_001")
        await b.handle(ev.AutoExitMaxDuration(elapsed_s=5400.0))
        assert len(ch.announce_calls) == 1
        parent_ref, text = ch.announce_calls[0]
        assert parent_ref == "mention_ts_001"
        assert "退出" in text

    # AC-4: IdleExitWarning は meeting chat へ（announce には出ない）
    async def test_idle_exit_warning_goes_to_chat_not_announce(self):
        ch = self._TrackingChannel()
        chat = _FakeChat()
        b = _broadcast(ch, parent="mention_ts_001", post_chat=chat)
        await b.handle(ev.IdleExitWarning(remaining_s=120.0))
        assert ch.announce_calls == []
        assert len(chat.calls) == 1

    # AC-5: SessionStarted で pre-set parent を維持し新規スレッドを開設しない
    async def test_session_started_reuses_preset_parent_no_new_thread(self):
        ch = self._TrackingChannel()
        b = _broadcast(ch, parent="mention_ts_001")
        await b.handle(ev.SessionStarted(project_name="p", session_ts="20260608-120000"))
        assert b.parent_ref == "mention_ts_001"
        assert ch.posts == []  # channel.post が呼ばれていない（新規スレッド未開設）


class TestOnMinutesFailureReturn:
    """#1365: ``on_minutes()`` の戻り値で soft-fail を呼び出し元（post-meeting）へ伝える。"""

    async def _minutes_file(self, tmp_path, name: str) -> Path:
        f = tmp_path / "1_Communication" / "Minutes" / name
        f.parent.mkdir(parents=True)
        f.write_text("# m\n", encoding="utf-8")
        return f

    # AC-1
    async def test_post_failure_returns_reason_and_runlog_stays_warn(self, tmp_path):
        ch = _FakeChannel(say_raises=_slack_api_error("channel_not_found"))
        b = _broadcast(ch, parent="1.1", abs_dir=tmp_path)
        f = await self._minutes_file(tmp_path, "20260725_x.md")
        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
            result = await b.on_minutes(f, "fallback body")
            lines = runlog.events_path.read_text(encoding="utf-8").strip().splitlines()
        assert result == "default: channel_not_found"  # 失敗した宛先の名前を添える（#2495）
        matched = [ln for ln in lines if '"slack_minutes_post_failed"' in ln]
        assert len(matched) == 1
        assert '"level": "warn"' in matched[0]  # 既存挙動の回帰なし

    async def test_success_returns_none(self, tmp_path):
        ch = _FakeChannel()
        b = _broadcast(ch, parent="1.1", abs_dir=tmp_path)
        f = await self._minutes_file(tmp_path, "20260725_ok.md")
        result = await b.on_minutes(f, "fallback body")
        assert result is None

    # AC-3 (裏面): 成功時は failure_summary も空のまま（on_minutes は _failures を汚さない）
    async def test_success_does_not_pollute_failure_summary(self, tmp_path):
        ch = _FakeChannel()
        b = _broadcast(ch, parent="1.1", abs_dir=tmp_path)
        f = await self._minutes_file(tmp_path, "20260725_ok2.md")
        await b.on_minutes(f, "fallback body")
        assert b.failure_summary() is None

    async def test_upload_failure_also_returns_reason(self, tmp_path):
        ch = _FakeChannel(upload_raises=_slack_api_error("channel_not_found"))
        b = _broadcast(ch, parent="1.1", abs_dir=tmp_path)
        f = await self._minutes_file(tmp_path, "20260725_u.md")
        result = await b.on_minutes(f, "fallback body")
        assert result == "default: channel_not_found"  # 失敗した宛先の名前を添える（#2495）

    async def test_upload_failure_still_records_posted_runlog(self, tmp_path):
        """親投稿自体は成功しているので、添付だけ失敗しても ``slack_minutes_posted`` は従来どおり
        記録される（回帰防止: 戻り値追加のために早期 return してこのイベントを飲み込まないこと）。"""
        ch = _FakeChannel(upload_raises=_slack_api_error("channel_not_found"))
        b = _broadcast(ch, parent="1.1", abs_dir=tmp_path)
        f = await self._minutes_file(tmp_path, "20260725_u2.md")
        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
            await b.on_minutes(f, "fallback body")
            lines = runlog.events_path.read_text(encoding="utf-8").strip().splitlines()
        assert sum('"slack_minutes_posted"' in ln for ln in lines) == 1
        assert sum('"slack_minutes_upload_failed"' in ln for ln in lines) == 1

    # AC-6: 送信側が RuntimeError を投げても同じ error コード文字列が拾える
    async def test_runtime_error_reason_contains_same_code(self, tmp_path):
        ch = _FakeChannel(say_raises=RuntimeError("Slack API エラー: channel_not_found"))
        b = _broadcast(ch, parent="1.1", abs_dir=tmp_path)
        f = await self._minutes_file(tmp_path, "20260725_rt.md")
        result = await b.on_minutes(f, "fallback body")
        assert result is not None
        assert "channel_not_found" in result

    # AC-7: channel=None は従来どおり静かに skip（戻り値も failure_summary も汚れない）
    async def test_no_channel_returns_none_and_no_failure_recorded(self):
        b = _broadcast(None, parent="1.1")
        result = await b.on_minutes(Path("/tmp/x.md"), "fb")
        assert result is None
        assert b.failure_summary() is None


class TestSessionFailureSummary:
    """#1365 AC-5: listen セッション中の soft-fail はセッション終了時に1ブロックで要約される。"""

    async def test_open_failure_accumulates_and_summarizes(self):
        class _Boom(_FakeChannel):
            def post_card(self, card: Card) -> str:
                raise _slack_api_error("channel_not_found")

        b = _broadcast(_Boom())  # parent="" のため open() が実際に post_card を試みる
        await b.open()
        summary = b.failure_summary()
        assert summary is not None
        assert "channel_not_found" in summary
        assert "スレッド開設" in summary

    async def test_no_failures_summary_is_none(self):
        b = _broadcast(_FakeChannel())
        await b.open()  # 成功
        assert b.failure_summary() is None

    async def test_multiple_failures_all_present_in_one_block(self):
        class _Boom(_FakeChannel):
            def announce(self, parent: str, text: str) -> None:
                raise RuntimeError("Slack API エラー: rate_limited")

        b = _broadcast(_Boom(), parent="1.1")
        await b.on_bot_joined("teams")
        await b.on_audio_source_failed("invalid_auth")
        summary = b.failure_summary()
        assert summary is not None
        assert summary.count("投稿:") == 2
        assert "rate_limited" in summary

    # AC-7: channel=None のときは open/_say/_announce のどれも失敗を蓄積しない
    async def test_channel_none_accumulates_nothing(self):
        b = _broadcast(None)
        await b.open()
        await b.handle(ev.BotJoined(provider="teams"))
        assert b.failure_summary() is None


class TestModelResolved:
    """実モデル観測は初投稿カードを書き換えない。"""

    async def test_update_card_called_once_with_resolved_model(self):
        ch = _FakeChannel()
        b = _broadcast(ch)
        await b.open()
        await b.handle(ev.ModelResolved(phase="pre", model="claude-sonnet-5"))
        assert ch.updates == []

    async def test_unset_phases_are_filled_with_resolved_model(self):
        ch = _FakeChannel()
        b = ShepherdBroadcast(channel=ch, config=_cfg())
        await b.open()
        assert b._initial_card().blocks[0].blocks[0].rows == (
            ("pre-meeting", "opus"),
            ("post-meeting", "opus"),
        )
        await b.handle(ev.ModelResolved(phase="pre", model="claude-sonnet-5"))
        assert ch.updates == []

    async def test_second_resolution_is_ignored(self):
        ch = _FakeChannel()
        b = _broadcast(ch)
        await b.open()
        await b.handle(ev.ModelResolved(phase="pre", model="claude-sonnet-5"))
        await b.handle(ev.ModelResolved(phase="in", model="claude-opus-5"))
        assert ch.updates == []

    async def test_never_resolved_leaves_card_untouched(self):
        ch = _FakeChannel()
        b = _broadcast(ch)
        await b.open()
        assert ch.updates == []

    async def test_update_failure_is_soft(self):
        class _Boom(_FakeChannel):
            def update_card(self, ref: str, card: Card) -> None:
                raise RuntimeError("network")

        b = _broadcast(_Boom())
        await b.open()
        await b.handle(ev.ModelResolved(phase="pre", model="m"))  # 例外を伝播しない


class TestModeValue:
    """#409: mode 行（TUI meta ペインと Slack 初投稿が共有する表記）。"""

    async def test_listen(self):
        assert mode_value(_cfg()) == "listen"

    async def test_join_teams_and_google_meet(self):
        """#50 AC-5: 会議サービスの名前は参加処理の名前（teams / google_meet）。 # [LOGIC]"""
        assert mode_value(_cfg(join_url="https://teams.microsoft.com/l/meetup/x")) == "join | teams"
        assert mode_value(_cfg(join_url="https://meet.google.com/abc-defg-hij")) == "join | google_meet"

    async def test_meeting_platform_names_the_joiner(self):
        """#50 AC-5: Teams は teams、Google Meet は google_meet、対応していない URL は other。 # [LOGIC]"""
        assert meeting_platform("https://teams.microsoft.com/meet/1?p=x") == "teams"
        assert meeting_platform("https://teams.live.com/meet/1") == "teams"
        assert meeting_platform("https://meet.google.com/abc-defg-hij") == "google_meet"
        assert meeting_platform("https://example.com/x") == "other"

    async def test_google_meet_start_post_shows_google_meet(self):
        """#50 AC-5: Slack の初投稿の mode 行と見出しの本文も google_meet になる。 # [LOGIC]"""
        ch = _FakeChannel()
        b = _broadcast(ch, join_url="https://meet.google.com/abc-defg-hij")
        await b.open()
        container = ch.cards[0].blocks[0]
        assert container.text == "join | google_meet"
        assert "- *mode*: join | google_meet" in container.blocks[1].text.splitlines()

    async def test_join_url_never_leaks_into_mode(self):
        url = "https://teams.microsoft.com/meet/secret-123?p=abc"
        assert "secret-123" not in mode_value(_cfg(join_url=url))
