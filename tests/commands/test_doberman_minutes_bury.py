"""``doberman patrol --target minutes`` の移動の段: 先月までの議事録を月・年のフォルダへ移す（#3205）。"""

from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.services.runlog_paths import project_logs
from doggies.cli import cli
from doggies.commands import session_lock
from doggies.commands.doberman import minutes_bury
from doggies.commands.doberman.minutes_ledger import unreviewed, write_record
from doggies.domain.doberman.index_page import MARK
from doggies.utils.object_id import new_id
from doggies.paths import CORRECTION_INFLIGHT_DIR

from tests import doberman_index
from tests.link_fixtures import make_dir_link

_MINUTES = Path("1_Communication/Minutes")
_INDEX = Path(".doggies/index/minutes/ALL_INDEX.md")


@pytest.fixture(autouse=True)
def _no_wait(monkeypatch):
    monkeypatch.setattr(minutes_bury, "_sleep", lambda _seconds: None)


def _today(monkeypatch, value: date) -> None:
    monkeypatch.setattr(minutes_bury, "_today", lambda: value)


def _write(project: Path, rel: str, text: str = "# 会議\n") -> Path:
    path = project / _MINUTES / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _patrol(project: Path, *args: str, limit: str = "0") -> tuple[int, dict]:
    """移動だけを見るので、既定は ``--limit 0``（LLM も檻も起こさない）。"""
    argv = ["doberman", "patrol", str(project), "--target", "minutes", "--json", "--limit", limit, *args]
    result = CliRunner().invoke(cli, argv)
    lines = [json.loads(line) for line in result.output.splitlines() if line.startswith("{")]
    return result.exit_code, lines[-1]["payload"] if lines else {}


def _plan(project: Path) -> dict:
    """何も変えずに調べた結果（``patrol --sniff``）。しまう予定は ``bury`` に入る。"""
    result = CliRunner().invoke(cli, ["doberman", "patrol", str(project), "--sniff", "--target", "minutes", "--json"])
    assert result.exit_code == 0, result.output
    return json.loads(result.output.splitlines()[-1])["payload"]["sniff"]["minutes"]


def _runs(project: Path) -> list[Path]:
    return sorted((project_logs(project) / "doberman").glob("*-patrol*"))


def _event_names(run: Path) -> list[str]:
    return [json.loads(line)["event"] for line in (run / "events.jsonl").read_text(encoding="utf-8").splitlines()]


class _FakeBackend:
    """メタデータの補完の LLM の代わり。決まった参加者・議題を返す。"""

    def __init__(self) -> None:
        self.prompts: list[str] = []

    def resolve(self, spec, *, ctx, backend_name):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args: object) -> bool:
        return False

    async def turn(self, prompt: str):
        from doggies.domain.common.ports import TurnResult

        self.prompts.append(prompt)
        return TurnResult(text="", session_id="s", structured_output={"participants": ["山田"], "topics": ["予算"]})


def _tree(project: Path) -> list[str]:
    root = project / _MINUTES
    return sorted(path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file())


def _events(project: Path, name: str) -> list[dict]:
    run = sorted((project_logs(project) / "doberman").glob("*-patrol*"))[-1]
    lines = (run / "events.jsonl").read_text(encoding="utf-8").splitlines()
    return [record["payload"] for line in lines if (record := json.loads(line))["event"] == name]


def _kept(payload: dict) -> dict[str, str]:
    return {item["path"]: item["reason"] for item in payload["bury"]["kept"]}


def _locations(project: Path) -> list[str]:
    """目次 ``.doggies/index/minutes/ALL_INDEX.md`` の行の場所（``Minutes/`` からの相対、#3493）。"""
    prefix = f"{_MINUTES.as_posix()}/"
    return [path.removeprefix(prefix) for path in doberman_index.paths(project, "minutes")]


