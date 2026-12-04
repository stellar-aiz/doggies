"""host の通知先解決。導入済みで設定のそろった connector を内部の 0〜n 件の宛先にする（#2495）。"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from doggies.services import confinement
from doggies.services.notifications.delivery import Destination, Notifications
from doggies.services.runlog import current_runlog

#: 接続の識別に使う鍵。プロセスごとに作り、どこにも保存しない（参照はプロセスの外へ出ない。#2495 AC-7）。
_IDENTITY_KEY = secrets.token_bytes(32)


def _event(name: str, **payload: Any) -> None:
    runlog = current_runlog()
    if runlog is not None:
        level = "warn" if payload.get("status") == "connector_missing" else "info"
        runlog.event_sync(name, stage="notification", level=level, **payload)


def connection_identity(name: str, values: dict[str, Any], org_id: str | None) -> str:
    """設定（secret を含む）と org が変われば変わる、秘密を復元できない接続の識別。

    参照（Ref）に入れて、別の接続へ古い参照を渡さないために使う。鍵はプロセスごとの乱数なので、記録に残っても
    secret の推測には使えない。
    """
    message = json.dumps([name, org_id or "", sorted(values.items())], ensure_ascii=False, default=str)
    return hmac.new(_IDENTITY_KEY, message.encode("utf-8"), hashlib.sha256).hexdigest()[:16]


@dataclass(frozen=True)
class NotificationPlan:
    """通知先の解決の結果。``notices`` は表示に出す案内（旧設定を引き継ぐ connector が無い等）。"""

    notifications: Notifications | None
    notices: tuple[str, ...] = ()


def resolve_notification_plan(project: Path, *, dog: str = "shepherd", capture_only: bool = False) -> NotificationPlan:
    """資格情報は host だけが読む。有効な connector（宛先 ``connector:<name>``）だけを宛先にする。

    connector は「導入済み」かつ「``provides`` に ``notification`` を宣言」かつ「宣言した必須の設定が解決できた」
    ものだけを宛先にする（#2495 / #3506）。
    設定の値は記録しない（状態と欠けたキーの名前・由来だけ）。旧設定だけが残っていて引き継ぐ connector が
    無ければ、``status=connector_missing`` を warn で記録し、``notices`` に導入の案内を入れる。
    """
    if capture_only or confinement.is_confined():
        return NotificationPlan(None)
    from doggies.services.connector_runtime import ConnectorChannel
    from doggies.services.connector_settings import declared_settings, resolve
    from doggies.services.connector_store import NOTIFICATION, discover, providers
    from doggies.services.notifications.migration import missing_connectors
    from doggies.services.project_registry import org_id_for

    org_id = org_id_for(project)
    found = discover()
    notifying = providers(NOTIFICATION, found)
    # 通知の宛先は「通知」の能力を宣言した connector だけ（#3506）。会議参加のセッションだけを提供する
    # connector などは、設定がそろっていても通知を送らない。落としたことは名前で残す（値は残さない）。
    # 使えない connector は下で理由を残す。
    entries = []
    for entry in found:
        if entry.status == "installed" and entry not in notifying:
            _event(
                "notification_resolved",
                destination=f"connector:{entry.name}",
                provider=entry.name,
                revision=entry.revision,
                status="not_notification",
            )
        else:
            entries.append(entry)
    destinations: list[Destination] = []
    for entry in entries:
        resolution = resolve(project, entry)
        destination = f"connector:{entry.name}"
        _event(
            "notification_resolved",
            destination=destination,
            provider=entry.name,
            revision=entry.revision,
            **resolution.log_fields(),
        )
        if resolution.ready:
            destinations.append(
                Destination(
                    destination,
                    entry.name,
                    ConnectorChannel(entry, resolution, dog=dog),
                    identity=connection_identity(entry.name, resolution.values, org_id),
                )
            )
    covered = {path for entry in entries for spec in declared_settings(entry) for path in spec.legacy}
    notices = tuple(missing.message for missing in missing_connectors(project, covered))
    for notice in notices:
        _event("notification_resolved", status="connector_missing", detail=notice)
    return NotificationPlan(Notifications(tuple(destinations)) if destinations else None, notices)


def resolve_notifications(project: Path, *, dog: str = "shepherd", capture_only: bool = False) -> Notifications | None:
    """:func:`resolve_notification_plan` の通知先だけ（案内を表示しない経路用）。"""
    return resolve_notification_plan(project, dog=dog, capture_only=capture_only).notifications
