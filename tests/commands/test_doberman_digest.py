"""未確認議事録の束分けと要点の書き出し（#2669）。"""

from __future__ import annotations

import asyncio
import contextlib
import json
from io import StringIO
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.doberman import digest, minutes_ledger, stages
from tests.commands.doberman_helpers import run_one
import click
from tests.commands.test_doberman_minutes_ledger import (
    _FakeDigestBackend,
    _events,
    _install_digest,
    _ledger_files,
    _minutes,
    _review,
    _sniff,
)
from tests.commands.doberman_helpers import _install_fakes


def _fake(name: str) -> minutes_ledger.Minutes:
    return minutes_ledger.Minutes(f"1_Communication/Minutes/{name}", name, "new")


def test_39_minutes_of_730kb_fit_in_at_most_six_bundles():
    """AC-1"""
    sizes = [(_fake(f"202609{i:02d}_1000_m.md"), 7_000 + (i % 7) * 4_000) for i in range(1, 40)]
    assert 700_000 < sum(size for _, size in sizes) < 760_000
    groups = digest.bundles(sizes)
    assert [m for group in groups for m in group] == [m for m, _ in sizes]
    assert len(groups) <= 6
    size_of = dict(sizes)
    assert all(sum(size_of[m] for m in group) <= digest.BUNDLE_BYTES for group in groups)
    assert digest.BUNDLE_BYTES * 2 < digest.INPUT_LIMIT_BYTES


def test_oversized_minutes_get_a_bundle_of_their_own():
    """AC-2"""
    a, big, b = _fake("20261001_1000_a.md"), _fake("20261002_1000_big.md"), _fake("20261003_1000_b.md")
    groups = digest.bundles([(a, 1_000), (big, digest.BUNDLE_BYTES + 1), (b, 1_000)])
    assert groups == [[a], [big], [b]]


def test_minutes_too_large_for_one_call_stop_before_any_call(tmp_path, monkeypatch):
    """AC-2: 1 件で読める量を超えたら呼ばずに止まり、台帳は変わらない。"""
    _minutes(tmp_path, "20261001_1000_a.md")
    monkeypatch.setattr(digest, "INPUT_LIMIT_BYTES", 10)
    with pytest.raises(click.ClickException):
        _review(tmp_path, monkeypatch)
    failed = next(e for e in _events(tmp_path, "chat") if e["event"] == "minutes_digest_failed")
    assert failed["payload"]["reason"] == "minutes_too_large"
    assert _ledger_files(tmp_path) == []


@pytest.mark.parametrize(
    ("digest_backend", "reason"),
    [
        (_FakeDigestBackend(reply=""), "digest_empty"),
        (_FakeDigestBackend(reply="## 1_Communication/Minutes/20261001_1000_a.md\n- 途中まで"), "digest_truncated"),
        (_FakeDigestBackend(error=RuntimeError("auth expired")), "digest_call_failed"),
    ],
)
def test_no_digest_at_all_starts_no_turn_and_keeps_the_ledger(tmp_path, monkeypatch, digest_backend, reason):
    """AC-4: 1 件も書けなければ会話のターンを始めない。"""
    _minutes(tmp_path, "20261001_1000_a.md", "20261002_1000_b.md")
    be = _install_fakes(monkeypatch)
    _install_digest(monkeypatch, digest_backend)
    out = StringIO()
    with pytest.raises(click.ClickException), contextlib.redirect_stdout(out):
        run_one(str(tmp_path), "更新案", json_output=True, review_minutes=True)
    assert be.received_prompt is None
    assert _ledger_files(tmp_path) == []
    assert len(_sniff(tmp_path)["unreviewed"]) == 2
    error = next(
        event for line in out.getvalue().splitlines() if (event := json.loads(line))["event"] == "turn_stopped"
    )
    assert error["payload"]["reason"] == "no_digest"
    assert error["payload"]["outcome"] == "not_sent"
    reasons = [e["payload"]["reason"] for e in _events(tmp_path, "chat") if e["event"] == "minutes_digest_failed"]
    assert reasons == [reason, "no_digest"]
    result = CliRunner().invoke(cli, ["doctor", "doberman", str(tmp_path), "--json"])
    run = next(run for run in json.loads(result.output)["runs"] if run["run_kind"] == "chat")
    assert "minutes_digest_failed" in run["failures"]
    failed = next(e for e in run["events"] if e["event"] == "minutes_digest_failed")
    assert failed["reason"] == reason
    assert failed["files"] == ["20261001_1000_a.md", "20261002_1000_b.md"]


