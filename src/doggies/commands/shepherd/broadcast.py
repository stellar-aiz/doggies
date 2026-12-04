"""shepherd の告知・議事録を人間向けサーフェスへ配信する driver（provider 非依存）。

shepherd の通知 driver。``services/slack`` の汎用
``EgressChannel`` だけに依存し、Slack も Block Kit も知らない（#624 の設計哲学を shepherd に展開）。
責務は 3 つ:

1. domain の結果（議事録の要約など）→ 汎用 ``Card``（一方向リッチ表示）へ **翻訳**
2. ``EgressChannel`` への投稿（スレッド開設・告知・議事録アップロード）を駆動
3. 会議プラットフォームの Meeting Chat（join モードのみ）への投稿（無音退出の予告）

会議中の助言の配信（Slack カード・会議チャットへの貼り付け）は #3185 で無くなった。

domain（``session.py``）は Slack も Meeting Chat も知らず、provider 中立な ``ShepherdEvent`` を
発火するだけ。本 driver がそれを受けて「どこに・どう見せるか」を決める。``EgressChannel`` は同期実装
（``SlackChannel``）なので、async なセッションループを塞がないよう ``asyncio.to_thread`` で逃がす。
"""

from __future__ import annotations

import asyncio
import getpass
import logging
from pathlib import Path
from urllib.parse import urlparse
from typing import Awaitable, Callable

from doggies.commands.console_encoding import MARK_WARN
from doggies.domain.shepherd import events as ev
from doggies.domain.shepherd.events import ShepherdEvent
from doggies.domain.shepherd.parsers import MINUTES_SUMMARY_LABELS, parse_minutes_summary
from doggies.domain.shepherd.types import (
    ListenSessionConfig,
    MinutesSummary,
    session_stamp,
)
from doggies.commands.shepherd.stages import SHEPHERD_POST_MEETING, SHEPHERD_PRE_MEETING
from doggies.services.config import find_org_settings
from doggies.services.runlog import current_runlog
from doggies.services.notifications import Block, Card, EgressChannel
from doggies.services.notifications.delivery import Notifications, single_destination

log = logging.getLogger(__name__)

# Meeting Chat 投稿先（join モード時の browser paste）。text と任意の簡易 HTML を受ける async callable。
MeetingChatPoster = Callable[[str, str | None], Awaitable[None]]


def _record_runlog(name: str, *, stage: str, level: str = "info", **payload: object) -> None:
    """副作用の成否を ``events.jsonl`` に残す（後追い検証用）。RunLog が無ければ no-op。"""
    runlog = current_runlog()
    if runlog is not None:
        runlog.event_sync(name, stage=stage, level=level, **payload)


def _error_reason(exc: Exception) -> str:
    """connector が秘匿情報を除いた失敗理由を返す。"""
    return str(exc) or type(exc).__name__


# 診断コマンドへの導線（#1365）。議事録個別失敗（render_minutes_failure）とセッション要約
# （failure_summary）の両方から参照するので、文言の drift を避けるため定数化する。
_DIAGNOSE_HINT = "`doggies connector test <名前>` で通知先を診断できます（名前は `doggies connector list`）"

#: 途中で終わった run の初投稿を書き換える文言（#2196）。薄い context 1 行で「起動した」表示を上書きする。
ABANDONED_TEXT = "⛔️ 途中中断あるいは何もせず終了しました"
#: 会議に入れないまま終わった run の初投稿を書き換える文言（#2201）。「途中で止まった」とは別物なので
#: ``ABANDONED_TEXT`` と分ける — 読者が Slack だけ見て「入れなかったのか、入ってから落ちたのか」を判別できる。
JOIN_FAILED_TEXT = "⛔️ 会議に入れませんでした"
#: 初投稿へ添える失敗理由の上限（文字数）。薄い context 1 行に収める。
_JOIN_FAILED_DETAIL_LIMIT = 200


