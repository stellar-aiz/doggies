"""会話で合意したルールが同じ場所で次の巡回に届くことと、競合時の非破壊性。"""

import os
from pathlib import Path

import pytest

from doggies.commands.doberman import maintenance, maintenance_files
from doggies.commands.project_maintenance import config_dir
from doggies.domain.doberman import maintenance as rules


def read(project: Path, target: str = "data") -> dict:
    return maintenance_files.operate(project, command="read", target=target)


def save(project: Path, target: str = "data", expected: str = "missing", **values) -> dict:
    config = {"organize": "month", "folders": [], "criteria": ""} | values
    return maintenance_files.operate(project, command="save", target=target, expected=expected, **config)


@pytest.mark.parametrize(
    ("content", "target", "name"),
    [
        (rules.TEMPLATES["minutes"], "minutes", "MAINTENANCE.md"),
        (rules.SAMPLE, "work", "maintenance.md"),
        (rules.TEMPLATES["data"], "data", "maintenance.MD"),
    ],
)
def test_update_keeps_location_spelling_and_values(tmp_path, content, target, name):
    base = tmp_path / maintenance.TARGET_DIRS[target]
    base.mkdir(parents=True)
    folder = tmp_path / config_dir(target)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(content, encoding="utf-8")
    before = read(tmp_path, target)
    assert before["path"] == path.relative_to(tmp_path).as_posix()
    values = before["values"] | {"criteria": (before["values"]["criteria"] + "\n追記：論文も対象").strip("\n")}
    saved = save(tmp_path, target, expected=before["version"], **values)
    assert saved["ok"] and saved["path"] == before["path"] and saved["version"] != before["version"]
    after = read(tmp_path, target)
    assert after["values"] == values
    assert after["version"] == saved["version"]
    assert maintenance.read(tmp_path, target).path == saved["path"]
    assert maintenance.read(tmp_path, target).outcome == "loaded"
    assert list(folder.iterdir()) == [path]


def test_create_only_requested_target_and_leave_materials_in_place(tmp_path):
    base = tmp_path / maintenance.TARGET_DIRS["work"]
    base.mkdir()
    material = base / "未整理.md"
    material.write_bytes(b"untouched")
    found = read(tmp_path, "work")
    assert found["version"] == "missing"
    assert save(tmp_path, "work", found["version"])["ok"]
    assert sorted(p.parent.name for p in (tmp_path / ".doggies/maintenance").rglob("*.md")) == ["work"]
    assert material.read_bytes() == b"untouched"
    assert save(tmp_path, "minutes")["reason"] == "missing_target"
    assert not (tmp_path / config_dir("minutes")).exists()


@pytest.mark.parametrize(
    ("values", "reason", "location"),
    [
        *[
            ({"folders": [{"name": name, "description": "説明"}]}, "reserved_folder", "folders.0.name")
            for name in ("Routine", "202611")
        ],
        ({"folders": [{"name": "../x", "description": "説明"}]}, "invalid_folder_name", "folders.0.name"),
        ({"folders": [{"name": str(n), "description": "説明"} for n in range(21)]}, "schema", "folders"),
        ({"criteria": "字" * 8001}, "criteria_too_large", "criteria"),
    ],
)
def test_invalid_proposal_keeps_original(tmp_path, values, reason, location):
    folder = tmp_path / "2_Data"
    folder.mkdir()
    folder = tmp_path / config_dir("data")
    folder.mkdir(parents=True)
    original = folder / rules.FILE_NAME
    original.write_text(rules.TEMPLATES["data"], encoding="utf-8")
    before = original.read_bytes()
    result = save(tmp_path, expected=read(tmp_path)["version"], **values)
    assert (result["reason"], result["location"]) == (reason, location)
    assert result["message"] and result["path"] == ".doggies/maintenance/data/MAINTENANCE.md"
    assert original.read_bytes() == before


def test_legacy_location_is_ignored_when_saving_and_on_conflict(tmp_path):
    legacy = tmp_path / "2_Data" / "maintenance.md"
    legacy.parent.mkdir()
    legacy.write_text(rules.SAMPLE, encoding="utf-8")
    original = legacy.read_bytes()
    assert read(tmp_path)["version"] == "missing"
    first = save(tmp_path)
    assert first["ok"] and first["path"] == ".doggies/maintenance/data/MAINTENANCE.md"
    path = tmp_path / first["path"]
    path.write_text(rules.TEMPLATES["data"], encoding="utf-8")
    before = path.read_bytes()
    stale = save(tmp_path, expected=first["version"])
    assert stale["reason"] == "conflict" and stale["version"] == read(tmp_path)["version"]
    assert path.read_bytes() == before and legacy.read_bytes() == original