def test_ac1_last_month_moves_to_month_folder_and_current_month_stays(tmp_path, monkeypatch):
    _today(monkeypatch, date(2026, 11, 14))
    _write(tmp_path, "20261014_1030_定例.md")
    _write(tmp_path, "20261101_0900_今月.md")
    code, payload = _patrol(tmp_path)
    assert code == 0
    assert _tree(tmp_path) == ["202610/20261014_1030_定例.md", "20261101_0900_今月.md"]
    assert payload["bury"]["moved"] == [
        {"kind": "file", "from": "20261014_1030_定例.md", "to": "202610/20261014_1030_定例.md"}
    ]
    assert payload["bury"]["stayed_current_month"] == 1
    assert payload["bury"]["today"] == "2026-11-14"
    (moved,) = _events(tmp_path, "minutes_buried")
    assert moved | {"to_year": "2026", "to_month": "202610"} == moved


def _new_year(project: Path) -> None:
    _write(project, "202610/20261014_1030_定例.md")
    _write(project, "20261205_1000_年末.md")
    _write(project, "20270110_0900_年始.md")


def test_ac2_new_year_moves_month_folders_and_last_year_minutes_under_the_year(tmp_path, monkeypatch):
    _today(monkeypatch, date(2027, 1, 15))
    _new_year(tmp_path)
    code, payload = _patrol(tmp_path)
    assert code == 0
    assert _tree(tmp_path) == [
        "2026/202610/20261014_1030_定例.md",
        "2026/202612/20261205_1000_年末.md",
        "20270110_0900_年始.md",
    ]
    assert {"kind": "folder", "from": "202610", "to": "2026/202610"} in payload["bury"]["moved"]


def test_ac3_index_lists_the_moved_paths(tmp_path, monkeypatch):
    _today(monkeypatch, date(2027, 1, 15))
    _new_year(tmp_path)
    for path in (tmp_path / _MINUTES).rglob("*.md"):  # 目次に載るのは ID のあるタグだけ（Issue #90）
        day = f"{path.name[:4]}-{path.name[4:6]}-{path.name[6:8]}"
        head = f"id: {new_id('minutes')}\ntitle: 会議\ndate: {day}\nparticipants: []\ntopics: [会議]"
        path.write_text(f"---\n{head}\n---\n", "utf-8")
    _, payload = _patrol(tmp_path)
    assert payload["index"]["outcome"] == "checked"
    assert _locations(tmp_path) == [
        "20270110_0900_年始.md",
        "2026/202612/20261205_1000_年末.md",
        "2026/202610/20261014_1030_定例.md",
    ]


def test_ac4_pdf_moves_with_its_minutes(tmp_path, monkeypatch):
    _today(monkeypatch, date(2026, 11, 14))
    _write(tmp_path, "20261014_1030_定例.md")
    (tmp_path / _MINUTES / "20261014_1030_定例.pdf").write_bytes(b"%PDF")
    (tmp_path / _MINUTES / "20261014_1030_定例.docx").write_bytes(b"x")
    code, payload = _patrol(tmp_path)
    assert code == 0
    assert "202610/20261014_1030_定例.md" in _tree(tmp_path)
    assert "202610/20261014_1030_定例.pdf" in _tree(tmp_path)
    assert "20261014_1030_定例.docx" in _tree(tmp_path)  # 同じ stem でも PDF 以外は動かさない
    assert payload["bury"]["moved"][0]["with"] == ["20261014_1030_定例.pdf"]
    assert _kept(payload)["20261014_1030_定例.docx"] == "not_minutes"


def test_pdf_failure_puts_the_minutes_back(tmp_path, monkeypatch):
    _today(monkeypatch, date(2026, 11, 14))
    _write(tmp_path, "20261014_1030_定例.md")
    (tmp_path / _MINUTES / "20261014_1030_定例.pdf").write_bytes(b"%PDF")
    real = os.rename

    def denied(src, dst, *args, **kwargs):
        if str(src).endswith(".pdf"):
            error = PermissionError(13, "Access is denied")
            error.winerror = 5  # type: ignore[attr-defined]
            raise error
        return real(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "rename", denied)
    code, payload = _patrol(tmp_path)
    assert code == 1
    assert "20261014_1030_定例.md" in _tree(tmp_path)
    assert "20261014_1030_定例.pdf" in _tree(tmp_path)
    (failed,) = payload["bury"]["failed"]
    assert failed | {"reason": "PermissionError", "rollback": "ok", "errno": 13} == failed


