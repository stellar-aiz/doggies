"""``services/store_migration``: 設定と台帳を旧 ``~/.config/doggies`` から ``~/.doggies/config`` へ移す（#3519）。

tmp の ``$HOME`` に旧置き場を作り、入口（``cli``）と ``migrate`` / ``probe`` を確かめる。実端末の置き場は触らない。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies import paths
from doggies.cli import cli
from doggies.services import project_registry, store_migration


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    isolated = tmp_path / "home"
    isolated.mkdir()
    monkeypatch.setenv("HOME", str(isolated))
    monkeypatch.setenv("USERPROFILE", str(isolated))
    monkeypatch.delenv("DOGGIES_IN_CONTAINER", raising=False)
    return isolated


def _legacy(home: Path) -> Path:
    return home / ".config" / "doggies"


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _old_config(home: Path, project: Path) -> None:
    """旧置き場に doggies 本体の設定と台帳を 5 つとも置く。"""
    legacy = _legacy(home)
    _write(legacy / "settings.json", json.dumps({"myself": {"email": "old@example.com"}}))
    _write(legacy / "projects.json", json.dumps({"projects": [{"path": str(project), "name": "p"}]}))
    _write(legacy / "orgs" / "acme" / "settings.json", "{}")
    _write(legacy / "binds.json", "{}")
    _write(legacy / "tool_grants.json", "{}")


def _outcomes(records: list[dict]) -> list[tuple[str, str, str]]:
    return [(r["store"], r["name"], r["outcome"]) for r in records]


def test_user_config_dir_is_under_doggies_home(home: Path) -> None:
    """[LOGIC] 新しい置き場の綴りそのもの: ``~/.doggies/config``。"""
    assert paths.user_config_dir() == home / ".doggies" / "config"
    assert paths.user_config_dir().parent == paths.doggies_home()


class TestConfigMoves:
    def test_old_only_moves_all_five_and_removes_the_empty_old_place(self, home: Path, tmp_path: Path) -> None:
        """[LOGIC] AC-1 / AC-2: 5 つとも移り、空になった旧置き場は消え、本体は新しい置き場を読む。"""
        project = tmp_path / "proj"
        _old_config(home, project)

        records = store_migration.migrate()

        assert _outcomes(records) == [("config", name, "moved") for name in store_migration.CONFIG_ITEMS]
        config = paths.user_config_dir()
        assert all((config / name).exists() for name in store_migration.CONFIG_ITEMS)
        assert (config / "orgs" / "acme" / "settings.json").is_file()
        assert not _legacy(home).exists()
        assert [p.path for p in project_registry.load_projects()] == [str(project)]
        assert "設定と台帳 settings.json を移しました（#3519）" in store_migration.describe(records[0])
        assert store_migration.stopping(records) == []
        assert store_migration.migrate() == []

    def test_collision_keeps_both_and_does_not_stop(self, home: Path, tmp_path: Path) -> None:
        """[LOGIC] AC-3: 新しい置き場に同名があれば上書きせず、止めずに旧の方を報告する。"""
        _old_config(home, tmp_path / "proj")
        _write(paths.user_config_dir() / "settings.json", '{"new": true}')

        records = store_migration.migrate()

        assert ("config", "settings.json", "collision") in _outcomes(records)
        assert (paths.user_config_dir() / "settings.json").read_text(encoding="utf-8") == '{"new": true}'
        assert (_legacy(home) / "settings.json").is_file()
        assert store_migration.stopping(records) == []
        pending = store_migration.probe()["pending"]
        assert [(p["name"], p["reason"]) for p in pending] == [("settings.json", "collision")]

    def test_foreign_items_stay_and_are_listed_by_name(self, home: Path, tmp_path: Path) -> None:
        """[LOGIC] AC-5: 本体の物ではない物は動かさず、旧置き場は残り、``doctor env`` に名前が出る。"""
        from doggies.commands import doctor_env

        _old_config(home, tmp_path / "proj")
        _write(_legacy(home) / "softwaredev" / "gitdirs" / "x.git" / "HEAD", "ref")
        _write(_legacy(home) / "settings.json.bak", "{}")
        (_legacy(home) / "locks").mkdir()

        store_migration.migrate()

        assert (_legacy(home) / "softwaredev" / "gitdirs" / "x.git" / "HEAD").is_file()
        assert sorted(p.name for p in _legacy(home).iterdir()) == ["locks", "settings.json.bak", "softwaredev"]
        pending = store_migration.probe()["pending"]
        assert {(p["store"], p["name"], p["reason"]) for p in pending} == {
            ("config", "locks", "foreign"),
            ("config", "settings.json.bak", "foreign"),
            ("config", "softwaredev", "foreign"),
        }
        rows = doctor_env._store_migration_rows(store_migration.probe())
        assert any(label == "config softwaredev" and "foreign" in text for label, text in rows)
        json.dumps(store_migration.probe())

    def test_rename_failure_stops(self, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """[LOGIC] AC-4: 移せなかった設定と台帳は、止める記録になる。"""
        _old_config(home, tmp_path / "proj")

        def boom(_src: object, _dst: object) -> None:
            raise PermissionError(13, "The process cannot access the file")

        monkeypatch.setattr(store_migration.os, "rename", boom)
        records = store_migration.migrate()

        assert {r["outcome"] for r in records} == {"failed"}
        assert [r["name"] for r in store_migration.stopping(records)] == list(store_migration.CONFIG_ITEMS)
        assert "settings.json" in store_migration.stop_message(store_migration.stopping(records))


class TestEntry:
    """入口（``cli``）: 移せなければ止め、空の台帳を作らない。直れば次で移る。"""

    def test_ordinary_command_migrates_and_reads_the_new_place(self, home: Path, tmp_path: Path) -> None:
        """[LOGIC] AC-1 / AC-2"""
        project = tmp_path / "proj"
        _old_config(home, project)

        result = CliRunner().invoke(cli, ["project", "list", "--json"])

        assert result.exit_code == 0, result.output
        assert result.stderr.count("を移しました（#3519）") == len(store_migration.CONFIG_ITEMS)
        assert json.dumps(str(project)) in result.stdout  # JSON の出力では、Windows のパスの区切りがエスケープされる
        assert not _legacy(home).exists()
        again = CliRunner().invoke(cli, ["project", "list", "--json"])
        assert "移し" not in again.stderr
        assert not _legacy(home).exists(), "旧置き場を作り直さない"

    @pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="POSIX の権限で書き込み不可を作る")
    def test_unwritable_stops_without_creating_an_empty_registry(self, home: Path, tmp_path: Path) -> None:
        """[LOGIC] AC-4: 0 以外で止まり、対処が出て、新しい置き場に空の台帳を作らない。直れば移る。"""
        project = tmp_path / "proj"
        _old_config(home, project)
        _legacy(home).chmod(0o555)
        try:
            result = CliRunner().invoke(cli, ["project", "list", "--json"])
        finally:
            _legacy(home).chmod(0o755)

        assert result.exit_code != 0
        assert "not_writable" in result.stderr
        assert "移せなかったので、止めました（#3519）" in result.stderr
        assert not (paths.user_config_dir() / "projects.json").exists()
        assert (_legacy(home) / "projects.json").is_file()

        retry = CliRunner().invoke(cli, ["project", "list", "--json"])
        assert retry.exit_code == 0, retry.output
        assert str(project) in retry.stdout

    def test_collision_does_not_stop_the_command(self, home: Path, tmp_path: Path) -> None:
        """[LOGIC] AC-3"""
        _old_config(home, tmp_path / "proj")
        _write(paths.user_config_dir() / "projects.json", '{"projects": []}')

        result = CliRunner().invoke(cli, ["project", "list", "--json"])

        assert result.exit_code == 0, result.output
        assert "collision" in result.stderr
        assert (_legacy(home) / "projects.json").is_file()

    @pytest.mark.parametrize(
        ("args", "env"),
        [
            (["doctor", "--help"], {}),
            (["--version"], {}),
            (["project", "list", "--json"], {"DOGGIES_IN_CONTAINER": "1"}),
        ],
        ids=["doctor", "version", "confined"],
    )
    def test_doctor_version_and_confined_children_do_not_migrate(
        self, home: Path, tmp_path: Path, args: list[str], env: dict[str, str]
    ) -> None:
        """[LOGIC] AC-2"""
        _old_config(home, tmp_path / "proj")

        CliRunner().invoke(cli, args, env=env)

        assert (_legacy(home) / "projects.json").is_file()
        assert not paths.user_config_dir().exists()
