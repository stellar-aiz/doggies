"""``doggies activation status`` / ``import`` の入口（``commands/activation.py``）。"""

from __future__ import annotations

import json
from pathlib import Path

from click.testing import CliRunner

from doggies.cli import cli
from doggies.services import activation
from datetime import datetime, timezone

from tests.services.test_activation import ACCOUNT, key, payload_of, pem_of, signed  # noqa: F401


def _events(home: Path) -> list[dict]:
    lines: list[dict] = []
    for path in sorted((home / ".doggies" / "logs" / "activation").glob("*/events.jsonl")):
        lines += [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    return lines


def test_status_then_import(key, tmp_path: Path, monkeypatch):  # noqa: F811
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(activation, "current_account", lambda: dict(ACCOUNT))
    monkeypatch.setenv(activation.PUBLIC_KEY_ENV, pem_of(key))
    runner = CliRunner()

    denied = runner.invoke(cli, ["activation", "status", "--json"])
    assert denied.exit_code == 1
    payload = json.loads(denied.stdout.strip().splitlines()[-1])
    assert payload["event"] == "activation_status"
    assert payload["payload"]["allowed"] is False
    assert payload["payload"]["account"] == ACCOUNT

    now = datetime.now(timezone.utc)
    source = tmp_path / "key.json"
    source.write_bytes(
        signed(
            key,
            payload_of(
                effective_from=now.replace(year=now.year - 1).isoformat(),
                expires_at=now.replace(year=now.year + 1).isoformat(),
            ),
        )
    )
    # desktop が渡す並び（``desktop/src/lib/activation.ts``）。option は ``--`` の前、ファイルは後ろ。
    allowed = runner.invoke(cli, ["activation", "import", "--json", "--", str(source)])
    assert allowed.exit_code == 0, allowed.output
    payload = json.loads(allowed.stdout.strip().splitlines()[-1])["payload"]
    assert payload["allowed"] is True
    assert payload["imported"]["stored"] == "copied"

    events = _events(home)
    names = [event["event"] for event in events]
    assert names.count("activation_checked") == 2
    imported = next(event for event in events if event["event"] == "activation_imported")
    assert imported["payload"]["source"] == str(source)
    assert imported["payload"]["stored"] == "copied"
    # 名簿の中身は残さない（件数だけ）
    assert "pc-001" not in json.dumps(events)