def test_ac5_undated_files_and_user_folders_stay(tmp_path, monkeypatch):
    _today(monkeypatch, date(2026, 11, 14))
    _write(tmp_path, "メモ.md")
    _write(tmp_path, "INDEX.md", f"---\ngenerated_by: {MARK}\n---\n")
    _write(tmp_path, "メモ/20261001_0900_置いた.md")
    _write(tmp_path, ".隠し.md")
    before = _tree(tmp_path)
    code, payload = _patrol(tmp_path)
    assert code == 0
    # 以前の目次 INDEX.md も、生成の印によらず日付の無いほかの議事録と同じに扱う。消しもしない（#20・#35）
    assert _tree(tmp_path) == before
    assert "legacy" not in payload["index"]
    assert _kept(payload) == {"メモ.md": "undated", "INDEX.md": "undated", "メモ": "user_folder", ".隠し.md": "hidden"}


def test_ac6_existing_destination_is_not_overwritten_and_logged(tmp_path, monkeypatch):
    _today(monkeypatch, date(2026, 11, 14))
    _write(tmp_path, "20261014_1030_定例.md", "# 直下\n")
    _write(tmp_path, "202610/20261014_1030_定例.md", "# 先にあった\n")
    code, payload = _patrol(tmp_path)
    assert code == 0
    assert (tmp_path / _MINUTES / "20261014_1030_定例.md").read_text(encoding="utf-8") == "# 直下\n"
    assert (tmp_path / _MINUTES / "202610/20261014_1030_定例.md").read_text(encoding="utf-8") == "# 先にあった\n"
    assert _kept(payload)["20261014_1030_定例.md"] == "destination_exists"
    kept = _events(tmp_path, "minutes_bury_kept")
    assert {"path": "20261014_1030_定例.md", "reason": "destination_exists"} in kept


def test_same_name_elsewhere_is_not_moved(tmp_path, monkeypatch):
    _today(monkeypatch, date(2026, 11, 14))
    _write(tmp_path, "20261014_1030_定例.md")
    _write(tmp_path, "メモ/20261014_1030_定例.md")
    _, payload = _patrol(tmp_path)
    assert "20261014_1030_定例.md" in _tree(tmp_path)
    assert _kept(payload)["20261014_1030_定例.md"] == "duplicate_name"


def test_ac7_minutes_under_correction_stay_and_markers_without_target_are_counted(tmp_path, monkeypatch):
    _today(monkeypatch, date(2026, 11, 14))
    _write(tmp_path, "20261014_1030_定例.md")
    _write(tmp_path, "20261015_1030_別件.md")
    markers = tmp_path / CORRECTION_INFLIGHT_DIR
    markers.mkdir(parents=True)
    target = {"run_id": "r1", "target": f"{_MINUTES.as_posix()}/20261014_1030_定例.md"}
    (markers / "r1.json").write_text(json.dumps(target), encoding="utf-8")
    (markers / "r0.json").write_text(json.dumps({"run_id": "r0", "session_id": "old"}), encoding="utf-8")
    _, payload = _patrol(tmp_path)
    assert "20261014_1030_定例.md" in _tree(tmp_path)
    assert "202610/20261015_1030_別件.md" in _tree(tmp_path)
    assert _kept(payload)["20261014_1030_定例.md"] == "correction_in_flight"
    (counted,) = _events(tmp_path, "minutes_bury_markers")
    assert counted == {"with_target": 1, "without_target": 1, "unreadable": 0}


def test_ac8_second_run_moves_nothing_and_keeps_the_index(tmp_path, monkeypatch):
    _today(monkeypatch, date(2027, 1, 15))
    _new_year(tmp_path)
    _patrol(tmp_path)
    before = doberman_index.db(tmp_path).read_bytes()
    code, payload = _patrol(tmp_path)
    assert code == 0
    assert payload["bury"]["moved"] == []
    assert payload["index"]["outcome"] == "checked"
    assert doberman_index.db(tmp_path).read_bytes() == before


def test_ac9_sniff_lists_plans_and_changes_nothing(tmp_path, monkeypatch):
    _today(monkeypatch, date(2027, 1, 15))
    _new_year(tmp_path)
    before = _tree(tmp_path)
    payload = _plan(tmp_path)
    assert _tree(tmp_path) == before
    assert not (tmp_path / _MINUTES / "2026").exists()
    assert payload["bury"]["moved"] == []
    assert payload["bury"]["planned"] == [
        {"kind": "folder", "from": "202610", "to": "2026/202610"},
        {"kind": "file", "from": "20261205_1000_年末.md", "to": "2026/202612/20261205_1000_年末.md"},
    ]
    assert payload["movable"] == 2 and not _runs(tmp_path)


