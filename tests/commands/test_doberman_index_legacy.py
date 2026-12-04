"""以前の目次の削除と目次の状態の判定を、議事録・データ・作業で共通にした（``records``、#3569）。

データの目次は、以前の目次 ``2_Data/INDEX.md`` がリンク・ハードリンクでも、新しい目次の書き込みの失敗にしない（議事録で
直した形にそろえる、#3493 の発見）。実 LLM は呼ばない（``--limit 0``）。
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.doberman import data_index, data_scan, records
from doggies.domain.doberman.minutes_index import MARK

_LEGACY = Path("2_Data/INDEX.md")


@pytest.fixture
def project(tmp_path: Path) -> Path:
    folder = tmp_path / "2_Data" / "20261101_資料"
    folder.mkdir(parents=True)
    (folder / "メモ.md").write_text("# メモ\n", encoding="utf-8")
    return tmp_path


def _patrol(project: Path, *args: str):
    return CliRunner().invoke(cli, ["doberman", "patrol", str(project), "--target", "data", "--limit", "0", *args])


def _events(project: Path) -> list[dict]:
    run = sorted((project / ".doggies/logs/doberman").glob("*-patrol*"))[-1]
    return [json.loads(line) for line in (run / "events.jsonl").read_text(encoding="utf-8").splitlines()]


@pytest.mark.skipif(os.name == "nt", reason="POSIX のリンク")
@pytest.mark.parametrize("link", ["symlink", "hardlink"])
def test_linked_legacy_data_index_is_kept_and_not_a_failure(project, tmp_path_factory, link):
    target = tmp_path_factory.mktemp("outside") / "INDEX.md"
    target.write_text(f"---\ngenerated_by: {MARK}\n---\n# 2_Data の目次\n", encoding="utf-8")
    (os.symlink if link == "symlink" else os.link)(target, project / _LEGACY)
    result = _patrol(project, "--json")
    index = json.loads(result.output.splitlines()[-1])["payload"]["index"]
    assert result.exit_code == 0
    assert index | {"outcome": "written", "legacy": "kept", "legacy_reason": "unsafe_entry"} == index
    assert (project / _LEGACY).exists() and target.read_text(encoding="utf-8").startswith("---\ngenerated_by:")
    events = _events(project)
    kept = next(e for e in events if e["event"] == "data_index_legacy_kept")
    assert kept["payload"]["reason"] == "unsafe_entry" and kept["level"] == "warning"
    assert next(e["payload"] for e in events if e["event"] == "data_index_written")["outcome"] == "written"
    # sniff も、patrol が消さない以前の目次を古さに数えない
    assert data_index.index_state(project, data_scan.scan(project)) == "current"
    shown = _patrol(project)
    assert shown.exit_code == 0 and "書き込めませんでした" not in shown.output
    assert "以前の目次 2_Data/INDEX.md はリンクか、普通のファイルではないため、消さずに残しました。" in shown.output


def test_legacy_data_index_that_cannot_be_removed_is_kept_and_not_a_failure(project, monkeypatch):
    (project / _LEGACY).write_text(f"---\ngenerated_by: {MARK}\n---\n", encoding="utf-8")

    def denied(*_args, **_kwargs):
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(records, "unlink", denied)
    result = _patrol(project, "--json")
    index = json.loads(result.output.splitlines()[-1])["payload"]["index"]
    assert result.exit_code == 0
    assert index | {"outcome": "written", "legacy": "kept", "legacy_reason": "remove_failed"} == index
    kept = next(e["payload"] for e in _events(project) if e["event"] == "data_index_legacy_kept")
    assert kept | {"reason": "remove_failed", "errno": 13} == kept
    # 生成の印がある普通のファイルが残っている間は、sniff は古いと数える
    assert data_index.index_state(project, data_scan.scan(project)) == "stale"


def test_index_state_rules(tmp_path):
    reldir, legacy = Path(".doggies/index/x"), Path("dir/INDEX.md")
    data = b"---\ngenerated_by: doggies doberman\n---\n"
    assert records.index_state(tmp_path, reldir, data, legacy, empty_ok=True) == "current"
    assert records.index_state(tmp_path, reldir, data, legacy, empty_ok=False) == "stale"
    (tmp_path / reldir).mkdir(parents=True)
    (tmp_path / reldir / "ALL_INDEX.md").write_bytes(b"# hand written\n")
    assert records.index_state(tmp_path, reldir, data, legacy, empty_ok=True) == "unmarked"
    (tmp_path / reldir / "ALL_INDEX.md").write_bytes(data)
    assert records.index_state(tmp_path, reldir, data, legacy, empty_ok=False) == "current"
    (tmp_path / reldir / "ALL_INDEX_2.md").write_bytes(data)  # 以前の続きのページ（#11）
    assert records.index_state(tmp_path, reldir, data, legacy, empty_ok=False) == "stale"
    (tmp_path / reldir / "ALL_INDEX_2.md").write_text("# 人が書いた\n", encoding="utf-8")  # patrol も消さない
    assert records.index_state(tmp_path, reldir, data, legacy, empty_ok=False) == "current"
    (tmp_path / reldir / "ALL_INDEX_2.md").unlink()
    (tmp_path / "dir").mkdir()
    (tmp_path / legacy).write_text("# 人が書いた\n", encoding="utf-8")
    assert records.index_state(tmp_path, reldir, data, legacy, empty_ok=False) == "current"
    (tmp_path / legacy).write_text(f"---\ngenerated_by: {MARK}\n---\n", encoding="utf-8")
    assert records.index_state(tmp_path, reldir, data, legacy, empty_ok=False) == "stale"
