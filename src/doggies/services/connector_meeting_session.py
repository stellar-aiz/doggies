"""能力「会議参加のセッション」（``meeting_session``）の窓口（#3506）。

犬は connector の部品（一覧・設定の解決・起動）を知らず、:func:`fetch_meeting_session` だけを呼ぶ。この窓口が、能力を
宣言した connector を 1 つに決め、``meeting_session`` 操作で頼み、返った値の形を確かめ、失敗を利用者向けの案内に直す
（通知の能力の ``notifications.resolve`` と同じ並び）。

返すのは、ブラウザで入る会議用の、ログイン済みのブラウザ状態（Playwright の storage_state の JSON 文字列）。値は
記録・表示しない。記録は ``meeting_session``（``stage=connector``）を呼び出しごとに 1 行残す（共有の診断の手引き）。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from doggies.services.connector_store import MEETING_SESSION, providers
from doggies.services.runlog import current_runlog

#: 提供する connector が無い・ログインしていないときの案内（Shepherd の前提の検査も同じ文を出す）。
SETUP_HINT = (
    "Google Meet にログイン済みで参加するには、会議参加のセッションを提供する connector が要ります。"
    "`doggies connector add <取得元>` で導入し、`doggies connector setup <名前>` でログインしてください"
)


class MeetingSessionError(RuntimeError):
    """セッションを受け取れなかった（参加を止める）。``code`` は分類（doctor の語彙）。"""

    def __init__(self, code: str, message: str, *, connectors: list[str] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.connectors = connectors or []

    def payload(self) -> dict[str, Any]:
        return {"code": self.code, "connectors": self.connectors}


def _record(status: str, *, level: str = "info", **fields: Any) -> None:
    runlog = current_runlog()
    if runlog is not None:
        runlog.event_sync("meeting_session", stage="connector", level=level, status=status, **fields)


def fetch_meeting_session(project: Path, *, dog: str) -> str | None:
    """能力を宣言した connector からセッションを受け取る。提供する connector が無ければ ``None``。

    2 つ以上・connector の失敗・形の違う値は :class:`MeetingSessionError`。
    """
    from doggies.services.connector_runtime import ConnectorCallError, invoke
    from doggies.services.connector_settings import resolve

    candidates = providers(MEETING_SESSION)
    names = [entry.name for entry in candidates]
    if not candidates:
        _record("no_provider", level="warn")
        return None
    if len(candidates) > 1:
        _record("ambiguous", level="error", connectors=names)
        raise MeetingSessionError(
            "ambiguous",
            f"会議参加のセッションを提供する connector が複数あります（{', '.join(names)}）。1 つにしてください",
            connectors=names,
        )
    entry = candidates[0]
    try:
        result = invoke(entry, resolve(project, entry), "meeting_session", {}, dog=dog)
    except ConnectorCallError as exc:
        _record("failed", level="error", connectors=names, code=exc.code)
        hint = f"`doggies connector setup {entry.name}` でログインしてください" if exc.code == "login_required" else ""
        raise MeetingSessionError(
            exc.code, f"{entry.name} から会議参加のセッションを受け取れませんでした: {exc}。{hint}", connectors=names
        ) from exc
    session = result["session"]
    try:
        parsed = json.loads(session)
    except ValueError:
        parsed = None
    if not isinstance(parsed, dict):
        _record("invalid", level="error", connectors=names)
        raise MeetingSessionError(
            "invalid_session", f"{entry.name} が返したセッションが JSON のオブジェクトではありません", connectors=names
        )
    _record("received", connectors=names, bytes=len(session))
    return session
