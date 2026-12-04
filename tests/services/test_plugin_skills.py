"""``services/plugin_skills``: v2 の plugin の skill を husky へ配送する（#2373）。

置き場（``~/.doggies/plugins``）も managed の置き場（``~/.doggies/plugins``）も tmp の ``$HOME`` の下に作る。
LLM は呼ばない。
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from doggies.services import plugin_skills
from tests.link_fixtures import make_dir_link, make_symlink
from tests.plugin_fixtures import plugins_root, write_manifest, write_plugin_v2, write_skill
from tests.services.test_plugin_store import V1_MANIFEST


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    isolated = tmp_path / "home"
    isolated.mkdir()
    monkeypatch.setenv("HOME", str(isolated))
    monkeypatch.setenv("USERPROFILE", str(isolated))
    return isolated


def _managed(home: Path) -> Path:
    return home / ".doggies" / "injections" / "husky"


def _leaves(path: Path) -> list[str]:
    return sorted(p.name for p in path.iterdir() if not p.name.startswith(".")) if path.is_dir() else []


def _plugin(report: dict, name: str) -> dict:
    return next(p for p in report["plugins"] if p["name"] == name)


class TestDeliver:
    def test_installed_plugin_leaves_are_copied_flat(self, home: Path) -> None:
        """[LOGIC] AC: 入っている v2 の plugin の葉が husky の置き場の ``<plugin>/skills/<leaf>`` に並ぶ。"""
        write_plugin_v2(plugins_root(home), leaves=("prep", "research"))
        report = plugin_skills.deliver()
        assert (report["outcome"], report["reason"]) == ("delivered", None)
        entry = _plugin(report, "duediligence")
        assert entry["outcome"] == "synced"
        assert entry["names"] == ["duediligence:prep", "duediligence:research"]
        assert entry["written"] == ["prep", "research"]
        dest = _managed(home) / "duediligence" / "skills"
        assert _leaves(dest) == ["prep", "research"]
        assert (dest / "prep" / "SKILL.md").read_text(encoding="utf-8").startswith("---\nname: duediligence:prep")
        # Claude backend が --plugin-dir で渡す dir と、preflight の判定が同じ写しを見る
        assert plugin_skills.plugin_dirs("husky") == (_managed(home).resolve() / "duediligence",)
        assert plugin_skills.skill_dir("duediligence:prep", dog="husky") == dest.resolve() / "prep"

    def test_second_delivery_is_idempotent(self, home: Path) -> None:
        write_plugin_v2(plugins_root(home))
        plugin_skills.deliver()
        entry = _plugin(plugin_skills.deliver(), "duediligence")
        assert (entry["written"], entry["unchanged"], entry["pruned"]) == ([], 1, [])
        assert entry["names"] == ["duediligence:prep"]

    def test_changed_leaf_is_rewritten_and_removed_leaf_is_pruned(self, home: Path) -> None:
        root = write_plugin_v2(plugins_root(home), leaves=("prep", "research"))
        plugin_skills.deliver()
        (root / "skills" / "prep" / "SKILL.md").write_text("---\nname: prep\n---\n新しい本文\n", encoding="utf-8")
        shutil.rmtree(root / "skills" / "research")
        entry = _plugin(plugin_skills.deliver(), "duediligence")
        assert (entry["written"], entry["pruned"], entry["names"]) == (["prep"], ["research"], ["duediligence:prep"])
        dest = _managed(home) / "duediligence" / "skills"
        assert _leaves(dest) == ["prep"]
        assert "新しい本文" in (dest / "prep" / "SKILL.md").read_text(encoding="utf-8")

    def test_declared_skills_dir_and_nested_dirs(self, home: Path) -> None:
        """family の ``skills`` の宣言に従う。葉は 1 段だけで、入れ子の SKILL.md は葉にならない。"""
        manifest = {
            "name": "dd",
            "version": "1",
            "requires": {"doggies": ">=0.14", "plugin_api": 3},
            "families": [{"name": "main", "skills": "my_skills"}],
        }
        root = write_plugin_v2(plugins_root(home), "dd", leaves=(), manifest=manifest)
        write_skill(root / "my_skills", "top")
        (root / "my_skills" / "group" / "nested").mkdir(parents=True)
        (root / "my_skills" / "group" / "nested" / "SKILL.md").write_text("x", encoding="utf-8")
        entry = _plugin(plugin_skills.deliver(), "dd")
        assert (entry["leaves"], entry["names"]) == (["top"], ["dd:top"])

    def test_every_declared_family_is_delivered_flat_and_undeclared_dirs_are_not(self, home: Path) -> None:
        """[LOGIC] #3274 AC-3 / AC-4: 2 つの family の葉が 1 つの置き場へ平らに並び、``<plugin>:<leaf>`` で報告される。
        宣言に書いていないフォルダの葉は報告にも置き場にも出ない。"""
        manifest = {
            "name": "stellar-skills",
            "version": "1",
            "requires": {"doggies": ">=0.14", "plugin_api": 3},
            "families": [{"name": "ddx", "skills": "skills/ddx"}, {"name": "analysis", "skills": "skills/analysis"}],
        }
        root = write_plugin_v2(plugins_root(home), "stellar-skills", leaves=(), manifest=manifest)
        write_skill(root / "skills" / "ddx", "confirm-research")
        write_skill(root / "skills" / "analysis", "get-market-share")
        write_skill(root / "skills" / "development", "grill")
        entry = _plugin(plugin_skills.deliver(), "stellar-skills")
        assert entry["names"] == ["stellar-skills:confirm-research", "stellar-skills:get-market-share"]
        dest = _managed(home) / "stellar-skills" / "skills"
        assert _leaves(dest) == ["confirm-research", "get-market-share"]
        assert (dest / "grill").exists() is False
        # 2 回目も family ごとに取り下げ合わない
        again = _plugin(plugin_skills.deliver(), "stellar-skills")
        assert (again["names"], again["pruned"]) == (entry["names"], [])

    @pytest.mark.parametrize("target", ["leaf", "file"])
    def test_symlinks_are_refused_and_recorded(self, home: Path, tmp_path: Path, target: str) -> None:
        """[LOGIC] symlink を含む葉は写さず、写さなかったことを名前と理由で残す（憲章 1・5）。"""
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "SKILL.md").write_text("---\nname: leak\n---\n", encoding="utf-8")
        root = write_plugin_v2(plugins_root(home), leaves=("prep",))
        if target == "leaf":
            make_dir_link(root / "skills" / "leak", outside)
            expected = {"leaf": "leak", "reason": "symlink:skills/leak"}
        else:
            (root / "skills" / "leak").mkdir()
            (root / "skills" / "leak" / "SKILL.md").write_text("---\nname: leak\n---\n", encoding="utf-8")
            make_symlink(root / "skills" / "leak" / "secret.md", outside / "SKILL.md")
            expected = {"leaf": "leak", "reason": "symlink:secret.md"}
        entry = _plugin(plugin_skills.deliver(), "duediligence")
        assert entry["refused"] == [expected]
        assert entry["names"] == ["duediligence:prep"]
        assert _leaves(_managed(home) / "duediligence" / "skills") == ["prep"]

    def test_symlinked_skills_root_is_refused(self, home: Path, tmp_path: Path) -> None:
        elsewhere = write_plugin_v2(tmp_path / "elsewhere", "x", leaves=("prep",))
        root = write_plugin_v2(plugins_root(home), leaves=())
        make_dir_link(root / "skills", elsewhere / "skills")
        entry = _plugin(plugin_skills.deliver(), "duediligence")
        assert (entry["names"], entry["refused"]) == ([], [{"leaf": "prep", "reason": "symlink:skills"}])
        assert not (_managed(home) / "duediligence").exists()

    def test_user_owned_leaf_with_the_same_name_is_not_overwritten(self, home: Path) -> None:
        write_plugin_v2(plugins_root(home))
        mine = _managed(home) / "duediligence" / "skills" / "prep"
        mine.mkdir(parents=True)
        (mine / "SKILL.md").write_text("利用者の物", encoding="utf-8")
        entry = _plugin(plugin_skills.deliver(), "duediligence")
        assert (entry["names"], entry["refused"]) == ([], [{"leaf": "prep", "reason": "unmanaged_leaf_exists"}])
        assert (mine / "SKILL.md").read_text(encoding="utf-8") == "利用者の物"

    def test_v1_plugin_is_rejected_by_name_and_not_delivered(self, home: Path) -> None:
        """[LOGIC] v1 の plugin は配送しない。何を落としたかは名前と detail_code で残す。"""
        legacy = plugins_root(home) / "legacy"
        (legacy / "skills" / "x").mkdir(parents=True)
        (legacy / "skills" / "x" / "SKILL.md").write_text("x", encoding="utf-8")
        write_manifest(legacy, {**V1_MANIFEST, "name": "legacy"})
        report = plugin_skills.deliver()
        assert report["plugins"] == []
        assert report["rejected"] == [{"name": "legacy", "phase": "manifest", "detail_code": "api_mismatch"}]
        assert not (_managed(home) / "legacy").exists()

    def test_removed_plugin_is_withdrawn_but_setup_assets_are_kept(self, home: Path) -> None:
        """[LOGIC] 入っていない plugin の写しは取り下げる。doggies が写していない物（document-skills）は触らない。"""
        root = write_plugin_v2(plugins_root(home))
        plugin_skills.deliver()
        pptx = _managed(home) / "document-skills" / "skills" / "pptx"
        pptx.mkdir(parents=True)
        (pptx / "SKILL.md").write_text("公式", encoding="utf-8")
        shutil.rmtree(root)
        report = plugin_skills.deliver()
        assert report["withdrawn"] == [{"name": "duediligence", "outcome": "withdrawn", "pruned": ["prep"]}]
        assert not (_managed(home) / "duediligence" / "skills").exists()
        assert (pptx / "SKILL.md").read_text(encoding="utf-8") == "公式"
        assert plugin_skills.plugin_dirs("husky") == (_managed(home).resolve() / "document-skills",)

    def test_no_plugins_creates_nothing(self, home: Path) -> None:
        report = plugin_skills.deliver()
        assert (report["outcome"], report["plugins"], report["withdrawn"]) == ("delivered", [], [])
        assert not _managed(home).exists()

    def test_copy_renames_skill_to_plugin_leaf_and_leaves_the_plugin_untouched(self, home: Path) -> None:
        """[LOGIC] 写しの ``name:`` は ``<plugin>:<leaf>``（Codex が使う）。plugin 本体は変えない。更新・取り下げは
        書き換えた中身の hash で判定する（#2768）。"""
        root = write_plugin_v2(plugins_root(home))
        original = (root / "skills" / "prep" / "SKILL.md").read_text(encoding="utf-8")
        plugin_skills.deliver()
        copy = _managed(home) / "duediligence" / "skills" / "prep" / "SKILL.md"
        assert "name: duediligence:prep\n" in copy.read_text(encoding="utf-8")
        assert (root / "skills" / "prep" / "SKILL.md").read_text(encoding="utf-8") == original
        assert _plugin(plugin_skills.deliver(), "duediligence")["unchanged"] == 1
        record = plugin_skills.purge("duediligence")
        assert (record["pruned"], record["deleted_unmanaged"]) == (["prep"], [])

    def test_report_has_no_backend_and_injected_roots_are_the_delivered_plugins_only(self, home: Path) -> None:
        """[LOGIC] 配送は provider を知らない。Adapter に渡す置き場は報告にある v2 plugin だけで、同じ置き場の
        公式 skill（``document-skills``）は含めない（#2768）。"""
        write_plugin_v2(plugins_root(home))
        report = plugin_skills.deliver()
        assert "backend" not in report
        official = _managed(home) / "document-skills" / "skills" / "pptx"
        official.mkdir(parents=True)
        (official / "SKILL.md").write_text("x", encoding="utf-8")
        assert plugin_skills.injected_roots(report) == (_managed(home).resolve() / "duediligence",)
        assert plugin_skills.root_skill_names(plugin_skills.injected_roots(report)[0]) == ("duediligence:prep",)

    def test_unexpected_failure_is_reported_not_raised(self, home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        from doggies.services import plugin_store

        def boom(_root: Path | None = None) -> list:
            raise PermissionError(1, "Operation not permitted")

        monkeypatch.setattr(plugin_store, "discover", boom)
        report = plugin_skills.deliver()
        assert (report["outcome"], report["reason"], report["exception"]) == (
            "failed",
            "delivery_error",
            "PermissionError",
        )


class TestHandoff:
    def test_round_trip_is_ascii_json(self, home: Path) -> None:
        write_plugin_v2(plugins_root(home))
        report = plugin_skills.deliver()
        raw = plugin_skills.encode(report)
        assert raw.isascii()
        assert plugin_skills.decode(raw) == report

    @pytest.mark.parametrize(
        ("raw", "reason"),
        [(None, "handoff_missing"), ("{", "handoff_invalid"), ('{"v": 99, "plugins": []}', "handoff_invalid")],
    )
    def test_missing_or_broken_handoff_adds_nothing(self, raw: str | None, reason: str) -> None:
        report = plugin_skills.decode(raw)
        assert (report["outcome"], report["reason"]) == ("failed", reason)
        assert plugin_skills.candidate_names(report) == ((), ())


class TestCandidates:
    def test_only_delivered_names_present_in_the_place(self, home: Path) -> None:
        """[LOGIC] AC: 候補に増えるのは置き場に実在する ``<plugin>:<leaf>`` だけ。"""
        write_plugin_v2(plugins_root(home), leaves=("prep", "research"))
        report = plugin_skills.deliver()
        shutil.rmtree(_managed(home) / "duediligence" / "skills" / "research")
        assert plugin_skills.candidate_names(report) == (
            ("duediligence:prep",),
            ("duediligence:research",),
        )

    def test_failed_plugins_contribute_no_names(self) -> None:
        report = {
            "v": 1,
            "outcome": "delivered",
            "plugins": [{"name": "a", "outcome": "failed", "names": ["a:x"]}, {"name": "b", "outcome": "withheld"}],
        }
        assert plugin_skills.delivered_names(report) == ()


class TestPurge:
    """``plugin remove --purge`` の片付け（#2381）。"""

    def test_after_purge_no_root_is_handed_to_any_backend(self, home: Path) -> None:
        """[LOGIC] AC-10: ``--purge`` の後の配送では、その plugin の置き場は Adapter に渡る root に入らない。"""
        write_plugin_v2(plugins_root(home))
        assert plugin_skills.injected_roots(plugin_skills.deliver()) != ()
        plugin_skills.purge("duediligence")
        shutil.rmtree(plugins_root(home) / "duediligence")
        assert plugin_skills.injected_roots(plugin_skills.deliver()) == ()

    def test_purge_removes_the_whole_place_including_unmanaged_leftovers(self, home: Path) -> None:
        """[LOGIC] AC-1/AC-2: 写した葉は取り下げ、manifest の外の古い写しと lock も dir ごと消す。"""
        write_plugin_v2(plugins_root(home), leaves=("prep",))
        plugin_skills.deliver()
        stale = _managed(home) / "duediligence" / "skills" / "get-market-share"
        stale.mkdir()
        (stale / "SKILL.md").write_text("古い写し", encoding="utf-8")
        record = plugin_skills.purge("duediligence")
        assert record["outcome"] == "purged"
        assert record["pruned"] == ["prep"]
        assert record["deleted_unmanaged"] == ["skills/get-market-share"]
        assert not (_managed(home) / "duediligence").exists()

    def test_purge_keeps_setup_assets_and_other_plugins(self, home: Path) -> None:
        """[LOGIC] AC-3: document-skills（manifest 無し）と他の plugin の写しは変化しない。"""
        write_plugin_v2(plugins_root(home), "duediligence")
        write_plugin_v2(plugins_root(home), "other")
        plugin_skills.deliver()
        pptx = _managed(home) / "document-skills" / "skills" / "pptx"
        pptx.mkdir(parents=True)
        (pptx / "SKILL.md").write_text("公式", encoding="utf-8")
        assert plugin_skills.purge("duediligence")["outcome"] == "purged"
        assert (pptx / "SKILL.md").read_text(encoding="utf-8") == "公式"
        assert _leaves(_managed(home) / "other" / "skills") == ["prep"]

    def test_purge_without_a_copy_reports_absent(self, home: Path) -> None:
        """[LOGIC] AC-4: 写しが無ければ何もせず ``absent``。"""
        record = plugin_skills.purge("duediligence")
        assert (record["outcome"], record["pruned"], record["deleted_unmanaged"]) == ("absent", [], [])

    def test_symlinked_place_is_unlinked_not_followed(self, home: Path, tmp_path: Path) -> None:
        """置き場や skills が symlink なら参照先を消さない。"""
        outside = tmp_path / "outside"
        (outside / "skills" / "keep").mkdir(parents=True)
        (outside / "skills" / "keep" / "SKILL.md").write_text("外", encoding="utf-8")
        _managed(home).mkdir(parents=True)
        make_dir_link(_managed(home) / "duediligence", outside)
        record = plugin_skills.purge("duediligence")
        assert (record["outcome"], record.get("unlinked")) == ("purged", True)
        assert (outside / "skills" / "keep" / "SKILL.md").is_file()
        (_managed(home) / "linked").mkdir()
        make_dir_link(_managed(home) / "linked" / "skills", outside / "skills")
        record = plugin_skills.purge("linked")
        assert (record["outcome"], record["deleted_unmanaged"]) == ("purged", ["skills"])
        assert (outside / "skills" / "keep" / "SKILL.md").is_file()

    @pytest.mark.parametrize("name", ["../x", "a/b", "-x", ""])
    def test_purge_refuses_names_outside_the_rule(self, name: str) -> None:
        """[LOGIC] AC-10: ``PLUGIN_NAME_RE`` に合わない名前は写しに触る前に拒む。"""
        with pytest.raises(ValueError):
            plugin_skills.purge(name)

    def test_failure_is_reported_not_raised(self, home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        write_plugin_v2(plugins_root(home))
        plugin_skills.deliver()

        def boom(_path: object, *args: object, **kwargs: object) -> None:
            raise PermissionError("denied")

        monkeypatch.setattr(shutil, "rmtree", boom)
        record = plugin_skills.purge("duediligence")
        assert (record["outcome"], record["exception"]) == ("failed", "PermissionError")
