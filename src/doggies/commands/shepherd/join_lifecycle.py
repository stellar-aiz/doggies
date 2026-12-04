"""会議参加 lifecycle を「DOM 真実に根ざした marker race」として組む土台 (#689, #664)。

``_join_page`` の暗黙の真実源は従来「Python コードが例外なく最後まで走ったこと」で、
DOM の実態（本当に入室したか）から切れていた。本モジュールは marker race の
「勝った key」を唯一の遷移源にし、その 1 key から 5 つの関心
（成功判定 / リードタイム / retry 規律 / evidence / 語彙）をすべて導出する。

新しい抽象は ``_race_markers`` という module-level helper 1 個 ＋ provider ごとの
marker 表（ただの dict）だけ。新 Protocol/factory/registry は作らない（YAGNI 厳守）。

## marker 表のスコープ境界 (#689 / #664)

本モジュールの marker 表は provider ごとに次の 4 種類を持つ:

- ``_*_PREJOIN_MARKERS``: prejoin 画面の name_input / join_browser 等（参加前確定）
- ``_*_JOINED_MARKERS``: 参加確定マーカー（toolbar / mic 等）。confirm_join の成功判定
- ``_*_LOBBY_MARKERS``: lobby 検出用。confirm_join が joined と同時 race する（#664）
- ``_*_TERMINAL_MARKERS``: post-click probe 用（declined/removed/ended/meeting_not_found）
- ``_*_PREJOIN_TERMINAL_MARKERS``: pre_click blocking page 用（Zoom sign-in 壁等）

Teams の selector は 2026-06 のライブ join 検証で確認した暫定値。実機 [UI][MANUAL] 後に
安定属性（aria-label/role/text）に更新する（#664 受け入れ条件）。
Zoom post-click lobby/terminal は #630（Google Meet）マージ後に追加。
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
from datetime import datetime
from typing import TYPE_CHECKING, cast, overload

from doggies.domain.shepherd.ports import AudioSourceUnavailable, JoinFailed, JoinFailureReason
from doggies.services.runlog import current_runlog

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

# ---------------------------------------------------------------------------
# Marker 表（key → selector）
# ---------------------------------------------------------------------------

_TEAMS_PREJOIN_MARKERS = {
    "name_input": '[data-tid="prejoin-display-name-input"], input[placeholder*="名前"], input[placeholder*="Name"]',
    "continue_browser": 'button:has-text("このブラウザーで続ける"), button:has-text("Continue on this browser")',
}

_TEAMS_JOINED_MARKERS = {
    # 参加確定の ground truth = 通話コントロール（hangup ボタン）の出現。hangup は
    # 「通話中」でしか存在しないため確実で、`_leave_meeting` が使う selector と一致させ
    # 「joined ⟺ 退出ボタンが見える」の不変則にする。旧 `calling-unified-bar` /
    # `calling-toolbar` / `callingButtons-containerV2` は 2026-06 時点の Teams DOM では
    # 消えており（#689 のライブ join 検証で stale を確認）、hangup ベースへ更新した。
    "toolbar": '#hangup-button, [data-tid="hangup-main-btn"], [data-tid="calling-unified-bar"]',
}

# Teams lobby 検出: 実機 [UI][MANUAL] で aria-label/role/text を確定する (#664)。
_TEAMS_LOBBY_MARKERS = {
    "lobby_waiting": (
        'text="ホストが間もなく参加をお知らせします", '
        'text="Someone will let you in soon", '
        'text="ロビーにいます", '
        'text="You\'re in the lobby"'
    ),
}

# Teams post-click terminal 分類: 実機 [UI][MANUAL] で selector を確定する (#664)。
_TEAMS_TERMINAL_MARKERS: dict[str, str] = {
    "declined": (
        'text="このリクエストは拒否されました", text="request was declined", text="request to join was denied"'
    ),
    "removed": ('text="通話から削除されました", text="removed from the meeting", text="removed from the call"'),
    "ended": ('text="この通話は終了されました", text="meeting has ended", text="call has ended"'),
    "meeting_not_found": (
        'text="IDとパスコードに一致する会議が見つかりませんでした", '
        'text="couldn\'t find your meeting", '
        'text="no meeting found"'
    ),
}

_ZOOM_PREJOIN_MARKERS = {
    "name_input": (
        'input#inputname, input[name="name"], input[data-testid="name-input"], '
        'input[placeholder*="名前"], input[placeholder*="Name"], '
        'input[aria-label*="名前"], input[aria-label*="Name"], input[type="text"]'
    ),
    "join_browser": (
        'button:has-text("ブラウザで参加"), button:has-text("Join from browser"), '
        'a:has-text("ブラウザで参加"), a:has-text("Join from browser")'
    ),
}

# Zoom pre_click blocking page 分類（sign-in 壁等）。
# 2026-06-30 の実機ログで「The host requires participants to be signed in」が確認済み。
_ZOOM_PREJOIN_TERMINAL_MARKERS: dict[str, str] = {
    "requires_signin": (
        'text="The host requires participants to be signed in with a Zoom account", '
        'text="ホストはZoomアカウントでのサインインを参加者に求めています"'
    ),
    # NOTE(#664/#630): Zoom の他の blocking page（invalid meeting ID 等）は実機確認後に追加。
}

_ZOOM_JOINED_MARKERS = {
    # ZoomSession._MIC_SELECTOR と同一。重複を避けるため class 側はこの定数を参照する。
    "mic": 'button[aria-label="mute my microphone"], button[aria-label="unmute my microphone"]',
}

# Google Meet の class 名はランダム生成（例 `.NWpY1d`）のため selector に使えず、aria-label/text
# に依存する（#630 実機知見）。以下はすべて実機 [UI][MANUAL] 未検証の暫定値で、初回の承認済み
# join run で `save_dom_evidence` の採取結果から確定させる前提。
# signed-in（#1066）では匿名の name_input は出ない（表示名は Google プロフィール名が支配）。
# prejoin の ready signal は参加ボタンの出現とし、これを race の勝者判定にも click 対象にも
# 使う。selector は実機 signed-in join run（`save_dom_evidence`）で確定する暫定値。
_GOOGLE_MEET_PREJOIN_MARKERS = {
    "join_button": (
        'button:has-text("参加をリクエスト"), button:has-text("Ask to join"), '
        'button:has-text("今すぐ参加"), button:has-text("Join now")'
    ),
}

# pre_click blocking page（無効な会議コード等）。実機確認後に selector を確定する (#630)。
_GOOGLE_MEET_PREJOIN_TERMINAL_MARKERS: dict[str, str] = {
    "meeting_not_found": ('text="このビデオ通話に参加できません", text="You can\'t join this video call"'),
}

_GOOGLE_MEET_JOINED_MARKERS = {
    # 参加確定の ground truth = 通話終了ボタン（Leave call）の出現。Teams の hangup と同じ
    # 「joined ⟺ 退出ボタンが見える」不変則を踏襲する。
    "toolbar": 'button[aria-label*="Leave call"], button[aria-label*="通話から退出"], button[aria-label="退出"]',
}

# 「参加をリクエストしています」待機画面。実機 [UI][MANUAL] で selector を確定する (#630)。
_GOOGLE_MEET_LOBBY_MARKERS = {
    "lobby_waiting": ('text="参加をリクエストしています", text="Asking to be let in", text="Asking to join"'),
}

# post-click terminal 分類。匿名ゲスト参加は anti-bot に拒否されるケースが実機知見（memory）で
# 確認済みのため優先的に分類する (#630)。「あなたはこのビデオハングアウトに参加できません」は
# 2026-07-07 の実機 join run（ホスト在室下）で確認済みの実文言（旧 Hangouts 由来の表現で
# 「ビデオ通話」ではなく「ビデオハングアウト」）。ブロック後は「ホーム画面に戻ります」の
# カウントダウンで自動リダイレクトされるため、marker 一致が遅れると evidence がリダイレクト後の
# LP を捉えてしまう。
_GOOGLE_MEET_TERMINAL_MARKERS: dict[str, str] = {
    "anti_bot": (
        'text="あなたはこのビデオハングアウトに参加できません", '
        'text="You can\'t join this video hangout", '
        'text="このビデオ通話に参加できません", text="You can\'t join this video call"'
    ),
    "declined": ('text="このリクエストは拒否されました", text="Your request to join was denied"'),
    "removed": ('text="通話から削除されました", text="removed from the call"'),
    "ended": ('text="この通話は終了されました", text="meeting has ended"'),
}


# ---------------------------------------------------------------------------
# 予算定数。joiner の最大健全壁時計を定義する。session.py 側はこの値の上に
# net timeout を置く（``session._JOIN_CONFIRM_TIMEOUT_S > JOINER_JOIN_BUDGET_S``）。
# ---------------------------------------------------------------------------

_PREJOIN_RACE_CEILING_MS = 30_000
_POSTCLICK_RACE_CEILING_MS = 60_000

# lobby 検出後の admit 待機上限。session net timeout (120s) が先に発火するため
# 実質的に net が上限になる。ceiling 超過なら JoinFailed("lobby_waiting", post_click)。
_LOBBY_ADMIT_CEILING_MS = 300_000

# post-race terminal probe の短縮 timeout。race 終了直後に failure marker が visible に
# なっているはずなので 3s で十分（ページロード待ちではない）。
_PROBE_CEILING_MS = 3_000

# joiner 内部予算 = prejoin 40s + post-click 60s。PUBLIC（先頭 underscore なし）。
# prejoin は #2230 で 2 段になった: light-meetings 直行 10s（``browser._TEAMS_DIRECT_PREJOIN_TIMEOUT_MS``）
# が空振りしたあと launcher 経路の race 30s（``_PREJOIN_RACE_CEILING_MS``）を丸々使うのが最悪形。
# session.py 側のテストがこれを import し、
# ``session._JOIN_CONFIRM_TIMEOUT_S > JOINER_JOIN_BUDGET_S`` を assert する (#689 A4)。
JOINER_JOIN_BUDGET_S = 100.0


async def _race_markers(page, markers: dict[str, str], *, timeout_ms: int) -> str | None:  # noqa: C901
    """複数の DOM マーカーを同時に待ち、最初に visible になった key を返す（Promise.race 相当）。

    各 marker を ``page.locator(sel).first.wait_for(state="visible")`` の task にし、
    ``asyncio.wait(..., FIRST_COMPLETED)`` で競わせる。最初に**例外なく**完了した task の
    key を返す（＝ race の勝者）。敗者 task は cancel し、cancel 完了まで待つ
    （CancelledError / PWTimeout は握り潰す）。どの marker も visible にならず全 task が
    PWTimeout で終わったら ``None`` を返す（呼び元が evidence 保存 + 分類する）。

    markers が空の場合は即座に ``None`` を返す。

    PWTimeout を送出した task は**勝者ではない**点に注意する。task→key の対応を保持し、
    勝った key をネイティブに返せるため、evidence（外れた key の記録）が後付け re-query
    なしで成立する。
    """
    if not markers:
        return None

    task_to_key: dict[asyncio.Task[None], str] = {}
    for key, sel in markers.items():
        coro = page.locator(sel).first.wait_for(state="visible", timeout=timeout_ms)
        task_to_key[asyncio.ensure_future(coro)] = key

    winner: str | None = None
    pending = set(task_to_key)
    try:
        while pending:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            found = False
            for task in done:
                if task.cancelled():
                    continue
                if task.exception() is None:
                    winner = task_to_key[task]
                    found = True
                    break
                # PWTimeout（or その他）で終わった task は勝者ではない。残りを待ち続ける。
            if found:
                break
    finally:
        for task in task_to_key:
            if not task.done():
                task.cancel()
        for task in task_to_key:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
    return winner


async def save_dom_evidence(page, *, prefix: str) -> str:
    """失敗時に screenshot(.png) + DOM(.html) を RunLog dir へ保存し screenshot path を返す (#882)。

    壊れやすいブラウザ自動化（join / chat / prejoin）の失敗点で共通利用する観測点。次に DOM が
    変わって selector が壊れても、RunLog の HTML から新 selector を起こせるようにする。
    screenshot / content の I/O は個別に suppress し、採取失敗が元の失敗を握り潰さない。返す path
    は最善努力値（撮れなくても文字列は返る）。RunLog が無い文脈では何もせず空文字を返す。
    """
    runlog = current_runlog()
    if runlog is None:
        return ""
    runlog.ensure_dir()
    ts = datetime.now().strftime("%H%M%S")
    shot = runlog.dir / f"{prefix}-{ts}.png"
    dom = runlog.dir / f"{prefix}-{ts}.html"
    with contextlib.suppress(Exception):
        await page.screenshot(path=str(shot))
    with contextlib.suppress(Exception):
        dom.write_text(await page.content())
    return str(shot)


def page_url(page) -> str:
    """``page.url`` を best-effort で読む (#2231)。

    失敗経路の evidence として「Teams のどの段（launcher 1 段目 / v2 / launcher 2 段目 /
    light-meetings）で止まったか」を決めるのはこの 1 値。page が既に壊れていても元の失敗を
    握り潰さないよう、読めなければ空文字を返す。
    """
    with contextlib.suppress(Exception):
        return str(page.url)
    return ""


# 会議 URL に載る passcode 相当のクエリ値。Teams の招待 URL (`p=`)、Zoom の web client URL
# (`pwd=`)、Teams 直行 URL (`coords=`。base64(JSON) で招待 URL と passcode をそのまま持つ
# #2230) の 3 キー。値だけを ``<redacted>`` へ完全置換する（部分残しはしない）。
_MEETING_URL_SECRET_PARAM_RE = re.compile(r"(?<=[?&])(p|pwd|coords)=[^&]*")
_REDACTED = "<redacted>"


@overload
def redact_meeting_url(url: str) -> str: ...
@overload
def redact_meeting_url(url: None) -> None: ...


def redact_meeting_url(url: str | None) -> str | None:
    """会議 URL から passcode 相当のクエリ値を ``<redacted>`` に落とす純関数 (#2237)。

    RunLog・log・wire に載る会議 URL は診断に「どの URL 形式・どの段まで進んだか」だけが
    要り、値そのもの（会議の鍵）は要らない。``p`` / ``pwd`` / ``coords`` はキーを残し値だけ
    ``<redacted>`` に完全置換する（末尾数文字残し等の部分マスクはしない。「一部でも残すと
    "漏れていない" と言えない」— grill 意思決定 #2）。``coords`` は Teams の直行 URL
    （``_to_light_meetings_url``）が持つ base64(JSON) で、中に招待 URL と passcode を丸ごと
    含む（#2230）が、decode / re-encode はせず値ごと置換する（Teams の内部形式に結合させない。
    診断に要るのは「coords が載っていたか」だけで、meetingCode は同じ URL の path にもある
    ― grill 意思決定 #3）。該当パラメータを持たない URL（Google Meet 等）は不変で返し、
    ``None`` は ``None`` のまま返す（呼び元の分岐を増やさない）。
    """
    if url is None:
        return None
    return _MEETING_URL_SECRET_PARAM_RE.sub(lambda m: f"{m.group(1)}={_REDACTED}", url)


async def _pre_click_failure(
    page,
    *,
    provider: str,
    prefix: str,
    reason: JoinFailureReason,
    detail: str,
) -> JoinFailed:
    """click 前失敗の共通形: evidence 保存 → ``join_failed`` emit → ``JoinFailed`` 返却 (#2231)。

    ``_join_page`` の click 前区間で落ちた失敗は、どの行で落ちても同じ 4 点
    （screenshot / DOM / 最終 URL / ``phase="pre_click"``）を RunLog に残す。doctor が
    ``audio_source_not_ready`` の 1 行から evidence まで辿れることが、この共通形の目的。
    """
    url = page_url(page)
    evidence = await save_dom_evidence(page, prefix=prefix)
    runlog = current_runlog()
    if runlog is not None:
        runlog.event_sync(
            "join_failed",
            stage="listen",
            level="warning",
            platform=provider,
            reason=reason,
            detail=detail,
            phase="pre_click",
            evidence=evidence,
            url=redact_meeting_url(url),
        )
    return JoinFailed(reason, detail, phase="pre_click")


async def fail_prejoin(
    page,
    *,
    provider: str,
    terminal_markers: dict[str, str] | None = None,
) -> JoinFailed:
    """prejoin marker 不在で失敗するとき reason を分類し evidence を残す (#882, #664)。

    pre_click は冪等（retry 可）。``terminal_markers`` を渡すと、quick probe でブロッキング
    ページ（sign-in 壁等）を検出し対応 reason を付ける。不明な場合は ``"unknown"``。
    """
    reason: JoinFailureReason = "unknown"
    detail = "prejoin markers absent"
    if terminal_markers:
        found = await _race_markers(page, terminal_markers, timeout_ms=_PROBE_CEILING_MS)
        if found is not None:
            reason = cast(JoinFailureReason, found)
            detail = f"blocking page: {found}"
    return await _pre_click_failure(
        page, provider=provider, prefix=f"{provider}-prejoin-failure", reason=reason, detail=detail
    )


async def fail_join_button_disabled(page, *, provider: str, detail: str) -> JoinFailed:
    """prejoin の参加ボタンが disabled のまま enable されないとき evidence を残し分類する (#1965)。

    従来は ``Locator.click`` の bare ``TimeoutError`` が ``_join_page`` を素通りし、evidence 0・
    ``reason=unknown``・``phase=null`` に丸められていた。2026-09-06 の実機では Teams が表示名に
    検証規則（英数字と ``- ' . _ @`` のみ）を導入し、既定の表示名が拒否されて 4 run 全滅した。
    ``detail`` には呼び元が読んだ画面上の理由（``role="alert"`` の検証文言・ボタンの
    ``aria-describedby`` 先テキスト・表示名の実値）を載せる。click 前なので ``pre_click``（冪等）。
    """
    return await _pre_click_failure(
        page,
        provider=provider,
        prefix=f"{provider}-prejoin-disabled",
        reason="join_button_disabled",
        detail=detail,
    )


async def run_pre_click(
    page,
    *,
    provider: str,
    prejoin_and_click: Callable[[], Awaitable[None]],
) -> None:
    """click 前区間を実行し、bare 例外を evidence + ``phase="pre_click"`` 付きの
    ``JoinFailed`` に変換する 3 provider 共通の制御 (#2231, #2236)。

    Teams / Zoom / Google Meet の ``_join_page`` は同じ形の try を必要とする:
    ``JoinFailed`` / ``AudioSourceUnavailable`` は既に分類済み（evidence 付き、または
    config ゲート由来の terminal）なのでそのまま素通しし、それ以外だけ
    ``fail_pre_click_exception`` で変換する。呼び元は::

        await run_pre_click(page, provider="zoom", prejoin_and_click=lambda: self._prejoin_and_click(page))
        await self._post_click(page, on_joined)

    の 2 行に落ちる。``_post_click`` を try の外に置く（post_click は非冪等 ＝ retry 禁止
    #688 ②）のは引き続き呼び元の責務で、ここでは包まない。
    """
    try:
        await prejoin_and_click()
    except (JoinFailed, AudioSourceUnavailable):
        raise
    except Exception as e:
        raise await fail_pre_click_exception(page, provider=provider, exc=e) from e


async def fail_pre_click_exception(page, *, provider: str, exc: BaseException) -> JoinFailed:
    """click 前区間の bare 例外を evidence + ``phase`` 付きの ``JoinFailed`` に変換する (#2231)。

    race 後の ``name_input.wait_for`` のように、``fail_prejoin`` /
    ``fail_join_button_disabled`` のどちらも通らずに落ちる行がある。従来この例外は
    ``_join_page`` を素通りし ``_classify_capture_failure`` で
    ``("unknown", "TimeoutError: …", None)`` に丸められ、screenshot も DOM も最終 URL も
    残らなかった（2026-08 以降 4 run が同一 detail で全滅）。ここで evidence を採り
    ``phase="pre_click"`` を明示することで、doctor が RunLog だけで「launcher のどの段で
    止まったか」を言えるようにする。``detail`` には元例外の型名と本文を載せる（#887 の続き）。

    click 前なので冪等 ＝ retry 規律（#689）は従来どおり retry 可のまま変わらない。
    """
    return await _pre_click_failure(
        page,
        provider=provider,
        prefix=f"{provider}-pre-click-failure",
        reason="unknown",
        detail=f"{type(exc).__name__}: {exc}",
    )


def emit_prejoin_race(provider: str, *, winner: str | None, elapsed_ms: int, url: str) -> None:
    """prejoin race の決着を ``prejoin_race_resolved`` として RunLog に残す (#2231)。

    勝者 key（``continue_browser`` / ``name_input`` / 勝者なしの ``null``）は、その後の
    失敗が「launcher の続行ボタンで止まった」のか「prejoin が最初から出ていた」のかを
    分ける唯一の観測点。従来は消去法で推定するしかなかった。``url`` は race 決着時点の
    ページ位置で、Teams の redirect chain のどこに居たかを示す。
    """
    runlog = current_runlog()
    if runlog is None:
        return
    runlog.event_sync(
        "prejoin_race_resolved",
        stage="listen",
        platform=provider,
        winner=winner,
        elapsed_ms=elapsed_ms,
        url=redact_meeting_url(url),
    )


def emit_direct_url_outcome(provider: str, *, reason: str, url: str | None, elapsed_ms: int) -> None:
    """prejoin 直行 URL を使えたか / 落としたかを ``join_direct_url`` に残す (#2230)。

    ``reason`` は 3 値: ``prejoin_visible``（直行で prejoin に着いた）/
    ``fallback_prejoin_absent``（直行したが名前欄が出ず launcher 経路へ落とした）/
    ``fallback_unsupported_url``（招待 URL の形から直行 URL を組み立てられず launcher 経路）。

    毎 run 必ず 1 行出る。直行が効かなくなったこと（Teams 側の仕様変更）は、この行が
    ``fallback_*`` に変わることでしか検知できない。落としたことを名前で残す観測点。
    """
    runlog = current_runlog()
    if runlog is None:
        return
    runlog.event_sync(
        "join_direct_url",
        stage="listen",
        platform=provider,
        reason=reason,
        url=redact_meeting_url(url),
        elapsed_ms=elapsed_ms,
    )


def emit_join_phase(provider: str, phase: str, elapsed_ms: int) -> None:
    """phase 遷移を ``join_phase`` イベントとして RunLog に記録する (#689)。

    ``bot_joined`` / ``bot_left`` / ``audio_capture_started`` と同一チャネル
    （events.jsonl の ``event_sync``）。``elapsed_ms`` は ``time.monotonic()`` 由来。
    """
    runlog = current_runlog()
    assert runlog is not None  # listen は常に with RunLog(...) 内で動く
    runlog.event_sync("join_phase", stage="listen", platform=provider, phase=phase, elapsed_ms=elapsed_ms)


async def confirm_join(
    page,
    *,
    provider: str,
    joined_markers: dict[str, str],
    on_joined: Callable[[], None] | None,
    ceiling_ms: int = _POSTCLICK_RACE_CEILING_MS,
    lobby_markers: dict[str, str] | None = None,
    terminal_markers: dict[str, str] | None = None,
) -> None:
    """post-click race を走らせ、ground truth に基づいて参加確定 or 失敗を確定する (#689, #664)。

    joined marker が**実際に勝った**ときだけ ``bot_joined`` を emit し ``on_joined`` を
    呼ぶ。

    ``lobby_markers`` を渡すと joined と同時 race し、lobby が勝った場合は
    ``_join_page`` を再実行せず joined を延長 race（admit 待機）する (#688 ②)。
    admit されたら ``on_joined``、ceiling 超過なら ``JoinFailed("lobby_waiting", post_click)``。

    joined も lobby も出なかった（None）ときは ``terminal_markers`` を quick probe して
    reason を分類する。分類できなければ従来通り ``"unknown"``。

    post_click は非冪等のため session は ``_join_page`` を再実行してはならない (#688 ②)。
    """
    if overlap := set(joined_markers) & set(lobby_markers or {}):
        raise AssertionError(f"joined/lobby marker key collision: {overlap}")

    started = time.monotonic()
    # joined + lobby を同時 race（lobby は joined と同列で race するが成功判定には使わない）。
    combined = {**joined_markers, **(lobby_markers or {})}
    winner = await _race_markers(page, combined, timeout_ms=ceiling_ms)
    elapsed_ms = int((time.monotonic() - started) * 1_000)
    emit_join_phase(provider, "post_click", elapsed_ms)

    runlog = current_runlog()
    assert runlog is not None  # listen は常に with RunLog(...) 内で動く

    # Case 1: joined marker が勝った → 参加確定（ground truth gate #689）
    if winner is not None and winner in joined_markers:
        runlog.event_sync("bot_joined", stage="listen", platform=provider, marker=winner)
        if on_joined is not None:
            on_joined()
        return

    # Case 2: lobby marker が勝った → admit 待機（_join_page 再実行禁止 #688）
    if winner is not None:  # winner ∈ lobby（joined_markers と lobby キーは非重複）
        runlog.event_sync("lobby_detected", stage="listen", platform=provider, marker=winner)
        admit_winner = await _race_markers(page, joined_markers, timeout_ms=_LOBBY_ADMIT_CEILING_MS)
        if admit_winner is not None:
            runlog.event_sync("bot_joined", stage="listen", platform=provider, marker=admit_winner)
            if on_joined is not None:
                on_joined()
            return
        evidence = await save_dom_evidence(page, prefix=f"{provider}-join-failure")
        runlog.event_sync(
            "join_failed",
            stage="listen",
            level="warning",
            platform=provider,
            reason="lobby_waiting",
            evidence=evidence,
        )
        raise JoinFailed("lobby_waiting", "admit timeout exceeded", phase="post_click")

    # Case 3: race が None → terminal probe で reason を分類
    reason: JoinFailureReason = "unknown"
    detail = "joined markers absent after Join click"
    if terminal_markers:
        failure_key = await _race_markers(page, terminal_markers, timeout_ms=_PROBE_CEILING_MS)
        if failure_key is not None:
            reason = cast(JoinFailureReason, failure_key)
            detail = f"failure marker: {failure_key}"

    missed = list(joined_markers)
    evidence = await save_dom_evidence(page, prefix=f"{provider}-join-failure")
    runlog.event_sync(
        "join_failed",
        stage="listen",
        level="warning",
        platform=provider,
        reason=reason,
        missed=missed,
        evidence=evidence,
    )
    raise JoinFailed(reason, detail, phase="post_click")