def test_ac10_reviewed_minutes_stay_reviewed_after_the_move(tmp_path, monkeypatch):
    _today(monkeypatch, date(2026, 11, 14))
    _write(tmp_path, "20261014_1030_定例.md")
    (found,) = unreviewed(tmp_path)
    write_record(tmp_path, found, run_id="test")
    _patrol(tmp_path)
    assert "202610/20261014_1030_定例.md" in _tree(tmp_path)
    result = CliRunner().invoke(cli, ["doberman", "patrol", "--sniff", "--json", str(tmp_path)])
    assert result.exit_code == 0
    assert json.loads(result.output.splitlines()[-1])["payload"]["unreviewed"] == []


def test_ac11_recording_stays_minuted_after_the_move(tmp_path, monkeypatch):
    from doggies.commands.shepherd.recordings import _recording_entry

    _today(monkeypatch, date(2026, 11, 14))
    _write(tmp_path, "20261014_1030_定例.md")
    session = tmp_path / ".doggies/sessions/20261014-103000"
    session.mkdir(parents=True)
    (session / "transcript.txt").write_text("発言", encoding="utf-8")
    sidecar = {"minutes_rel": f"{_MINUTES.as_posix()}/20261014_1030_定例.md", "summary_text": ""}
    (session / ".post-meeting-result.json").write_text(json.dumps(sidecar), encoding="utf-8")
    _patrol(tmp_path)
    entry = _recording_entry(session, tmp_path.resolve())
    assert entry is not None
    # Shepherd は成功の記録だけで議事録ありと判定し、移動先を探さない（stellar-aiz/doggies#568）
    assert entry["minutes_rel"] == f"{_MINUTES.as_posix()}/20261014_1030_定例.md"


def test_ac12_linked_month_folder_is_not_a_destination(tmp_path, monkeypatch):
    _today(monkeypatch, date(2026, 11, 14))
    project = tmp_path / "project"
    outside = tmp_path / "outside"
    outside.mkdir()
    _write(project, "20261014_1030_定例.md")
    make_dir_link(project / _MINUTES / "202610", outside)
    code, payload = _patrol(project)
    assert code == 0
    assert list(outside.iterdir()) == []
    assert (project / _MINUTES / "20261014_1030_定例.md").is_file()
    assert _kept(payload)["20261014_1030_定例.md"] == "linked_destination"
    assert _kept(payload)["202610"] == "linked_entry"


def test_future_dates_and_mismatched_dates_stay(tmp_path, monkeypatch):
    _today(monkeypatch, date(2026, 11, 14))
    _write(tmp_path, "20261201_0900_来月.md")
    _write(tmp_path, "202610/20260901_0900_ずれ.md")
    _write(tmp_path, "20261399_0900_ありえない.md")
    before = _tree(tmp_path)
    _, payload = _patrol(tmp_path)
    assert _tree(tmp_path) == before
    assert _kept(payload) == {
        "20261201_0900_来月.md": "future_date",
        "202610/20260901_0900_ずれ.md": "date_mismatch",
        "20261399_0900_ありえない.md": "undated",
    }


def test_existing_year_month_folder_is_merged_one_by_one_and_left(tmp_path, monkeypatch):
    _today(monkeypatch, date(2027, 1, 15))
    _write(tmp_path, "2026/202610/20261001_0900_先.md")
    _write(tmp_path, "202610/20261014_1030_定例.md")
    _write(tmp_path, "202610/20260901_0900_ずれ.md")
    code, payload = _patrol(tmp_path)
    assert code == 0
    assert "2026/202610/20261014_1030_定例.md" in _tree(tmp_path)
    assert "202610/20260901_0900_ずれ.md" in _tree(tmp_path)
    assert _kept(payload)["202610/20260901_0900_ずれ.md"] == "date_mismatch"
    assert _kept(payload)["202610"] == "folder_left_after_merge"


