"""listen 開始時に、使う Swift バイナリが古ければ作り直しの手順つきで知らせる（#1751）。

録音は止めない。判定不能・対象外は警告せず、RunLog にだけ状態を残す。
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
from rich.console import Console

from doggies.commands.shepherd import listen
from doggies.domain.shepherd.types import ListenSessionConfig
from doggies.services.runlog import RunLog
from doggies.services.swift_binaries import BinaryFreshness
from doggies.tui.shepherd.listen import ListenTUI


def _freshness(name: str, state: str) -> BinaryFreshness:
    return BinaryFreshness(
        name=name,
        state=state,  # type: ignore[arg-type]
        rebuild_cmd="make systap" if name == "doggies-systap" else "make speech",
        binary_path=Path(f"/repo/swift/{name}"),
        binary_mtime=1751000000.0,
        source_commit_ts=1752000000.0 if state == "stale" else 1750000000.0,
    )


def _run(tmp_path, monkeypatch, states: dict[str, str], **config_kwargs):
    asked: list[tuple[str, ...]] = []

    def fake_freshness(names):
        asked.append(names)
        return [_freshness(name, states[name]) for name in names]

    monkeypatch.setattr(listen.sys, "platform", "darwin")
    monkeypatch.setattr(listen, "swift_binary_freshness", fake_freshness)
    config = ListenSessionConfig(abs_dir=tmp_path, **config_kwargs)
    tui = ListenTUI(project_name="p", session_ts="s")
    wire = io.StringIO()
    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="listen") as runlog:
        listen._warn_stale_swift_binaries(config, tui, wire)
        events_path = runlog.dir / "events.jsonl"
    lines = events_path.read_text(encoding="utf-8").splitlines() if events_path.exists() else []
    records = [json.loads(line) for line in lines if line.strip()]
    envelopes = [json.loads(line) for line in wire.getvalue().splitlines() if line.strip()]
    console = Console(record=True, width=200)
    console.print(tui.render_meta())
    return asked, records, envelopes, console.export_text()


def test_stale_systap_warns_once_on_wire_tui_and_runlog(tmp_path, monkeypatch):
    """AC-5 / AC-6: wire に 1 回、TUI の固定行、RunLog に詳細つき。 # [LOGIC]"""
    _, records, envelopes, meta = _run(tmp_path, monkeypatch, {"doggies-systap": "stale"})

    warnings = [e["payload"]["message"] for e in envelopes if e["event"] == "warning"]
    assert len(warnings) == 1 and "make systap" in warnings[0]
    assert "make systap" in meta
    (warned,) = [r for r in records if r["event"] == "preflight_warning"]
    assert warned["payload"]["key"] == "stale_swift_binary"
    assert {"name", "binary_path", "binary_mtime", "source_commit_ts", "rebuild_cmd"} <= set(warned["payload"])


def test_pinned_warning_survives_status_flood(tmp_path, monkeypatch):
    """AC-6: status 行が流れても固定行は消えない。 # [LOGIC]"""
    monkeypatch.setattr(listen.sys, "platform", "darwin")
    monkeypatch.setattr(listen, "swift_binary_freshness", lambda names: [_freshness(n, "stale") for n in names])
    tui = ListenTUI(project_name="p", session_ts="s")
    listen._warn_stale_swift_binaries(ListenSessionConfig(abs_dir=tmp_path), tui, None)
    for i in range(50):
        tui.append_status(f"status {i}")
    console = Console(record=True, width=200)
    console.print(tui.render_meta(height=12))
    assert "make systap" in console.export_text()


@pytest.mark.parametrize("stt_backend", ["whisper", "native"])
def test_speech_is_never_checked(tmp_path, monkeypatch, stt_backend):
    """#3185: 会議中は録音だけなので speech は使わず、判定もしない（``--stt native`` でも）。 # [LOGIC]"""
    asked, _, envelopes, _ = _run(
        tmp_path, monkeypatch, {"doggies-systap": "fresh", "doggies-speech": "stale"}, stt_backend=stt_backend
    )
    assert asked == [("doggies-systap",)]
    assert [e for e in envelopes if e["event"] == "warning"] == []


def test_join_does_not_check_swift_binaries(tmp_path, monkeypatch):
    """AC-7: --join はブラウザ音源なので systap も判定しない。 # [LOGIC]"""
    asked, _, envelopes, _ = _run(
        tmp_path, monkeypatch, {"doggies-systap": "stale"}, join_url="https://teams.microsoft.com/meet/x"
    )
    assert asked == []
    assert envelopes == []


def test_fresh_unknown_and_not_applicable_do_not_warn(tmp_path, monkeypatch):
    """AC-9 / AC-4: 最新・判定不能・対象外では警告しない。状態は RunLog に残る。 # [LOGIC]"""
    for state in ("fresh", "unknown", "not_applicable"):
        _, records, envelopes, meta = _run(tmp_path, monkeypatch, {"doggies-systap": state})
        assert [e for e in envelopes if e["event"] == "warning"] == []
        assert "make systap" not in meta
        (checked,) = [r for r in records if r["event"] == "swift_binary_freshness"]
        assert checked["payload"]["state"] == state
