"""Tests for config.py — settings discovery."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from doggies.services.config import (
    collect_settings_layers,
    find_org_settings,
    settings_layer_paths,
)
from doggies.paths import user_config_dir


@pytest.fixture(autouse=True)
def _isolate_user_home(monkeypatch, tmp_path_factory):
    """全テストで ``Path.home()`` を空の隔離 dir に向ける。

    user 層（``~/.doggies/config/settings.json``）は常時ロードされる（#779）ため、
    隔離しないと実機の ``~/.doggies/config/`` がテストへ漏れる。home を自前で
    monkeypatch するテストは、この後で上書きするのでそちらが優先される。
    """
    home = tmp_path_factory.mktemp("isolated-home")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    return home


def _write_settings(path: Path, data: dict) -> None:
    doggies = path / ".doggies"
    doggies.mkdir(parents=True, exist_ok=True)
    (doggies / "settings.json").write_text(json.dumps(data))


class TestRegistryOrgLayer:
    """registry org 層（~/.doggies/config/orgs/<org_id>/settings.json・#1216）。

    autouse ``_isolate_user_home`` が Path.home を隔離 dir に向けているため、レジストリ
    （~/.doggies/config/projects.json）と org 層はその隔離 home 配下に閉じる。
    """

    def _make_project(self, base: Path, name: str) -> Path:
        proj = base / name
        (proj / "0_KeyContext").mkdir(parents=True)
        return proj

    def _write_org_storage(self, org_id: str, data: dict) -> None:
        from doggies.services import project_registry as pr

        path = pr.org_storage_dir(org_id) / "settings.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data))

    def test_ac2_shared_org_id_resolves_same_token(self, tmp_path):
        """AC-2: 共通の親を持たない 2 project が同じ org_id なら同じ Slack token を解決する。"""
        from doggies.services import project_registry as pr

        proj_a = self._make_project(tmp_path / "alpha_root", "projA")
        proj_b = self._make_project(tmp_path / "beta_root", "projB")
        pr.add_project(proj_a, org_id="acme")
        pr.add_project(proj_b, org_id="acme")
        self._write_org_storage("acme", {"myself": {"email": "xoxb-acme"}})

        assert find_org_settings(proj_a).myself_email == "xoxb-acme"
        assert find_org_settings(proj_b).myself_email == "xoxb-acme"

    def test_project_layer_overrides_registry_org(self, tmp_path):
        from doggies.services import project_registry as pr

        proj = self._make_project(tmp_path, "projA")
        pr.add_project(proj, org_id="acme")
        self._write_org_storage("acme", {"myself": {"email": "xoxb-acme"}})
        _write_settings(proj, {"myself": {"email": "xoxb-proj"}})
        assert find_org_settings(proj).myself_email == "xoxb-proj"  # 近接（project）が勝つ

    def test_ancestor_settings_file_is_ignored(self, tmp_path):
        """AC-1: 祖先に実在する .doggies/settings.json は読まれず registry org 層が勝つ（#1313）。

        旧実装では祖先ファイルが後方互換で registry org に勝っていたが、純粋 3 層化で
        祖先 walk-up は廃止された。祖先の xoxb-ancestor は無視され、registry org が解決される。
        """
        from doggies.services import project_registry as pr

        org = tmp_path / "org"
        proj = org / "projA"
        (proj / "0_KeyContext").mkdir(parents=True)
        _write_settings(org, {"myself": {"email": "xoxb-ancestor"}})
        pr.add_project(proj, org_id="acme")
        self._write_org_storage("acme", {"myself": {"email": "xoxb-registry"}})
        assert find_org_settings(proj).myself_email == "xoxb-registry"

    def test_unregistered_project_ignores_registry_org(self, tmp_path):
        proj = self._make_project(tmp_path, "projA")  # 未登録
        self._write_org_storage("acme", {"myself": {"email": "xoxb-acme"}})
        assert find_org_settings(proj) is None

    def test_org_token_surfaced_when_project_has_only_retired_models(self, tmp_path):
        """廃止済み models キーは無視し、org 層の token は解決する。"""
        from doggies.services import project_registry as pr

        proj = self._make_project(tmp_path, "projA")
        pr.add_project(proj, org_id="acme")
        self._write_org_storage("acme", {"myself": {"email": "xoxb-org"}})
        _write_settings(
            proj,
            {"models": {"shepherd": {"profiles": {"default": {"pre_meeting": "sonnet"}}, "active": "default"}}},
        )
        result = find_org_settings(proj)
        assert result is not None
        assert result.myself_email == "xoxb-org"  # org 層から surface
        assert "models" not in result.to_dict()

    def test_retired_org_models_are_ignored(self, tmp_path):
        """org 層の廃止済み models キーは project 設定へ混入しない。"""
        from doggies.services import project_registry as pr

        proj = self._make_project(tmp_path, "projA")
        pr.add_project(proj, org_id="acme")
        self._write_org_storage(
            "acme",
            {
                "models": {
                    "shepherd": {
                        "profiles": {"default": {"pre_meeting": "sonnet", "post_meeting": "opus"}},
                        "active": "default",
                    }
                }
            },
        )
        _write_settings(proj, {"myself": {"email": "xoxb-proj"}})
        result = find_org_settings(proj)
        assert result is not None
        assert result.myself_email == "xoxb-proj"
        assert "models" not in result.to_dict()

    def test_retired_models_are_ignored_in_all_layers(self, tmp_path):
        """project・org の廃止済み models キーはいずれも無視する。"""
        from doggies.services import project_registry as pr

        proj = self._make_project(tmp_path, "projA")
        pr.add_project(proj, org_id="acme")
        self._write_org_storage(
            "acme",
            {"models": {"shepherd": {"profiles": {"quality": {"pre_meeting": "opus"}}, "active": "quality"}}},
        )
        _write_settings(
            proj,
            {"models": {"shepherd": {"profiles": {"fast": {"pre_meeting": "haiku"}}, "active": "fast"}}},
        )
        result = find_org_settings(proj)
        assert result is not None
        assert "models" not in result.to_dict()


class TestFindOrgSettings:
    def test_finds_settings_in_current_dir(self, tmp_path):
        _write_settings(tmp_path, {"myself": {"email": "xoxb-test"}})
        result = find_org_settings(tmp_path)
        assert result is not None
        assert result.myself_email == "xoxb-test"

    def test_ancestor_settings_not_read(self, tmp_path):
        """AC-1: 祖先フォルダの .doggies/settings.json は読まれない（純粋 3 層・#1313）。

        親に settings があっても、レジストリ未登録の子サブディレクトリからは解決されない
        （祖先 walk-up 廃止）。子自身・org・user のどの層にも設定が無ければ None を返す。
        """
        _write_settings(tmp_path, {"myself": {"email": "xoxb-parent"}})
        child = tmp_path / "project" / "subdir"
        child.mkdir(parents=True)
        assert find_org_settings(child) is None

    def test_returns_none_when_not_found(self, tmp_path):
        child = tmp_path / "empty"
        child.mkdir()
        result = find_org_settings(child)
        assert result is None

    def test_user_layer_always_read(self, tmp_path, monkeypatch):
        """user 層（~/.doggies/config/settings.json）は project の位置に関係なく常に読む（#779）。"""
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
        user_dir = user_config_dir(tmp_path)
        user_dir.mkdir(parents=True)
        (user_dir / "settings.json").write_text(json.dumps({"myself": {"email": "xoxb-user"}}))

        proj = tmp_path / "projects" / "myproj"
        proj.mkdir(parents=True)
        result = find_org_settings(proj)
        assert result is not None
        assert result.myself_email == "xoxb-user"

    def test_home_dot_doggies_not_read(self, tmp_path, monkeypatch):
        """AC-1: $HOME/.doggies/settings.json は 3 層のどれでもないため読まれない（#1313）。

        旧 walk-up は $HOME/.doggies/settings.json を最上位祖先として読んでいたが、純粋 3 層は
        project / org / user のみ。user 層は ~/.doggies/config/settings.json であり別物。
        """
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
        _write_settings(tmp_path, {"myself": {"email": "xoxb-home"}})  # $HOME/.doggies

        proj = tmp_path / "projects" / "myproj"
        proj.mkdir(parents=True)
        assert find_org_settings(proj) is None  # 3 層のどれにも無い

    def test_project_overrides_user_layer(self, tmp_path, monkeypatch):
        """Project layer (closer) beats user layer (farthest)."""
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
        user_dir = user_config_dir(tmp_path)
        user_dir.mkdir(parents=True)
        (user_dir / "settings.json").write_text(json.dumps({"myself": {"email": "xoxb-user"}}))

        proj = tmp_path / "projects" / "myproj"
        _write_settings(proj, {"myself": {"email": "xoxb-proj"}})
        result = find_org_settings(proj)
        assert result is not None
        assert result.myself_email == "xoxb-proj"


