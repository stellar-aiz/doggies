"""前からあるプロジェクトに標準の MAINTENANCE.md を置く ``doberman maintenance-init``（#9）。"""

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.commands import pinned_files
from doggies.cli import cli
from doggies.commands import session_lock
from doggies.commands.doberman import maintenance, maintenance_init
from doggies.commands.project_maintenance import config_dir
from doggies.domain.doberman import maintenance as rules

TARGETS = maintenance_init.TARGETS


def existing_project(root: Path, *, without: tuple[str, ...] = ()) -> Path:
    """``.doggies`` があり、MAINTENANCE.md の無い前からあるプロジェクト。"""
    (root / ".doggies").mkdir()
    for target in TARGETS:
        if target not in without:
            (root / maintenance.TARGET_DIRS[target]).mkdir(parents=True)
    return root


def run(project: Path, *args: str) -> tuple[int, dict]:
    result = CliRunner().invoke(cli, ["doberman", "maintenance-init", *args, "--json", str(project)])
    lines = [line for line in result.output.splitlines() if line.startswith("{")]
    assert len(lines) == 1, result.output
    envelope = json.loads(lines[0])
    assert envelope["event"] == "maintenance_initialized"
    return result.exit_code, envelope["payload"]


def files(project: Path) -> list[str]:
    """RunLog を除いた、プロジェクトの中のファイルとフォルダ。"""
    return sorted(
        p.relative_to(project).as_posix() for p in project.rglob("*") if "logs" not in p.relative_to(project).parts
    )


def skipped(report: dict) -> dict[str, str]:
    return {item["target"]: item["reason"] for item in report["skipped"]}


def test_templates_parse():
    for target in TARGETS:
        assert isinstance(rules.parse(rules.TEMPLATES[target].encode("utf-8")), rules.Maintenance)


def test_dry_run_plans_all_and_writes_nothing_but_runlog(tmp_path):
    project = existing_project(tmp_path)
    before = files(project)
    code, report = run(project, "--dry-run")
    assert code == 0
    assert [item["target"] for item in report["planned"]] == list(TARGETS)
    data = next(item for item in report["planned"] if item["target"] == "data")
    assert data["organize"] == "month"
    assert [folder["name"] for folder in data["folders"]] == ["Reference"]
    assert report["skipped"] == []
    assert files(project) == before  # .doggies/maintenance/ も文脈のロックファイルもできない


def test_apply_places_templates_and_leaves_materials(tmp_path):
    project = existing_project(tmp_path)
    material = project / "2_Data" / "売上明細.xlsx"
    material.write_bytes(b"untouched")
    code, report = run(project)
    assert code == 0 and report["reason"] is None and report["skipped"] == []
    assert [item["target"] for item in report["placed"]] == list(TARGETS)
    for target in TARGETS:
        path = project / config_dir(target) / rules.FILE_NAME
        assert path.read_text(encoding="utf-8") == rules.TEMPLATES[target]
        assert maintenance.read(project, target).outcome == "loaded"
    assert material.read_bytes() == b"untouched"
    assert sorted(p.name for p in (project / "2_Data").iterdir()) == ["売上明細.xlsx"]


def test_legacy_location_is_left_alone(tmp_path):
    project = existing_project(tmp_path)
    legacy = project / "2_Data" / rules.FILE_NAME
    legacy.write_text(rules.SAMPLE, encoding="utf-8")
    code, report = run(project)
    assert code == 0
    assert skipped(report) == {}
    assert (project / config_dir("data") / rules.FILE_NAME).is_file()
    assert legacy.read_text(encoding="utf-8") == rules.SAMPLE
    assert maintenance.read(project, "data").outcome == "loaded"


def test_rejected_file_is_not_touched(tmp_path):
    project = existing_project(tmp_path)
    broken = project / config_dir("work") / rules.FILE_NAME
    broken.parent.mkdir(parents=True)
    broken.write_text("---\nunknown: 1\n---\n", encoding="utf-8")
    code, report = run(project)
    assert code == 0
    assert skipped(report) == {"work": "rejected"}
    code, plan = run(project, "--dry-run")
    assert code == 0
    work = next(item for item in plan["skipped"] if item["target"] == "work")
    assert work["maintenance"] == maintenance.read(project, "work").summary()
    assert broken.read_text(encoding="utf-8") == "---\nunknown: 1\n---\n"
    assert list(broken.parent.iterdir()) == [broken]