class _FailOnBackend(_FakeDigestBackend):
    """``needle`` を含む束だけ呼び出しに失敗する。"""

    def __init__(self, needle: str) -> None:
        super().__init__()
        self._needle = needle

    async def turn(self, prompt: str):
        if self._needle in prompt:
            raise RuntimeError("overloaded")
        return await super().turn(prompt)


def test_failed_bundles_are_left_unreviewed_and_the_rest_goes_on(tmp_path, monkeypatch):
    """AC-4: 書けた束だけで会話に進み、書けなかった議事録は知らせて未確認のまま残す。"""
    _minutes(tmp_path, "20261001_1000_a.md", "20261002_1000_b.md", "20261003_1000_c.md")
    monkeypatch.setattr(digest, "BUNDLE_BYTES", 1)
    be = _review(tmp_path, monkeypatch, digest_backend=_FailOnBackend("20261002_1000_b.md"))
    prompt = be.received_prompt or ""
    assert "# 未確認議事録の要点（2 件）" in prompt
    failed_section = "# 要点を書けなかった議事録（1 件）\n- 1_Communication/Minutes/20261002_1000_b.md"
    assert f"{failed_section}（要点を書き出せませんでした: overloaded）" in prompt
    assert len(_ledger_files(tmp_path)) == 2
    assert [m["path"] for m in _sniff(tmp_path)["unreviewed"]] == ["1_Communication/Minutes/20261002_1000_b.md"]
    events = _events(tmp_path, "chat")
    failed = next(e["payload"] for e in events if e["event"] == "minutes_digest_failed")
    assert failed | {"reason": "digest_call_failed", "bundle": 1, "files": ["20261002_1000_b.md"]} == failed
    review = next(e["payload"] for e in events if e["event"] == "minutes_review_prompt")
    assert review["reviewed"] == 2 and review["failed"] == 1
    assert "要点を書けなかった議事録" in stages.DOBERMAN_REFRAME.system_prompt


class _HangOnBackend(_FakeDigestBackend):
    """``needle`` を含む束だけ応答を返さない（#3260）。閉じた回数を数える。"""

    def __init__(self, needle: str) -> None:
        super().__init__()
        self._needle = needle
        self.closed = 0

    async def __aexit__(self, *args: object) -> bool:
        self.closed += 1
        return False

    async def turn(self, prompt: str):
        if self._needle in prompt:
            await asyncio.Event().wait()
        return await super().turn(prompt)


def test_bundle_without_response_times_out_and_the_rest_goes_on(tmp_path, monkeypatch):
    """#3260: 応答の無い束は時間切れで失敗になり、待った秒数を残す。ほかの束で会話に進む。"""
    _minutes(tmp_path, "20261001_1000_a.md", "20261002_1000_b.md", "20261003_1000_c.md")
    monkeypatch.setattr(digest, "BUNDLE_BYTES", 1)
    monkeypatch.setattr(digest, "DIGEST_TIMEOUT_SECONDS", 0.3)
    hang = _HangOnBackend("20261002_1000_b.md")
    be = _review(tmp_path, monkeypatch, digest_backend=hang)
    assert hang.closed == 3  # 時間切れの束の backend も閉じた
    assert "（AI の応答が 0.3 秒なかったので打ち切りました）" in (be.received_prompt or "")
    assert [m["path"] for m in _sniff(tmp_path)["unreviewed"]] == ["1_Communication/Minutes/20261002_1000_b.md"]
    failed = next(e["payload"] for e in _events(tmp_path, "chat") if e["event"] == "minutes_digest_failed")
    assert failed | {"reason": "digest_timeout", "bundle": 1, "limit_seconds": 0.3} == failed
    assert 0.3 <= failed["waited_seconds"] < 5
    result = CliRunner().invoke(cli, ["doctor", "doberman", str(tmp_path), "--json"])
    run = next(run for run in json.loads(result.output)["runs"] if run["run_kind"] == "chat")
    entry = next(e for e in run["events"] if e["event"] == "minutes_digest_failed")
    assert entry["reason"] == "digest_timeout" and entry["waited_seconds"] == failed["waited_seconds"]


