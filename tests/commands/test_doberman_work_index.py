"""作業の目次 ``.doggies/index/work/ALL_INDEX*.md`` の書き込み・以前の目次の削除・状態・ログ（#3569）。

実 LLM は呼ばない（``--limit 0``。``TAG.md`` は置いておく）。
作業フォルダは 2026-11 の日付で置くので、日付の振り分けで動かないよう今日を 2026-11-30 に固定する。
"""

from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.doberman import minutes_bury, records
from doggies.domain.doberman import index_page
from doggies.domain.doberman.minutes_index import MARK

_WORK = Path("3_Work")
_INDEX_DIR = Path(".doggies/index/work")
_LEGACY = _WORK / "INDEX.md"
_OUTPUT = "提案  書 最終 #1.pptx" if os.name == "nt" else "提案  書 | 最終 #1.pptx"


def _work(project: Path, name: str, summary: str = "概要", continues: str | None = None) -> None:
    folder = project / _WORK / name
    (folder / "v1" / "outputs").mkdir(parents=True)
    (folder / "v1" / "outputs" / "a.md").write_text("# a\n", encoding="utf-8")
    tag = f"---\nsummary: {summary}\n" + (f"continues: {continues}\n" if continues else "") + "---\n"
    (folder / "TAG.md").write_text(tag, encoding="utf-8")