def test_missing_target_folder_is_skipped(tmp_path):
    project = existing_project(tmp_path, without=("data",))
    code, report = run(project)
    assert code == 0
    assert skipped(report) == {"data": "missing_target"}
    assert [item["target"] for item in report["placed"]] == ["minutes", "work"]
    assert not (project / "2_Data").exists()
    assert not (project / config_dir("data")).exists()


def test_second_run_changes_nothing(tmp_path):
    project = existing_project(tmp_path)
    run(project)
    paths = [project / config_dir(target) / rules.FILE_NAME for target in TARGETS]
    before = [(path.read_bytes(), path.stat().st_mtime_ns) for path in paths]
    code, report = run(project)
    assert code == 0 and report["placed"] == []
    assert skipped(report) == dict.fromkeys(TARGETS, "exists")
    assert [(path.read_bytes(), path.stat().st_mtime_ns) for path in paths] == before


def test_target_option_limits_targets(tmp_path):
    project = existing_project(tmp_path)
    code, report = run(project, "--target", "data")
    assert code == 0
    assert [item["target"] for item in report["placed"]] == ["data"]
    assert not (project / config_dir("minutes")).exists()


def test_lock_busy_writes_nothing(tmp_path):
    project = existing_project(tmp_path)
    with session_lock.acquire_context_lock(project):
        code, report = run(project)
    assert code == 1
    assert report["reason"] == "lock_busy" and report["placed"] == []
    assert not (project / ".doggies" / "maintenance").exists()


def test_write_failure_leaves_no_partial_file(tmp_path, monkeypatch):
    project = existing_project(tmp_path)
    real = pinned_files.replace_file

    def failing(directory, dir_fd, name, data, **kwargs):
        if directory.name == "data":
            raise OSError("disk full")
        return real(directory, dir_fd, name, data, **kwargs)

    monkeypatch.setattr(pinned_files, "replace_file", failing)
    code, report = run(project)
    assert code == 1
    assert skipped(report) == {"data": "io_error"}
    assert list((project / config_dir("data")).iterdir()) == []
    assert maintenance.read(project, "data").outcome == "absent"


@pytest.mark.parametrize("dry_run", [True, False])
def test_runlog_names_targets_and_reasons(tmp_path, dry_run):
    project = existing_project(tmp_path, without=("work",))
    run(project, *(["--dry-run"] if dry_run else []))
    result = CliRunner().invoke(cli, ["doctor", "doberman", "--json", "-n", "1", str(project)])
    report = json.loads(result.output)["runs"][0]
    assert report["run_kind"] == "maintenance-init"
    events = {(entry["event"], entry["target"]): entry for entry in report["events"]}
    if dry_run:
        assert events[("maintenance_seed_planned", "data")]["outcome"] == "planned"
        assert events[("maintenance_seed_planned", "work")]["outcome"] == "missing_target"
    else:
        assert events[("maintenance_seeded", "data")]["path"] == ".doggies/maintenance/data/MAINTENANCE.md"
        assert events[("maintenance_seed_skipped", "work")]["reason"] == "missing_target"
    assert report["failures"] == []


def test_lock_busy_is_a_failure_in_doctor(tmp_path):
    project = existing_project(tmp_path)
    with session_lock.acquire_context_lock(project):
        run(project)
    result = CliRunner().invoke(cli, ["doctor", "doberman", "--json", "-n", "1", str(project)])
    report = json.loads(result.output)["runs"][0]
    assert "lock_busy" in report["failures"]


def test_failure_reasons():
    assert maintenance_init.failure({"reason": None, "skipped": [{"reason": "exists"}]}) is None
    assert maintenance_init.failure({"reason": None, "skipped": [{"reason": "io_error"}]}) == "io_error"
