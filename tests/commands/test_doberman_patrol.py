"""``doberman patrol --target minutes``: 議事録の目次を機械で作り直す（#3204、#3493）。

目次は ``.doggies/index/minutes/ALL_INDEX.md``（1 件 1 行、1 ファイル）。目次だけを見るので ``--limit 0``（LLM を
使わない）で走らせる。Issue #90 から目次に載るのは汎用の宣言に合い ID のある札だけ。札の書き方・行の形・ID の扱いは
``test_doberman_tags.py``。
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.doberman import records
from doggies.domain.doberman import index_page
from doggies.domain.doberman.index_page import MARK
from doggies.utils.tag_id import new_id

_MINUTES = Path("1_Communication/Minutes")
_INDEX_DIR = Path(".doggies/index/minutes")
_INDEX = _INDEX_DIR / "ALL_INDEX.md"

_WITH_FRONTMATTER = f"""---
id: {new_id("minutes")}
title: 定例会議
date: 2026-10-14T10:30
participants: [山田, 佐藤]
topics: [予算]
---

# 定例会議
"""


def _tagged(title: str, day: str) -> str:
    """汎用の宣言の札（Issue #90）。"""
    head = f"id: {new_id('minutes')}\ntitle: {title}\ndate: {day}\nparticipants: []\ntopics: [会議]"
    return f"---\n{head}\n---\n# {title}\n"


@pytest.fixture(autouse=True)
def _fixed_today(monkeypatch):
    """移動の段（#3205）は実行日で動くので、この fixture の議事録が動かない日に固定する。"""
    from datetime import date

    from doggies.commands.doberman import minutes_bury

    monkeypatch.setattr(minutes_bury, "_today", lambda: date(2026, 11, 14))


@pytest.fixture
def project(tmp_path: Path) -> Path:
    files = {
        "20261101_0900_直下の会議.md": _tagged("直下の会議", "2026-11-01T09:00"),
        "202610/20261014_1030_定例会議.md": _WITH_FRONTMATTER,
        "2026/202609/20260930_0900_壊れた.md": "---\ntitle: [broken\n---\n# 壊れた frontmatter の会議\n",
        "メモ.md": _tagged("日付の無いメモ", "").replace("date: \n", ""),
    }
    for name, text in files.items():
        path = tmp_path / _MINUTES / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return tmp_path


def _patrol(project: Path, *args: str) -> tuple[int, dict]:
    result = CliRunner().invoke(cli, ["doberman", "patrol", str(project), "--limit", "0", *args])
    lines = [json.loads(line) for line in result.output.splitlines() if line.startswith("{")]
    return result.exit_code, lines[-1] if lines else {}


def _events(project: Path) -> list[dict]:
    run = sorted((project / ".doggies/logs/doberman").glob("*-patrol*"))[-1]
    return [json.loads(line) for line in (run / "events.jsonl").read_text(encoding="utf-8").splitlines()]


def _pages(project: Path) -> list[Path]:
    """``.doggies/index/minutes/`` の ``ALL_INDEX*.md``（以前の続きのページが残っていればそれも）。"""
    return sorted((project / _INDEX_DIR).glob("ALL_INDEX*.md"), key=lambda p: (len(p.name), p.name))


def _rows(project: Path) -> list[str]:
    """目次の行（議事録 1 件が 1 行）を順に。"""
    return [
        line
        for page in _pages(project)
        for line in page.read_text(encoding="utf-8").splitlines()
        if line.startswith("- ")
    ]


def _locations(project: Path) -> list[str]:
    return [row.split(" | ")[0].removeprefix("- 1_Communication/Minutes/") for row in _rows(project)]


def test_ac1_index_lists_all_minutes_newest_first_with_relative_paths(project):
    code, envelope = _patrol(project, "--target", "minutes", "--json")
    assert code == 0
    assert envelope["event"] == "patrol_completed"
    index = envelope["payload"]["index"]
    expected = {"outcome": "written", "listed": 3, "mismatched": 1, "path": _INDEX.as_posix()}
    assert index | expected == index and "pages" not in index
    assert _locations(project) == [
        "20261101_0900_直下の会議.md",
        "202610/20261014_1030_定例会議.md",
        "メモ.md",  # 日時の無い札は最後
    ]
    data = (project / _INDEX).read_bytes()
    assert b"\r" not in data and data.startswith(f"---\ngenerated_by: {MARK}\n---\n".encode())


