"""org の表示名（#3148）。id とは別に ``orgs/<id>/org.json`` に持ち、一覧と画面に出すだけ。

``Path.home()`` と ``HOME`` を tmp に向け、利用者の ``~/.doggies/config/`` に触れない。
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.services import project_registry as pr
from doggies.services.config import collect_settings_layers
from doggies.paths import user_config_dir


@pytest.fixture(autouse=True)
def home(monkeypatch, tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setenv("COLUMNS", "200")
    return home


def _project(base: Path, name: str, org_id: str | None = None) -> Path:
    proj = base / name
    (proj / "0_KeyContext").mkdir(parents=True)
    pr.add_project(proj, org_id=org_id)
    return proj


def _invoke(argv: list[str]):
    return CliRunner().invoke(cli, argv, catch_exceptions=False)


def _snapshot(home: Path) -> dict[str, bytes | None]:
    """``projects.json`` の中身と ``orgs/`` 直下のフォルダ名（表示名を付けても変わらないもの）。"""
    root = user_config_dir(home)
    orgs = root / "orgs"
    return {
        "projects.json": (root / "projects.json").read_bytes(),
        **{f"orgs/{p.name}": None for p in sorted(orgs.iterdir()) if p.is_dir()},
    }


def _org_name_records(stderr: str) -> list[dict]:
    return [
        r
        for r in (json.loads(line) for line in stderr.splitlines() if line.startswith("{"))
        if r["event"] == "org_name_set"
    ]


class TestSetName:
    def test_set_name_on_default_org_writes_only_org_json(self, tmp_path, home):
        """AC-1: 既定の所属に表示名を付けても projects.json とフォルダ名は変わらない。"""
        _project(tmp_path, "solo")
        _project(tmp_path, "client", org_id="acme")
        (user_config_dir(home) / "orgs" / "acme").mkdir(parents=True)
        before = _snapshot(home)
        result = _invoke(["org", "set-name", pr.DEFAULT_ORG_ID, "サンプル株式会社"])
        assert result.exit_code == 0, result.output
        stored = json.loads(pr.org_file_path(pr.DEFAULT_ORG_ID).read_text(encoding="utf-8"))
        assert stored == {"name": "サンプル株式会社"}
        after = _snapshot(home)
        assert after.pop(f"orgs/{pr.DEFAULT_ORG_ID}", "absent") is None  # 置き場のフォルダは org.json のために作られる
        assert after == before

    def test_list_and_show_display_name_and_id(self, tmp_path):
        """AC-2: 表示名を付けた後、一覧と詳細に表示名と id の両方が出る。"""
        _project(tmp_path, "client", org_id="acme")
        assert _invoke(["org", "set-name", "acme", "Acme 合同会社"]).exit_code == 0
        listed = _invoke(["org", "list"]).output
        row = next(line for line in listed.splitlines() if line.startswith("acme"))
        assert "Acme 合同会社" in row
        shown = _invoke(["org", "show", "acme"]).output
        assert "org: Acme 合同会社（acme）" in shown

    def test_without_name_shows_id_or_default_label(self, tmp_path):
        """AC-3: 表示名の無い org は id、表示名の無い既定の所属は「既定の所属」。"""
        _project(tmp_path, "solo")
        _project(tmp_path, "client", org_id="acme")
        listed = _invoke(["org", "list"]).output
        assert next(line for line in listed.splitlines() if line.startswith("acme")).split()[:2] == ["acme", "acme"]
        assert next(line for line in listed.splitlines() if line.startswith("_default")).split()[1] == "既定の所属"
        assert "org: acme\n" in _invoke(["org", "show", "acme"]).output

    def test_name_is_not_inherited_by_settings(self, tmp_path):
        """AC-4: 表示名はどの層の設定にも現れない。"""
        _project(tmp_path, "a1", org_id="a")
        b = _project(tmp_path, "b1", org_id="b")
        solo = _project(tmp_path, "solo")
        assert _invoke(["org", "set-name", "a", "表示名A"]).exit_code == 0
        for proj in (b, solo):
            for _, settings in collect_settings_layers(proj):
                assert "表示名A" not in settings.to_json()
            listed = _invoke(["project", "settings", "list", str(proj), "--json"]).output
            assert "表示名A" not in listed

    def test_empty_name_clears(self, tmp_path):
        """AC-5: 空文字で消すと id（既定の所属は「既定の所属」）の表示に戻り、org.json も消える。"""
        _project(tmp_path, "solo")
        _project(tmp_path, "client", org_id="acme")
        for org_id, fallback in (("acme", "acme"), (pr.DEFAULT_ORG_ID, "既定の所属")):
            assert _invoke(["org", "set-name", org_id, "名前"]).exit_code == 0
            assert pr.org_display_name(org_id) == "名前"
            assert _invoke(["org", "set-name", org_id, ""]).exit_code == 0
            assert pr.org_display_name(org_id) == fallback
            assert not pr.org_file_path(org_id).exists()
            assert not pr.org_storage_dir(org_id).exists()  # set-name が作った空の置き場も残さない

    def test_clearing_keeps_folder_with_other_files(self, tmp_path):
        _project(tmp_path, "client", org_id="acme")
        settings = pr.org_storage_dir("acme") / "settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text("{}", encoding="utf-8")
        assert _invoke(["org", "set-name", "acme", "名前"]).exit_code == 0
        assert _invoke(["org", "set-name", "acme", ""]).exit_code == 0
        assert settings.exists() and not pr.org_file_path("acme").exists()

    def test_clearing_keeps_other_attributes(self, tmp_path):
        _project(tmp_path, "client", org_id="acme")
        path = pr.org_file_path("acme")
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"name": "x", "future": 1}), encoding="utf-8")
        assert _invoke(["org", "set-name", "acme", ""]).exit_code == 0
        assert json.loads(path.read_text(encoding="utf-8")) == {"future": 1}

    def test_broken_org_json_falls_back_to_id_and_is_logged(self, tmp_path, caplog):
        """AC-6: 壊れた org.json でも一覧は失敗せず id で表示し、読めなかったことを警告に残す。"""
        _project(tmp_path, "client", org_id="acme")
        path = pr.org_file_path("acme")
        path.parent.mkdir(parents=True)
        path.write_text("{broken", encoding="utf-8")
        with caplog.at_level(logging.WARNING, logger="doggies.services.project_registry"):
            result = _invoke(["org", "list"])
        assert result.exit_code == 0
        assert next(line for line in result.output.splitlines() if line.startswith("acme")).split()[:2] == [
            "acme",
            "acme",
        ]
        assert any("org.json を読めません" in r.getMessage() and str(path) in r.getMessage() for r in caplog.records)

    @pytest.mark.parametrize("org_id", ["nope", "_other", "a/b", ".."])
    def test_unknown_or_invalid_org_is_rejected_without_creating_anything(self, tmp_path, home, org_id):
        """AC-8: 存在しない org・指定できない形の id には付けられず、何も作らない。"""
        _project(tmp_path, "client", org_id="acme")
        result = _invoke(["org", "set-name", org_id, "名前"])
        assert result.exit_code != 0
        assert not (user_config_dir(home) / "orgs").exists()

    def test_default_org_accepts_name_without_projects(self, home):
        """AC-8: 既定の所属の予約 id は、案件やフォルダが無くても通る。"""
        assert _invoke(["org", "set-name", pr.DEFAULT_ORG_ID, "自社"]).exit_code == 0
        assert pr.org_display_name(pr.DEFAULT_ORG_ID) == "自社"

    def test_change_is_logged_as_one_envelope(self, tmp_path):
        """AC-9: 変更は 1 行の org_name_set（id と変更前後の表示名の有無。名前そのものは残さない）。"""
        _project(tmp_path, "client", org_id="acme")
        runner = CliRunner()
        first = runner.invoke(cli, ["org", "set-name", "acme", "Acme"], catch_exceptions=False)
        second = runner.invoke(cli, ["org", "set-name", "acme", ""], catch_exceptions=False)
        assert [r["payload"] for r in _org_name_records(first.stderr)] == [
            {"org_id": "acme", "had_name": False, "has_name": True}
        ]
        assert [r["payload"] for r in _org_name_records(second.stderr)] == [
            {"org_id": "acme", "had_name": True, "has_name": False}
        ]
        assert "Acme" not in first.stderr


class TestProjectListOrgName:
    def test_project_list_json_carries_org_name(self, tmp_path):
        """AC-7: project list --json の各案件に、付けた表示名（無ければ null。id や「既定の所属」で代用しない）。"""
        _project(tmp_path, "solo")
        _project(tmp_path, "client", org_id="acme")
        _project(tmp_path, "named", org_id="beta")
        assert _invoke(["org", "set-name", "beta", "ベータ社"]).exit_code == 0
        payload = json.loads(_invoke(["project", "list", "--json"]).output)["payload"]["projects"]
        assert {p["name"]: p["org_name"] for p in payload} == {
            "solo": None,
            "client": None,
            "named": "ベータ社",
        }
        assert _invoke(["org", "set-name", pr.DEFAULT_ORG_ID, "自社"]).exit_code == 0
        payload = json.loads(_invoke(["project", "list", "--json"]).output)["payload"]["projects"]
        assert {p["name"]: p["org_name"] for p in payload}["solo"] == "自社"
        registry = json.loads(pr.registry_path().read_text(encoding="utf-8"))
        assert all("org_name" not in entry for entry in registry["projects"])  # 保存はしない
