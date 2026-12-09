"""#3613: 初期設定を 3 つ揃えて置くこと（途中の失敗・再実行・同時実行）と、直置きのファイルを移すフォルダの日付。"""

from __future__ import annotations

import errno
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from doggies.commands import project as cmd
from doggies.commands.doberman import data_bury
from doggies.commands import project_maintenance as layouts
from doggies.commands.doberman.data_scan import File
from doggies.services import project_registry as pr

_FILES = tuple(f".doggies/maintenance/{target}/MAINTENANCE.md" for target in ("minutes", "data", "work"))


@pytest.fixture(autouse=True)
def _isolate_home(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))


def _init(path: Path) -> int:
    with patch("doggies.commands.project.Prompt.ask", side_effect=["", ""]):
        return cmd.run_init(str(path))


def _fail_on_second_write(exc: BaseException):
    """2 つ目の設定を書くところで ``exc`` を上げる（1 つ目は書けている途中の失敗）。"""
    real = layouts._create_template
    calls = []

    def fake(*args, **kwargs):
        calls.append(args[0])
        if len(calls) == 2:
            raise exc
        return real(*args, **kwargs)

    return patch.object(layouts, "_create_template", fake)


def _seeded(project: Path) -> bool:
    return all((project / relative).is_file() for relative in _FILES)


@pytest.mark.parametrize("exc", [OSError(errno.ENOSPC, "full"), KeyboardInterrupt()])
def test_interrupted_seed_leaves_the_folder_empty_and_retry_seeds_all_three(tmp_path, exc):
    project = tmp_path / "NewProj"
    project.mkdir()
    expected = KeyboardInterrupt if isinstance(exc, KeyboardInterrupt) else layouts.SeedError
    with _fail_on_second_write(exc), pytest.raises(expected):
        layouts.seed(project)
    assert list(project.iterdir()) == []  # 書けた 1 つ目も一時フォルダも残さない

    assert _init(project) == 0
    assert _seeded(project)
    assert not any(layouts.is_seed_staging(p.name) for p in project.iterdir())


def test_init_fails_clearly_without_folders_or_registration_when_seed_fails(tmp_path, capsys):
    project = tmp_path / "NewProj"
    project.mkdir()
    with _fail_on_second_write(OSError(errno.ENOSPC, "full")):
        assert _init(project) == 1
    out = capsys.readouterr().out
    assert "整理方針の初期設定を置けませんでした（ENOSPC）" in out
    assert "標準フォルダを用意しました" not in out
    assert list(project.iterdir()) == []  # 標準フォルダより先に置くので、空のまま＝再実行で置き直せる
    assert pr.load_projects() == []

    assert _init(project) == 0
    assert _seeded(project)


def test_create_fails_with_an_error_event_and_removes_its_own_empty_folder(tmp_path, capsys):
    project = tmp_path / "NewProj"
    with _fail_on_second_write(OSError(errno.EACCES, "denied")):
        assert cmd.run_create(str(project), json_output=True) == 1
    [record] = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert record["event"] == "error"
    assert "EACCES" in record["payload"]["message"]
    assert not project.exists()
    assert pr.load_projects() == []

    assert cmd.run_create(str(project), json_output=True) == 0
    assert _seeded(project)


def test_import_ensure_fails_instead_of_registering_a_half_seeded_project(tmp_path, capsys):
    project = tmp_path / "NewProj"
    project.mkdir()
    with _fail_on_second_write(OSError(errno.EIO, "io")):
        assert cmd.run_import(str(project), ensure=True, json_output=True) == 1
    assert "EIO" in capsys.readouterr().out
    assert pr.load_projects() == []
    assert list(project.iterdir()) == []


def test_a_leftover_staging_folder_from_a_killed_run_does_not_block_the_retry(tmp_path):
    project = tmp_path / "NewProj"
    leftover = project / f"{layouts.SEED_STAGING_PREFIX}dead" / "maintenance" / "data"
    leftover.mkdir(parents=True)
    (leftover / "MAINTENANCE.md").write_text("half", encoding="utf-8")

    assert _init(project) == 0
    assert _seeded(project)
    assert (leftover / "MAINTENANCE.md").read_text(encoding="utf-8") == "half"  # 他人のかもしれないものは消さない


def test_losing_a_concurrent_publish_keeps_the_winner_and_cleans_only_own_staging(tmp_path):
    project = tmp_path / "NewProj"
    project.mkdir()
    real_rename = layouts.os.rename

    def winner_first(src, dst):
        # 別の実行が先に 3 つ揃えて出した
        for relative in _FILES:
            (project / relative).parent.mkdir(parents=True, exist_ok=True)
            (project / relative).write_text("winner", encoding="utf-8")
        real_rename(src, dst)

    with patch.object(layouts.os, "rename", winner_first):
        assert layouts.seed(project) == []
    assert sorted(p.name for p in project.iterdir()) == [".doggies"]
    assert all((project / relative).read_text(encoding="utf-8") == "winner" for relative in _FILES)


def test_existing_doggies_folder_counts_as_existing_project(tmp_path):
    project = tmp_path / "Legacy"
    (project / ".doggies").mkdir(parents=True)
    assert _init(project) == 0
    assert not (project / ".doggies" / "maintenance").exists()


# --- 直置きのファイルを移すフォルダの日付（#78 で以前のタグの first_seen を使わなくなった）---


def test_own_folder_dates_by_the_name_date_then_the_run_date(tmp_path):
    values = {"kind": "その他", "summary": "s", "short_name": "話題"}
    for monthly in (False, True):
        destination = data_bury._own_folder(tmp_path, File("見積.md", 1, 0), values, "20261130", monthly)
        expected = Path("20261130_話題") / "見積.md"
        assert destination == (Path("202611") / expected if monthly else expected)
    dated = File("20250102_見積.md", 1, 0)
    assert data_bury._own_folder(tmp_path, dated, values, "20261130", True) == Path(
        "202501/20250102_話題/20250102_見積.md"
    )