def test_ac2_rows_show_the_tag_values_by_their_names(project):
    _patrol(project, "--target", "minutes")
    tag_id = next(line for line in _WITH_FRONTMATTER.splitlines() if line.startswith("id: "))
    assert _rows(project)[1] == (
        f"- 1_Communication/Minutes/202610/20261014_1030_定例会議.md | {tag_id} | title: 定例会議"
        " | date: 2026-10-14T10:30 | participants: 山田 / 佐藤 | topics: 予算 | latest: 予算"
    )


def test_ac3_second_run_is_unchanged_and_does_not_write(project, monkeypatch):
    _patrol(project, "--target", "minutes")
    before = (project / _INDEX).read_bytes()
    stamp = os.stat(project / _INDEX).st_mtime_ns
    monkeypatch.setattr(records, "replace_file", lambda *_a, **_k: pytest.fail("must not write"))
    code, envelope = _patrol(project, "--target", "minutes", "--json")
    assert code == 0
    assert envelope["payload"]["index"]["outcome"] == "unchanged"
    assert (project / _INDEX).read_bytes() == before
    assert os.stat(project / _INDEX).st_mtime_ns == stamp


def test_ac4_added_and_removed_minutes_follow(project):
    _patrol(project, "--target", "minutes")
    added = project / _MINUTES / "20261120_1000_追加.md"
    added.write_text(_tagged("追加の会議", "2026-11-20T10:00"), encoding="utf-8")
    assert _patrol(project, "--target", "minutes", "--json")[1]["payload"]["index"]["listed"] == 4
    assert _locations(project)[0] == "20261120_1000_追加.md"
    added.unlink()
    (project / _MINUTES / "メモ.md").unlink()
    _patrol(project, "--target", "minutes")
    assert "20261120_1000_追加.md" not in _locations(project)
    assert "メモ.md" not in _locations(project)
    assert len(_rows(project)) == 2


def test_ac4_no_machine_index_is_left_in_the_minutes_folder(project):
    _patrol(project, "--target", "minutes")
    names = sorted(p.relative_to(project / _MINUTES).as_posix() for p in (project / _MINUTES).rglob("*"))
    assert [name for name in names if "INDEX" in name] == []


def _many(project: Path, count: int) -> None:
    for day in range(count):
        name = f"2026{10 + day // 28:02d}{day % 28 + 1:02d}_0900_会議{day:03d}.md"
        path = project / _MINUTES / name
        long = _tagged(f"会議 {day}", "2026-10-01").replace("topics: [会議]", f"topics: [{'議' * 50}]")
        path.write_text(long, "utf-8")


def _old_page(project: Path, number: int) -> Path:
    """分けていたころに patrol が書いた続きのページ（生成の印つき）。"""
    path = project / _INDEX_DIR / f"ALL_INDEX_{number}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\ngenerated_by: {MARK}\npage: {number}\n---\n\n- 1_Communication/Minutes/古い.md\n", "utf-8")
    return path


def test_ac2_many_minutes_go_into_one_file(project):
    """#11 AC-2: 32,000 バイトを超えても ALL_INDEX.md 1 ファイルに全件が載る。"""
    _many(project, 300)
    code, envelope = _patrol(project, "--target", "minutes", "--json")
    assert code == 0 and envelope["payload"]["index"]["outcome"] == "written"
    assert [page.name for page in _pages(project)] == ["ALL_INDEX.md"]
    assert len((project / _INDEX).read_bytes()) > 32_000
    assert sorted(_locations(project)) == sorted(set(_locations(project))) and len(_locations(project)) == 300 + 3


