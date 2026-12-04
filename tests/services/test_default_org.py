"""既定の所属（#3147）。``org_id`` が空の案件は予約 id ``_default`` の org に属する。

``Path.home()`` と ``HOME`` を tmp に向け、利用者の ``~/.doggies/config/`` に触れない。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.services import project_registry as pr
from doggies.services.config import collect_settings_layers, find_org_settings, settings_layer_paths
from doggies.paths import user_config_dir


@pytest.fixture(autouse=True)
def home(monkeypatch, tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    return home


def _project(base: Path, name: str, org_id: str | None = None) -> Path:
    proj = base / name
    (proj / "0_KeyContext").mkdir(parents=True)
    pr.add_project(proj, org_id=org_id)
    return proj


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def _default_dir() -> Path:
    return pr.org_storage_dir(pr.DEFAULT_ORG_ID)


def _backend(proj: Path) -> str | None:
    settings = find_org_settings(proj)
    return settings.llm.backend if settings else None


def _invoke(argv: list[str]):
    return CliRunner().invoke(cli, argv, catch_exceptions=False)


class TestResolution:
    def test_registered_project_without_org_belongs_to_default(self, tmp_path):
        proj = _project(tmp_path, "solo")
        assert pr.load_projects()[0].org_id == ""  # 保存値は空文字のまま（移行しない）
        assert pr.org_id_for(proj) == pr.DEFAULT_ORG_ID
        assert pr.org_id_for(proj / "0_KeyContext") == pr.DEFAULT_ORG_ID  # 配下からも引ける

    def test_unregistered_folder_has_no_org(self, tmp_path):
        loose = tmp_path / "loose"
        loose.mkdir()
        assert pr.org_id_for(loose) is None
        assert [name for name, _ in settings_layer_paths(loose)] == ["project", "user"]

    def test_settings_inherit_default_org_between_project_and_user(self, tmp_path, home):
        """AC-2: 既定の所属の settings.json が org 層として積まれる（project > org > user）。"""
        proj = _project(tmp_path, "solo")
        _write_json(_default_dir() / "settings.json", {"llm": {"backend": "codex"}})
        _write_json(user_config_dir(home) / "settings.json", {"llm": {"backend": "claude"}})
        layers = collect_settings_layers(proj)
        assert [name for name, _ in layers] == ["org", "user"]
        assert _backend(proj) == "codex"  # user より org が勝つ
        _write_json(proj / ".doggies" / "settings.json", {"llm": {"backend": "claude"}})
        assert _backend(proj) == "claude"  # project が勝つ

    @pytest.mark.parametrize("make_dir", [False, True])
    def test_absent_or_empty_default_org_changes_nothing(self, tmp_path, home, make_dir):
        """AC-3: 既定の所属のフォルダが無い・空なら、設定の解決は org 層が無いときと同じ。"""
        proj = _project(tmp_path, "solo")
        _write_json(user_config_dir(home) / "settings.json", {"llm": {"backend": "codex"}})
        if make_dir:
            _default_dir().mkdir(parents=True)
        assert [name for name, _ in collect_settings_layers(proj)] == ["user"]
        assert _backend(proj) == "codex"

    def test_named_org_does_not_read_default_org(self, tmp_path):
        """AC-4: org を指定した案件は既定の所属の設定を読まない。"""
        proj = _project(tmp_path, "client", org_id="acme")
        _write_json(_default_dir() / "settings.json", {"llm": {"backend": "codex"}})
        assert pr.org_id_for(proj) == "acme"
        assert all(pr.DEFAULT_ORG_ID not in str(path) for _, path in settings_layer_paths(proj))
        assert _backend(proj) != "codex"


class TestOrgIdValidation:
    @pytest.mark.parametrize("value", ["_other", "_", "a/b", "a\\b", ".", ".."])
    def test_rejects_reserved_and_path_like_ids(self, value):
        with pytest.raises(pr.ProjectRegistryError):
            pr.check_org_id(value)

    @pytest.mark.parametrize("value", ["acme", "サンプル・ガ", "株式会社X", "a_b", pr.DEFAULT_ORG_ID])
    def test_accepts_existing_ids_and_default(self, value):
        assert pr.check_org_id(value) == value

    @pytest.mark.parametrize("value", ["_other", "a/b", ".."])
    def test_import_and_create_reject_without_side_effects(self, tmp_path, value):
        """AC-8: import / create は使えない id でエラーになり、レジストリもフォルダも変えない。"""
        raw = tmp_path / "raw"
        raw.mkdir()
        result = _invoke(["project", "import", str(raw), "--ensure", "--org-id", value, "--json"])
        assert result.exit_code == 1
        assert not (raw / "0_KeyContext").exists()  # --ensure の標準フォルダも作らない
        new = tmp_path / "new"
        result = _invoke(["project", "create", str(new), "--org-id", value, "--json"])
        assert result.exit_code == 1
        assert not new.exists()
        assert not pr.registry_path().exists()
        assert not (pr.registry_path().parent / "orgs").exists()

    def test_cjk_id_still_registers(self, tmp_path):
        raw = _project(tmp_path, "client")
        assert _invoke(["project", "import", str(raw), "--org-id", "サンプル", "--json"]).exit_code == 0
        assert pr.load_projects()[0].org_id == "サンプル"


class TestReimportKeepsOrg:
    def test_import_without_org_id_keeps_existing_org(self, tmp_path):
        """AC-9: 取り込み直しは所属を保ち、_default を明示したときだけ既定の所属へ戻す。"""
        proj = _project(tmp_path, "client")
        assert _invoke(["project", "import", str(proj), "--org-id", "acme", "--json"]).exit_code == 0
        assert _invoke(["project", "import", str(proj), "--json"]).exit_code == 0
        assert pr.load_projects()[0].org_id == "acme"
        assert _invoke(["project", "import", str(proj), "--org-id", pr.DEFAULT_ORG_ID, "--json"]).exit_code == 0
        assert pr.load_projects()[0].org_id == ""
        assert pr.org_id_for(proj) == pr.DEFAULT_ORG_ID

    def test_set_org_id_default_stores_empty(self, tmp_path):
        proj = _project(tmp_path, "client", org_id="acme")
        pr.set_org_id(proj, pr.DEFAULT_ORG_ID)
        assert pr.load_projects()[0].org_id == ""


class TestOrgCommands:
    def test_list_and_show_default_org(self, tmp_path):
        """AC-6: 既定の所属の実体と宣言が org list / show に既定の所属として出る。"""
        _project(tmp_path, "solo1")
        _project(tmp_path, "solo2")
        _write_json(_default_dir() / "settings.json", {})
        listed = _invoke(["org", "list"]).output
        rows = [line for line in listed.splitlines() if line.startswith(pr.DEFAULT_ORG_ID)]
        assert len(rows) == 1 and rows[0].split()[2] == "2"  # 実体と宣言を 1 行に合流させる
        shown = _invoke(["org", "show", pr.DEFAULT_ORG_ID]).output
        assert f"org: 既定の所属（{pr.DEFAULT_ORG_ID}）" in shown

    def test_no_absent_layer_warning_for_default_org(self, tmp_path):
        """AC-7: 何も置いていない既定の所属には警告を出さない。org を明示した案件には従来どおり出す。"""
        _project(tmp_path, "solo")
        listed = _invoke(["org", "list"]).output
        assert "⚠" not in listed and "[!]" not in listed and "宣言のみ" not in listed
        shown = _invoke(["org", "show", pr.DEFAULT_ORG_ID]).output
        assert "宣言のみ" not in shown and "孤児" not in shown
        _project(tmp_path, "client", org_id="acme")
        assert "宣言のみ" in _invoke(["org", "list"]).output

    def test_default_storage_without_projects_is_not_an_orphan(self):
        _write_json(_default_dir() / "settings.json", {})
        listed = _invoke(["org", "list"]).output
        assert "孤児" not in listed
        shown = _invoke(["org", "show", pr.DEFAULT_ORG_ID]).output
        assert "孤児" not in shown

    def test_show_rejects_reserved_id(self):
        assert _invoke(["org", "show", "_other"]).exit_code == 2