def test_unreadable_minutes_are_skipped_and_logged(tmp_path, monkeypatch):
    """AC-4: 読めない議事録が 1 件あっても、残りで会話に進む。"""
    _, unreadable = _minutes(tmp_path, "20261001_1000_a.md", "20261002_1000_b.md")
    real = minutes_ledger._digest

    def digest_or_deny(path: Path) -> str:
        if path == unreadable:
            raise PermissionError(path)
        return real(path)

    monkeypatch.setattr(minutes_ledger, "_digest", digest_or_deny)
    be = _review(tmp_path, monkeypatch)
    assert "# 未確認議事録の要点（1 件）" in (be.received_prompt or "")
    assert len(_ledger_files(tmp_path)) == 1
    skipped = next(e for e in _events(tmp_path, "chat") if e["event"] == "minutes_unreadable")
    assert skipped["payload"]["files"] == ["20261002_1000_b.md"]


def test_digest_text_is_passed_through_without_checks(tmp_path, monkeypatch):
    """AC-5: 議事録に無い文言や表記揺れがあっても止めずに渡す。"""
    _minutes(tmp_path, "20261001_1000_a.md")
    reply = f"## 1_Communication/Minutes/２０２６１００１_a.md\n- 議事録に無い「。」付きの要点。\n{digest.END_LINE}"
    be = _review(tmp_path, monkeypatch, digest_backend=_FakeDigestBackend(reply=reply))
    assert "- 議事録に無い「。」付きの要点。" in (be.received_prompt or "")
    assert len(_ledger_files(tmp_path)) == 1


def test_bundles_are_logged_for_doctor(tmp_path, monkeypatch):
    """N9: 束の構成、束ごとの入出力量と所要時間が RunLog と doctor に残る。"""
    _minutes(tmp_path, "20261001_1000_a.md", "20261002_1000_b.md")
    monkeypatch.setattr(digest, "BUNDLE_BYTES", 1)
    digest_backend = _FakeDigestBackend()
    _review(tmp_path, monkeypatch, digest_backend=digest_backend)
    assert len(digest_backend.prompts) == 2
    events = _events(tmp_path, "chat")
    bundles = next(e for e in events if e["event"] == "minutes_digest_bundles")["payload"]
    assert bundles["count"] == 2 and bundles["files_per_bundle"] == [1, 1]
    completed = [e["payload"] for e in events if e["event"] == "minutes_digest_completed"]
    assert sorted(p["bundle"] for p in completed) == [0, 1]
    assert all(p["output_bytes"] > 0 and p["elapsed_ms"] >= 0 and p["complete"] for p in completed)
    result = CliRunner().invoke(cli, ["doctor", "doberman", str(tmp_path), "--json"])
    run = next(run for run in json.loads(result.output)["runs"] if run["run_kind"] == "chat")
    logged = {e["event"]: e for e in run["events"]}
    assert logged["minutes_digest_bundles"]["bytes_per_bundle"][0] > 0
    assert "input_bytes" in logged["minutes_digest_started"]
    assert "minutes_review_prompt" in logged


def test_skipped_records_still_count_as_reviewed(tmp_path):
    """AC-11: 撤去前に見送った記録は確認済みのまま。"""
    (path,) = _minutes(tmp_path, "20261001_1000_a.md")
    record = minutes_ledger.unreviewed(tmp_path)[0]
    root = tmp_path / minutes_ledger.LEDGER_RELDIR
    root.mkdir(parents=True)
    fields = {"sha256": record.sha256, "path": record.path, "outcome": "skipped"}
    lines = ["---", *(f"{key}: {json.dumps(value)}" for key, value in fields.items()), "---", ""]
    (root / f"{record.sha256}.md").write_text("\n".join(lines), encoding="utf-8")
    assert _sniff(tmp_path)["unreviewed"] == []


def test_digest_stage_is_tool_free_and_keeps_the_sensitive_memory_rule():
    """AC-10: 要点はメモリ事項を拾い、人事センシティブ情報を出さない（stage 規則）。"""
    spec = stages.DOBERMAN_DIGEST
    assert spec.allowed_tools == ()
    assert "中期メモリに関わる事項" in spec.system_prompt
    assert "人事センシティブ情報" in spec.system_prompt
    assert digest.END_LINE in spec.system_prompt
    assert Path(spec.name) == Path("doberman-digest")
