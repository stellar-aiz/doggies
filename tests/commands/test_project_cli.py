"""``doggies project`` の CLI（click）層 CliRunner テスト（#1303）。

``tests/commands/test_project.py`` は ``run_import``/``run_create`` を直呼びして click 層を
素通りするため、``--project-type`` 省略時に click の ``Choice`` 検証が ``default=""`` を
拒否して exit 2 になる回帰（#1303）を検知できなかった。本ファイルは CliRunner 経由で
click オプション解決まで含めて検証する。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from tests.commands.conftest import make_project_dir as _make_project


@pytest.fixture(autouse=True)
def _isolate_home(monkeypatch, tmp_path_factory):
    """``Path.home()`` を隔離 dir に向ける（レジストリ書き込みが実 HOME を汚さない）。"""
    home = tmp_path_factory.mktemp("project-cli-home")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    return home


def _invoke(argv: list[str]):
    return CliRunner().invoke(cli, argv)


class TestProjectImportCliDefault:
    def test_import_without_project_type_exits_zero(self, tmp_path: Path) -> None:
        """AC-1: --project-type 省略時、exit 0 でレジストリ登録され settings.json は書かれない。"""
        proj = _make_project(tmp_path, "client_a")
        result = _invoke(["project", "import", str(proj), "--org-id", "acme", "--json"])
        assert result.exit_code == 0, result.output
        envelope = json.loads(result.output.strip())
        assert envelope["event"] == "projects_listed"
        assert {p["name"] for p in envelope["payload"]["projects"]} == {"client_a"}
        assert not (proj / ".doggies" / "settings.json").exists()

    def test_import_with_invalid_project_type_still_rejected(self, tmp_path: Path) -> None:
        """AC-1: 無効値は従来どおり click が拒否する（回帰なし）。"""
        proj = _make_project(tmp_path, "client_b")
        result = _invoke(["project", "import", str(proj), "--project-type", "foo"])
        assert result.exit_code == 2
        assert "Invalid value for '--project-type'" in result.output

    def test_import_with_valid_project_type_writes_settings(self, tmp_path: Path) -> None:
        """AC-1: 有効値指定時は従来どおり project.type が書かれる。"""
        proj = _make_project(tmp_path, "client_c")
        result = _invoke(["project", "import", str(proj), "--project-type", "strategy", "--json"])
        assert result.exit_code == 0, result.output
        settings = json.loads((proj / ".doggies" / "settings.json").read_text(encoding="utf-8"))
        assert settings["project"]["type"] == "strategy"

    def test_add_command_removed(self, tmp_path: Path) -> None:
        """AC-2: 旧 `project add` は廃止され No such command になる（alias なし）。"""
        proj = _make_project(tmp_path, "client_a")
        result = _invoke(["project", "add", str(proj), "--json"])
        assert result.exit_code == 2
        assert "No such command 'add'" in result.output


class TestProjectCreateCliDefault:
    def test_create_without_project_type_exits_zero(self, tmp_path: Path) -> None:
        """AC-2: --project-type 省略時、exit 0 で標準フォルダ作成 + 登録される。"""
        result = _invoke(["project", "create", str(tmp_path / "NewProj"), "--json"])
        assert result.exit_code == 0, result.output
        envelope = json.loads(result.output.strip())
        assert envelope["event"] == "projects_listed"
        assert {p["name"] for p in envelope["payload"]["projects"]} == {"NewProj"}
        assert (tmp_path / "NewProj" / "0_KeyContext").is_dir()
        assert not (tmp_path / "NewProj" / ".doggies" / "settings.json").exists()

    def test_create_with_invalid_project_type_still_rejected(self, tmp_path: Path) -> None:
        """AC-3: 無効値は従来どおり click が拒否する（回帰なし）。"""
        result = _invoke(["project", "create", str(tmp_path / "BadProj"), "--project-type", "foo"])
        assert result.exit_code == 2
        assert "Invalid value for '--project-type'" in result.output
        assert not (tmp_path / "BadProj").exists()


def _rename_registered(tmp_path: Path, old_name: str, new_name: str) -> tuple[Path, Path]:
    """登録 → mv リネームで「旧パスが stale なレジストリ」を再現し (旧, 新) を返す（#1315）。"""
    old = _make_project(tmp_path, old_name)
    assert _invoke(["project", "import", str(old), "--json"]).exit_code == 0
    new = tmp_path / new_name
    old.rename(new)
    return old, new


class TestProjectListMissing:
    def test_missing_flag_only_on_nonexistent_path(self, tmp_path: Path) -> None:
        """AC-1: リネームで消えた path の entry にだけ missing: true が付く。"""
        alive = _make_project(tmp_path, "alive")
        assert _invoke(["project", "import", str(alive), "--json"]).exit_code == 0
        _rename_registered(tmp_path, "renamed", "renamed_to_elsewhere")

        result = _invoke(["project", "list", "--json"])

        assert result.exit_code == 0, result.output
        by_name = {p["name"]: p for p in json.loads(result.output.strip())["payload"]["projects"]}
        assert "missing" not in by_name["alive"]  # 存在する entry には付かない
        assert by_name["renamed"]["missing"] is True

    def test_missing_flag_is_not_persisted(self, tmp_path: Path) -> None:
        """missing は実行時計算の表示用フラグで、projects.json には保存されない。"""
        from doggies.services.project_registry import registry_path

        _rename_registered(tmp_path, "gone", "moved")
        assert _invoke(["project", "list", "--json"]).exit_code == 0

        raw = json.loads(registry_path().read_text(encoding="utf-8"))
        assert "missing" not in raw["projects"][0]


class TestProjectRelinkCli:
    def test_relink_returns_updated_full_list(self, tmp_path: Path) -> None:
        """AC-3: relink 成功で保存後のレジストリ全件が projects_listed で返り、missing が消える。"""
        old, new = _rename_registered(tmp_path, "client_old", "client_new")

        result = _invoke(["project", "relink", str(old), str(new), "--json"])

        assert result.exit_code == 0, result.output
        projects = json.loads(result.output.strip())["payload"]["projects"]
        assert [p["path"] for p in projects] == [str(new.resolve())]
        assert projects[0]["name"] == "client_new"
        assert "missing" not in projects[0]

    def test_relink_unregistered_emits_error_and_exit_1(self, tmp_path: Path) -> None:
        """AC-5: 未登録の旧パスは error イベント + 非 0 終了で拒否される。"""
        new = _make_project(tmp_path, "client_new")

        result = _invoke(["project", "relink", str(tmp_path / "never_registered"), str(new), "--json"])

        assert result.exit_code == 1
        envelope = json.loads(result.output.strip())
        assert envelope["event"] == "error"
        assert "登録されていません" in envelope["payload"]["message"]
