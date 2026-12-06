"""``doberman patrol --target minutes``: 議事録の目次を機械で作り直す（#3204、#3493）。

目次は ``.doggies/index/minutes/ALL_INDEX.md``（1 件 1 行、1 ファイル）。目次だけを見るので ``--limit 0``（LLM を
使わない）で走らせる。メタデータの補完は ``test_doberman_patrol_tag.py``。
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
from doggies.domain.doberman.minutes_index import MARK

_MINUTES = Path("1_Communication/Minutes")
_INDEX_DIR = Path(".doggies/index/minutes")
_INDEX = _INDEX_DIR / "ALL_INDEX.md"

_WITH_FRONTMATTER = """---
title: 定例会議
started_at: '2026-10-14T10:30:00'
duration_minutes: 60
source_type: live_meeting
participants: [山田, 佐藤]
agenda: [予算]
language: ja
session_id: 20261014_1030
---

# 定例会議
"""


@pytest.fixture(autouse=True)
def _fixed_today(monkeypatch):
    """移動の段（#3205）は実行日で動くので、この fixture の議事録が動かない日に固定する。"""
    from datetime import date

    from doggies.commands.doberman import minutes_bury

    monkeypatch.setattr(minutes_bury, "_today", lambda: date(2026, 11, 14))


@pytest.fixture
def project(tmp_path: Path) -> Path:
    files = {
        "20261101_0900_直下の会議.md": "# 直下の会議\n",
        "202610/20261014_1030_定例会議.md": _WITH_FRONTMATTER,
        "2026/202609/20260930_0900_壊れた.md": "---\ntitle: [broken\n---\n# 壊れた frontmatter の会議\n",
        "メモ.md": "# 日付の無いメモ\n",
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
    expected = {"outcome": "written", "listed": 4, "path": _INDEX.as_posix()}
    assert index | expected == index and "pages" not in index
    assert _locations(project) == [
        "20261101_0900_直下の会議.md",
        "202610/20261014_1030_定例会議.md",
        "2026/202609/20260930_0900_壊れた.md",
        "メモ.md",
    ]
    data = (project / _INDEX).read_bytes()
    assert b"\r" not in data and data.startswith(f"---\ngenerated_by: {MARK}\n---\n".encode())


def test_ac2_frontmatter_items_show_participants_and_agenda(project):
    _patrol(project, "--target", "minutes")
    assert _rows(project) == [
        "- 1_Communication/Minutes/20261101_0900_直下の会議.md | 2026-11-01 09:00 | 直下の会議",
        "- 1_Communication/Minutes/202610/20261014_1030_定例会議.md | 2026-10-14 10:30 | 定例会議"
        " | 種別: 会議 | 参加者: 山田、佐藤 | 議題: 予算",
        "- 1_Communication/Minutes/2026/202609/20260930_0900_壊れた.md | 2026-09-30 09:00 | 壊れた frontmatter の会議",
        "- 1_Communication/Minutes/メモ.md | 日付なし | 日付の無いメモ",
    ]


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
    added.write_text("# 追加の会議\n", encoding="utf-8")
    assert _patrol(project, "--target", "minutes", "--json")[1]["payload"]["index"]["listed"] == 5
    assert _locations(project)[0] == "20261120_1000_追加.md"
    added.unlink()
    (project / _MINUTES / "メモ.md").unlink()
    _patrol(project, "--target", "minutes")
    assert "20261120_1000_追加.md" not in _locations(project)
    assert "メモ.md" not in _locations(project)
    assert len(_rows(project)) == 3


def test_ac4_no_machine_index_is_left_in_the_minutes_folder(project):
    _patrol(project, "--target", "minutes")
    names = sorted(p.relative_to(project / _MINUTES).as_posix() for p in (project / _MINUTES).rglob("*"))
    assert [name for name in names if "INDEX" in name] == []


def _many(project: Path, count: int) -> None:
    for day in range(count):
        name = f"2026{10 + day // 28:02d}{day % 28 + 1:02d}_0900_会議{day:03d}.md"
        path = project / _MINUTES / name
        path.write_text(f"---\ntitle: 会議 {day}\nagenda: [{'議題' * 40}]\n---\n", encoding="utf-8")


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
    assert sorted(_locations(project)) == sorted(set(_locations(project))) and len(_locations(project)) == 300 + 4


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
    assert summary["failed_reasons"] == [{"reason": "index_unmarked"}]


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


@pytest.mark.parametrize("mark", [MARK, "doggies doberman sniff"])
def test_issue29_generated_files_are_not_minutes(project, mark):
    """#29 AC-1・AC-2・AC-7: 生成の印のある ``.md``（以前の目次 ``INDEX.md``。改名前の印も）は、場所と名前によらず
    未確認の議事録に数えず、目次に載せず、動かさず、消さない。外したことは RunLog に名前で残る。"""
    legacy = f"---\ngenerated_by: {mark}\nminutes_count: 0\n---\n# 議事録の目次\n".encode()
    (project / _MINUTES / "INDEX.md").write_bytes(legacy)
    (project / _MINUTES / "202610/20261001_目次.md").write_bytes(legacy)  # 日付の名前・月フォルダの中でも
    code, envelope = _patrol(project, "--target", "minutes", "--json")
    assert code == 0 and envelope["payload"]["index"]["outcome"] == "written"
    assert (project / _MINUTES / "INDEX.md").read_bytes() == legacy
    assert (project / _MINUTES / "202610/20261001_目次.md").read_bytes() == legacy
    assert "INDEX.md" not in _locations(project) and "202610/20261001_目次.md" not in _locations(project)
    kept = [e["payload"] for e in _events(project) if e["event"] == "minutes_bury_kept"]
    assert {"path": "INDEX.md", "reason": "generated"} in [{k: p[k] for k in ("path", "reason")} for p in kept]
    paths = [m["path"] for m in _sniff_unreviewed(project)]
    assert not any(path.endswith(("INDEX.md", "目次.md")) for path in paths) and len(paths) == 4
    run = sorted((project / ".doggies/logs/doberman").glob("*-sniff*"))[-1]
    events = [json.loads(line) for line in (run / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    skipped = [e["payload"]["files"] for e in events if e["event"] == "minutes_generated_skipped"]
    assert skipped and sorted(skipped[0]) == ["202610/20261001_目次.md", "INDEX.md"]


def test_issue29_unmarked_or_other_mark_index_is_still_minutes(project):
    """#29 AC-4: 生成の印の無い ``INDEX.md``（ほかの道具の ``generated_by`` を含む）は、PR #28 のとおり議事録。"""
    (project / _MINUTES / "INDEX.md").write_text("---\ngenerated_by: someone else\n---\n# 人の目次\n", "utf-8")
    _patrol(project, "--target", "minutes")
    assert "INDEX.md" in _locations(project)
    assert "1_Communication/Minutes/INDEX.md" in [m["path"] for m in _sniff_unreviewed(project)]


def test_ac6_broken_frontmatter_is_listed_by_h1_and_logged(project):
    code, envelope = _patrol(project, "--target", "minutes", "--json")
    assert code == 0
    assert envelope["payload"]["index"]["frontmatter_unreadable"] == ["2026/202609/20260930_0900_壊れた.md"]
    assert " | 2026-09-30 09:00 | 壊れた frontmatter の会議" in (project / _INDEX).read_text(encoding="utf-8")
    unreadable = [e["payload"] for e in _events(project) if e["event"] == "minutes_frontmatter_unreadable"]
    assert unreadable == [{"file": "2026/202609/20260930_0900_壊れた.md", "reason": "invalid_yaml", "field": None}]


def test_ac6_no_minutes_writes_an_empty_index_and_sniff_says_current(tmp_path):
    (tmp_path / _MINUTES).mkdir(parents=True)
    assert _sniff(tmp_path)["index"] == "current"
    code, envelope = _patrol(tmp_path, "--target", "minutes", "--json")
    assert (
        code == 0 and envelope["payload"]["index"] | {"outcome": "written", "listed": 0} == envelope["payload"]["index"]
    )
    assert _rows(tmp_path) == [] and len(_pages(tmp_path)) == 1
    assert _sniff(tmp_path)["index"] == "current"


def test_long_agenda_is_cut_only_in_the_agenda_column_and_logged(project):
    """1 行が上限を超える議事録だけ、議題の末尾を切って印を付ける。ログには場所・列の名前・大きさだけを残す。"""
    agenda = "長い議題" * 3_000  # 36 KB
    (project / _MINUTES / "20261102_1000_長い.md").write_text(
        f"---\ntitle: 長い会議\nparticipants: [山田]\nagenda: {agenda}\n---\n", encoding="utf-8"
    )
    code, envelope = _patrol(project, "--target", "minutes", "--json")
    assert code == 0
    row = next(row for row in _rows(project) if "長い.md" in row)
    assert len(row.encode()) <= index_page.MAX_LINE_BYTES
    assert row.startswith(
        "- 1_Communication/Minutes/20261102_1000_長い.md | 2026-11-02 10:00 | 長い会議 | 参加者: 山田 | 議題: 長い議題"
    )
    assert row.endswith("…（長いので以降を省きました。全文は議事録にあります）")
    cut = [e["payload"] for e in _events(project) if e["event"] == "minutes_index_line_truncated"]
    assert cut == [{"file": "20261102_1000_長い.md", "columns": ["agenda"], "bytes": len(row.encode())}]
    assert "長い議題" not in json.dumps(cut, ensure_ascii=False)


def test_extreme_title_and_participants_still_fit_one_line(project):
    """UAT の発見: 題名 6,000 字・参加者 6,000 字の議事録でも、1 行は上限以下（#11 AC-7）。"""
    (project / _MINUTES / "20261102_1000_極端.md").write_text(
        f"---\ntitle: {'題' * 6_000}\nparticipants: [{'参' * 6_000}]\nagenda: {'議' * 6_000}\n---\n",
        encoding="utf-8",
    )
    code, _ = _patrol(project, "--target", "minutes", "--json")
    assert code == 0
    row = next(row for row in _rows(project) if "極端.md" in row)
    assert len(row.encode()) <= index_page.MAX_LINE_BYTES
    assert all(len(other.encode()) < 1_000 for other in _rows(project) if other != row)  # 他の行は切らない
    assert row.startswith("- 1_Communication/Minutes/20261102_1000_極端.md | 2026-11-02 10:00 | 題")
    cut = next(e["payload"] for e in _events(project) if e["event"] == "minutes_index_line_truncated")
    assert cut["columns"] == ["agenda", "title"]  # 列の内部の名前（doctor が表示できる ASCII、#3569）
    assert "題題" not in json.dumps(cut, ensure_ascii=False)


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
    assert len(paths) == 4 and not any(path.startswith(".doggies") for path in paths)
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
    assert before["incomplete"] == dry["payload"]["tag"]["incomplete"]
    code, envelope = _patrol(project, "--target", "minutes", "--json")
    assert code == 0
    tag, index = envelope["payload"]["tag"], envelope["payload"]["index"]
    assert before["incomplete"] == tag["incomplete"] == 3
    assert len(envelope["payload"]["bury"]["moved"]) == 1
    assert before["unsupported"] == len(tag["unsupported"])
    assert (before["index"], index["outcome"]) == ("stale", "written")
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
    assert events["minutes_index_scanned"] == {
        "event": "minutes_index_scanned",
        "scanned": 4,
        "listed": 4,
        "with_frontmatter": 1,  # 壊れた frontmatter は数えない
    }
    assert events["minutes_index_written"] | {"outcome": "written"} == events["minutes_index_written"]
    assert events["minutes_index_written"]["bytes"] > 0
    assert events["minutes_frontmatter_unreadable"]["file"] == "20260930_0900_壊れた.md"
    assert written["failures"] == []
    assert "index_unmarked" in refused["failures"]
    assert result.exit_code == 1


def test_ac10_doctor_shows_the_index_vocabulary_by_name(project, monkeypatch):
    """#3493 AC-10: 議題を切った議事録と目次の書き込みを、doctor が名前で出す。"""
    monkeypatch.setattr(index_page, "MAX_LINE_BYTES", 2_000)
    (project / _MINUTES / "20261102_1000_長い.md").write_text(f"---\nagenda: {'議題' * 1_000}\n---\n", "utf-8")
    _patrol(project, "--target", "minutes")
    result = CliRunner().invoke(cli, ["doctor", "doberman", str(project), "--json"])
    (first,) = json.loads(result.output)["runs"]
    cut = next(entry for entry in first["events"] if entry["event"] == "minutes_index_line_truncated")
    assert cut["file"] == "1_Communication/Minutes/20261102_1000_長い.md" and cut["bytes"] > 0
    assert cut["columns"] == ["agenda"]  # 切った列を doctor が名前で出す（#3569）
    written = next(entry for entry in first["events"] if entry["event"] == "minutes_index_written")
    assert written["outcome"] == "written" and written["bytes"] > 0
    assert first["failures"] == []


def test_failed_replace_keeps_previous_index_and_logs_os_error(project, monkeypatch):
    """#3019: 同期フォルダで置き換えが WinError 5 になっても、元の目次は残る。"""
    _patrol(project, "--target", "minutes")
    before = (project / _INDEX).read_bytes()
    (project / _MINUTES / "20261120_1000_追加.md").write_text("# 追加\n", encoding="utf-8")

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
    assert "--limit 0 のため、LLM を使ったメタデータの補完はしませんでした（未整備 2 件）。" in result.output
    assert "目次を書き込みました: .doggies/index/minutes/ALL_INDEX.md（4 件）" in result.output
    assert "frontmatter を読めなかった議事録: 2026/202609/20260930_0900_壊れた.md" in result.output