def test_rename_failure_keeps_the_file_and_the_rest_continue(tmp_path, monkeypatch):
    """#3019: 同期フォルダで rename が WinError 5 になっても、その 1 件だけ残して続ける。"""
    _today(monkeypatch, date(2026, 11, 14))
    _write(tmp_path, "20261014_1030_定例.md")
    _write(tmp_path, "20261015_1030_別件.md")
    real = os.rename

    def denied(src, dst, *args, **kwargs):
        if Path(src).name == "20261014_1030_定例.md":
            error = PermissionError(13, "Access is denied")
            error.winerror = 5  # type: ignore[attr-defined]
            raise error
        return real(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "rename", denied)
    code, payload = _patrol(tmp_path)
    assert code == 1
    assert "20261014_1030_定例.md" in _tree(tmp_path)
    assert "202610/20261015_1030_別件.md" in _tree(tmp_path)
    (failed,) = _events(tmp_path, "minutes_bury_failed")
    assert failed | {"reason": "PermissionError", "errno": 13} == failed
    assert payload["index"]["outcome"] == "checked"


def test_still_changing_minutes_wait_for_the_next_run(tmp_path, monkeypatch):
    _today(monkeypatch, date(2026, 11, 14))
    path = _write(tmp_path, "20261014_1030_定例.md")
    monkeypatch.setattr(minutes_bury, "_sleep", lambda _s: path.write_text("# 書き足し中\n追記\n", encoding="utf-8"))
    _, payload = _patrol(tmp_path)
    assert "20261014_1030_定例.md" in _tree(tmp_path)
    assert _kept(payload)["20261014_1030_定例.md"] == "still_changing"


def test_minutes_of_a_meeting_shepherd_holds_stay(tmp_path, monkeypatch):
    _today(monkeypatch, date(2026, 11, 14))
    _write(tmp_path, "20261014_1030_定例.md", "---\ntitle: 定例\nsession_id: 20261014-103000\n---\n# 定例\n")
    with session_lock.acquire_session_lock(tmp_path, "20261014-103000", dog="shepherd"):
        _, payload = _patrol(tmp_path)
    assert "20261014_1030_定例.md" in _tree(tmp_path)
    assert _kept(payload)["20261014_1030_定例.md"] == "session_busy"
    _, payload = _patrol(tmp_path)
    assert "202610/20261014_1030_定例.md" in _tree(tmp_path)


def test_minutes_found_by_their_id_in_the_session_manifest_stay_while_shepherd_holds_it(tmp_path, monkeypatch):
    """新しい議事録は session_id を持たず、会議との対応は manifest の minutes_id で引く（Issue #90・Issue #92）。"""
    _today(monkeypatch, date(2026, 11, 14))
    minutes_id = new_id("minutes")
    _write(tmp_path, "20261014_1030_定例.md", f'---\nid: "{minutes_id}"\ntitle: "定例"\n---\n# 定例\n')
    session = tmp_path / ".doggies/sessions/20261014-103000"
    session.mkdir(parents=True)
    (session / "manifest.json").write_text(json.dumps({"minutes_id": minutes_id}), encoding="utf-8")
    with session_lock.acquire_session_lock(tmp_path, "20261014-103000", dog="shepherd"):
        _, payload = _patrol(tmp_path)
    assert _kept(payload)["20261014_1030_定例.md"] == "session_busy"
    _, payload = _patrol(tmp_path)
    assert "202610/20261014_1030_定例.md" in _tree(tmp_path)


def test_doctor_reads_moves_and_reasons(tmp_path, monkeypatch):
    _today(monkeypatch, date(2027, 1, 15))
    _new_year(tmp_path)
    _write(tmp_path, "メモ.md")
    _patrol(tmp_path)
    result = CliRunner().invoke(cli, ["doctor", "doberman", str(tmp_path), "--json"])
    (run,) = json.loads(result.output)["runs"]
    events = run["events"]
    assert {
        "event": "minutes_buried",
        "kind": "folder",
        "to_year": "2026",
        "to_month": "202610",
        # 元と先は project からの相対パス（末尾の名前だけでは移動先が読めない、#3257）
        "from": "1_Communication/Minutes/202610",
        "to": "1_Communication/Minutes/2026/202610",
    } in events
    assert {"event": "minutes_bury_kept", "reason": "undated", "path": "1_Communication/Minutes/メモ.md"} in events
    completed = next(e for e in events if e["event"] == "minutes_bury_completed")
    assert completed | {"today": "2027-01-15", "mode": "apply", "moved": 2, "failed": 0} == completed
    assert run["failures"] == []


