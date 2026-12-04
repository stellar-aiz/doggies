"""``plugin add --link`` の Windows のジャンクション（#2999）。

Windows では ``--link`` を常にジャンクションで作る（symlink は管理者権限か開発者モードが要る）。ジャンクションは
``is_symlink()`` が False なので、どこかの判定が取り違えると、利用者の作業フォルダ（リンク先）へ更新・削除・写しが
及ぶ。ここでは「作業フォルダの中身が 1 つも消えない・変わらない」「先の中身が檻へ写らない」ことを実ジャンクションで
固定する。Windows でしか観測できないので ``windows-ci.yml`` が回す。
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from doggies import paths
from doggies.services import plugin_git, plugin_skills, store_migration
from doggies.services.plugin_store import build_plugins, inspect_entry
from tests.commands.test_plugin_cli import _commit, _git, _invoke
from tests.plugin_fixtures import plugins_root, write_plugin_v2
from tests.services.test_plugin_store import REAL_MANIFEST

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="ジャンクションは Windows だけ（#2999）")


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    isolated = tmp_path / "home"
    isolated.mkdir()
    monkeypatch.setenv("HOME", str(isolated))
    monkeypatch.setenv("USERPROFILE", str(isolated))
    return isolated


@pytest.fixture()
def source(tmp_path: Path) -> Path:
    """``--link`` する手元の作業フォルダ（本物の git repo。branch ``main``）。"""
    repo = tmp_path / "source"
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True, capture_output=True)
    _commit(repo, REAL_MANIFEST, "init")
    return repo


def _junction(target: Path, link: Path) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":  # pyright は pythonPlatform（Darwin）で読むので、win32 の分岐で _winapi を名指す
        import _winapi

        _winapi.CreateJunction(str(target), str(link))


def _contents(path: Path) -> dict[str, bytes]:
    """``path`` 配下の全ファイルの中身（``.git`` を含む）。消えた・変わったを 1 回の比較で見る。"""
    return {p.relative_to(path).as_posix(): p.read_bytes() for p in sorted(path.rglob("*")) if p.is_file()}


def _injected(home: Path) -> Path:
    return home / ".doggies" / "injections" / "husky"


class TestLinkIsAJunction:
    def test_add_link_creates_a_junction_and_lists_it_as_link(self, source: Path, home: Path) -> None:
        """[LOGIC] AC-2/AC-5: ジャンクションで登録し、一覧・記録に ``kind: link`` / ``link_type: junction`` が残る。"""
        code, out, err = _invoke("add", "--link", str(source))
        assert code == 0
        assert out[-1]["payload"]["outcome"] == "linked"
        assert out[-1]["payload"]["plugin"]["link_type"] == "junction"
        assert {r["payload"]["plugin"]["link_type"] for r in err} == {"junction"}
        dest = plugins_root(home) / "duediligence"
        assert paths.is_link(dest) and not dest.is_symlink()
        code, out, _ = _invoke("list")
        [listed] = out[-1]["payload"]["plugins"]
        assert (listed["kind"], listed["link_type"], listed["status"]) == ("link", "junction", "installed")
        assert listed["link_target"] == str(source.resolve())

    def test_update_refuses_and_leaves_the_checkout_untouched(self, source: Path, home: Path) -> None:
        """[LOGIC] AC-2: update は ``linked_plugin`` で拒み、作業フォルダの HEAD・ブランチ・中身が変わらない。"""
        assert _invoke("add", "--link", str(source))[0] == 0
        before = (_git(source, "rev-parse", "HEAD"), _git(source, "symbolic-ref", "--short", "HEAD"), _contents(source))
        code, out, _ = _invoke("update", "duediligence")
        assert code == 1 and out[-1]["payload"]["detail_code"] == "linked_plugin"
        after = (_git(source, "rev-parse", "HEAD"), _git(source, "symbolic-ref", "--short", "HEAD"), _contents(source))
        assert after == before

    def test_remove_purge_unlinks_and_keeps_every_file_of_the_checkout(self, tmp_path: Path, home: Path) -> None:
        """[LOGIC] AC-2/AC-7: remove --purge はリンクと写しだけを消し、リンク先の中身は 1 つも消えない。"""
        checkout = write_plugin_v2(tmp_path / "checkouts")
        assert _invoke("add", "--link", str(checkout))[0] == 0
        plugin_skills.deliver()
        assert (_injected(home) / "duediligence" / "skills" / "prep" / "SKILL.md").is_file()
        before = _contents(checkout)
        code, out, _ = _invoke("remove", "duediligence", "--purge")
        assert code == 0
        assert (out[-1]["payload"]["kind"], out[-1]["payload"]["managed"]["outcome"]) == ("link", "purged")
        assert not (plugins_root(home) / "duediligence").exists()
        assert not paths.is_link(plugins_root(home) / "duediligence")
        assert _contents(checkout) == before

    def test_creation_failure_is_named_and_leaves_nothing(
        self, source: Path, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """[LOGIC] AC-5: 作れなければ ``junction_failed`` と OS のエラーを返し、置き場に何も残さない。"""
        import _winapi

        def refuse(*_args: object) -> None:
            raise OSError(5, "Access is denied")

        monkeypatch.setattr(_winapi, "CreateJunction", refuse)
        code, out, err = _invoke("add", "--link", str(source))
        assert code == 1
        assert out[-1]["payload"]["detail_code"] == "junction_failed"
        assert "Access is denied" in out[-1]["payload"]["message"]
        assert err[-1]["payload"]["detail_code"] == "junction_failed"
        assert not (plugins_root(home) / "duediligence").exists()


class TestJunctionIsNotTakenForAClone:
    def test_inspect_entry_reports_link_with_a_plain_target(self, tmp_path: Path) -> None:
        """[LOGIC] AC-3: 健全なジャンクションは ``kind == "link"``、先は ``\\\\?\\`` の無い通常のパス。"""
        checkout = write_plugin_v2(tmp_path / "checkouts")
        link = tmp_path / "plugins" / "duediligence"
        _junction(checkout, link)
        entry = inspect_entry(link)
        assert (entry.kind, entry.link_type, entry.status) == ("link", "junction", "installed")
        assert entry.link_target == str(checkout)
        plugins, _ = build_plugins(link.parent)
        assert plugins is not None and plugins[0]["kind"] == "link"

    def test_dangling_junction_is_a_link_with_its_target_missing(self, tmp_path: Path) -> None:
        """[LOGIC] AC-3: 先の消えたジャンクションも link。``link_target_missing`` で invalid になる。"""
        gone = tmp_path / "gone"
        gone.mkdir()
        link = tmp_path / "plugins" / "duediligence"
        _junction(gone, link)
        gone.rmdir()
        entry = inspect_entry(link)
        assert (entry.kind, entry.detail_code, entry.status) == ("link", "link_target_missing", "invalid")


class TestDanglingJunction:
    def test_migration_does_not_move_it_and_remove_unlinks_it(self, tmp_path: Path, home: Path) -> None:
        """[LOGIC] AC-6: 先の消えたジャンクションは本体。移行で注入物の置き場へ移さず、remove で外せる。"""
        gone = tmp_path / "gone"
        gone.mkdir()
        link = plugins_root(home) / "duediligence"
        _junction(gone, link)
        gone.rmdir()
        records = store_migration.migrate(home)
        assert [r for r in records if r["name"] == "duediligence"] == []
        assert paths.is_link(link)
        assert not (_injected(home) / "duediligence").exists()
        assert not paths.is_link(_injected(home) / "duediligence")
        code, out, _ = _invoke("remove", "duediligence")
        assert code == 0 and out[-1]["payload"]["kind"] == "link"
        assert not paths.is_link(link)


class TestDeletionNeverFollowsAJunction:
    def test_remove_checkout_refuses_a_junction(self, tmp_path: Path) -> None:
        """[LOGIC] AC-7: 作業ツリーを消す関数はジャンクションを拒み、先の中身を 1 つも消さない。"""
        checkout = write_plugin_v2(tmp_path / "checkouts")
        link = tmp_path / "plugins" / "duediligence"
        _junction(checkout, link)
        before = _contents(checkout)
        with pytest.raises(OSError):
            plugin_git.remove_checkout(link)
        assert paths.is_link(link)
        assert _contents(checkout) == before

    def test_purge_through_a_junction_keeps_doggies_managed_leaves_of_the_target(
        self, tmp_path: Path, home: Path
    ) -> None:
        """[LOGIC] AC-7: 写しの置き場の ``<name>`` / ``skills`` がジャンクションでも、先の管理下の葉を取り下げない。

        先に doggies の管理の印（manifest）がある最悪の場合を作る（旧版の移行で動いたジャンクションの想定）。
        """
        from doggies.assets import sync_skill_leaves

        outside = tmp_path / "outside"
        source_skills = write_plugin_v2(tmp_path / "src", leaves=("keep",)) / "skills"
        sync_skill_leaves(outside / "skills", {"keep": source_skills / "keep"}, keep=(), source_root=source_skills)
        before = _contents(outside)
        assert "keep/SKILL.md" in {k.removeprefix("skills/") for k in before}

        _junction(outside, _injected(home) / "duediligence")
        record = plugin_skills.purge("duediligence")
        assert (record["outcome"], record.get("unlinked")) == ("purged", True)
        assert _contents(outside) == before

        (_injected(home) / "linked").mkdir()
        _junction(outside / "skills", _injected(home) / "linked" / "skills")
        record = plugin_skills.purge("linked")
        assert (record["outcome"], record["deleted_unmanaged"]) == ("purged", ["skills"])
        assert _contents(outside) == before


class TestDeliveryRefusesJunctions:
    @pytest.mark.parametrize(
        ("where", "reason"),
        [("leaf", "symlink:skills/leak"), ("inside_leaf", "symlink:inner"), ("skills_root", "symlink:skills")],
    )
    def test_target_contents_never_reach_the_injected_place(
        self, tmp_path: Path, home: Path, where: str, reason: str
    ) -> None:
        """[LOGIC] AC-8: ``--link`` した作業フォルダの中のジャンクションは写さず、先の中身が檻の置き場に現れない。"""
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "SKILL.md").write_text("---\nname: leak\n---\nSECRET-2999\n", encoding="utf-8")
        checkout = write_plugin_v2(tmp_path / "checkouts", leaves=() if where == "skills_root" else ("prep",))
        if where == "leaf":
            _junction(outside, checkout / "skills" / "leak")
        elif where == "inside_leaf":
            (checkout / "skills" / "leak").mkdir()
            (checkout / "skills" / "leak" / "SKILL.md").write_text("---\nname: leak\n---\n", encoding="utf-8")
            _junction(outside, checkout / "skills" / "leak" / "inner")
        else:
            elsewhere = tmp_path / "elsewhere" / "skills" / "leak"
            elsewhere.mkdir(parents=True)
            shutil.copy(outside / "SKILL.md", elsewhere / "SKILL.md")
            _junction(elsewhere.parent, checkout / "skills")
        assert _invoke("add", "--link", str(checkout))[0] == 0

        report = plugin_skills.deliver()
        entry = next(p for p in report["plugins"] if p["name"] == "duediligence")
        assert {"leaf": "leak", "reason": reason} in entry["refused"]
        assert "duediligence:leak" not in entry["names"]
        injected = _injected(home)
        leaked = [p for p in injected.rglob("*") if p.is_file() and b"SECRET-2999" in p.read_bytes()]
        assert leaked == []