def test_ac5_old_page_without_the_mark_is_kept(project):
    """#11 AC-5: 人が書いた ``ALL_INDEX_2.md`` は置き換えも削除もしない。"""
    (project / _INDEX_DIR).mkdir(parents=True, exist_ok=True)
    (project / _INDEX_DIR / "ALL_INDEX_2.md").write_text("# 人が書いた\n", encoding="utf-8")
    code, _ = _patrol(project, "--target", "minutes", "--json")
    assert code == 0 and (project / _INDEX_DIR / "ALL_INDEX_2.md").read_text(encoding="utf-8") == "# 人が書いた\n"


def test_unchanged_index_is_not_written(project, monkeypatch):
    """内容が同じ目次はバイトで比べて書かない（#3493）。"""
    _patrol(project, "--target", "minutes")
    written: list[str] = []
    real = records.replace_file

    def counted(directory, dir_fd, name, data, **kwargs):
        written.append(name)
        return real(directory, dir_fd, name, data, **kwargs)

    monkeypatch.setattr(records, "replace_file", counted)
    assert _patrol(project, "--target", "minutes", "--json")[1]["payload"]["index"]["outcome"] == "unchanged"
    assert written == []


@pytest.mark.parametrize(
    "existing",
    [b"# \xe4\xba\xba\xe3\x81\x8c\xe6\x9b\xb8\xe3\x81\x84\xe3\x81\x9f\n", b"", b"---\ngenerated_by: someone\n---\n"],
)
def test_ac5_unmarked_index_is_not_overwritten(project, existing):
    (project / _INDEX_DIR).mkdir(parents=True)
    (project / _INDEX).write_bytes(existing)
    code, envelope = _patrol(project, "--target", "minutes", "--json")
    assert code == 1
    assert envelope["level"] == "error"
    index = envelope["payload"]["index"]
    assert index | {"outcome": "refused_unmarked", "reason": "index_not_generated_by_doggies"} == index
    assert (project / _INDEX).read_bytes() == existing
    written = [e for e in _events(project) if e["event"] == "minutes_index_written"]
    assert written[0]["payload"]["outcome"] == "refused_unmarked"
    run = sorted((project / ".doggies/logs/doberman").glob("*-patrol*"))[-1]
    summary = json.loads((run / "summary.json").read_text(encoding="utf-8"))
    assert summary["status"] == "failed"
    assert summary["failed_reasons"] == [{"reason": "index_unmarked", "path": _INDEX.as_posix()}]


def test_marked_index_edited_by_hand_is_regenerated(project):
    (project / _INDEX_DIR).mkdir(parents=True)
    (project / _INDEX).write_text(f"---\ngenerated_by: {MARK}\n---\n手で直した\n", encoding="utf-8")
    assert _patrol(project, "--target", "minutes", "--json")[1]["payload"]["index"]["outcome"] == "written"
    assert "手で直した" not in (project / _INDEX).read_text(encoding="utf-8")


def test_issue20_old_index_files_are_left_alone(project):
    """#20 AC-2・AC-3・AC-5: 以前の目次 ``Minutes/INDEX.md`` と続きのページ（どちらも生成の印つき）は消さず、
    古さにも数えない。以前の目次を消すログは出ない。"""
    legacy = f"---\ngenerated_by: {MARK}\nminutes_count: 0\n---\n# 議事録の目次\n".encode()
    (project / _MINUTES / "INDEX.md").write_bytes(legacy)
    page = _old_page(project, 2)
    before = page.read_bytes()
    code, envelope = _patrol(project, "--target", "minutes", "--json")
    index = envelope["payload"]["index"]
    assert code == 0 and index["outcome"] == "written" and "legacy" not in index
    assert (project / _MINUTES / "INDEX.md").read_bytes() == legacy and page.read_bytes() == before
    assert "ALL_INDEX_2" not in (project / _INDEX).read_text(encoding="utf-8")
    assert not [e for e in _events(project) if "legacy" in e["event"] or e["event"].endswith("_page_removed")]
    assert _sniff(project)["index"] == "current"