def _human(project: Path, *args: str) -> str:
    result = CliRunner().invoke(cli, ["doberman", "patrol", str(project), "--target", "minutes", "--limit", "0", *args])
    assert result.exit_code == 0, result.output
    return result.output


def test_human_output_explains_reasons_and_summarizes(tmp_path, monkeypatch):
    _today(monkeypatch, date(2027, 1, 15))
    _write(tmp_path, "202610/20261014_1030_定例.md")
    _write(tmp_path, "20261205_1000_年末.md")
    (tmp_path / _MINUTES / "20261205_1000_年末.pdf").write_bytes(b"%PDF")
    _write(tmp_path, "20270110_0900_今月.md")
    _write(tmp_path, "メモ.md")
    _write(tmp_path, "メモ/20261001_0900_置いた.md")
    _write(tmp_path, "20270301_0900_来月.md")
    long_name = "20261120_1000_" + "とても長い会議の名前" * 4 + ".md"  # 1 行が 80 桁を超える（Windows のパス長の内側）
    _write(tmp_path, long_name)
    output = _human(tmp_path)
    lines = output.splitlines()
    assert "フォルダごと移動しました: 202610 → 2026/202610" in lines
    assert "移動しました: 20261205_1000_年末.md → 2026/202612/20261205_1000_年末.md（PDF も一緒に）" in lines
    # 長いパスも 1 行のまま（折り返さない）
    assert f"移動しました: {long_name} → 2026/202611/{long_name}" in lines
    assert "動かしませんでした: メモ.md（ファイル名に日付がありません）" in lines
    assert "動かしませんでした: メモ（月別フォルダではありません）" in lines
    assert "動かしませんでした: 20270301_0900_来月.md（日付が今月より後です）" in lines
    # 当月分は 1 件ずつ出さない（--json と RunLog には残る）
    assert "20270110_0900_今月.md" not in output
    assert "移動 3 件、動かさなかったもの 3 件（今月分 1 件はそのまま）。" in lines


def test_human_output_names_unknown_reasons_as_is(capsys):
    from rich.console import Console

    report = minutes_bury.empty_report(dry_run=False, today=date(2026, 11, 14))
    report["kept"] = [{"path": "x.md", "reason": "something_new"}, {"path": ".隠し.md", "reason": "hidden"}]
    minutes_bury.print_report(report, Console(soft_wrap=True), Console(stderr=True))
    out = capsys.readouterr().out
    assert "動かしませんでした: x.md（something_new）" in out
    assert ".隠し.md" not in out
    assert "移動 0 件、動かさなかったもの 1 件。" in out


def test_human_sniff_lists_plans(tmp_path, monkeypatch):
    _today(monkeypatch, date(2026, 11, 14))
    _write(tmp_path, "20261014_1030_定例.md")
    result = CliRunner().invoke(cli, ["doberman", "patrol", str(tmp_path), "--sniff", "--target", "minutes"])
    assert result.exit_code == 0, result.output
    assert "月別フォルダへ移す予定の議事録: 1 件" in result.output
    assert "- 20261014_1030_定例.md → 202610/20261014_1030_定例.md" in result.output
    assert _tree(tmp_path) == ["20261014_1030_定例.md"]


# ---------------------------------------------------------------------------
# メタデータの補完（#3206、tag）との並び: 移動は host で、子を起こす前に 1 回だけ
# ---------------------------------------------------------------------------


