"""解決済み通知先への配信と参照の対応付け。

Ref は不透明文字列で、宛先が 1 つでも常に封筒（``doggies-notification-v2:`` + JSON）にする。封筒は宛先ごとに
接続の識別（``Destination.identity``）と、その宛先が返した参照を持つ。connector に渡す直前に必ず宛先の参照へ戻し、
識別が今の接続と違う参照・形の壊れた参照・旧形式（v1 や生の参照）は捨てて ``notification_ref_rejected`` を
warn で記録し、その宛先は「親なし」として扱う（#2495 AC-7）。資格情報は含めない。
再送・永続キューは持たず、各操作を各宛先へ一回だけ試みる。
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from doggies.services.notifications.protocol import Card, DeliveryError, EgressChannel, Ref, UnsupportedOperation
from doggies.services.runlog import current_runlog

_PREFIX = "doggies-notification-v2:"
#: 記録を warn にする状態。unsupported は失敗に数えないが、操作が行われなかったことを目立たせる（#2495）。
_WARN_STATUSES = {"failed", "partial", "unsupported"}


@dataclass(frozen=True)
class Destination:
    """host が解決した通知先。id は配信・参照対応付けに使う安定した識別子。"""

    id: str
    provider: str
    channel: EgressChannel
    #: 接続の識別（設定・org が変われば変わる。秘密を含まない）。参照の照合に使う。
    identity: str = ""


def _event(name: str, *, level: str | None = None, **payload: Any) -> None:
    runlog = current_runlog()
    if runlog is not None:
        warn = payload.get("status") in _WARN_STATUSES or payload.get("unsupported")
        try:
            runlog.event_sync(name, stage="notification", level=level or ("warn" if warn else "info"), **payload)
        except Exception:
            logging.getLogger(__name__).warning("通知のログ記録に失敗: %s", name)


def _pack(refs: dict[str, tuple[str, str]]) -> Ref:
    """宛先 id → (接続の識別, 参照) を封筒にする。参照の無い宛先は入れない（全部無ければ空文字）。"""
    body = {dest: {"c": identity, "r": ref} for dest, (identity, ref) in refs.items() if ref}
    if not body:
        return ""
    return _PREFIX + json.dumps(body, ensure_ascii=False, sort_keys=True)


def _unpack(ref: Ref) -> tuple[dict[str, dict[str, Any]], str | None]:
    """封筒を開く。形が壊れていれば中身は空で、2 つ目に理由（値は記録しない）。"""
    if not ref:
        return {}, None
    if not ref.startswith(_PREFIX):
        return {}, "legacy_format"
    try:
        data = json.loads(ref[len(_PREFIX) :])
    except ValueError:
        return {}, "malformed"
    if not isinstance(data, dict):
        return {}, "malformed"
    return data, None


def _parent_for(target: Destination, envelope: dict[str, dict[str, Any]]) -> str:
    """その宛先の参照。識別が違う・形が違う参照は捨てて記録する。"""
    entry = envelope.get(target.id)
    if entry is None:
        return ""
    if not (isinstance(entry, dict) and isinstance(entry.get("r"), str) and isinstance(entry.get("c"), str)):
        _event("notification_ref_rejected", level="warn", destination=target.id, reason="malformed")
        return ""
    if entry["c"] != target.identity:
        _event("notification_ref_rejected", level="warn", destination=target.id, reason="connection_mismatch")
        return ""
    return entry["r"]


def single_destination(channel: EgressChannel, ref: Ref) -> tuple[Notifications, Ref]:
    """1 つの ``EgressChannel`` を宛先 1 つの配信にし、その channel が返した生の参照を封筒に入れる。"""
    target = Destination("default", "notification", channel)
    return Notifications((target,)), _pack({target.id: (target.identity, ref)})


class Notifications:
    """0〜n 宛先を単一の通知サーフェスとして扱う。部分成功でも参照を失わない。"""

    def __init__(self, destinations: tuple[Destination, ...]) -> None:
        if len({d.id for d in destinations}) != len(destinations):
            raise ValueError("通知先の識別子が重複しています")
        self.destinations = destinations
        self._failures: list[str] = []

    def take_failures(self) -> list[str]:
        failures, self._failures = self._failures, []
        return failures

    def _dispatch(
        self,
        operation: str,
        call: Callable[[Destination, str], str | None],
        parent: Ref | None = None,
        *,
        allow_missing: bool = False,
    ) -> Ref:
        return self._deliver(operation, call, parent, allow_missing=allow_missing)[0]

    def _deliver(
        self,
        operation: str,
        call: Callable[[Destination, str], str | None],
        parent: Ref | None = None,
        *,
        allow_missing: bool = False,
    ) -> tuple[Ref, str]:
        """宛先ごとに配信し、(参照, 集計 status) を返す。status は ``notification_delivery_summary`` と同じ語彙。"""
        envelope, broken = _unpack(parent) if parent is not None else ({}, None)
        if broken:
            _event("notification_ref_rejected", level="warn", operation=operation, reason=broken)
        refs: dict[str, tuple[str, str]] = {}
        failures: list[str] = []
        succeeded = skipped = unsupported = 0
        for target in self.destinations:
            target_ref = _parent_for(target, envelope)
            if parent is not None and not target_ref and not allow_missing:
                skipped += 1
                _event(
                    "notification_delivery",
                    destination=target.id,
                    provider=target.provider,
                    operation=operation,
                    status="skipped",
                    reason="missing_parent",
                )
                continue
            try:
                ref = call(target, target_ref)
                if ref:
                    refs[target.id] = (target.identity, ref)
                succeeded += 1
                _event(
                    "notification_delivery",
                    destination=target.id,
                    provider=target.provider,
                    operation=operation,
                    status="success",
                )
            except UnsupportedOperation as exc:  # 宛先が扱わない操作。失敗には数えず warn で残す（#2495）
                unsupported += 1
                _event(
                    "notification_delivery",
                    destination=target.id,
                    provider=target.provider,
                    operation=operation,
                    status="unsupported",
                    reason=str(exc) or type(exc).__name__,
                )
            except Exception as exc:  # 通知失敗は他の宛先を止めない
                reason = str(exc) or type(exc).__name__
                failures.append(f"{target.id}: {reason}")
                _event(
                    "notification_delivery",
                    destination=target.id,
                    provider=target.provider,
                    operation=operation,
                    status="failed",
                    reason=reason,
                )
        status = (
            "partial"
            if failures and succeeded
            else "failed"
            if failures
            else "success"
            if succeeded
            else "unsupported"
            if unsupported
            else "skipped"
        )
        _event(
            "notification_delivery_summary",
            operation=operation,
            status=status,
            succeeded=succeeded,
            failed=len(failures),
            skipped=skipped,
            unsupported=unsupported,
        )
        if failures and not succeeded:
            raise DeliveryError("; ".join(failures))
        self._failures.extend(failures)
        return _pack(refs), status

    def post(self, text: str) -> Ref:
        return self._dispatch("post", lambda d, _: d.channel.post(text))

    def post_card(self, card: Card) -> Ref:
        return self._dispatch("post_card", lambda d, _: d.channel.post_card(card))

    def say(self, parent: Ref, card: Card, *, broadcast: bool = False) -> Ref:
        return self._dispatch("say", lambda d, p: d.channel.say(p, card, broadcast=broadcast), parent)

    def announce(self, parent: Ref, text: str) -> Ref:
        return self._dispatch("announce", lambda d, p: d.channel.announce(p, text), parent)

    def update_card(self, ref: Ref, card: Card) -> str:
        """差し替えを配る。戻り値は集計 status（どの宛先にも届かなければ ``unsupported`` / ``skipped``）。"""
        return self._deliver("update_card", lambda d, p: d.channel.update_card(p, card), ref)[1]

    def delete(self, ref: Ref) -> None:
        self._dispatch("delete", lambda d, p: d.channel.delete(p), ref)

    def upload(self, file_path: Path, comment: str = "", thread_ts: str = "") -> None:
        self._dispatch("upload", lambda d, p: d.channel.upload(file_path, comment, p), thread_ts if thread_ts else None)

    def document(self, parent: Ref, card: Card, file_path: Path, fallback: str) -> tuple[Ref, str | None]:
        """親ありは返信、親なしは独立投稿。添付・補助通知を宛先ごとに処理する。"""
        errors: list[str] = []
        posted: dict[str, tuple[str, str]] = {}
        previous_failures = len(self._failures)

        def attempt(target: Destination, operation: str, call: Callable[[], str | None]) -> str:
            try:
                result = call()
            except UnsupportedOperation:
                raise  # unsupported として _dispatch が記録する
            except Exception as exc:
                _event(
                    "notification_delivery",
                    destination=target.id,
                    provider=target.provider,
                    operation=operation,
                    status="failed",
                    reason=str(exc) or type(exc).__name__,
                )
                raise
            _event(
                "notification_delivery",
                destination=target.id,
                provider=target.provider,
                operation=operation,
                status="success",
            )
            return result or ""

        def send(target: Destination, ref: str) -> str:
            try:
                if ref:
                    attempt(target, "say", lambda: target.channel.say(ref, card, broadcast=True))
                    thread = ref
                else:
                    thread = attempt(target, "post_card", lambda: target.channel.post_card(card))
            except Exception:
                if ref:
                    try:
                        attempt(target, "announce", lambda: target.channel.announce(ref, fallback))
                    except Exception:
                        pass  # 本文の失敗が主因。補助通知の失敗も配信ログに残る。
                raise
            posted[target.id] = (target.identity, thread)
            attempt(target, "upload", lambda: target.channel.upload(file_path, "📎 議事録", thread))
            return thread

        try:
            self._dispatch("document", send, parent, allow_missing=True)
        except DeliveryError as exc:
            errors.append(str(exc))
        errors.extend(self._failures[previous_failures:])
        del self._failures[previous_failures:]
        return _pack(posted), "; ".join(errors) or None