@pytest.fixture
def project(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setattr(minutes_bury, "_today", lambda: date(2026, 11, 30))
    for day in range(1, 6):
        _work(tmp_path, f"202611{day:02d}_0900_作業{day}", continues="20261101_0900_作業1" if day == 3 else None)
    return tmp_path


def _patrol(project: Path, *args: str) -> tuple[int, dict]:
    result = CliRunner().invoke(
        cli, ["doberman", "patrol", str(project), "--target", "work", "--limit", "0", "--json", *args]
    )
    lines = [json.loads(line) for line in result.output.splitlines() if line.startswith("{")]
    return result.exit_code, lines[-1]["payload"] if lines else {}


def _human(project: Path) -> str:
    return CliRunner().invoke(cli, ["doberman", "patrol", str(project), "--target", "work", "--limit", "0"]).output


def _events(project: Path) -> list[dict]:
    run = sorted((project / ".doggies/logs/doberman").glob("*-patrol*"))[-1]
    return [json.loads(line) for line in (run / "events.jsonl").read_text(encoding="utf-8").splitlines()]


def _pages(project: Path) -> list[Path]:
    return sorted((project / _INDEX_DIR).glob("ALL_INDEX*.md"), key=lambda p: (len(p.name), p.name))


def _rows(project: Path) -> list[str]:
    return [
        line for page in _pages(project) for line in page.read_text("utf-8").splitlines() if line[:9] == "- 3_Work/"
    ]


def _sniff(project: Path) -> str:
    result = CliRunner().invoke(cli, ["doberman", "sniff", "--json", str(project)])
    return json.loads(result.output.splitlines()[-1])["payload"]["sniff"]["work"]["index"]


def test_ac1_five_works_are_five_lines_newest_first(project):
    code, payload = _patrol(project)
    assert code == 0 and payload["index"] | {"outcome": "written", "works": 5} == payload["index"]
    rows = _rows(project)
    assert [row.split(" | ")[2] for row in rows] == [f"作業{day}" for day in range(5, 0, -1)]
    assert "前の作業: 3_Work/20261101_0900_作業1/" in rows[2] and "後継: 3_Work/20261103_0900_作業3/" in rows[4]
    assert not (project / _LEGACY).exists()


@pytest.mark.parametrize("mark", [MARK, "doggies doberman sniff"])
def test_ac3_legacy_index_with_the_mark_is_removed(project, mark):
    legacy = f"---\ngenerated_by: {mark}\nwork_count: 0\n---\n# 作業の目次\n".encode()
    (project / _LEGACY).write_bytes(legacy)
    assert _sniff(project) == "stale"
    code, payload = _patrol(project)
    assert code == 0 and payload["index"]["legacy"] == "removed" and not (project / _LEGACY).exists()
    assert [e["payload"] for e in _events(project) if e["event"] == "work_index_legacy_removed"] == [
        {"bytes": len(legacy)}
    ]
    assert _sniff(project) == "current"


def test_ac3_legacy_index_without_the_mark_is_kept_byte_for_byte(project):
    legacy = "# 作業の一覧\r\n人が書いた\r\n".encode()
    (project / _LEGACY).write_bytes(legacy)
    stamp = os.stat(project / _LEGACY).st_mtime_ns
    code, payload = _patrol(project)
    assert code == 0 and payload["index"] | {"legacy": "kept", "legacy_reason": "unmarked"} == payload["index"]
    assert (project / _LEGACY).read_bytes() == legacy and os.stat(project / _LEGACY).st_mtime_ns == stamp
    assert [e["payload"] for e in _events(project) if e["event"] == "work_index_legacy_kept"] == [
        {"reason": "unmarked", "bytes": len(legacy)}
    ]
    assert _sniff(project) == "current"


@pytest.mark.skipif(os.name == "nt", reason="POSIX のリンク")
@pytest.mark.parametrize("link", ["symlink", "hardlink"])
def test_ac3_linked_legacy_index_is_not_followed_or_removed_and_not_a_failure(project, tmp_path_factory, link):
    target = tmp_path_factory.mktemp("outside") / "INDEX.md"
    target.write_text(f"---\ngenerated_by: {MARK}\n---\n", encoding="utf-8")
    (os.symlink if link == "symlink" else os.link)(target, project / _LEGACY)
    code, payload = _patrol(project)
    index = payload["index"]
    assert code == 0 and index | {"outcome": "written", "legacy": "kept", "legacy_reason": "unsafe_entry"} == index
    assert (project / _LEGACY).exists() and target.read_text(encoding="utf-8").startswith("---\ngenerated_by:")
    kept = next(e for e in _events(project) if e["event"] == "work_index_legacy_kept")
    assert kept["payload"]["reason"] == "unsafe_entry" and kept["level"] == "warning"
    run = sorted((project / ".doggies/logs/doberman").glob("*-patrol*"))[-1]
    assert json.loads((run / "summary.json").read_text(encoding="utf-8"))["status"] != "failed"
    assert _sniff(project) == "current"
    output = _human(project)
    assert "書き込めませんでした" not in output
    assert "以前の目次 3_Work/INDEX.md はリンクか、普通のファイルではないため、消さずに残しました。" in output


def test_ac3_legacy_index_that_cannot_be_removed_is_kept(project, monkeypatch):
    (project / _LEGACY).write_text(f"---\ngenerated_by: {MARK}\n---\n", encoding="utf-8")

    def denied(*_args, **_kwargs):
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(records, "unlink", denied)
    code, payload = _patrol(project)
    assert code == 0 and payload["index"] | {"legacy": "kept", "legacy_reason": "remove_failed"} == payload["index"]
    kept = next(e["payload"] for e in _events(project) if e["event"] == "work_index_legacy_kept")
    assert kept | {"reason": "remove_failed", "errno": 13} == kept


def _old_page(project: Path, number: int) -> None:
    """分けていたころに patrol が書いた続きのページ（生成の印つき）。"""
    path = project / ".doggies/index/work" / f"ALL_INDEX_{number}.md"
    path.write_text(f"---\ngenerated_by: {MARK}\npage: {number}\n---\n\n- 3_Work/古い/\n", encoding="utf-8")


def test_ac2_ac4_many_works_go_into_one_file_rewritten_only_when_changed_and_old_pages_removed(project, monkeypatch):
    """#11 AC-2・AC-4: 32,000 バイトを超えても 1 ファイル。以前の続きのページは消えてログに残る。"""
    for day in range(200):
        _work(project, f"2026{day // 28 + 1:02d}{day % 28 + 1:02d}_0900_追加{day}", summary="追加の作業の概要" * 10)
    _patrol(project)
    _old_page(project, 2), _old_page(project, 3)
    code, payload = _patrol(project)
    assert code == 0 and payload["index"]["outcome"] == "written"
    assert [page.name for page in _pages(project)] == ["ALL_INDEX.md"] and len(_rows(project)) == 205
    assert (project / ".doggies/index/work/ALL_INDEX.md").stat().st_size > 32_000
    removed = [e["payload"]["file"] for e in _events(project) if e["event"] == "work_index_page_removed"]
    assert removed == [f".doggies/index/work/ALL_INDEX_{n}.md" for n in (2, 3)]
    written: list[str] = []
    real = records.replace_file
    monkeypatch.setattr(
        records, "replace_file", lambda d, fd, name, data, **k: written.append(name) or real(d, fd, name, data, **k)
    )
    code, payload = _patrol(project)
    assert code == 0 and payload["index"]["outcome"] == "unchanged" and written == []


def test_ac5_output_names_on_the_line_open_as_written(project):
    outputs = project / _WORK / "20261101_0900_作業1" / "v1" / "outputs"
    (outputs / _OUTPUT).write_bytes(b"PK")
    (outputs / "  二重  空白.md").write_text("x", encoding="utf-8")
    _patrol(project)
    row = next(row for row in _rows(project) if row.startswith("- 3_Work/20261101_0900_作業1/ | "))
    column = next(col for col in row.split(" | ") if col.startswith("成果物: "))
    names = column.removeprefix("成果物: ").split(" / ")
    assert "  二重  空白.md" in names and "a.md" in names
    # `|` は行の形を壊すので置き換わる（Windows ではそういう名前は作れない）。ほかの名前はそのまま開ける
    assert all((outputs / name).is_file() for name in names if "�" not in name)


def test_ac7_no_work_writes_a_header_only_index_and_sniff_is_current(tmp_path):
    (tmp_path / _WORK).mkdir()
    assert _sniff(tmp_path) == "current"
    code, payload = _patrol(tmp_path)
    assert code == 0 and payload["index"] | {"outcome": "written", "works": 0} == payload["index"]
    assert _rows(tmp_path) == [] and _sniff(tmp_path) == "current"


def test_ac6_ac12_doctor_shows_the_new_vocabulary_by_name(project, monkeypatch):
    monkeypatch.setattr(index_page, "MAX_LINE_BYTES", 300)
    _work(project, "20261110_0900_長い", summary="長い概要")
    tag = project / _WORK / "20261110_0900_長い" / "TAG.md"
    for day in range(11, 25):
        _work(project, f"202611{day:02d}_0900_続き{day}", continues="20261110_0900_長い")
    _patrol(project)
    for day in range(11, 25):
        for path in sorted((project / _WORK / f"202611{day:02d}_0900_続き{day}").rglob("*"), reverse=True):
            path.unlink() if path.is_file() else path.rmdir()
        (project / _WORK / f"202611{day:02d}_0900_続き{day}").rmdir()
    tag.write_text("---\nsummary: 短い\n---\n", encoding="utf-8")
    _old_page(project, 2)
    (project / _LEGACY).write_text(f"---\ngenerated_by: {MARK}\n---\n", encoding="utf-8")
    _patrol(project)
    (project / _LEGACY).write_text("# 人が書いた目次\n", encoding="utf-8")
    _patrol(project)
    result = CliRunner().invoke(cli, ["doctor", "doberman", str(project), "--json"])
    third, second, first = json.loads(result.output)["runs"]  # 新しい順
    cut = next(entry for entry in first["events"] if entry["event"] == "work_index_line_truncated")
    assert cut["file"] == "3_Work/20261110_0900_長い" and cut["bytes"] > 0 and cut["columns"] == ["successors"]
    written = next(entry for entry in first["events"] if entry["event"] == "work_index_written")
    assert written["outcome"] == "written" and written["bytes"] > 0
    assert {"work_index_page_removed", "work_index_legacy_removed"} <= {entry["event"] for entry in second["events"]}
    kept = next(entry for entry in third["events"] if entry["event"] == "work_index_legacy_kept")
    assert kept | {"reason": "unmarked"} == kept
    assert all(run["failures"] == [] for run in (first, second, third))
    assert "長い概要" not in result.output
