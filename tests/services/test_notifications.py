"""通知の複数配信・接続解決・秘密の隔離（実サービスへ接続しない）。"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from doggies.services.notifications import Card
from doggies.services.notifications.delivery import DeliveryError, Destination, Notifications
from doggies.services.notifications.resolve import resolve_notifications
from doggies.services.runlog import RunLog


class RecordingChannel:
    def __init__(self, ref: str, *, failures: tuple[str, ...] = ()) -> None:
        self.ref = ref
        self.failures = set(failures)
        self.calls: list[tuple[str, str]] = []

    def _call(self, operation: str, parent: str = "") -> str:
        self.calls.append((operation, parent))
        if operation in self.failures:
            raise DeliveryError("connection_failed")
        return self.ref

    def post(self, text: str) -> str:
        return self._call("post")

    def post_card(self, card: Card) -> str:
        return self._call("post_card")

    def say(self, parent: str, card: Card, *, broadcast: bool = False) -> str:
        return self._call("broadcast" if broadcast else "say", parent)

    def announce(self, parent: str, text: str) -> str:
        return self._call("announce", parent)

    def update_card(self, ref: str, card: Card) -> None:
        self._call("update", ref)

    def delete(self, ref: str) -> None:
        self._call("delete", ref)

    def upload(self, file_path: Path, comment: str = "", thread_ts: str = "") -> None:
        self._call("upload", thread_ts)


def _group(*channels: RecordingChannel) -> Notifications:
    return Notifications(tuple(Destination(str(i), "fake", channel) for i, channel in enumerate(channels)))


def _events(runlog: RunLog) -> list[dict]:
    return [json.loads(line) for line in runlog.events_path.read_text().splitlines()]


@pytest.mark.parametrize("count", [0, 1, 2])
def test_each_destination_receives_once(count):
    channels = [RecordingChannel(str(i)) for i in range(count)]
    sender = _group(*channels)
    sender.post_card(Card(()))
    assert all(c.calls == [("post_card", "")] for c in channels)


@pytest.mark.parametrize("same_ref", [False, True])
def test_references_survive_new_host_instance(tmp_path, same_ref):
    a, b = RecordingChannel("ref-a"), RecordingChannel("ref-a" if same_ref else "ref-b")
    ref = _group(a, b).post_card(Card(()))
    # listen と会議後処理で配信インスタンスを作り直しても対応を保持する。
    sender = _group(a, b)
    sender.say(ref, Card(()))
    sender.update_card(ref, Card(()))
    sender.upload(tmp_path / "minutes.md", thread_ts=ref)
    sender.delete(ref)
    for c in (a, b):
        assert c.calls[1:] == [(op, c.ref) for op in ("say", "update", "upload", "delete")]


def test_partial_initial_failure_preserves_minutes_delivery(tmp_path):
    a, b = RecordingChannel("a", failures=("post_card",)), RecordingChannel("b")
    sender = _group(a, b)
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        ref = sender.post_card(Card(()))
        assert sender.take_failures() == ["0: connection_failed"]
        sender.say(ref, Card(()))
        sender.update_card(ref, Card(()))
        # 開始時の障害が解消。会議後処理で接続を再構築する。
        a.failures.clear()
        restored = _group(a, b)
        posted, error = restored.document(ref, Card(()), tmp_path / "minutes.md", "fallback")
    assert posted and error is None
    assert a.calls == [("post_card", ""), ("post_card", ""), ("upload", "a")]
    assert ("broadcast", "b") in b.calls and ("upload", "b") in b.calls
    events = _events(runlog)
    assert any(e["payload"].get("status") == "partial" for e in events)
    assert any(e["payload"].get("reason") == "missing_parent" for e in events)


@pytest.mark.parametrize("failed", [1, 2])
def test_failures_do_not_prevent_other_attempts(tmp_path, failed):
    channels = [RecordingChannel(str(i), failures=("post_card",) if i < failed else ()) for i in range(2)]
    sender = _group(*channels)
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        if failed == 2:
            with pytest.raises(DeliveryError):
                sender.post_card(Card(()))
        else:
            assert sender.post_card(Card(()))
    assert [c.calls for c in channels] == [[("post_card", "")]] * 2
    summary = _events(runlog)[-1]["payload"]
    assert summary["status"] == ("failed" if failed == 2 else "partial")
    assert summary["failed"] == failed


def test_document_post_and_attachment_failures_are_independent(tmp_path):
    a = RecordingChannel("a", failures=("broadcast",))
    b = RecordingChannel("b", failures=("upload",))
    sender = _group(a, b)
    ref = sender.post_card(Card(()))
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        posted, error = sender.document(ref, Card(()), tmp_path / "minutes.md", "fallback")
    assert posted and error
    assert a.calls == [("post_card", ""), ("broadcast", "a"), ("announce", "a")]
    assert b.calls == [("post_card", ""), ("broadcast", "b"), ("upload", "b")]
    events = _events(runlog)
    assert any(e["payload"].get("operation") == "upload" and e["payload"]["status"] == "failed" for e in events)


def test_duplicate_destination_rejected():
    channel = RecordingChannel("a")
    with pytest.raises(ValueError, match="重複"):
        Notifications((Destination("a", "fake", channel), Destination("a", "fake", channel)))


@pytest.mark.parametrize("capture_only,confined", [(True, False), (False, True)])
def test_workers_never_resolve_credentials(tmp_path, monkeypatch, capture_only, confined):
    discover = Mock(side_effect=AssertionError("資格情報へ到達"))
    monkeypatch.setattr("doggies.services.connector_store.discover", discover)
    monkeypatch.setattr("doggies.services.notifications.resolve.confinement.is_confined", lambda: confined)
    assert resolve_notifications(tmp_path, capture_only=capture_only) is None
    discover.assert_not_called()


def _identified(channel: RecordingChannel, identity: str) -> Notifications:
    return Notifications((Destination("connector:x", "x", channel, identity=identity),))


def test_reference_from_another_connection_is_rejected(tmp_path):
    """AC-7: 設定や org が変わった（識別が違う）接続へ、古い参照を渡さない。"""
    old, new = RecordingChannel("old-ts"), RecordingChannel("new-ts")
    ref = _identified(old, "conn-1").post_card(Card(()))
    assert ref.startswith("doggies-notification-v2:")
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        sender = _identified(new, "conn-2")
        sender.say(ref, Card(()))
        posted, error = sender.document(ref, Card(()), tmp_path / "minutes.md", "fallback")
    assert posted and error is None
    # 返信は親なしで送らず、議事録は独立投稿にする。
    assert new.calls == [("post_card", ""), ("upload", "new-ts")]
    rejected = [e for e in _events(runlog) if e["event"] == "notification_ref_rejected"]
    assert {e["payload"]["reason"] for e in rejected} == {"connection_mismatch"}
    assert all(e["level"] == "warn" for e in rejected)
    assert "old-ts" not in runlog.events_path.read_text()


@pytest.mark.parametrize(
    "legacy", ["1234.5678", 'doggies-notification-v1:{"connector:x": "1234.5678"}', "doggies-notification-v2:{"]
)
def test_legacy_or_broken_references_are_rejected_and_logged(tmp_path, legacy):
    channel = RecordingChannel("ts")
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        _identified(channel, "conn").update_card(legacy, Card(()))
    assert channel.calls == []
    (rejected,) = [e for e in _events(runlog) if e["event"] == "notification_ref_rejected"]
    assert rejected["payload"]["reason"] in {"legacy_format", "malformed"}


def test_broken_entry_affects_only_its_destination(tmp_path):
    a, b = RecordingChannel("a"), RecordingChannel("b")
    sender = Notifications((Destination("A", "x", a, identity="ia"), Destination("B", "x", b, identity="ib")))
    ref = 'doggies-notification-v2:{"A": "not-an-entry", "B": {"c": "ib", "r": "b-ts"}}'
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="test") as runlog:
        sender.update_card(ref, Card(()))
    assert (a.calls, b.calls) == ([], [("update", "b-ts")])
    (rejected,) = [e for e in _events(runlog) if e["event"] == "notification_ref_rejected"]
    assert rejected["payload"] == {"destination": "A", "reason": "malformed"}


@pytest.mark.asyncio
async def test_shepherd_phase_handoff_uses_destination_references(tmp_path):
    from doggies.commands.shepherd.broadcast import ShepherdBroadcast
    from doggies.domain.shepherd.types import ListenSessionConfig

    a, b = RecordingChannel("a", failures=("post_card",)), RecordingChannel("b")
    config = ListenSessionConfig(abs_dir=tmp_path, session_ts="20261015-120000", slack_enabled=True)
    initial = ShepherdBroadcast(channel=_group(a, b), config=config)
    await initial.open()
    assert "0: connection_failed" in (initial.failure_summary() or "")
    a.failures.clear()
    minutes = tmp_path / "minutes.md"
    minutes.write_text("議事録")
    final = ShepherdBroadcast(channel=_group(a, b), config=config, parent=initial.parent_ref, stage="post_meeting")
    assert await final.on_minutes(minutes, "要約") is None
    assert a.calls == [("post_card", ""), ("post_card", ""), ("upload", "a")]
    assert b.calls == [("post_card", ""), ("broadcast", "b"), ("upload", "b")]


def test_doctor_receives_delivery_evidence_and_new_vocabulary(tmp_path, monkeypatch):
    from doggies.commands.shepherd import doctor
    from doggies.domain.common.ports import TurnMetrics, TurnResult

    sender = _group(RecordingChannel("a", failures=("post_card",)), RecordingChannel("b"))
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as runlog:
        sender.post_card(Card(()))
        # 過去形式の記録も同じ診断対象にある。
        runlog.event_sync("slack_thread_open_failed", message="legacy_failure")
    observed = []

    async def inspect(cwd, spec, prompt, *, backend_name, guides):
        guide_id = "shepherd/slack.md"
        assert f"]({guide_id})" in spec.system_prompt
        result = await guides.in_process_tool().handler({"guide_id": guide_id})
        guide = result["content"][0]["text"]
        for event in (
            "notification_delivery_summary",
            "notification_ref_rejected",
            "connector_missing",
            "slack_thread_open_failed",
        ):
            assert event in guide
        records = _events(runlog)
        failed = next(
            e["payload"]
            for e in records
            if e["event"] == "notification_delivery" and e["payload"]["status"] == "failed"
        )
        assert failed["destination"] == "0" and failed["operation"] == "post_card"
        assert failed["reason"] == "connection_failed"
        assert any(e["payload"].get("status") == "partial" for e in records)
        assert str(doctor.LOGS_REL) in prompt
        observed.append(failed)
        return TurnResult(
            text="通知先0のpost_cardがconnection_failed。部分成功。", session_id="", metrics=TurnMetrics()
        )

    monkeypatch.setattr(doctor, "_turn", inspect)
    monkeypatch.setattr(doctor, "_warn_stale_swift_binaries", lambda: None)
    monkeypatch.setattr(doctor, "_maybe_offer_issue", lambda *a, **k: None)
    assert doctor.run_doctor(str(tmp_path)) == 0
    assert len(observed) == 1


def test_update_card_returns_summary_status():
    ok = _group(RecordingChannel("a"))
    ref = ok.post_card(Card(()))
    assert ok.update_card(ref, Card(())) == "success"
    other = Notifications((Destination("x", "fake", RecordingChannel("a")),))
    assert other.update_card(ref, Card(())) == "skipped"  # 参照が宛先に無い