def test_host_buries_once_then_child_tags_and_reports_the_bury(tmp_path, monkeypatch):
    from doggies.commands.doberman import minutes_tags
    from doggies.services import confinement

    _today(monkeypatch, date(2026, 11, 14))
    _write(tmp_path, "20261014_1030_定例.md")
    _write(tmp_path, "20261101_0900_今月.md")
    monkeypatch.delenv(confinement.IN_CONTAINER_ENV, raising=False)
    monkeypatch.setattr(minutes_tags, "resolve", (fake := _FakeBackend()).resolve)
    child: dict = {}

    def reexec(argv, **kwargs):
        # 子の代わりに、同じ argv を confined の中として in-process で走らせる。
        argv = [str(tmp_path) if part == confinement.PROJECT_PLACEHOLDER else part for part in argv]
        monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
        result = CliRunner().invoke(cli, argv)
        monkeypatch.delenv(confinement.IN_CONTAINER_ENV)
        child["argv"], child["output"] = argv, result.output
        return result.exit_code

    monkeypatch.setattr(confinement, "reexec_confined", reexec)
    result = CliRunner().invoke(cli, ["doberman", "patrol", str(tmp_path), "--target", "minutes", "--json"])
    assert result.exit_code == 0
    payload = json.loads(child["output"].splitlines()[-1])["payload"]
    assert set(payload) == {"target", "bury", "tag", "index"}
    host_run, child_run = _runs(tmp_path)
    assert child["argv"][-2:] == ["--bury-run", host_run.name]
    assert payload["bury"]["moved"] == [
        {"kind": "file", "from": "20261014_1030_定例.md", "to": "202610/20261014_1030_定例.md"}
    ]
    assert payload["bury"]["host_run_id"] == host_run.name
    # tag と目次は移動後の場所で動く
    assert {item["path"] for item in payload["tag"]["results"]} == {
        "1_Communication/Minutes/202610/20261014_1030_定例.md",
        "1_Communication/Minutes/20261101_0900_今月.md",
    }
    assert len(fake.prompts) == 2
    assert "202610/20261014_1030_定例.md" in _locations(tmp_path)
    # 親の RunLog は移動だけ、子の RunLog は受け取った印と補完・目次（子は移動しない）
    host_events, child_events = _event_names(host_run), _event_names(child_run)
    assert "minutes_buried" in host_events and "minutes_tag_scanned" not in host_events
    assert "minutes_buried" not in child_events and "minutes_bury_completed" not in child_events
    assert "minutes_bury_carried" in child_events and "minutes_index_written" in child_events
    # 子は読み終えた受け渡しのファイルを消し、消せたことを残す（#3257）
    assert not (tmp_path / minutes_bury.HANDOFF_RELDIR / minutes_bury.HANDOFF_NAME).exists()
    carried = [
        json.loads(line)["payload"]
        for line in (child_run / "events.jsonl").read_text(encoding="utf-8").splitlines()
        if json.loads(line)["event"] == "minutes_bury_carried"
    ]
    assert carried == [{"host_run_id": host_run.name, "outcome": "read", "handoff": "removed"}]


def test_sniff_moves_nothing_calls_no_llm_and_writes_no_index(tmp_path, monkeypatch):
    from doggies.commands.doberman import minutes_tags
    from doggies.services import confinement

    _today(monkeypatch, date(2026, 11, 14))
    _write(tmp_path, "20261014_1030_定例.md")
    monkeypatch.delenv(confinement.IN_CONTAINER_ENV, raising=False)
    monkeypatch.setattr(confinement, "reexec_confined", lambda *a, **k: pytest.fail("must not start the child"))
    monkeypatch.setattr(minutes_tags, "resolve", lambda *a, **k: pytest.fail("must not call the LLM"))
    payload = _plan(tmp_path)
    assert payload | {"incomplete": 1, "movable": 1, "index": "absent"} == payload
    assert payload["bury"]["planned"][0]["to"] == "202610/20261014_1030_定例.md"
    assert _tree(tmp_path) == ["20261014_1030_定例.md"]
    assert not (tmp_path / ".doggies/index").exists()


def test_limit_zero_moves_and_rebuilds_the_index_without_llm(tmp_path, monkeypatch):
    from doggies.services import confinement

    _today(monkeypatch, date(2026, 11, 14))
    _write(tmp_path, "20261014_1030_定例.md")
    monkeypatch.delenv(confinement.IN_CONTAINER_ENV, raising=False)
    monkeypatch.setattr(confinement, "reexec_confined", lambda *a, **k: pytest.fail("must not start the child"))
    code, payload = _patrol(tmp_path)
    assert code == 0
    assert payload["tag"]["outcome"] == "limit_zero"
    assert payload["index"]["outcome"] == "checked"
    assert _tree(tmp_path) == ["202610/20261014_1030_定例.md"]
    (run,) = _runs(tmp_path)
    assert "minutes_bury_carried" not in _event_names(run)