@pytest.mark.parametrize("mark", [MARK, "doggies doberman sniff", "other-tool"])
def test_issue35_generated_files_are_minutes(project, mark):
    """#35 AC-1: 先頭に ``generated_by`` を持つ ``.md``（以前の目次 ``INDEX.md``。Doberman の印・改名前の印・
    ほかの道具の印）も、名前によらず普通の議事録として未確認に数える。消さず、外した理由 ``generated`` は
    RunLog に出ない。札としては宣言に無い項目を持つので、形の合わない札として報告し、目次には載せない（Issue #90）。"""
    legacy = f"---\ngenerated_by: {mark}\nminutes_count: 0\n---\n# 議事録の目次\n".encode()
    (project / _MINUTES / "INDEX.md").write_bytes(legacy)
    (project / _MINUTES / "202610/20261001_目次.md").write_bytes(legacy)  # 日付の名前・月フォルダの中でも
    paths = [m["path"] for m in _sniff_unreviewed(project)]
    assert {"1_Communication/Minutes/INDEX.md", "1_Communication/Minutes/202610/20261001_目次.md"} <= set(paths)
    code, envelope = _patrol(project, "--target", "minutes", "--json")
    assert code == 0 and envelope["payload"]["index"]["outcome"] == "written"
    assert (project / _MINUTES / "INDEX.md").is_file()
    mismatched = {item["path"] for item in envelope["payload"]["tag"]["mismatched_items"]}
    assert {"1_Communication/Minutes/INDEX.md", "1_Communication/Minutes/202610/20261001_目次.md"} <= mismatched
    kept = [e["payload"] for e in _events(project) if e["event"] == "minutes_bury_kept"]
    assert {"path": "INDEX.md", "reason": "undated"} in [{k: p[k] for k in ("path", "reason")} for p in kept]
    logs = "".join(p.read_text(encoding="utf-8") for p in (project / ".doggies/logs").rglob("events.jsonl"))
    assert '"generated"' not in logs and "generated_skipped" not in logs


def test_ac6_broken_frontmatter_is_reported_and_left_alone(project):
    before = (project / _MINUTES / "2026/202609/20260930_0900_壊れた.md").read_bytes()
    code, envelope = _patrol(project, "--target", "minutes", "--json")
    assert code == 0
    [item] = envelope["payload"]["tag"]["mismatched_items"]
    assert item["path"] == "1_Communication/Minutes/2026/202609/20260930_0900_壊れた.md"
    assert (project / _MINUTES / "2026/202609/20260930_0900_壊れた.md").read_bytes() == before
    assert "壊れた" not in (project / _INDEX).read_text(encoding="utf-8")
    [event] = [e["payload"] for e in _events(project) if e["event"] == "minutes_tag_mismatched"]
    assert event["file"] == "2026/202609/20260930_0900_壊れた.md" and event["reasons"] == item["reasons"]


def test_ac6_no_minutes_writes_an_empty_index_and_sniff_says_current(tmp_path):
    (tmp_path / _MINUTES).mkdir(parents=True)
    assert _sniff(tmp_path)["index"] == "current"
    code, envelope = _patrol(tmp_path, "--target", "minutes", "--json")
    assert (
        code == 0 and envelope["payload"]["index"] | {"outcome": "written", "listed": 0} == envelope["payload"]["index"]
    )
    assert _rows(tmp_path) == [] and len(_pages(tmp_path)) == 1
    assert _sniff(tmp_path)["index"] == "current"