class TestAlwaysLoadUserLayer:
    """user 層は project の位置に関係なく常に読む（#779 の $HOME gap 修正）。"""

    def test_user_layer_loaded_for_project_outside_home(self, tmp_path, monkeypatch):
        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
        user_dir = user_config_dir(home)
        user_dir.mkdir(parents=True)
        (user_dir / "settings.json").write_text(json.dumps({"myself": {"email": "xoxb-user"}}))
        # project は $HOME の外
        proj = tmp_path / "elsewhere" / "proj"
        proj.mkdir(parents=True)
        result = find_org_settings(proj)
        assert result is not None
        assert result.myself_email == "xoxb-user"


class TestTokenUserLayerResolution:
    """AC-2 / AC-3: token を user 層に置き、org 層に無い場合に merge で解決される（#832）。"""

    def test_ac2_user_layer_token_resolves_when_org_has_none(self, tmp_path, monkeypatch):
        """AC-2: user 層にのみ token → find_org_settings がそれを解決する。"""
        home = tmp_path / "home"
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
        # user 層に token を書く
        user_settings_path = user_config_dir(home) / "settings.json"
        user_settings_path.parent.mkdir(parents=True)
        user_settings_path.write_text(json.dumps({"myself": {"email": "xoxb-user"}}))
        # org 層は token 無し（channel.id のみ）
        org_dir = tmp_path / "org"
        _write_settings(org_dir, {"project": {"slack": {"channel": {"id": "C1234567890"}}}})

        settings = find_org_settings(org_dir)
        assert settings is not None
        assert settings.myself_email == "xoxb-user"


