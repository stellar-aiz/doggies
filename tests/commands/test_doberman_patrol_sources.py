"""Project-open inventory and index checkpoints (#3633, #3667)."""

import json
import os
import shutil
from pathlib import Path

import pytest
from tests import doberman_index

from doggies.services.runlog_paths import project_logs
from doggies.commands.doberman import maintenance, patrol, patrol_sources, work_sources, work_tags
from doggies.commands.doberman.doctor import run_doctor
from doggies.paths import long_path
from tests.commands.conftest import read_runlog_events
from tests.link_fixtures import make_dir_link
from doggies.services.runlog import RunLog
from doggies.utils.object_id import new_id
from tests.commands import test_doberman_patrol_all as suite
from tests.commands.test_doberman_patrol_all import children as children

_INPUTS = {
    "minutes": ("notes.md", "# Old minutes"),
    "work": ("deal/v1/outputs/results.md", "# Old results"),
    "data": ("reports/results.md", "# Old report"),
}


def _put(path: Path, text: str) -> None:
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(text, encoding="utf-8")


@pytest.mark.parametrize(
    ("target", "files", "folders"),
    [
        ("minutes", ("meeting.md", "2026/another.md", "INDEX.md"), ()),  # INDEX.md も議事録（#20）
        ("work", ("work/v1/output.exe", "work/_input/reference.md"), ("work", "work/v1", "work/_input")),
        ("data", ("monthly/report.tsv", "monthly/TAG.md", "INDEX.md"), ()),  # INDEX.md もデータ（#20）
    ],
)
def test_scandir_snapshot_preserves_lstat_fingerprints(tmp_path, target, files, folders):
    project = tmp_path / "project"
    root = project / maintenance.TARGET_DIRS[target]
    outside = tmp_path / "outside"
    _put(outside / "excluded.md", "outside")
    for relative in (*files, ".hidden/excluded.md", ".hidden.md"):
        _put(root / relative, relative)
    if target == "work":
        for relative in ("Routine/excluded.md", "_archive/excluded.md", "work/v1/.hidden.md"):
            _put(root / relative, relative)
    make_dir_link(root / "linked", outside)
    make_dir_link((root / files[0]).parent / "nested_link", outside)
    expected = {path.relative_to(project).as_posix(): [] for path in (root, *(root / name for name in folders))}
    for name in files:
        path = root / name
        info = path.lstat()
        expected[path.relative_to(project).as_posix()] = [info.st_mode, info.st_size, info.st_mtime_ns]
    assert patrol_sources.snapshot(project, target) == expected


def test_scandir_work_entries_preserve_paths_and_sizes(tmp_path):
    project = tmp_path / "project"
    work = project / "3_Work/work"
    included = ("notes.md", "_input/reference.md", "v1/outputs/result.md", "v1/TAG.md", "v1/.hidden/report.md")
    for relative in (*included, ".root.md", "TAG.md", f"TAG.md.{32 * 'a'}.tmp"):
        _put(work / relative, relative)
    outside = tmp_path / "outside"
    _put(outside / "excluded.md", "outside")
    make_dir_link(work / "v1/linked", outside)
    expected = {name: (work / name).stat().st_size for name in included if "/.hidden/" not in name}
    source = work_sources.read(project, "work")
    assert dict(source.entries) == expected
    assert source.raw == b"TAG.md"
    assert source.shape.outputs == ("result.md",)


