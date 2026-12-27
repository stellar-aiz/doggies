"""``shepherd listen`` の長命トークン未設定の予告（#1976）。

listen は数時間走り続け、その間ずっと ``listen-worker`` が LLM ターンを回すため、Keychain の
回転する OAuth 資格情報のスナップショットで走ると回転レースに最も当たりやすい（実機では
2026-08-06 / 08-11 / 09-06 と繰り返し踏んでいる）。セッションは止めず、開始時に 1 回予告する。
"""

from __future__ import annotations

import io
import json

from doggies.services.runlog_paths import project_logs
from doggies.commands.shepherd import listen
from doggies.services import confinement


def _run(tmp_path, monkeypatch, *, claude_auth: bool) -> list[dict]:
    async def noop(*_args, **_kwargs):
        return None

    monkeypatch.setattr(listen, "_listen", noop)
    if claude_auth:
        monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "sk-ant-oat-dummy")
    else:
        for name in confinement.CLAUDE_AUTH_ENV:
            monkeypatch.delenv(name, raising=False)

    wire = io.StringIO()
    listen.run_listen(str(tmp_path), wire_out=wire)
    return [json.loads(line) for line in wire.getvalue().splitlines() if line.strip()]


def _warnings(envelopes: list[dict]) -> list[str]:
    return [e["payload"]["message"] for e in envelopes if e["event"] == "warning"]


def test_missing_long_lived_token_warns_once_at_session_start(tmp_path, monkeypatch):
    """未設定なら warning が 1 本、対処つきで出る（セッションは止まらない）。"""
    envelopes = _run(tmp_path, monkeypatch, claude_auth=False)

    messages = [m for m in _warnings(envelopes) if "長命トークン" in m]
    assert len(messages) == 1
    assert "claude setup-token" in messages[0]
    assert "設定 → Claude 長命トークン" in messages[0]
    # 開始側に出ること（走り切ってから知らせても手遅れ）。
    assert [e["event"] for e in envelopes].index("warning") < [e["event"] for e in envelopes].index("session_ended")


def test_missing_long_lived_token_is_recorded_in_the_runlog(tmp_path, monkeypatch):
    """事後診断が ``events.jsonl`` だけで「予告は出ていた」に届く（値そのものは載せない）。"""
    _run(tmp_path, monkeypatch, claude_auth=False)

    (events_path,) = (project_logs(tmp_path) / "shepherd").glob("*-listen/events.jsonl")
    records = [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    # sounddevice 未導入予告（#1937）も同じ "preflight_warning" 語彙を使うため key で絞る。
    warned = [
        r for r in records if r["event"] == "preflight_warning" and r["payload"]["key"] == "claude_code_oauth_token"
    ]
    assert len(warned) == 1
    assert "sk-ant-oat" not in json.dumps(warned[0], ensure_ascii=False)


def test_configured_token_is_silent(tmp_path, monkeypatch):
    envelopes = _run(tmp_path, monkeypatch, claude_auth=True)

    assert [m for m in _warnings(envelopes) if "長命トークン" in m] == []