def _truncate(text: str, limit: int) -> str:
    """``limit`` を超えたら末尾を省略記号に畳む（Slack の 1 ブロックに収める）。"""
    return text if len(text) <= limit else text[: limit - 1] + "…"


#: 「Slack に投稿」を外して議事録だけ作った run で、初投稿スレッドに残す reply（#2196）。
SLACK_STEP_SKIPPED_TEXT = "✅ 通知先への投稿はスキップされました"


def render_minutes_failure(reason: str) -> str:
    """議事録 Slack 投稿失敗を端末に出す定型文（#1365）。

    ``PostMeetingStepFailed("slack", …)`` の console renderer（``post_meeting._render_step_failed``）が
    使う（#2072）。post-meeting のどの入口（in-process / confined / container join 後の host egress）も
    その event を通るので、文言はここ 1 箇所に置く。
    """
    return (
        f"[yellow]{MARK_WARN} 通知先への投稿に失敗しました: {reason}[/]\n"
        f"  [dim]→ {_DIAGNOSE_HINT}（議事録は 1_Communication/Minutes/ に保存済みです）[/]"
    )


# ---------------------------------------------------------------------------
# 翻訳: domain 型 → 汎用 Card / Meeting Chat テキスト
# ---------------------------------------------------------------------------


#: Block Kit の section text の上限（文字数）。構造化できなかった要約を 1 section に入れるときの切り詰め先（#2196）。
_SECTION_TEXT_LIMIT = 3000


def _minutes_summary_card(summary: MinutesSummary | str, stamp: str, stem: str) -> Card:
    """議論サマリのカード（#2196）。初投稿スレッドへの reply として also send to channel で出す。

    ``summary`` が型付き 4 欄なら欄ごとの section、構造化できなかった生テキストなら 1 section に入れる
    （空なら section を置かない。Slack は空 text の section を ``invalid_blocks`` で拒否する）。
    """
    if isinstance(summary, MinutesSummary):
        body = tuple(
            Block(kind="section", label=label, text=getattr(summary, field))
            for label, field in MINUTES_SUMMARY_LABELS.items()
        )
    else:
        raw = _truncate(summary.strip(), _SECTION_TEXT_LIMIT)
        body = (Block(kind="section", text=raw),) if raw else ()
    return Card(
        blocks=(
            Block(kind="header", text="📝 議論サマリ"),
            Block(kind="context", text=f"{stamp} · {stem}"),
            *body,
            Block(kind="context", text="📎 議事録はこのスレッドに添付しています"),
        ),
        fallback=f"📝 議論サマリ — {stem}",
    )


def meeting_platform(join_url: str) -> str:
    """join URL から会議 platform 名を引く。URL 自体は表に出さない（#409）。

    公開ヘルパなのは、``container.py`` が wire の ``bot_joined`` に載せる provider 名を同じ判定で
    引くため（#2203）。表記が 2 か所で割れないようにする。

    判定粒度は ``ZoomJoiner.matches``（``browser.py``）に合わせて **hostname だけ**を見る。
    URL 全体の部分一致だと、クエリに他サービスのドメインが混ざったときに誤判定する。
    表示のためだけに browser モジュール（playwright 側）へ依存させたくないので、
    実装は共有せず判定粒度だけ揃える。
    """
    host = (urlparse(join_url).hostname or "").lower()
    return "zoom" if "zoom.us" in host else "teams"


def mode_value(config: ListenSessionConfig) -> str:
    """セッションの駆動モードを 1 行で表す（``listen`` / ``join | zoom``）。

    TUI meta ペインと Slack 初投稿の両方がこれを使い、表記が drift しないようにする（#409）。
    """
    parts = ["listen"] if config.join_url is None else ["join", meeting_platform(config.join_url)]
    return " | ".join(parts)