def test_settings_layer_that_cannot_be_read_is_treated_as_absent(monkeypatch, tmp_path):
    """読めない settings 層は「無い層」として畳む（confined 子。#1605 の回帰対応）。

    confined 子から ``~/.doggies/config/settings.json``（user 層）は EPERM になる。この層は
    ``GOOGLE_MEET_STORAGE_STATE_PATH`` 等の egress 資格情報を持つので、**grant ではなく
    「見えないまま進む」が正しい**（#1598 が env から塞いだものをファイル経由で渡さない）。
    """
    project = tmp_path / "proj"
    (project / ".doggies").mkdir(parents=True)
    (project / ".doggies" / "settings.json").write_text('{"whisper": {"model": "base"}}', encoding="utf-8")

    real_exists = Path.exists

    def _deny_user_layer(self):
        if str(self).startswith(str(user_config_dir())):
            raise PermissionError(1, "Operation not permitted")
        return real_exists(self)

    monkeypatch.setattr(Path, "exists", _deny_user_layer)

    settings = find_org_settings(project)

    assert settings is not None, "project 層まで巻き込んで落ちてはならない"


class TestSettingsLayerPaths:
    """層のパス解決は 1 本（#2097）。

    読み取り（``collect_settings_layers``）と健康診断（``doctor env``）が同じ並びを見る。
    2 か所に書くと、片方だけ直したときに「doctor が見ていない層に設定が居る」という
    最悪の観測性になる。
    """

    def test_returns_project_and_user_when_unbound(self, tmp_path):
        """[LOGIC] AC-11: org 未紐付けなら project → user の 2 層（近接優先）。"""
        proj = tmp_path / "p"
        proj.mkdir()
        assert settings_layer_paths(proj) == [
            ("project", (proj / ".doggies" / "settings.json").resolve()),
            ("user", user_config_dir() / "settings.json"),
        ]

    def test_includes_org_layer_when_registered(self, tmp_path, monkeypatch):
        """[LOGIC] AC-11: org_id が引ければ project と user の間に org 層が入る（#1216）。"""
        import doggies.services.config as config_mod

        proj = tmp_path / "p"
        proj.mkdir()
        monkeypatch.setattr(config_mod, "org_id_for", lambda _d: "acme")
        monkeypatch.setattr(config_mod, "org_storage_dir", lambda oid: tmp_path / "orgs" / oid)
        assert [name for name, _ in settings_layer_paths(proj)] == ["project", "org", "user"]
        assert settings_layer_paths(proj)[1][1] == tmp_path / "orgs" / "acme" / "settings.json"

    def test_reports_paths_that_do_not_exist(self, tmp_path):
        """[LOGIC] AC-11: **実在は問わない**。doctor が「未作成」を答えられるように。"""
        proj = tmp_path / "p"
        proj.mkdir()
        assert all(not path.exists() for _, path in settings_layer_paths(proj))

    def test_collect_settings_layers_uses_the_same_paths(self, tmp_path):
        """[LOGIC] AC-11: 読み取りは同じ並びの、読めた層だけを返す。"""
        proj = tmp_path / "p"
        proj.mkdir()
        _write_settings(proj, {"project": {"type": "strategy"}})
        (user_config_dir()).mkdir(parents=True, exist_ok=True)
        (user_config_dir() / "settings.json").write_text("{}", encoding="utf-8")
        assert [name for name, _ in collect_settings_layers(proj)] == ["project", "user"]