@pytest.mark.parametrize("target", _INPUTS)
def test_inventory_tracks_changes_without_opening_sources(tmp_path, monkeypatch, target):
    root = tmp_path / maintenance.TARGET_DIRS[target]
    relative, text = _INPUTS[target]
    item = root / relative
    before = patrol_sources.snapshot(tmp_path, target)
    _put(item, text)
    original = Path.open

    def watched(path, *args, **kwargs):
        assert not path.is_relative_to(root)
        return original(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", watched)
        after = patrol_sources.snapshot(tmp_path, target)
        assert before != after
        assert after == patrol_sources.snapshot(tmp_path, target)
    item.write_text("revision", encoding="utf-8")
    assert after != patrol_sources.snapshot(tmp_path, target)
    moved = item.rename(item.with_stem("renamed"))
    renamed = patrol_sources.snapshot(tmp_path, target)
    assert item.relative_to(tmp_path).as_posix() not in renamed
    assert moved.relative_to(tmp_path).as_posix() in renamed
    moved.unlink()
    assert moved.relative_to(tmp_path).as_posix() not in patrol_sources.snapshot(tmp_path, target)


@pytest.mark.parametrize("target", _INPUTS)
def test_render_checkpoints_sources_and_clears_deleted_root(tmp_path, target):
    root = tmp_path / maintenance.TARGET_DIRS[target]
    relative, text = _INPUTS[target]
    _put(root / relative, text)
    # 目次に載るのは ID のあるタグだけ（Issue #90）
    prefix = {"minutes": "minutes", "work": "work", "data": "data"}[target]
    tag = f"---\nid: {new_id(prefix)}\n---\n"
    if target == "minutes":
        _put(root / relative, tag + text)
    else:
        _put(root / relative.split("/")[0] / "TAG.md", tag)
    with RunLog(cwd=tmp_path, dog="doberman", run_kind="patrol") as log, patrol_sources.observing() as observed:

        def render():
            result = patrol.patrol_target(tmp_path, log, target, limit=0, judge_limit=0, backend_name="claude")
            from doggies.commands.doberman import object_catalog

            assert result["index"]["outcome"] in ("checked", target + "_dir_missing")
            assert observed[target] == patrol_sources.snapshot(tmp_path, target)
            assert object_catalog.refresh(tmp_path, log, (target,))
            return doberman_index.paths(tmp_path, target)

        assert len(render()) == 1
        shutil.rmtree(root)
        assert not render()
        assert not root.exists()


def test_canonical_rules_and_nested_sources_are_inputs(tmp_path):
    rules = tmp_path / ".doggies/maintenance/data/maintenance.MD"
    _put(rules, "rules")
    root = tmp_path / "2_Data"
    for relative in ("folder/TAG.md", "folder/wiki/INDEX.md", ".tmp/name.md", "INDEX.md"):
        _put(root / relative, "sample")
    inputs = patrol_sources.snapshot(tmp_path, "data")
    assert set(inputs) == {
        "2_Data",
        "2_Data/folder/TAG.md",
        "2_Data/folder/wiki/INDEX.md",
        "2_Data/INDEX.md",  # 直下の INDEX.md も普通のデータ（#20）
        rules.relative_to(tmp_path).as_posix(),
    }


@pytest.mark.parametrize("target", _INPUTS)
def test_reopen_reindexes_only_changed_target(tmp_path, target, monkeypatch, children):
    answer = suite._reply

    def reply(spec, prompt):
        fields = answer(spec, prompt)
        if "改訂された営業資料" in prompt and "summary" in fields:
            fields["summary"] = "改訂された営業資料の概要"
        return fields

    monkeypatch.setattr(suite, "_reply", reply)
    fake = suite._Fake()
    suite._use(fake, monkeypatch)
    monkeypatch.setattr(suite.minutes_bury, "_today", lambda: suite._NOW.date())
    monkeypatch.setattr(suite.patrol_all, "_now", lambda: suite._NOW)
    monkeypatch.setattr(suite.minutes_bury, "_sleep", lambda _: None)
    suite._seed(tmp_path, minutes=1, works=1, data=1)

    def reopen():
        assert suite._invoke(tmp_path, "--due")[1]["due"]
        code, result = suite._invoke(tmp_path, "--auto")
        assert (code, result["outcome"]) == (0, "done")

    reopen()
    fake.asked.clear()
    others = {k: doberman_index.rows(tmp_path, k) for k in _INPUTS if k != target}
    root = tmp_path / maintenance.TARGET_DIRS[target]
    place = root / ("added.md" if target == "minutes" else "added")
    sources = {"minutes": place, "work": place / "v1/outputs/new.md", "data": place / "new.txt"}
    source = sources[target]
    _put(source, "# 会議 added\nnew file")
    reopen()
    assert fake.asked and all("added" in item for item in fake.asked)
    assert source.is_file()

    assert place.relative_to(tmp_path).as_posix() in str(doberman_index.rows(tmp_path, target))
    fake.asked.clear()

    if target == "minutes":
        # タグを消して書き直させる（議事録のタグはファイルの先頭にある）
        source.write_text("# 会議 added 改訂\nnew file", encoding="utf-8")
        revised = "改訂"
    elif target == "work":
        revised = "revised.md"
        source.rename(source.with_name(revised))
    else:
        revised = "改訂された営業資料"
        source.write_text(revised, encoding="utf-8")
    reopen()
    if target == "minutes":
        assert fake.asked == ["added 改訂"]
    else:  # タグは作業・フォルダに付くので、中のファイルが変わっても聞き直さない（Issue #90）
        assert fake.asked == []
        assert revised not in str(doberman_index.rows(tmp_path, target))

    moved = place.rename(place.with_name("moved.md" if target == "minutes" else "moved"))
    reopen()
    assert moved.relative_to(tmp_path).as_posix() in str(doberman_index.rows(tmp_path, target))
    assert place.relative_to(tmp_path).as_posix() not in str(doberman_index.rows(tmp_path, target))
    if moved.is_dir():
        shutil.rmtree(moved)
    else:
        moved.unlink()
    reopen()
    assert moved.relative_to(tmp_path).as_posix() not in str(doberman_index.rows(tmp_path, target))
    assert {k: doberman_index.rows(tmp_path, k) for k in others} == others
    assert all("added" in item or "moved" in item for item in fake.asked)
    before = len(children)
    assert not suite._invoke(tmp_path, "--due")[1]["due"]
    assert len(children) == before


# ---------------------------------------------------------------------------
# #3667: 260 文字を超える場所・読めないフォルダ・長いパスのジャンクション
# ---------------------------------------------------------------------------

_WORK_NAME = "20261110_0000_作業000"


def _deep(project: Path, length: int = 300) -> Path:
    """作業の下に、フルパスが ``length`` 文字を超えるファイルを作る（拡張長の綴りで作る）。返すのは通常の綴り。"""
    folder = project / "3_Work" / _WORK_NAME / "v1" / "outputs"
    parts = []
    while len(str(folder.joinpath(*parts))) < length:
        parts.append("d" * 40)
    deep = folder.joinpath(*parts) / "results.md"
    Path(long_path(deep.parent)).mkdir(parents=True)
    Path(long_path(deep)).write_text("# deep", encoding="utf-8")
    return deep


def _refuse(monkeypatch, name: str) -> None:
    """名前が ``name`` のフォルダの列挙を、権限の失敗にする（長さ以外の理由で読めないフォルダ）。"""
    original = os.scandir

    def scandir(path=None):
        if path is not None and os.path.basename(os.fspath(path)) == name:
            raise PermissionError(13, "Access is denied", os.fspath(path))
        return original(path) if path is not None else original()

    monkeypatch.setattr(os, "scandir", scandir)


def _events(project: Path, kind: str, name: str) -> list[dict]:
    runs = sorted((project_logs(project) / "doberman").glob(f"*-{kind}"))
    return [event["payload"] for run in runs for event in read_runlog_events(run) if event["event"] == name]


@pytest.mark.skipif(os.name != "nt", reason="260 文字の上限と拡張長の綴りは Windows のもの")
def test_ac1_ac2_long_paths_under_a_work_are_read(tmp_path):
    deep = _deep(tmp_path)
    assert len(str(deep)) > 260
    key = deep.relative_to(tmp_path).as_posix()
    inputs = patrol_sources.snapshot(tmp_path, "work")
    assert len(inputs[key]) == 3
    assert not any(name.startswith("\\?\\") or name.startswith("//?/") for name in inputs)
    assert patrol_sources.UNREADABLE not in inputs.values()
    scanned = work_tags.scan(tmp_path)
    assert [unit.location for unit in scanned.units] == [f"3_Work/{_WORK_NAME}/"] and scanned.unreadable == []
    material = scanned.units[0].material() if scanned.units[0].material else ""
    assert deep.relative_to(tmp_path / "3_Work" / _WORK_NAME).as_posix() in material
    assert "# deep" in material  # 一覧だけでなく、先頭の抜粋も長いパスから読める（Issue #575）


def test_ac3_unreadable_folder_is_marked_and_stable(tmp_path, monkeypatch):
    suite._seed(tmp_path, works=1)
    locked = tmp_path / "3_Work" / _WORK_NAME / "v1" / "locked"
    _put(locked / "secret.md", "x")
    _refuse(monkeypatch, "locked")
    with RunLog(cwd=tmp_path, dog="doberman", run_kind="patrol-due"):
        first = patrol_sources.snapshot(tmp_path, "work")
        assert first == patrol_sources.snapshot(tmp_path, "work")
    key = locked.relative_to(tmp_path).as_posix()
    assert first[key] == patrol_sources.UNREADABLE
    assert key + "/secret.md" not in first
    assert (tmp_path / "3_Work" / _WORK_NAME / "v1/outputs/memo.md").relative_to(tmp_path).as_posix() in first
    skipped = _events(tmp_path, "patrol-due", "patrol_source_skipped")
    assert {(event["target"], event["path"], event["reason"], event["error"]) for event in skipped} == {
        ("work", key, "unreadable", "PermissionError")
    }
    metrics = _events(tmp_path, "patrol-due", "patrol_sources_scanned")
    assert [event["skipped"] for event in metrics] == [1, 1]
    assert all(event["entries"] == len(first) for event in metrics)


def test_doctor_shows_latest_due_and_sniff_timings(tmp_path, capsys):
    suite._seed(tmp_path, minutes=1, works=1, data=1)
    for _ in range(2):
        assert suite._invoke(tmp_path, "--due")[0] == 0
    from doggies.commands.doberman.sniff import run_sniff

    run_sniff(str(tmp_path), json_output=True)
    capsys.readouterr()
    assert run_doctor(str(tmp_path), json_output=True) == 0
    runs = json.loads(capsys.readouterr().out)["runs"]
    [due] = [run for run in runs if run["run_kind"] == "patrol-due"]
    scans = [event for event in due["events"] if event["event"] == "patrol_sources_scanned"]
    assert {event["target"] for event in scans} == set(_INPUTS)
    assert all(event["entries"] > 0 and event["elapsed_ms"] >= 0 and event["skipped"] == 0 for event in scans)
    [sniff] = [run for run in runs if run["run_kind"] == "sniff"]
    assert {
        event["target"] for event in sniff["events"] if event["event"].endswith("_sniffed") and event["elapsed_ms"] >= 0
    } == set(_INPUTS)


def test_ac3_unlisted_work_is_unreadable_not_partial(tmp_path, monkeypatch):
    """作業の一覧は、列挙できないフォルダを黙って飛ばさず、その作業を読めないものにする。"""
    suite._seed(tmp_path, works=1)
    _put(tmp_path / "3_Work" / _WORK_NAME / "v1" / "locked" / "secret.md", "x")
    _refuse(monkeypatch, "locked")
    scanned = work_tags.scan(tmp_path)
    assert scanned.units == []
    assert scanned.unreadable == [{"path": f"3_Work/{_WORK_NAME}/", "reason": "unreadable"}]


def test_ac4_ac5_ac7_due_and_auto_patrol_continue_and_doctor_reads(tmp_path, monkeypatch, children, capsys):
    suite._use(suite._Fake(), monkeypatch)
    monkeypatch.setattr(suite.minutes_bury, "_today", lambda: suite._NOW.date())
    monkeypatch.setattr(suite.patrol_all, "_now", lambda: suite._NOW)
    monkeypatch.setattr(suite.minutes_bury, "_sleep", lambda _: None)
    suite._seed(tmp_path, minutes=1, works=1, data=1)
    locked = tmp_path / "3_Work" / _WORK_NAME / "v1" / "locked"
    _put(locked / "secret.md", "x")
    _refuse(monkeypatch, "locked")
    key = locked.relative_to(tmp_path).as_posix()

    code, due = suite._invoke(tmp_path, "--due")
    assert (code, due["due"]) == (0, True)
    assert _events(tmp_path, "patrol-due", "patrol_due_checked")
    skipped = _events(tmp_path, "patrol-due", "patrol_source_skipped")
    assert any(e["path"] == key and e["reason"] == "unreadable" for e in skipped)

    code, result = suite._invoke(tmp_path, "--auto")
    assert code == 0 and result["outcome"] in ("done", "unfinished")
    assert suite._ledger(tmp_path)["targets"]["work"]["state"] in ("done", "left")
    saved = json.loads((tmp_path / ".doggies/doberman/patrol-sources/work.json").read_text(encoding="utf-8"))
    assert saved[key] == patrol_sources.UNREADABLE

    capsys.readouterr()
    run_doctor(str(tmp_path), limit=20, json_output=True)
    runs = json.loads(capsys.readouterr().out)["runs"]
    due_runs = [run for run in runs if run["run_kind"] == "patrol-due"]
    assert due_runs and not any(run["failures"] for run in due_runs)
    shown = [e for run in due_runs for e in run.get("events", []) if e["event"] == "patrol_source_skipped"]
    assert shown and (shown[0]["path"], shown[0]["reason"], shown[0]["target"]) == (key, "unreadable", "work")
    assert shown[0]["error"] == "PermissionError" and shown[0]["errno"] == 13


@pytest.mark.skipif(os.name != "nt", reason="ジャンクションと 260 文字の上限は Windows のもの")
def test_ac6_long_junction_is_not_followed(tmp_path):
    project = tmp_path / "project"
    outside = tmp_path / "outside"
    _put(outside / "secret.md", "外の資料")
    deep = _deep(project)
    link = deep.parent / "linked"
    make_dir_link(Path(long_path(link)), outside)  # リンクの側が 260 文字を超えるので拡張長の綴りで作る
    assert len(str(link)) > 260
    with RunLog(cwd=project, dog="doberman", run_kind="patrol-due"):
        inputs = patrol_sources.snapshot(project, "work")
    key = link.relative_to(project).as_posix()
    assert not any(name.startswith(key) for name in inputs)
    skipped = _events(project, "patrol-due", "patrol_source_skipped")
    assert [(event["path"], event["reason"]) for event in skipped] == [(key, "link")]


@pytest.mark.parametrize("tagged", [False, True])
def test_bounded_work_inventory(tmp_path, monkeypatch, tagged):
    work = tmp_path / "3_Work" / _WORK_NAME
    output = work / "v10/outputs/report.md"
    _put(output, "report")
    _put(work / "v2/old.md", "old")
    for i in range(1000):
        _put(work / f"a_dump/{i:04}.txt", "x")
    if tagged:
        _put(work / "TAG.md", f"---\nid: {new_id('work')}\ndate: 2026-11-10\ntopics: [報告]\n---\n")
    with RunLog(cwd=tmp_path, dog="doberman", run_kind="patrol-due"):
        before = patrol_sources.snapshot(tmp_path, "work")
        [item] = work_tags.scan(tmp_path).units
    if tagged:  # 整備済みのタグは中を読まずに済む
        assert item.tag.state == "complete"
        _put(work / "TAG.md", f"---\nid: {item.tag.id}\ndate: 2026-11-10\ntopics: [改訂]\n---\n")
        assert before != patrol_sources.snapshot(tmp_path, "work")
        before = patrol_sources.snapshot(tmp_path, "work")
    else:  # 資料の一覧は先頭 200 件までで、残りの件数を書く
        assert item.tag.state == "absent" and item.material is not None
        material = item.material()
        assert "- v10/outputs/report.md" in material and "…ほか" in material
    _put(work / "a_dump/0999.txt", "revised")
    assert before == patrol_sources.snapshot(tmp_path, "work")
    _put(output.with_name("another.md"), "new")
    assert before != patrol_sources.snapshot(tmp_path, "work")


def test_complete_work_with_only_deep_material(tmp_path):
    work = tmp_path / "3_Work" / _WORK_NAME
    _put(work / "TAG.md", f"---\nid: {new_id('work')}\ndate: 2026-11-10\ntopics: [報告]\n---\n")
    _put(work / "archive/deep/folder/file.txt", "x")
    assert work_tags.scan(tmp_path).units[0].tag.state == "complete"


def test_due_auto_and_doctor_report_bounded_work(tmp_path, monkeypatch, children, capsys):
    suite._use(suite._Fake(), monkeypatch)
    suite._seed(tmp_path, works=1)
    for i in range(205):
        _put(tmp_path / "3_Work" / _WORK_NAME / f"dump/{i}.txt", "x")
    for option in ("--due", "--auto"):
        assert suite._invoke(tmp_path, option)[0] == 0
    capsys.readouterr()
    assert run_doctor(str(tmp_path), limit=20, json_output=True) == 0
    runs = json.loads(capsys.readouterr().out)["runs"]
    for kind in ("patrol-due", "patrol-all"):
        shown = [e for r in runs if r["run_kind"] == kind for e in r["events"] if e["event"] == "work_scan_truncated"]
        assert shown and all((e["file"], e["listed"]) == (_WORK_NAME, 200) for e in shown)