# モデル未解決（``model=None`` を渡し backend の既定に委ねている）ことを表す表示値。
# ``doggies models list`` の source="default" と同じ概念（#1259）。
def model_rows(backend_name: str = "claude") -> tuple[tuple[str, str], ...]:
    """frontmatter が宣言する会議の stage（会議前・会議後）のモデルを返す。"""
    return (
        ("pre-meeting", getattr(SHEPHERD_PRE_MEETING.models, backend_name) or ""),
        ("post-meeting", getattr(SHEPHERD_POST_MEETING.models, backend_name) or ""),
    )


# ---------------------------------------------------------------------------
# Driver: イベント / domain 型を受けて EgressChannel + Meeting Chat を駆動する
# ---------------------------------------------------------------------------


# ``Notifications.update_card`` の集計 status のうち「1 宛先にも届かなかった」ものと、RunLog に残す理由。
_NOT_DELIVERED = {"unsupported": "unsupported", "skipped": "missing_parent"}


class ShepherdBroadcast:
    """shepherd の告知・議事録を ``EgressChannel`` と Meeting Chat へ配信する（状態 = スレッド ref を保持）。

    - ``channel`` が ``None`` のとき Slack 投稿はスキップ（ドライラン / Slack 未設定）
    - ``post_chat`` が ``None`` のとき Meeting Chat 投稿はスキップ（listen モード / 非対応）
    投稿失敗はすべて soft-fail（RunLog に記録して握り潰す）。セッションを止めない。
    """

    def __init__(
        self,
        *,
        channel: EgressChannel | None,
        config: ListenSessionConfig,
        post_chat: MeetingChatPoster | None = None,
        parent: str = "",
        stage: str = "listen",
    ) -> None:
        self._channel = channel
        self._config = config
        self._post_chat = post_chat
        self._parent = parent
        self._stage = stage
        # listen セッション中の soft-fail（スレッド開設・投稿）を人が読める1行ずつで蓄積する（#1365）。
        # 議事録投稿（``on_minutes``）はここに含めない: 戻り値で直接呼び出し元へ返し、
        # post-meeting ステップの直後に個別表示する（TUI が既に無い文脈のため即時表示できる）。
        self._failures: list[str] = []
        # 初投稿の書き換え（``mark_abandoned`` / ``mark_join_failed``）は 1 run で 1 回だけ（#2196 / #2201）。
        self._rewritten = False

    @property
    def config(self) -> ListenSessionConfig:
        """この送り手の会議の設定。会議後の処理も同じ設定で進める（#3452）。"""
        return self._config

    @property
    def parent_ref(self) -> str:
        """開設済みスレッドの ref（Slack の thread_ts）。未開設 / Slack 無効なら空文字列。"""
        return self._parent

    def failure_summary(self) -> str | None:
        """listen セッション中に蓄積された Slack soft-fail の要約（1 ブロック）。

        ``open`` / ``_say`` / ``_announce`` 経由の失敗（スレッド開設失敗・カード投稿失敗・
        announce 失敗）を対象にする。TUI が端末を占有している最中は表示しない設計（#1365）なので、
        呼び出し側（``listen.py``）が TUI 破棄後にこれを呼んで表示する。失敗が無ければ ``None``。
        """
        if isinstance(self._channel, Notifications):
            self._failures.extend(self._channel.take_failures())
        if not self._failures:
            return None
        lines = [f"[yellow]{MARK_WARN} セッション中に通知先への投稿が失敗した項目があります:[/]"]
        lines.extend(f"  - {failure}" for failure in self._failures)
        lines.append(f"  [dim]→ {_DIAGNOSE_HINT}[/]")
        return "\n".join(lines)

    # --- 翻訳補助（スレッド初投稿の本文） ---

    def _thread_label(self) -> str:
        """``YYYYMMDD_HHMM [議論メモ]``。session_ts が想定形式でなければそのまま使う。

        RunLog ラベル（``slack_thread_opened.label``）が依存しているので**表記を変えない**。
        初投稿カードは ``[議論メモ]`` を含まない別表記を使う（#409）。
        """
        ts = self._config.session_ts
        return (session_stamp(ts) or ts) + " [議論メモ]"

    def _initial_card(self) -> Card:
        """スレッド初投稿のカード（#409）。

        ``container`` 1 個に「モデルの表」と「実行環境 6 行の context」を畳み込む。
        既定は畳む（``collapsed=True``。#2196）。毎回チャンネルに表と 6 行が広がるのを避け、
        見たい人だけが展開する。畳んでも subtitle は見える（Block Kit Builder で実測。#409）。見出しは
        ``{フォルダ名} {YYYYMMDD_HHMM}``、副題は畳んだ状態でも見える 1 行（mode）。
        絵文字は使わない。
        """
        config = self._config
        stamp = session_stamp(config.session_ts) or config.session_ts
        title = f"{config.abs_dir.name} {stamp}"
        mode = mode_value(config)
        rows = model_rows(config.backend_name)
        context_lines = "\n".join(
            f"- *{key}*: {value}"
            for key, value in (
                ("mode", mode),
                ("$USER", getpass.getuser()),
                ("backend", config.backend_name),
                ("stt", config.stt_backend or "-"),
                ("lang", config.language),
            )
        )
        return Card(
            blocks=(
                Block(
                    kind="container",
                    label=title,
                    text=mode,
                    collapsed=True,
                    blocks=(
                        Block(kind="table", columns=("phase", "model"), rows=rows),
                        Block(kind="context", text=context_lines),
                    ),
                ),
            ),
            fallback=title,
        )

    # --- EgressChannel 駆動（同期実装を to_thread で逃がす） ---

    async def open(self) -> None:
        """スレッドを開設して ref を保持する。Slack 無効なら no-op。

        ``_parent`` が構築時に設定済みの場合（既存スレッドの再利用）は新規スレッドを開設せず
        既存 ref を維持する。
        """
        if self._channel is None:
            _record_runlog("slack_thread_skipped", stage=self._stage, reason="no_channel")
            return
        if self._parent:
            _record_runlog("slack_thread_reused", stage=self._stage, thread_ts=self._parent)
            return
        try:
            self._parent = await asyncio.to_thread(self._channel.post_card, self._initial_card())
            _record_runlog("slack_thread_opened", stage=self._stage, label=self._thread_label(), thread_ts=self._parent)
        except Exception as exc:  # noqa: BLE001  (投稿失敗はセッションを止めない)
            log.warning("slack thread open failed: %s", exc)
            _record_runlog(
                "slack_thread_open_failed",
                stage=self._stage,
                level="warn",
                error_kind=type(exc).__name__,
                message=str(exc),
            )
            self._failures.append(f"スレッド開設: {_error_reason(exc)}")

    async def _say(self, card: Card) -> None:
        if self._channel is None or not self._parent:
            return
        try:
            await asyncio.to_thread(self._channel.say, self._parent, card)
        except Exception as exc:  # noqa: BLE001
            log.warning("slack say failed: %s", exc)
            _record_runlog(
                "slack_post_failed",
                stage=self._stage,
                level="warn",
                error_kind=type(exc).__name__,
                message=str(exc),
            )
            self._failures.append(f"投稿: {_error_reason(exc)}")

    async def _announce(self, text: str) -> None:
        if self._channel is None or not self._parent:
            return
        try:
            await asyncio.to_thread(self._channel.announce, self._parent, text)
        except Exception as exc:  # noqa: BLE001
            log.warning("slack announce failed: %s", exc)
            _record_runlog(
                "slack_post_failed",
                stage=self._stage,
                level="warn",
                error_kind=type(exc).__name__,
                message=str(exc),
            )
            self._failures.append(f"投稿: {_error_reason(exc)}")

    async def mark_abandoned(self, reason: str) -> None:
        """途中で終わった run の初投稿を「⛔️ 途中中断…」の薄い context 1 行に書き換える（#2196）。soft-fail。

        ``reason`` は終わり方の機械語彙（``gate_<GateOutcome.reason>`` / ``no_transcript_and_no_audio`` /
        ``interrupted`` / ``error`` / ``audio_never_ready`` / ``post_meeting_cancelled`` / ``container_exit``）。
        doctor が読む。
        """
        await self._rewrite_initial_post(ABANDONED_TEXT, event="slack_thread_marked_abandoned", reason=reason)

    async def mark_join_failed(self, reason: str, detail: str = "") -> None:
        """会議に入れないまま終わった run の初投稿を「⛔️ 会議に入れませんでした」に書き換える（#2201）。soft-fail。

        初投稿は「誰かが shepherd を起動した」という周知なので、コマンド実行直後に必ず出す。入室に失敗
        したらその初投稿自体を**入室できなかったことのフィードバック**へ変える（中断と同じ文言にすると、
        読者が「入れなかった」のか「入ってから落ちた」のかを区別できない）。``detail`` があれば理由を
        短く添える。``reason`` は機械語彙（``audio_never_ready`` / ``join_not_confirmed``）で doctor が読む。
        """
        summary = _truncate(" ".join(detail.split()), _JOIN_FAILED_DETAIL_LIMIT)
        text = f"{JOIN_FAILED_TEXT}（{summary}）" if summary else JOIN_FAILED_TEXT
        await self._rewrite_initial_post(text, event="slack_thread_marked_join_failed", reason=reason)

    async def _rewrite_initial_post(self, text: str, *, event: str, reason: str) -> None:
        """初投稿を薄い context 1 行へ書き換える唯一の点（#2196 / #2201）。soft-fail。

        1 run で 1 回だけ書き換え、書き換えなかったときも理由（``no_channel`` / ``no_parent`` / ``already_marked`` /
        どの宛先にも届かなかった ``unsupported`` / ``missing_parent``）を RunLog に残す
        （憲章 5: 落としたことを残す）。API の失敗は ``update_card`` 側の ``slack_update_failed`` が残す。
        """
        channel = self._channel
        skipped = (
            "no_channel"
            if channel is None
            else "no_parent"
            if not self._parent
            else "already_marked"
            if self._rewritten
            else ""
        )
        if channel is None or skipped:
            _record_runlog("slack_thread_mark_abandoned_skipped", stage=self._stage, reason=skipped, requested=reason)
            return
        self._rewritten = True
        card = Card(blocks=(Block(kind="context", text=text),), fallback=text)
        try:
            delivery = await asyncio.to_thread(channel.update_card, self._parent, card)
        except Exception as exc:  # noqa: BLE001  (書き換え失敗で終了処理を止めない)
            log.warning("slack thread rewrite failed: %s", exc)
            _record_runlog(
                "slack_post_failed",
                stage=self._stage,
                level="warn",
                error_kind=type(exc).__name__,
                message=str(exc),
            )
            return
        # どの宛先にも届かなかった（部品が update_card 非対応 / 宛先の参照が欠けた）。書き換えていない。
        if delivery in _NOT_DELIVERED:
            _record_runlog(
                "slack_thread_mark_abandoned_skipped",
                stage=self._stage,
                reason=_NOT_DELIVERED[delivery],
                requested=reason,
            )
            return
        _record_runlog(event, stage=self._stage, reason=reason, thread_ts=self._parent)

    async def on_slack_step_skipped(self) -> None:
        """議事録は作ったが「Slack に投稿」が選ばれなかったことを初投稿スレッドへ reply する（#2196）。

        初投稿は書き換えない（中断ではないので ⛔️ は嘘になる）。soft-fail。
        """
        if self._channel is None:
            _record_runlog("slack_minutes_skipped", stage="post_meeting", reason="no_channel")
            return
        await self._announce(SLACK_STEP_SKIPPED_TEXT)
        _record_runlog(
            "slack_minutes_skipped", stage="post_meeting", reason="step_not_selected", thread_ts=self._parent
        )

    async def on_bot_joined(self, provider: str) -> None:
        """bot が会議へ参加確定したことを egress channel（``_announce`` 経由）に通知する（#785）。soft-fail。

        ``--json``（desktop 経由 join）は TUI が無く参加確定を観測できないため、配信チャンネルに出す。
        投稿先 provider は ``EgressChannel`` 実装次第で broadcast は関知しない（duck type）。join 専用イベント
        なので listen モードでは発火しない。
        """
        await self._announce(f"✅ 会議に参加しました（{provider}）。")

    async def on_audio_source_failed(self, error: str) -> None:
        """音声ソースの起動失敗を egress channel（``_announce`` 経由）に通知する（#785）。soft-fail。

        join 不成立（拒否 / anti-bot / lobby timeout / retry 上限）と listen の STT モデルロード
        失敗の両方の終端シグナル。TUI 非表示の ``--json`` 経路で無言失敗にしないために出す。
        """
        await self._announce(f"⚠️ 音声ソースを準備できませんでした: {error}")

    async def on_idle_exit_warning(self, remaining_s: float) -> None:
        """無音退出予告を meeting chat に投稿する（#785）。soft-fail（投稿失敗で退出ロジックを止めない）。

        poster（``post_chat``）が無い listen モードでは何もしない。Slack スレッドではなく会議参加者の
        いる meeting chat に出すのが要件なので、``_announce`` ではなく ``post_chat`` 経路を使う。
        """
        if self._post_chat is None:
            return
        minutes = max(round(remaining_s / 60), 1)
        text = f"🔇 無音が続いています。あと約 {minutes} 分で退出します。"
        try:
            await self._post_chat(text, None)
        except Exception as exc:  # noqa: BLE001
            log.warning("meeting-chat idle warning failed: %s", exc)
            _record_runlog(
                "meeting_chat_post_failed",
                stage=self._stage,
                level="warn",
                error_kind=type(exc).__name__,
                message=str(exc),
            )

    # --- 業務イベントごとの配信 ---

    def _trial_minutes_pdf(self, minutes_path: Path) -> Path | None:
        """トライアル運用なら議事録を PDF 化して返す。通常運用 / 生成失敗時は ``None``。

        ``None`` のときは呼び出し側が従来どおり ``.md`` を添付する（後方互換）。トライアルでは
        Slack UI で完結させるため、folder の ``.md`` ではなく整形済み PDF を添付する（#867）。
        PDF 生成失敗は配信自体を止めず md 添付へ degrade する（soft-fail）。
        """
        settings = find_org_settings(self._config.abs_dir)
        if settings is None or not settings.spec.is_trial:
            return None
        try:
            from doggies.services.markdown_pdf import render_minutes_pdf

            return render_minutes_pdf(minutes_path)
        except Exception as exc:  # noqa: BLE001  (PDF 生成失敗で議事録配信を止めない)
            log.warning("minutes PDF render failed, falling back to markdown: %s", exc)
            _record_runlog(
                "minutes_pdf_failed",
                stage="post_meeting",
                level="warn",
                error_kind=type(exc).__name__,
                message=str(exc),
            )
            return None

    async def on_minutes(self, minutes_path: Path | None, fallback_text: str) -> str | None:
        """議論サマリと議事録ファイルを、listen の初投稿スレッドへ投稿する（#922 → #2196）。

        1 回の会議の Slack 上の足跡を初投稿 1 本のスレッドに閉じる: 議論サマリのカード
        （``fallback_text`` を型付き 4 欄に読んだもの）を初投稿へ reply し、**also send to channel**
        でチャンネル直下にも出す。続けて議事録ファイル（トライアルなら PDF / 通常運用は ``.md``）を
        同じスレッドへ添付する。初投稿が無い run（スレッド開設に失敗した等）だけは、議事録を失わない
        ためにカードを親として立て、そのスレッドへ添付する。

        戻り値は soft-fail を呼び出し元（post-meeting）へ伝える契約（#1365）: 成功（または意図的な
        skip）なら ``None``、投稿 / 添付のいずれかが失敗したら人が読める理由文字列。呼び出し元は
        TUI が既に無い console 文脈にいるので、この戻り値を ``PostMeetingStepFailed("slack", …)`` に
        包んで console と wire へ即時に出す（#2072）。例外は一切伝播しない（soft-fail 維持）。
        """
        if self._channel is None:
            _record_runlog("slack_minutes_skipped", stage="post_meeting", reason="no_channel")
            return None
        if minutes_path is None:
            # 議事録が無いのに「会議後処理完了」を出さない（#1700）。呼び出し側の契約では到達しない
            # （議事録が無い経路は driver を呼ばない）が、防御的に来た場合も失敗として扱う。
            # 従来はここで完了 announce を打っており、Slack 上では事故が成功に見えていた。
            _record_runlog(
                "slack_minutes_skipped", stage="post_meeting", level="warn", reason="minutes_path_not_resolved"
            )
            return "minutes_path_not_resolved"
        attach_path = self._trial_minutes_pdf(minutes_path) or minutes_path
        summary = parse_minutes_summary(fallback_text)
        if summary is None:
            # 型付き 4 欄に読めなかった。配信は止めず生テキストのカードで出す（本文は載せない）。
            _record_runlog(
                "minutes_summary_unstructured", stage="post_meeting", level="warn", length=len(fallback_text)
            )
        stamp = session_stamp(self._config.session_ts) or self._config.session_ts
        card = _minutes_summary_card(summary or fallback_text, stamp, minutes_path.stem)
        sender, parent = (
            (self._channel, self._parent)
            if isinstance(self._channel, Notifications)
            else single_destination(self._channel, self._parent)
        )
        thread, error = await asyncio.to_thread(
            sender.document, parent, card, attach_path, "📝 *会議後処理完了*\n\n" + fallback_text
        )
        if thread:
            _record_runlog(
                "slack_minutes_posted",
                stage="post_meeting",
                file=minutes_path.name,
                thread_ts=thread,
                reply_broadcast=bool(self._parent),
            )
        if error:
            _record_runlog(
                "slack_minutes_upload_failed" if thread else "slack_minutes_post_failed",
                stage="post_meeting",
                level="warn",
                message=error,
                file=minutes_path.name,
            )
        return error

    # --- listen フェーズの ShepherdEvent ストリームから駆動するアダプタ ---

    async def _announce_exit(self, event: ShepherdEvent) -> bool:
        """退出・早期終了イベントを Slack に告知する。処理した場合 True を返す。"""
        if isinstance(event, ev.AutoExitIdle):
            await self._announce(f"🔇 無音が {round(event.idle_s / 60)} 分続いたため自動退出しました。")
        elif isinstance(event, ev.AutoExitMaxDuration):
            await self._announce(f"⏱ 会議時間の上限（{round(event.elapsed_s / 60)} 分）に達したため退出しました。")
        else:
            return False
        return True

    async def handle(self, event: ShepherdEvent) -> None:
        """listen フェーズの event consumer から呼ばれる。配信対象の event だけ反応する。"""
        if isinstance(event, ev.SessionStarted):
            # 初投稿は「誰かが shepherd を起動した」という周知なので、listen / join のどちらでも
            # コマンド実行直後に出す（#2201 で #1966 の入室確定待ちを撤回）。
            await self.open()
        elif isinstance(event, ev.IdleExitWarning):
            await self.on_idle_exit_warning(event.remaining_s)
        elif isinstance(event, ev.BotJoined):
            await self.on_bot_joined(event.provider)
        elif isinstance(event, ev.AudioSourceFailed):
            await self.on_audio_source_failed(event.error)
        else:
            await self._announce_exit(event)