def test_long_participants_are_cut_only_in_their_column_and_logged(project, monkeypatch):
    """1 行が上限を超える議事録だけ、長い列の末尾を切って印を付ける。ログには場所・列の名前・大きさだけを残す。

    宣言の上限（題名 200 字・参加者 100 字 × 100 人）の札は上限（約 30 KB）に収まるので、上限を下げて確かめる。
    """
    monkeypatch.setattr(index_page, "MAX_LINE_BYTES", 2_000)
    people = ", ".join(f"{n:02d}" + "長い名前" * 3 for n in range(100))
    (project / _MINUTES / "20261102_1000_長い.md").write_text(
        _tagged("長い会議", "2026-11-02T10:00").replace("participants: []", f"participants: [{people}]"),
        encoding="utf-8",
    )
    code, _ = _patrol(project, "--target", "minutes", "--json")
    assert code == 0
    row = next(row for row in _rows(project) if "長い.md" in row)
    assert len(row.encode()) <= 2_000
    assert " | title: 長い会議 | date: 2026-11-02T10:00 | participants: 00長い名前" in row
    assert row.endswith(index_page.TRUNCATED + " | topics: 会議 | latest: 会議")
    cut = [e["payload"] for e in _events(project) if e["event"] == "minutes_index_row_truncated"]
    assert cut == [{"file": "20261102_1000_長い.md", "columns": ["participants"], "bytes": len(row.encode())}]
    assert "長い名前" not in json.dumps(cut, ensure_ascii=False)
    result = CliRunner().invoke(cli, ["doctor", "doberman", str(project), "--json"])
    shown = next(e for e in json.loads(result.output)["runs"][-1]["events"] if e["event"].endswith("_row_truncated"))
    assert shown["file"] == "1_Communication/Minutes/20261102_1000_長い.md"


@pytest.mark.parametrize("args", [(), ("--target", "tasks"), ("--target", "minutes", "--target", "nope")])
def test_ac7_missing_or_unknown_target_is_a_usage_error(project, args):
    result = CliRunner().invoke(cli, ["doberman", "patrol", str(project), "--json", *args])
    assert result.exit_code == 2
    assert not (project / _INDEX).exists()
    assert not (project / ".doggies").exists()


@pytest.mark.parametrize("verb", ["sniff", "patrol", "tag", "bury"])
def test_old_task_target_is_a_usage_error(project, verb):
    """#3482 AC-13: 改名前の ``--target task`` は受け付けず、何も実行しない。"""
    result = CliRunner().invoke(cli, ["doberman", verb, str(project), "--target", "task"])
    assert result.exit_code == 2
    assert not (project / ".doggies").exists()


def test_ac8_index_md_is_counted_as_minutes_like_any_other_file(project):
    """#20: 目次は ``.doggies/index/`` の下だけなので、``Minutes/`` の ``INDEX.md`` も議事録として数える。"""
    _patrol(project, "--target", "minutes")
    paths = [m["path"] for m in _sniff_unreviewed(project)]
    assert len(paths) == 4 and not any(path.startswith(".doggies") for path in paths)  # 札の形によらず数える
    (project / _MINUTES / "INDEX.md").write_text("# 直下の INDEX も議事録として数える\n", encoding="utf-8")
    (project / _MINUTES / "202610/INDEX.md").write_text("# 下位フォルダの INDEX も数える\n", encoding="utf-8")
    paths = [m["path"] for m in _sniff_unreviewed(project)]
    assert {"1_Communication/Minutes/INDEX.md", "1_Communication/Minutes/202610/INDEX.md"} <= set(paths)


def _sniff_payload(project: Path) -> dict:
    result = CliRunner().invoke(cli, ["doberman", "sniff", "--json", str(project)])
    assert result.exit_code == 0
    return json.loads(result.output.splitlines()[-1])["payload"]


def _sniff(project: Path) -> dict:
    return _sniff_payload(project)["sniff"]["minutes"]


def _sniff_unreviewed(project: Path) -> list[dict]:
    return _sniff_payload(project)["unreviewed"]


def test_sniff_compares_only_the_index_under_doggies_index(project):
    _patrol(project, "--target", "minutes")
    assert _sniff(project)["index"] == "current"
    _old_page(project, 2)
    assert _sniff(project)["index"] == "current"  # 以前の続きのページは目次ではない（#20）
    (project / _INDEX).write_text("# 人が書いた\n", encoding="utf-8")
    assert _sniff(project)["index"] == "unmarked"


