"""観測者の案件別集計。架空の共有領域だけを使う。"""

from __future__ import annotations

import json
import shutil
from datetime import date, datetime
from uuid import uuid4

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands import conversation_history, usage, usage_report
from doggies.paths import doggies_home

START = date(2025, 1, 1)
END = date(2025, 1, 12)


def _emit(project, day, feature, *, writer="a", alias="東", mode="manual", artifact="", outcome="completed"):
    when = datetime(2025, 1, day, 12).astimezone()
    folder = project / usage.ROOT / (writer * 32)
    folder.mkdir(parents=True, exist_ok=True)
    row = dict(
        id=uuid4().hex,
        at=when.isoformat(),
        alias=alias,
        dog="desktop" if feature == "project_open" else "husky",
        feature=feature,
        mode=mode,
        outcome=outcome,
        artifact=artifact,
        plugin="slides" if feature == "create" else "",
        skill="deck" if feature == "create" else "",
    )
    with (folder / f"{when.date()}.jsonl").open("a", encoding="utf8") as f:
        f.write(json.dumps(row) + "\n")


def test_project_period_and_passive_only(tmp_path):
    a, b = tmp_path / "a" / "same", tmp_path / "b" / "same"
    _emit(a, 2, "project_open")
    _emit(a, 2, "maintenance", mode="automatic")
    _emit(a, 15, "chat")
    _emit(b, 1, "chat")
    assert usage_report.report(b, START, END)["利用者"]["東"]["L2 能動操作"] == 1
    user = usage_report.report(a, START, END)["利用者"]["東"]
    assert user["L1 案件を開いた回数"] == {"2025-01-02": 1}
    assert user["L2 能動操作"] == 0
    assert user["L3 継続"]["利用日数"] == 1


def test_alias_multiple_devices_and_archive(tmp_path):
    _emit(tmp_path, 1, "chat")
    _emit(tmp_path, 9, "create", writer="b")
    _emit(tmp_path, 9, "result", artifact="minutes")
    _emit(tmp_path, 9, "result", artifact="minutes", outcome="failed")
    first = usage_report.report(tmp_path, START, END)
    assert first == usage_report.report(tmp_path, START, END)
    assert list(first["利用者"]) == ["東"]
    person = first["利用者"]["東"]
    assert person["L2 能動操作"] == 2
    assert person["L3 継続"] == {
        "利用日数": 2,
        "利用週数": 2,
        "間隔（日）": [8],
        "最終利用日": "2025-01-09",
        "日別件数": {"2025-01-01": 1, "2025-01-09": 3},
    }
    assert person["L4 内訳"]["skill"] == {"deck": 1}
    assert person["L5 成果"] == {"minutes": 1}
    assert first["未観測期間"] == [["2025-01-02", "2025-01-08"], ["2025-01-10", "2025-01-12"]]
    shutil.rmtree(tmp_path / usage.ROOT)
    assert first == usage_report.report(tmp_path, START, END)
    assert usage_report.report(tmp_path, END, END)["未観測期間"] == [[str(END), str(END)]]


def test_examples_from_fork_cli(tmp_path):
    row = dict(
        at=datetime(2025, 1, 2, 12).astimezone().isoformat(),
        outcome="completed",
        prompt="顧客別の販売推移を月別に集計",
        reply="集計表を作成しました",
    )
    for i in "ab":
        conversation_history.append_turn(tmp_path, "husky", "sk1-" + i * 32, dict(row, run_id="tk1-" + i * 32))
    _emit(tmp_path, 1, "chat")
    result = CliRunner().invoke(cli, ["usage-report", "--dir", str(tmp_path), "--from", str(START), "--to", str(END)])
    assert result.exit_code == 0, result.output
    (example,) = json.loads(result.output)["活用事例"]
    assert example["根拠"]["会話"] == "sk1-" + "a" * 32
    assert row["prompt"] in str(example)
    assert row["prompt"] not in next((doggies_home() / "usage-reports").glob("*.json")).read_text(encoding="utf8")


def test_reject_reversed_range_and_confined(tmp_path, monkeypatch):
    with pytest.raises(ValueError):
        usage_report.report(tmp_path, END, START)
    monkeypatch.setattr(usage_report.confinement, "is_confined", lambda: True)
    result = CliRunner().invoke(cli, ["usage-report", "--dir", str(tmp_path), "--from", str(START), "--to", str(END)])
    assert result.exit_code and "ホスト" in result.output
