"""Meeting Chat 送信失敗時の observability（#601 / #772）。

browser.py から切り出した診断ヘルパ。会議チャットの composer / 送信ボタンは Teams /
Zoom Web の DOM 変更で繰り返し壊れ（#597 → #669 → #713 → #768）、その都度 live 実機
調査で selector を確定し直していた。失敗時に現行 DOM の手掛かりと送信ボタン候補の実
属性を RunLog + スクショに残すことで、次の再発時は RunLog だけから新 selector を確定
できるようにする（自己改善のための観測点）。

browser.py が 1100 行上限に達したため、診断ロジックをここへ集約した（#631 の分割方針に沿う）。
"""

from __future__ import annotations

import contextlib
import logging

from doggies.commands.shepherd.join_lifecycle import redact_meeting_url, save_dom_evidence
from doggies.services.runlog import current_runlog

log = logging.getLogger(__name__)


def emit_teams_send_degraded() -> None:
    """Enter では submit されず送信ボタン fallback で救済できたことを記録する（#772）。

    送信自体は成功しているが、primary 経路（composer への Enter）が drift した兆候。
    #768 のような「全 advice 落ち」へ至る前に、このカナリアで早期に気付けるようにする。
    """
    runlog = current_runlog()
    if runlog is not None:
        runlog.event_sync(
            "meeting_chat_send_degraded",
            stage="listen",
            level="warning",
            platform="teams",
            detail="Enter did not submit; recovered via send button (#768). Primary path may have drifted.",
        )


async def dump_teams_send_diagnostics(page, reason: str) -> None:
    """送信が確定しなかったとき、現行 Teams DOM の手掛かりを RunLog に残す（#772）。

    ``composer not cleared after Enter`` 系の失敗は #597 → #669 → #713 → #768 と再発を
    繰り返してきた。失敗時に composer 候補と「送信ボタンに見える要素」の実属性
    （``data-tid`` / ``aria-label`` / ``name`` / ``title`` / disabled）を
    ``meeting_chat_send_unconfirmed`` として記録し、スクショも保存することで、次の再発時は
    RunLog だけから新 selector を確定できるようにする。全体を suppress で囲み、診断採取の
    失敗が本来のエラー伝播を妨げないようにする。
    """
    runlog = current_runlog()
    with contextlib.suppress(Exception):
        snapshot = await page.evaluate(
            """() => {
                const attrs = el => ({
                    tag: el.tagName.toLowerCase(),
                    dataTid: el.getAttribute('data-tid'),
                    role: el.getAttribute('role'),
                    name: el.getAttribute('name'),
                    ariaLabel: el.getAttribute('aria-label'),
                    title: el.getAttribute('title'),
                    placeholder: el.getAttribute('placeholder'),
                    contenteditable: el.getAttribute('contenteditable'),
                    disabled: el.disabled ?? el.getAttribute('aria-disabled'),
                });
                const composers = Array.from(
                    document.querySelectorAll('[contenteditable="true"], [role="textbox"], textarea')
                ).map(attrs);
                const isSendish = el => {
                    const s = [el.getAttribute('data-tid'), el.getAttribute('aria-label'),
                               el.getAttribute('name'), el.getAttribute('title')]
                        .filter(Boolean).join(' ').toLowerCase();
                    return s.includes('send') || s.includes('送信');
                };
                const sendButtons = Array.from(
                    document.querySelectorAll('button, [role="button"]')
                ).filter(isSendish).map(attrs);
                return { composers, sendButtons };
            }"""
        )
        log.warning(
            "Teams: send unconfirmed (%s). composer candidates=%s send-button candidates=%s",
            reason,
            snapshot.get("composers"),
            snapshot.get("sendButtons"),
        )
        if runlog is not None:
            runlog.event_sync(
                "meeting_chat_send_unconfirmed",
                stage="listen",
                level="warning",
                platform="teams",
                reason=reason,
                page_url=redact_meeting_url(page.url),
                composer_candidates=snapshot.get("composers"),
                send_button_candidates=snapshot.get("sendButtons"),
            )
    # screenshot + DOM HTML を残す（#882）。HTML が無いと壊れた selector を起こせない。
    shot = await save_dom_evidence(page, prefix="teams-chat-failure")
    if shot:
        log.warning("Teams: saved chat-failure evidence (png+html): %s", shot)


async def dump_zoom_chat_diagnostics(page, frame) -> None:
    """チャット composer 検出失敗時の実 DOM 手掛かりを RunLog に残す (#601)。

    frame 内の入力候補要素（textarea / input / contenteditable / role=textbox）と
    toolbar ボタンの aria-label を採取し、``meeting_chat_composer_not_found`` として
    RunLog に記録する。スクショも RunLog ディレクトリに保存する。次回の実機 run の
    ログから正しい composer selector を確定する材料になる。全体を suppress で囲み、
    診断採取の失敗が本来のエラー伝播を妨げないようにする。

    DOM ダンプとスクショは独立した suppress に分け、evaluate が落ちてもスクショは
    撮れるようにする。``runlog`` の解決は両者で共通なので 1 度だけ行う。
    """
    runlog = current_runlog()
    with contextlib.suppress(Exception):
        candidates = await frame.evaluate(
            """() => {
                const pick = el => ({
                    tag: el.tagName.toLowerCase(),
                    id: el.id || null,
                    role: el.getAttribute('role'),
                    ariaLabel: el.getAttribute('aria-label'),
                    placeholder: el.getAttribute('placeholder'),
                    contenteditable: el.getAttribute('contenteditable'),
                    cls: el.className || null,
                });
                const inputs = Array.from(
                    document.querySelectorAll('textarea, input, [contenteditable="true"], [role="textbox"]')
                ).map(pick);
                const buttons = Array.from(
                    document.querySelectorAll('button[aria-label]')
                ).map(b => b.getAttribute('aria-label'));
                return { inputs, buttons };
            }"""
        )
        log.warning(
            "Zoom: chat composer not found. input candidates=%s toolbar buttons=%s",
            candidates.get("inputs"),
            candidates.get("buttons"),
        )
        if runlog is not None:
            runlog.event_sync(
                "meeting_chat_composer_not_found",
                stage="listen",
                level="warning",
                platform="zoom",
                frame_url=redact_meeting_url(frame.url),
                input_candidates=candidates.get("inputs"),
                toolbar_buttons=candidates.get("buttons"),
            )
    # screenshot + DOM HTML（page 最上位）を残す（#882）。frame 内 composer の selector 候補は
    # 上の meeting_chat_composer_not_found イベントに採取済み。
    shot = await save_dom_evidence(page, prefix="zoom-chat-failure")
    if shot:
        log.warning("Zoom: saved chat-failure evidence (png+html): %s", shot)
