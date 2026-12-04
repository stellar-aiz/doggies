"""behavior/plugin/report.py: 実行環境の記録と前回との比較（#3449）。実機の設定・文字起こしの手段は読まない。"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from behavior.plugin import report


def _result(result_dir, *, suite="behavior/macos -m smoke", machine="arm64", cer=None, settings=None, finished=True):
    detail = {"metrics": {"cer": cer}} if cer is not None else {}
    return {
        "suite": suite,
        "result_dir": str(result_dir),
        "finished_at": "2026-11-24T12:00:00+09:00" if finished else None,
        "environment": {
            "platform": "macOS-27",
            "machine": machine,
            "commit": "a",
            "recognizer": {"chosen": "x"},
            "settings": {"values": settings or {}},
        },
        "scenarios": {"test_文字起こし": {"status": "pass", "detail": detail}},
    }


def _save(result):
    path = Path(result["result_dir"])
    path.mkdir(parents=True)
    report.write(result)
    return result


def test_settings_snapshot_withholds_secrets_and_personal_values(monkeypatch, tmp_path):
    from doggies.commands import project_settings

    fields = {
        "shepherd.delayed_transcription_minutes": SimpleNamespace(secret=False),
        "api.token": SimpleNamespace(secret=True),
        "myself.email": SimpleNamespace(secret=False),
        "broken.key": SimpleNamespace(secret=False),
    }

    def fake_get(project, key, *, layer):
        assert layer == "user"
        if key == "broken.key":
            raise ValueError("壊れた")
        return "8"

    monkeypatch.setattr(project_settings, "FIELDS", fields)
    monkeypatch.setattr(project_settings, "get_value", fake_get)
    snap = report.settings_snapshot(tmp_path)
    assert snap["values"] == {"broken.key": "<読めない: ValueError>", "shepherd.delayed_transcription_minutes": "8"}
    assert snap["withheld"] == ["api.token", "myself.email"]


def test_environment_keeps_reader_failures(monkeypatch):
    monkeypatch.setattr(report, "settings_snapshot", lambda project: {"values": {}})

    def broken():
        raise RuntimeError("plan に失敗")

    monkeypatch.setattr(report, "recognizer", broken)
    env = report.environment()
    assert env["recognizer"] == {"error": "RuntimeError: plan に失敗"}
    assert {"commit", "uncommitted_changes", "platform", "machine", "python"} <= set(env)


@pytest.mark.parametrize(
    ("commit", "status", "expected"),
    [
        ("abc123", None, False),  # 変更なし: git status --porcelain の出力が空で、_run_git は None を返す
        ("abc123", " M behavior/README.md", True),
        (None, None, None),  # git が使えない: 分からない
    ],
)
def test_environment_uncommitted_changes(monkeypatch, commit, status, expected):
    monkeypatch.setattr(report, "settings_snapshot", lambda project: {"values": {}})
    monkeypatch.setattr(report, "recognizer", lambda: {"chosen": None})
    answers = {"rev-parse": commit, "status": status}
    monkeypatch.setattr(report, "_run_git", lambda root, command, *args, timeout: answers[command])
    env = report.environment()
    assert env["commit"] == commit
    assert env["uncommitted_changes"] is expected


def test_previous_result_picks_latest_finished_same_suite_same_pc(tmp_path):
    _save(_result(tmp_path / "20261124-100000-a", cer=0.1))
    _save(_result(tmp_path / "20261124-110000-b", cer=0.2))
    _save(_result(tmp_path / "20261124-113000-c", suite="behavior/macos -m file_transcription"))
    _save(_result(tmp_path / "20261124-114000-d", machine="x86_64"))
    _save(_result(tmp_path / "20261124-115000-e", finished=False))
    (tmp_path / "20261124-115500-broken").mkdir()
    (tmp_path / "20261124-115500-broken" / "result.json").write_text("{", encoding="utf-8")
    current = _result(tmp_path / "20261124-120000-now")
    found = report.previous_result(tmp_path, current)
    assert found is not None
    assert found["result_dir"] == str(tmp_path / "20261124-110000-b")


def test_compare_with_previous_reports_changes(tmp_path):
    previous = _result(tmp_path / "old", cer=0.02, settings={"k": "0"})
    now = _result(tmp_path / "new", cer=0.1, settings={"k": "1"})
    now["environment"]["commit"] = "b"
    got = report.compare_with_previous(now, previous)
    assert got is not None
    assert got["metrics"] == {"test_文字起こし": {"cer": {"previous": 0.02, "now": 0.1, "change": 0.08}}}
    assert got["settings_changed"] == {"k": {"previous": "0", "now": "1"}}
    assert got["commit_changed"] is True
    assert got["recognizer_changed"] is False
    assert got["notable"] == ["test_文字起こし.cer 0.02→0.1"]
    assert report.compare_with_previous(now, None) is None


def test_summary_counts_statuses(tmp_path):
    result = _result(tmp_path / "r")
    result["scenarios"]["test_skip"] = {"status": "not_run"}
    result["exit_code"] = 2
    line = report.summary(result)
    assert line.startswith("behavior/macos -m smoke: pass 1 / fail 0 / error 0 / not_run 1 / unmeasurable 0 → exit 2")


def test_write_is_valid_json(tmp_path):
    result = _save(_result(tmp_path / "r"))
    assert json.loads((tmp_path / "r" / "result.json").read_text(encoding="utf-8")) == result
