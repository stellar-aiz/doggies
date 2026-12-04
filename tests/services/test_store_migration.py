"""``services/store_migration``: 旧配置の置き場を新しい置き場へ移す（#2502）。

旧配置（``~/.doggies/plugins`` に注入物、``~/.config/doggies/plugins`` に plugin の本体）を tmp の ``$HOME`` に
作り、入口（``cli``）と ``migrate`` / ``probe`` を直接確かめる。実端末の置き場は触らない。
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
from doggies.services import plugin_skills, plugin_store, store_migration
from tests.link_fixtures import make_dir_link
from tests.plugin_fixtures import MANIFEST_PATH, write_plugin_v2


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    isolated = tmp_path / "home"
    isolated.mkdir()
    monkeypatch.setenv("HOME", str(isolated))
    monkeypatch.setenv("USERPROFILE", str(isolated))
    monkeypatch.delenv("DOGGIES_IN_CONTAINER", raising=False)
    return isolated


def _old_bodies(home: Path) -> Path:
    return home / ".config" / "doggies" / "plugins"


def _old_injections(home: Path) -> Path:
    return home / ".doggies" / "plugins"


def _skill(root: Path, plugin: str, leaf: str, text: str = "skill") -> Path:
    leaf_dir = root / plugin / "skills" / leaf
    leaf_dir.mkdir(parents=True)
    (leaf_dir / "SKILL.md").write_text(text, encoding="utf-8")
    return leaf_dir


def _old_layout(home: Path, tmp_path: Path) -> Path:
    """旧配置を作る。``--link`` の参照先（手元の checkout）を返す。"""
    _skill(_old_injections(home), "document-skills", "pptx", "公式")
    _skill(_old_injections(home), "document-skills", "mine", "利用者が置いた葉")
    _skill(_old_injections(home), "duediligence", "prep", "写し")
    (_old_injections(home) / "duediligence" / ".doggies-sync.lock").write_text("", encoding="utf-8")
    write_plugin_v2(_old_bodies(home), "duediligence")
    checkout = write_plugin_v2(tmp_path / "checkouts", "linked")
    make_dir_link(_old_bodies(home) / "linked", checkout)
    (home / ".config" / "doggies" / "settings.json").write_text("{}", encoding="utf-8")
    return checkout


def _outcomes(records: list[dict]) -> list[tuple[str, str, str]]:
    return [(r["store"], r["name"], r["outcome"]) for r in records]


class TestMigrate:
    def test_old_layout_moves_once_and_everything_still_resolves(self, home: Path, tmp_path: Path) -> None:
        """[LOGIC] AC-3: 注入物は ``injections/husky`` へ、本体は ``~/.doggies/plugins`` へ。2 回目は何もしない。"""
        checkout = _old_layout(home, tmp_path)

        records = store_migration.migrate()

        assert _outcomes(records) == [
            ("injection", "document-skills", "moved"),
            ("injection", "duediligence", "moved"),
            ("plugin", "duediligence", "moved"),
            ("plugin", "linked", "moved"),
            ("config", "settings.json", "moved"),
        ]
        husky = paths.injections_dir("husky")
        mine = husky / "document-skills" / "skills" / "mine" / "SKILL.md"
        assert mine.read_text(encoding="utf-8") == "利用者が置いた葉"
        assert [d.name for d in plugin_skills.plugin_dirs("husky")] == ["document-skills", "duediligence"]
        assert plugin_skills.skill_dir("document-skills:pptx", dog="husky") is not None
        # 本体: clone はそのまま、--link はリンクのまま移り、参照先は変わらない
        assert (paths.plugins_dir() / "duediligence" / MANIFEST_PATH).is_file()
        linked = paths.plugins_dir() / "linked"
        assert paths.is_link(linked) and Path(paths.link_target(linked)).resolve() == checkout.resolve()
        assert (checkout / MANIFEST_PATH).is_file()
        assert sorted(e.name for e in plugin_store.discover()) == ["duediligence", "linked"]
        # 設定と台帳は ~/.doggies/config へ移り（#3519）、空になった旧置き場は片付く
        assert (paths.user_config_dir() / "settings.json").is_file()
        assert not _old_bodies(home).exists()
        assert not (home / ".config" / "doggies").exists()

        assert store_migration.migrate() == []
        assert store_migration.probe() == {"pending": []}

    def test_nothing_to_move_on_a_fresh_home(self, home: Path) -> None:
        assert store_migration.migrate() == []
        assert not (home / ".doggies").exists(), "移す物が無ければ何も作らない"

    def test_new_layout_bodies_are_never_taken_for_injections(self, home: Path) -> None:
        """[LOGIC] AC-4: ``~/.config/doggies`` だけを消された端末でも、宣言を持つ本体は動かさない。"""
        write_plugin_v2(paths.plugins_dir(), "duediligence")

        assert store_migration.migrate() == []
        assert (paths.plugins_dir() / "duediligence" / MANIFEST_PATH).is_file()
        assert not paths.injections_dir("husky").exists()

    def test_broken_clone_without_manifest_stays_a_body(self, home: Path) -> None:
        """``plugin.json`` の無い clone（壊れた・clone の途中）も ``.git`` で本体と見て、注入物として動かさない。"""
        broken = paths.plugins_dir() / "halfway"
        (broken / ".git").mkdir(parents=True)

        assert store_migration.migrate() == []
        assert (broken / ".git").is_dir()

    def test_work_in_progress_names_are_left_alone(self, home: Path) -> None:
        """``.`` で始まる物（``plugin add`` の ``.staging-*``・ACL の付与済みマーカー）は注入物として動かさない。"""
        staging = _old_injections(home) / ".staging-abc"
        staging.mkdir(parents=True)
        (_old_injections(home) / ".staging-metadata").write_text("", encoding="utf-8")
        (_old_bodies(home) / ".staging-def").mkdir(parents=True)

        assert store_migration.migrate() == []
        assert staging.is_dir() and (_old_injections(home) / ".staging-metadata").is_file()
        assert (_old_bodies(home) / ".staging-def").is_dir()

    @pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="POSIX の権限で列挙不可を作る")
    def test_unreadable_old_place_is_reported_not_treated_as_empty(self, home: Path) -> None:
        """[LOGIC] AC-4: 列挙できない旧置き場を「残り無し」と言わず、``unreadable`` で出す。"""
        _skill(_old_injections(home), "document-skills", "pptx")
        _old_injections(home).chmod(0o000)
        try:
            records = store_migration.migrate()
            probe = store_migration.probe()
        finally:
            _old_injections(home).chmod(0o755)

        assert [(r["store"], r["name"], r["outcome"]) for r in records] == [("injection", "*", "unreadable")]
        assert [(p["store"], p["name"], p["reason"]) for p in probe["pending"]] == [("injection", "*", "unreadable")]

    def test_existing_destination_is_not_overwritten(self, home: Path) -> None:
        """[LOGIC] AC-4: 移し先に同名の物があれば ``collision`` で残し、上書きしない。"""
        _skill(_old_injections(home), "document-skills", "pptx", "旧")
        _skill(paths.injections_dir("husky"), "document-skills", "pptx", "新")

        records = store_migration.migrate()

        assert _outcomes(records) == [("injection", "document-skills", "collision")]
        assert (paths.injections_dir("husky") / "document-skills" / "skills" / "pptx" / "SKILL.md").read_text(
            encoding="utf-8"
        ) == "新"
        assert (_old_injections(home) / "document-skills").is_dir()
        assert store_migration.probe()["pending"][0]["reason"] == "collision"

    def test_stop_after_the_first_step_resumes_on_the_next_run(
        self, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """[LOGIC] AC-4: 1 段目だけ終えて止まっても、次の起動で続きが移る（印を持たない）。"""
        _old_layout(home, tmp_path)
        plugin_moves = store_migration.plugin_moves
        monkeypatch.setattr(store_migration, "plugin_moves", lambda home=None: [])
        store_migration.migrate()
        monkeypatch.setattr(store_migration, "plugin_moves", plugin_moves)

        assert [r["name"] for r in store_migration.probe()["pending"]] == ["duediligence", "linked"]
        assert _outcomes(store_migration.migrate()) == [
            ("plugin", "duediligence", "moved"),
            ("plugin", "linked", "moved"),
        ]

    @pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="POSIX の権限で書き込み不可を作る")
    def test_unwritable_destination_is_reported_and_retried(self, home: Path, tmp_path: Path) -> None:
        """[LOGIC] AC-4: 書けない 1 件は残り、理由が出る。同名の本体は ``pending``。直した次の起動で移る。"""
        _old_layout(home, tmp_path)
        injections = paths.injections_dir("husky")
        injections.mkdir(parents=True)
        injections.chmod(0o555)
        try:
            records = store_migration.migrate()
            probe = store_migration.probe()
        finally:
            injections.chmod(0o755)

        assert _outcomes(records) == [
            ("injection", "document-skills", "not_writable"),
            ("injection", "duediligence", "not_writable"),
            ("plugin", "duediligence", "pending"),
            ("plugin", "linked", "moved"),
            ("config", "settings.json", "moved"),
        ]
        assert "not_writable" in store_migration.describe(records[0])
        assert {(p["store"], p["name"], p["reason"]) for p in probe["pending"]} == {
            ("injection", "document-skills", "not_writable"),
            ("injection", "duediligence", "not_writable"),
            ("plugin", "duediligence", "pending"),
        }
        assert _outcomes(store_migration.migrate()) == [
            ("injection", "document-skills", "moved"),
            ("injection", "duediligence", "moved"),
            ("plugin", "duediligence", "moved"),
        ]
        assert store_migration.probe() == {"pending": []}

    def test_rename_failure_is_recorded_not_raised(self, home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        _skill(_old_injections(home), "document-skills", "pptx")

        def boom(_src: object, _dst: object) -> None:
            raise OSError(18, "Invalid cross-device link")

        monkeypatch.setattr(store_migration.os, "rename", boom)
        (record,) = store_migration.migrate()

        assert (record["outcome"], record["exception"]) == ("failed", "OSError")
        assert "Invalid cross-device link" in store_migration.describe(record)


@pytest.mark.parametrize("dog", ["", ".", "..", "../plugins", "a/b"])
def test_injections_dir_accepts_a_single_path_element_only(dog: str) -> None:
    with pytest.raises(ValueError):
        paths.injections_dir(dog)


class TestEntry:
    """[LOGIC] AC-9: 入口（``cli``）は檻の外かつ ``doctor`` 以外のときだけ移す。"""

    def _old(self, home: Path) -> None:
        _skill(_old_injections(home), "document-skills", "pptx")

    def test_ordinary_command_migrates_and_reports_on_stderr(self, home: Path) -> None:
        self._old(home)

        result = CliRunner().invoke(cli, ["plugin", "list", "--json"])

        assert result.exit_code == 0, result.output
        assert (paths.injections_dir("husky") / "document-skills").is_dir()
        assert "document-skills を移しました" in result.stderr
        again = CliRunner().invoke(cli, ["plugin", "list", "--json"])
        assert "移し" not in again.stderr, "2 回目は何も表示しない"

    @pytest.mark.parametrize(
        ("args", "env"),
        [
            (["doctor", "--help"], {}),
            (["--version"], {}),
            (["plugin", "list", "--json"], {"DOGGIES_IN_CONTAINER": "1"}),
        ],
        ids=["doctor", "version", "confined"],
    )
    def test_doctor_version_and_confined_children_do_not_migrate(
        self, home: Path, args: list[str], env: dict[str, str]
    ) -> None:
        self._old(home)

        result = CliRunner().invoke(cli, args, env=env)

        assert result.exit_code == 0, result.output
        assert (_old_injections(home) / "document-skills").is_dir()
        assert not paths.injections_dir("husky").exists()


def test_doctor_env_lists_leftovers_by_name_and_reason(home: Path) -> None:
    """``doctor env`` は旧置き場の残りを読むだけで並べる（何も移さない）。"""
    from doggies.commands import doctor_env

    _skill(_old_injections(home), "document-skills", "pptx")
    probe = store_migration.probe()

    assert probe["pending"] == [
        {
            "store": "injection",
            "name": "document-skills",
            "from": str(_old_injections(home) / "document-skills"),
            "to": str(paths.injections_dir("husky") / "document-skills"),
            "reason": "pending",
        }
    ]
    rows = doctor_env._store_migration_rows(probe)
    assert rows[0][0] == "injection document-skills" and "pending" in rows[0][1]
    assert doctor_env._store_migration_rows({"pending": []}) == [("旧置き場", "[green]残り無し[/]")]
    assert (_old_injections(home) / "document-skills").is_dir()
    json.dumps(probe)  # --json にそのまま載る