def test_sniff_counts_match_what_patrol_does(project):
    """#3208 AC-2: sniff の件数は ``patrol --dry-run`` の予定と、未整備の件数・目次の状態は patrol の結果と合う。"""
    (project / _MINUTES / "20261020_1000_先月の会議.md").write_text("# 先月の会議\n", encoding="utf-8")
    before = _sniff(project)
    code, dry = _patrol(project, "--target", "minutes", "--dry-run", "--json")
    assert code == 0
    assert before["movable"] == len(dry["payload"]["bury"]["planned"]) == 1
    assert before["incomplete"] == dry["payload"]["tag"]["incomplete"] == 1
    assert before["mismatched"] == dry["payload"]["tag"]["mismatched"] == 1
    code, envelope = _patrol(project, "--target", "minutes", "--json")
    assert code == 0
    assert len(envelope["payload"]["bury"]["moved"]) == 1
    assert (before["index"], envelope["payload"]["index"]["outcome"]) == ("stale", "written")
    after = _sniff(project)
    _, envelope = _patrol(project, "--target", "minutes", "--json")
    assert (after["index"], after["movable"], envelope["payload"]["index"]["outcome"]) == ("current", 0, "unchanged")


def test_ac9_doctor_reads_counts_and_outcome(project):
    _patrol(project, "--target", "minutes")
    (project / _INDEX).write_text("人が書いた\n", encoding="utf-8")
    _patrol(project, "--target", "minutes")
    result = CliRunner().invoke(cli, ["doctor", "doberman", str(project), "--json"])
    runs = json.loads(result.output)["runs"]
    assert [run["run_kind"] for run in runs] == ["patrol", "patrol"]
    refused, written = runs
    events = {entry["event"]: entry for entry in written["events"]}
    assert events["minutes_tag_scanned"] | {"complete": 3, "mismatched": 1} == events["minutes_tag_scanned"]
    assert events["minutes_index_written"] | {"outcome": "written", "listed": 3} == events["minutes_index_written"]
    assert events["minutes_index_written"]["bytes"] > 0
    assert events["minutes_tag_mismatched"]["file"] == "1_Communication/Minutes/2026/202609/20260930_0900_壊れた.md"
    assert written["failures"] == []
    assert "index_unmarked" in refused["failures"]
    assert result.exit_code == 1


def test_failed_replace_keeps_previous_index_and_logs_os_error(project, monkeypatch):
    """#3019: 同期フォルダで置き換えが WinError 5 になっても、元の目次は残る。"""
    _patrol(project, "--target", "minutes")
    before = (project / _INDEX).read_bytes()
    (project / _MINUTES / "20261120_1000_追加.md").write_text(_tagged("追加", "2026-11-20"), encoding="utf-8")

    real_replace = os.replace

    def denied(src, dst, *args, **kwargs):
        if Path(dst).name != "ALL_INDEX.md":
            return real_replace(src, dst, *args, **kwargs)
        error = PermissionError(13, "Access is denied")
        error.winerror = 5  # type: ignore[attr-defined]
        raise error

    monkeypatch.setattr(os, "replace", denied)
    code, envelope = _patrol(project, "--target", "minutes", "--json")
    assert code == 1
    assert (
        envelope["payload"]["index"] | {"outcome": "write_failed", "reason": "PermissionError"}
        == envelope["payload"]["index"]
    )
    assert (project / _INDEX).read_bytes() == before
    assert sorted(p.name for p in (project / _INDEX_DIR).iterdir() if p.name.endswith(".tmp")) == []
    written = next(e["payload"] for e in _events(project) if e["event"] == "minutes_index_written")
    assert written | {"outcome": "write_failed", "errno": 13, "winerror": 5} == written


def test_missing_minutes_folder_creates_nothing(tmp_path):
    code, envelope = _patrol(tmp_path, "--target", "minutes", "--json")
    assert code == 0
    assert envelope["payload"]["index"]["outcome"] == "minutes_dir_missing"
    assert not (tmp_path / "1_Communication").exists() and not (tmp_path / _INDEX_DIR).exists()


def test_human_output_without_json(project):
    result = CliRunner().invoke(cli, ["doberman", "patrol", str(project), "--target", "minutes", "--limit", "0"])
    assert result.exit_code == 0
    assert "形の合わない札" in result.output and "2026/202609/20260930_0900_壊れた.md" in result.output
    assert "目次を書き込みました: .doggies/index/minutes/ALL_INDEX.md（3 件）" in result.output