def test_ambiguous_case_refused_before_opening_either_file(tmp_path, monkeypatch):
    folder = tmp_path / "2_Data"
    folder.mkdir()
    folder = tmp_path / config_dir("data")
    folder.mkdir(parents=True)
    upper = folder / rules.FILE_NAME
    lower = folder / rules.FILE_NAME.lower()
    upper.write_text(rules.SAMPLE, encoding="utf-8")
    case_sensitive = not lower.exists()
    if case_sensitive:
        lower.write_text(rules.TEMPLATES["data"], encoding="utf-8")
    else:
        # 大小を区別しないボリュームでも、2 件見つかったときの判定を検証する。
        listdir = os.listdir

        def list_both(directory):
            names = listdir(directory)
            return names + [lower.name] if upper.name in names else names

        monkeypatch.setattr(os, "listdir", list_both)
    assert save(tmp_path)["reason"] == "ambiguous_name"
    assert upper.read_text(encoding="utf-8") == rules.SAMPLE
    if case_sensitive:
        assert lower.read_text(encoding="utf-8") == rules.TEMPLATES["data"]


@pytest.mark.skipif(os.name == "nt", reason="symlink privilege required")
def test_linked_current_setting_is_refused(tmp_path):
    folder = tmp_path / "2_Data"
    folder.mkdir()
    folder = tmp_path / config_dir("data")
    folder.mkdir(parents=True)
    actual = tmp_path / "outside.md"
    actual.write_text(rules.SAMPLE, encoding="utf-8")
    (folder / rules.FILE_NAME).symlink_to(actual)
    assert save(tmp_path)["reason"] == "unsafe_entry"
    assert actual.read_text(encoding="utf-8") == rules.SAMPLE


def test_edit_during_validation_is_not_overwritten(tmp_path, monkeypatch):
    folder = tmp_path / "2_Data"
    folder.mkdir()
    saved = save(tmp_path)
    path = tmp_path / saved["path"]
    render = rules.render

    def concurrent_edit(*args):
        path.write_text("編集中の文面", encoding="utf-8")
        return render(*args)

    monkeypatch.setattr(rules, "render", concurrent_edit)
    result = save(tmp_path, expected=saved["version"], criteria="保存する案")
    assert result["reason"] == "conflict" and result["version"] != saved["version"]
    assert path.read_text(encoding="utf-8") == "編集中の文面"


def test_reserved_folder_edit_preserves_settings_and_checks_version(tmp_path):
    base = tmp_path / maintenance.TARGET_DIRS["work"]
    base.mkdir()
    path = tmp_path / config_dir("work") / rules.FILE_NAME
    path.parent.mkdir(parents=True)
    original = rules.SAMPLE.replace("WS1_営業改革", "Routine").replace("WS2_業務効率化", "ChatAttachments")
    path.write_text(original, encoding="utf-8")
    loaded = maintenance.read(tmp_path, "work")
    assert loaded.outcome == "rejected" and loaded.classifier is None
    assert loaded.summary()["reserved_folder_name"] == "Routine"
    draft = read(tmp_path, "work")
    assert draft["reserved_folder_names"] == ["Routine", "ChatAttachments"]
    version = draft["version"]
    values = draft["values"]
    values["folders"][0]["name"] = "定例作業"
    rejected = save(tmp_path, "work", version, **values)
    assert (rejected["reason"], rejected["location"]) == ("reserved_folder", "folders.1.name")
    assert path.read_text(encoding="utf-8") == original
    path.write_text(original + "\n追記\n", encoding="utf-8")
    values["folders"][1]["name"] = "業務効率化"
    assert save(tmp_path, "work", version, **values)["reason"] == "conflict"
    latest = read(tmp_path, "work")
    assert latest["values"]["criteria"] == values["criteria"] + "\n\n追記"
    latest["values"]["folders"] = values["folders"]
    assert save(tmp_path, "work", latest["version"], **latest["values"])["ok"]
    assert read(tmp_path, "work")["values"] == latest["values"]
    assert maintenance.read(tmp_path, "work").outcome == "loaded"


def test_reserved_folder_with_other_errors_cannot_be_previewed_in_chat(tmp_path):
    folder = tmp_path / "2_Data"
    folder.mkdir()
    folder = tmp_path / config_dir("data")
    folder.mkdir(parents=True)
    path = folder / rules.FILE_NAME
    original = rules.SAMPLE.replace("WS1_営業改革", "Routine").replace("WS2_業務効率化", "../unsafe")
    path.write_text(original, encoding="utf-8")
    rejected = read(tmp_path)
    assert not rejected["ok"]
    assert (rejected["reason"], rejected["location"]) == ("reserved_folder", "folders.0.name")
    assert not {"values", "reserved_folder_names"} & rejected.keys()
    assert path.read_text(encoding="utf-8") == original
