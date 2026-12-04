"""``doggies plugin add / update / list / remove`` の CLI test（#2311）。

取得元は tmp に作る本物の git repo（ネットワークに出ない）。置き場は ``$HOME`` 基準なので、
``tests/conftest.py`` の ``isolate_home`` と同じく ``HOME`` を tmp に向けて実 HOME を汚さない。
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from doggies import paths
from doggies.cli import cli
from doggies.services import build_identity
from doggies.services.runlog import RunLog
from tests.link_fixtures import make_dir_link
from tests.plugin_fixtures import MANIFEST_PATH, plugins_root, write_manifest, write_skill
from tests.services.test_plugin_store import REAL_MANIFEST, REAL_SUGGESTIONS, V1_MANIFEST

_GIT_ID = ["-c", "user.email=plugin-test@example.com", "-c", "user.name=plugin-test"]


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    isolated = tmp_path / "home"
    isolated.mkdir()
    monkeypatch.setenv("HOME", str(isolated))
    monkeypatch.setenv("USERPROFILE", str(isolated))
    return isolated


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(["git", *_GIT_ID, *args], cwd=repo, check=True, capture_output=True, text=True)
    return proc.stdout.strip()


def _commit(repo: Path, manifest: dict, message: str) -> str:
    write_manifest(repo, manifest)
    if not (repo / "skills" / "prep").is_dir():
        write_skill(repo / "skills", "prep")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture()
def source(tmp_path: Path) -> Path:
    """plugin の取得元。import されたら印を残す package を持つ（list が import しないことの検証用）。"""
    repo = tmp_path / "source"
    package = repo / "python" / "doggies_plugin_duediligence"
    package.mkdir(parents=True)
    marker = tmp_path / "imported.marker"
    (package / "__init__.py").write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).write_text('imported')\n", encoding="utf-8"
    )
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True, capture_output=True)
    _commit(repo, REAL_MANIFEST, "init")
    return repo


def _invoke(*args: str) -> tuple[int, list[dict], list[dict]]:
    """``--json`` で実行し、``(exit, stdout の envelope, stderr の plugin_lifecycle)`` を返す。"""
    result = CliRunner().invoke(cli, ["plugin", *args, "--json"])
    stdout = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    stderr = [json.loads(line) for line in result.stderr.splitlines() if line.startswith("{")]
    return result.exit_code, stdout, stderr


def _snapshot(path: Path) -> tuple[str, list[str]]:
    files = sorted(str(p.relative_to(path)) for p in path.rglob("*") if ".git" not in p.parts)
    return _git(path, "rev-parse", "HEAD"), files


class TestAdd:
    def test_add_twice_is_idempotent(self, source: Path, home: Path) -> None:
        """[LOGIC] AC-1: 2 回目は clone せず、置き場の HEAD とファイル一覧が変わらない。"""
        code, out, err = _invoke("add", str(source))
        assert code == 0
        assert out[-1]["event"] == "plugin_added"
        assert out[-1]["payload"]["outcome"] == "installed"
        # 1 phase 1 行: list と同じ 3 段（#3282）がちょうど 1 行ずつ。取得元と選んだ revision は discover に載る。
        assert [(r["payload"]["phase"], r["payload"]["outcome"]) for r in err] == [
            ("discover", "succeeded"),
            ("manifest", "succeeded"),
            ("dependency", "succeeded"),
        ]
        assert err[0]["payload"]["requested"] == {"repo": str(source.resolve()), "ref": None}
        assert err[0]["payload"]["selected"] == _git(source, "rev-parse", "HEAD")
        placement = home / ".doggies" / "plugins" / "duediligence"
        before = _snapshot(placement)
        assert before[0] == _git(source, "rev-parse", "HEAD")
        # 2 回目の間に取得元が進んでも、置き場は上書きされない。
        _commit(source, {**REAL_MANIFEST, "version": "0.3.0"}, "bump")
        code, out, err = _invoke("add", str(source))
        assert code == 0
        assert out[-1]["payload"]["outcome"] == "already_installed"
        assert _snapshot(placement) == before
        assert [r["payload"]["detail_code"] for r in err if r["payload"]["outcome"] == "skipped"] == [
            "already_installed"
        ]
        assert sorted(p.name for p in placement.parent.iterdir()) == ["duediligence"]

    def test_add_resolves_ref_to_a_detached_sha(self, source: Path, home: Path) -> None:
        first = _git(source, "rev-parse", "HEAD")
        _git(source, "tag", "v0.1.0")
        _commit(source, {**REAL_MANIFEST, "version": "0.3.0"}, "bump")
        code, out, _ = _invoke("add", f"{source}@v0.1.0")
        assert code == 0
        placement = home / ".doggies" / "plugins" / "duediligence"
        assert (placement / ".git" / "HEAD").read_text(encoding="utf-8").strip() == first
        assert out[-1]["payload"]["plugin"]["revision"] == first

    def test_add_rejects_invalid_manifest_and_places_nothing(self, source: Path, home: Path) -> None:
        """[LOGIC] AC-2: add 時の不備は manifest_invalid とキー名で返り、置き場に何も残らない。"""
        bad = copy.deepcopy(REAL_MANIFEST)
        bad["families"][0]["cards"][0]["surprise"] = True
        _commit(source, bad, "break")
        code, out, err = _invoke("add", str(source))
        assert code == 1
        assert out[-1]["event"] == "error"
        assert out[-1]["payload"]["detail_code"] == "manifest_invalid"
        assert [e["key"] for e in out[-1]["payload"]["errors"]] == ["families.0.cards.0.surprise"]
        failed = [r for r in err if r["payload"]["outcome"] == "failed"]
        assert failed[-1]["payload"]["phase"] == "manifest"
        assert [e["key"] for e in failed[-1]["payload"]["errors"]] == ["families.0.cards.0.surprise"]
        root = home / ".doggies" / "plugins"
        assert list(root.iterdir()) == []

    def test_add_rejects_a_v1_plugin_as_a_version_mismatch(self, source: Path, home: Path) -> None:
        """[LOGIC] AC: v1 の宣言は版の不一致（api_mismatch）として置かない。"""
        _commit(source, V1_MANIFEST, "v1")
        code, out, err = _invoke("add", str(source))
        assert code == 1
        assert out[-1]["payload"]["detail_code"] == "api_mismatch"
        assert [e["key"] for e in out[-1]["payload"]["errors"]] == ["requires.plugin_api"]
        failed = [r for r in err if r["payload"]["outcome"] == "failed"]
        assert (failed[-1]["payload"]["phase"], failed[-1]["payload"]["detail_code"]) == ("manifest", "api_mismatch")
        assert list((home / ".doggies" / "plugins").iterdir()) == []

    def test_add_shows_trust_model(self, source: Path) -> None:
        """[LOGIC] AC-8・#2383 AC-1/2: 人間向けの表示にも JSON にも v2 の信頼のモデルが出る。"""
        result = CliRunner().invoke(cli, ["plugin", "add", str(source)])
        assert result.exit_code == 0
        flat = "".join(result.stdout.split())
        assert "本体はpluginのコードを読み込みません" in flat
        assert "本体と同じ権限" not in flat
        code, out, _ = _invoke("add", str(source))
        trust = out[-1]["payload"]["trust_model"]
        assert "husky の turn の中" in trust and "project を読み書き" in trust
        assert "本体と同じ権限" not in trust
        # #2441: host 道具は承認のうえ檻の外で動くので、「隔離の中でだけ動く」とは言わない。
        assert "でだけ動きます" not in trust and "承認したときだけ" in trust

    def test_help_does_not_describe_v1_in_process_import(self) -> None:
        """[LOGIC] #2383 AC-3: ``plugin --help`` の group の説明に v1 の説明（プロセスの中で動く・import）が無い。

        sub command の一覧（``list`` の「import しない」など）は今の挙動の説明なので見ない（#2375 で消す）。
        """
        result = CliRunner().invoke(cli, ["plugin", "--help"])
        assert result.exit_code == 0
        flat = "".join(result.stdout.split("Options:")[0].split())
        assert "プロセスの中で動" not in flat and "import" not in flat
        assert "huskyのturnの中" in flat

    def test_clone_failure_is_named(self, tmp_path: Path) -> None:
        code, out, err = _invoke("add", str(tmp_path / "no-such-repo.git"))
        assert code == 1
        assert out[-1]["payload"]["detail_code"] == "git_clone_failed"
        assert err[-1]["payload"]["detail_code"] == "git_clone_failed"
        assert err[-1]["payload"]["stderr"]


class TestLinkAndRemove:
    def test_link_then_remove_keeps_the_checkout(self, source: Path, home: Path) -> None:
        """[LOGIC] AC-5: --link はリンク（Windows はジャンクション。#2999）、remove はリンクだけ消し先を残す。"""
        code, out, _ = _invoke("add", "--link", str(source))
        assert code == 0
        assert out[-1]["payload"]["outcome"] == "linked"
        dest = home / ".doggies" / "plugins" / "duediligence"
        assert paths.is_link(dest) and dest.resolve() == source.resolve()
        code, out, _ = _invoke("remove", "duediligence")
        assert code == 0
        assert out[-1]["payload"]["kind"] == "link"
        assert not dest.exists() and not paths.is_link(dest)
        assert (source / MANIFEST_PATH).is_file()

    def test_remove_clone_deletes_the_placement(self, source: Path, home: Path) -> None:
        """[LOGIC] AC-5: clone の remove は置き場を消す（git の読み取り専用 object ごと）。"""
        assert _invoke("add", str(source))[0] == 0
        dest = home / ".doggies" / "plugins" / "duediligence"
        code, out, _ = _invoke("remove", "duediligence")
        assert code == 0 and out[-1]["payload"]["kind"] == "clone"
        assert not dest.exists()

    @pytest.mark.parametrize("name", ["../home", "nothing"])
    def test_remove_refuses_unsafe_or_unknown_names(self, name: str) -> None:
        code, out, _ = _invoke("remove", name)
        assert code == 1
        assert out[-1]["payload"]["detail_code"] in ("invalid_name", "not_installed")


class TestRemovePurge:
    """``plugin remove --purge``（#2381）。写しは husky の配送（``plugin_skills.deliver``）で作る。"""

    @staticmethod
    def _managed(home: Path) -> Path:
        return home / ".doggies" / "injections" / "husky" / "duediligence"

    def _add_and_deliver(self, tmp_path: Path, home: Path) -> Path:
        from doggies.services import plugin_skills
        from tests.plugin_fixtures import write_plugin_v2

        checkout = write_plugin_v2(tmp_path / "checkouts")
        assert _invoke("add", "--link", str(checkout))[0] == 0
        plugin_skills.deliver()
        assert (self._managed(home) / "skills" / "prep" / "SKILL.md").is_file()
        return checkout

    def test_purge_removes_registration_and_copy_but_keeps_link_target(self, tmp_path: Path, home: Path) -> None:
        """[LOGIC] AC-1/AC-6: 登録と写しが消え、link 先は残る。"""
        checkout = self._add_and_deliver(tmp_path, home)
        code, out, _ = _invoke("remove", "duediligence", "--purge")
        assert code == 0
        payload = out[-1]["payload"]
        assert (payload["registered"], payload["purge"], payload["kind"]) == (True, True, "link")
        assert payload["managed"]["outcome"] == "purged"
        assert payload["managed"]["pruned"] == ["prep"]
        assert not self._managed(home).exists()
        assert not (plugins_root(home) / "duediligence").exists()
        assert (checkout / MANIFEST_PATH).is_file()

    def test_plain_remove_keeps_the_copy(self, tmp_path: Path, home: Path) -> None:
        """[LOGIC] AC-5: --purge 無しは今のまま（写しは husky の次の turn で取り下げる）。"""
        self._add_and_deliver(tmp_path, home)
        code, out, _ = _invoke("remove", "duediligence")
        assert code == 0
        payload = out[-1]["payload"]
        assert (payload["registered"], payload["purge"]) == (True, False)
        assert "managed" not in payload
        assert (self._managed(home) / "skills" / "prep").is_dir()

    def test_purge_after_plain_remove_cleans_only_the_copy(self, tmp_path: Path, home: Path) -> None:
        """[LOGIC] AC-9: 登録が無く写しだけが残る状態でも --purge で片付く。--purge 無しは not_installed。"""
        self._add_and_deliver(tmp_path, home)
        assert _invoke("remove", "duediligence")[0] == 0
        code, out, _ = _invoke("remove", "duediligence")
        assert (code, out[-1]["payload"]["detail_code"]) == (1, "not_installed")
        code, out, _ = _invoke("remove", "duediligence", "--purge")
        assert code == 0
        payload = out[-1]["payload"]
        assert (payload["registered"], payload["kind"], payload["managed"]["outcome"]) == (False, None, "purged")
        assert not self._managed(home).exists()
        code, out, _ = _invoke("remove", "duediligence", "--purge")
        assert (code, out[-1]["payload"]["detail_code"]) == (1, "not_installed")

    def test_purge_of_a_plugin_never_delivered_reports_absent(self, tmp_path: Path, home: Path) -> None:
        """[LOGIC] AC-4: 写しがまだ無い plugin でも成功し、``managed.outcome`` が ``absent``。"""
        from tests.plugin_fixtures import write_plugin_v2

        assert _invoke("add", "--link", str(write_plugin_v2(tmp_path / "checkouts")))[0] == 0
        code, out, _ = _invoke("remove", "duediligence", "--purge")
        assert (code, out[-1]["payload"]["managed"]["outcome"]) == (0, "absent")

    def test_purge_removes_copies_in_every_dogs_place(self, tmp_path: Path, home: Path) -> None:
        """[LOGIC] #2502 AC-6: 各犬の ``injections/{dog}/<name>`` を消し、他の部品は残す。"""
        self._add_and_deliver(tmp_path, home)
        other = home / ".doggies" / "injections" / "shepherd" / "duediligence" / "skills" / "prep"
        other.mkdir(parents=True)
        keep = home / ".doggies" / "injections" / "husky" / "document-skills" / "skills" / "pptx"
        keep.mkdir(parents=True)

        code, out, _ = _invoke("remove", "duediligence", "--purge")

        assert code == 0
        managed = out[-1]["payload"]["managed"]
        assert managed["outcome"] == "purged"
        assert [o["outcome"] for o in managed["other_dogs"]] == ["purged"]
        assert not self._managed(home).exists()
        assert not other.parents[1].exists()
        assert keep.is_dir()

    def test_purge_finds_copies_left_only_in_another_dogs_place(self, home: Path) -> None:
        other = home / ".doggies" / "injections" / "shepherd" / "duediligence"
        (other / "skills" / "prep").mkdir(parents=True)

        code, out, _ = _invoke("remove", "duediligence", "--purge")

        payload = out[-1]["payload"]
        assert (code, payload["registered"], payload["managed"]["outcome"]) == (0, False, "purged")
        assert not other.exists()

    @pytest.mark.parametrize("name", ["../x", "../.doggies"])
    def test_purge_refuses_unsafe_names(self, name: str, home: Path) -> None:
        """[LOGIC] AC-10: ``NAME_RE`` に合わない名前は ``invalid_name`` で何も消さない。"""
        (home / ".doggies" / "injections" / "husky").mkdir(parents=True)
        code, out, _ = _invoke("remove", name, "--purge")
        assert (code, out[-1]["payload"]["detail_code"]) == (1, "invalid_name")
        assert (home / ".doggies" / "injections" / "husky").is_dir()


class TestStoreMigrationGuards:
    """#2502: 移行の途中の名前・旧版の ACL が残る置き場には触らない。"""

    def test_remove_refuses_while_the_body_is_still_in_the_old_place(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """注入物が衝突して本体を移せない状態で remove すると、旧注入物を本体と取り違えて消さない。"""
        from doggies.services import store_migration
        from tests.plugin_fixtures import write_plugin_v2

        write_plugin_v2(home / ".config" / "doggies" / "plugins", "duediligence")  # 旧置き場（#2502）
        old_injection = home / ".doggies" / "plugins" / "duediligence" / "skills" / "prep"
        old_injection.mkdir(parents=True)
        (home / ".doggies" / "injections" / "husky" / "duediligence").mkdir(parents=True)

        code, out, _ = _invoke("remove", "duediligence")

        assert (code, out[-1]["payload"]["detail_code"]) == (1, "migration_pending")
        assert old_injection.is_dir()
        assert store_migration.pending_body("duediligence")


class TestUpdate:
    def test_update_moves_to_the_default_branch_head(self, source: Path, home: Path) -> None:
        """[LOGIC] AC-6: ref 省略時は remote の既定 branch の最新 SHA へ移る。"""
        before = _git(source, "rev-parse", "HEAD")
        assert _invoke("add", str(source))[0] == 0
        after = _commit(source, {**REAL_MANIFEST, "version": "0.3.0"}, "bump")
        code, out, _ = _invoke("update", "duediligence")
        assert code == 0
        payload = out[-1]["payload"]
        assert (payload["outcome"], payload["previous_revision"], payload["plugin"]["revision"]) == (
            "updated",
            before,
            after,
        )
        assert payload["plugin"]["version"] == "0.3.0"
        code, out, _ = _invoke("update", "duediligence")
        assert out[-1]["payload"]["outcome"] == "already_at_revision"

    def test_update_to_invalid_manifest_rolls_back(self, source: Path, home: Path) -> None:
        """[LOGIC] AC-6: 移った先の宣言が不備なら元の SHA に戻す。"""
        before = _git(source, "rev-parse", "HEAD")
        assert _invoke("add", str(source))[0] == 0
        bad = copy.deepcopy(REAL_MANIFEST)
        bad["requires"]["unknown"] = 1
        _commit(source, bad, "break")
        code, out, _ = _invoke("update", "duediligence@main")
        assert code == 1
        assert out[-1]["payload"]["detail_code"] == "manifest_invalid"
        assert [e["key"] for e in out[-1]["payload"]["errors"]] == ["requires.unknown"]
        placement = home / ".doggies" / "plugins" / "duediligence"
        assert _git(placement, "rev-parse", "HEAD") == before

    def test_update_refuses_links(self, source: Path) -> None:
        assert _invoke("add", "--link", str(source))[0] == 0
        code, out, _ = _invoke("update", "duediligence", "@main")
        assert code == 1 and out[-1]["payload"]["detail_code"] == "linked_plugin"


class TestList:
    def test_distinguishes_not_installed_installed_and_invalid(self, source: Path, home: Path, tmp_path: Path) -> None:
        """[LOGIC] AC-3: 未導入 = 空配列、導入済み = installed、不備あり = invalid。import しない。"""
        code, out, _ = _invoke("list")
        assert code == 0
        assert out == [out[0]] and out[0]["event"] == "plugins_listed"
        assert (out[0]["payload"]["plugins"], out[0]["payload"]["root_exists"]) == ([], False)

        assert _invoke("add", str(source))[0] == 0
        broken = home / ".doggies" / "plugins" / "broken"
        broken.mkdir()
        write_manifest(broken, {**REAL_MANIFEST, "name": "broken", "x": 1})

        legacy = home / ".doggies" / "plugins" / "legacy"
        legacy.mkdir()
        write_manifest(legacy, {**V1_MANIFEST, "name": "legacy"})

        code, out, err = _invoke("list")
        assert code == 0
        plugins = {p["name"]: p for p in out[0]["payload"]["plugins"]}
        # 実 plugin（v2）の形は requires.doggies >=0.15 を満たすので通る。
        assert (plugins["duediligence"]["status"], plugins["duediligence"]["phase"]) == ("installed", "dependency")
        assert plugins["duediligence"]["kind"] == "clone"
        assert plugins["duediligence"]["errors"] == []
        assert plugins["duediligence"]["requires"] == REAL_MANIFEST["requires"]
        # desktop（#2374）との契約: plugin ごとの suggestions。v2 は犬を足さないので dogs は空。
        assert plugins["duediligence"]["suggestions"] == REAL_SUGGESTIONS
        assert "dogs" not in plugins["duediligence"] and "package" not in plugins["duediligence"]
        assert (plugins["broken"]["status"], plugins["broken"]["detail_code"]) == ("invalid", "manifest_invalid")
        assert "x" in [e["key"] for e in plugins["broken"]["errors"]]
        assert plugins["broken"]["suggestions"] == {}
        # host で動かす道具（#2440）。宣言が無い・installed でない plugin は {}。
        assert plugins["duediligence"]["tools"] == {} and plugins["broken"]["tools"] == {}
        # 人が desktop から道具を動かす入口（#2716 AC-1）。宣言が無い plugin はキーが空の {}。
        assert plugins["duediligence"]["actions"] == {} and plugins["broken"]["actions"] == {}
        # v1 の plugin は invalid で、理由は版の不一致。
        assert (plugins["legacy"]["status"], plugins["legacy"]["phase"], plugins["legacy"]["detail_code"]) == (
            "invalid",
            "manifest",
            "api_mismatch",
        )
        assert [e["key"] for e in plugins["legacy"]["errors"]] == ["requires.plugin_api"]
        assert plugins["legacy"]["suggestions"] == {}
        assert out[0]["payload"]["checked_phases"] == ["discover", "manifest", "dependency"]
        # --json では全 record が stderr に出る（desktop 経由なら applog に残る）。
        phases = sorted((r["payload"]["plugin"]["name"], r["payload"]["phase"], r["payload"]["outcome"]) for r in err)
        assert phases == [
            ("broken", "discover", "succeeded"),
            ("broken", "manifest", "failed"),
            ("duediligence", "dependency", "succeeded"),
            ("duediligence", "discover", "succeeded"),
            ("duediligence", "manifest", "succeeded"),
            ("legacy", "discover", "succeeded"),
            ("legacy", "manifest", "failed"),
        ]
        assert not (tmp_path / "imported.marker").exists()

    def test_list_json_carries_tools_of_installed_plugins(self, home: Path) -> None:
        """[LOGIC] AC-6: ``plugin list --json`` の各 plugin に ``tools``（名前と run）が出る（#2440）。"""
        from tests.plugin_fixtures import plugins_root, write_plugin_v2

        write_plugin_v2(plugins_root(home), "softwaredev", tools=("repo-add", "pr-create", "issue-create"))
        code, out, _ = _invoke("list")
        assert code == 0
        (plugin,) = out[0]["payload"]["plugins"]
        assert (plugin["name"], plugin["status"]) == ("softwaredev", "installed")
        assert plugin["tools"] == {
            "issue-create": {"run": "tools/issue_create.py"},
            "pr-create": {"run": "tools/pr_create.py"},
            "repo-add": {"run": "tools/repo_add.py"},
        }

    def test_list_commands_is_removed(self) -> None:
        result = CliRunner().invoke(cli, ["plugin", "list", "--commands"])
        assert result.exit_code == 2
        assert "No such option" in result.output
        assert "--commands" in result.output

    def test_human_list_shows_reason(self, home: Path) -> None:
        broken = home / ".doggies" / "plugins" / "broken"
        broken.mkdir(parents=True)
        (broken / ".doggies-plugin").mkdir()
        (broken / MANIFEST_PATH).write_text("{", encoding="utf-8")
        result = CliRunner().invoke(cli, ["plugin", "list"])
        assert result.exit_code == 0
        assert "manifest_invalid" in result.stdout
        # 人間向けの表示では failed の記録だけが stderr に出る。
        (record,) = [json.loads(line) for line in result.stderr.splitlines() if line.startswith("{")]
        assert record["payload"]["outcome"] == "failed"


class TestPortedClaudeCodeRepo:
    """Claude Code / Codex 向けの repo に宣言を 1 つ足しただけで入る（#3274）。

    ``stellar-aiz/skills`` と同じ並べ方: ``.claude-plugin/marketplace.json`` と ``skills/<family>/<skill>/``。
    """

    @staticmethod
    def _claude_code_repo(tmp_path: Path) -> Path:
        repo = tmp_path / "skills-repo"
        (repo / ".claude-plugin").mkdir(parents=True)
        marketplace = {
            "name": "stellar-skills",
            "plugins": [
                {"name": "analysis", "source": "./", "strict": False, "skills": ["./skills/analysis/get-market-share"]},
                {"name": "development", "source": "./", "strict": False, "skills": ["./skills/development/grill"]},
            ],
        }
        (repo / ".claude-plugin" / "marketplace.json").write_text(json.dumps(marketplace), encoding="utf-8")
        write_skill(repo / "skills" / "analysis", "get-market-share", "市場シェアを調べる")
        write_skill(repo / "skills" / "analysis", "get-market-transition", "市場規模の推移を調べる")
        write_skill(repo / "skills" / "development", "grill", "Issue の曖昧さを解消する")
        return repo

    @staticmethod
    def _tree(repo: Path) -> dict[str, bytes]:
        return {
            str(p.relative_to(repo)): p.read_bytes()
            for p in sorted(repo.rglob("*"))
            if p.is_file() and ".doggies-plugin" not in p.parts
        }

    def test_adding_one_declaration_installs_and_delivers_without_touching_the_repo(
        self, tmp_path: Path, home: Path
    ) -> None:
        """[LOGIC] AC-1 / AC-13 / AC-6: 宣言を 1 つ足すだけで ``-`` を含む名前の plugin が installed になり、
        宣言した family の skill がすべて配送される。skill 本文と ``.claude-plugin/`` は変わらない。
        ``remove --purge`` で写しごと消える。"""
        from doggies.services import plugin_skills

        repo = self._claude_code_repo(tmp_path)
        before = self._tree(repo)
        write_manifest(
            repo,
            {
                "name": "stellar-skills",
                "version": "1.0.0",
                "requires": {"doggies": ">=0.14", "plugin_api": 3},
                "families": [
                    {"name": "analysis", "title": "分析", "skills": "skills/analysis"},
                    {"name": "development", "skills": "skills/development"},
                ],
            },
        )
        code, out, _ = _invoke("add", "--link", str(repo))
        assert code == 0, out
        code, out, _ = _invoke("list")
        (plugin,) = out[0]["payload"]["plugins"]
        assert (plugin["name"], plugin["status"]) == ("stellar-skills", "installed")
        cards = [(f["name"], c["title"], c["prompt"]) for f in plugin["suggestions"]["husky"] for c in f["cards"]]
        assert cards == [
            ("analysis", "get-market-share", "/stellar-skills:get-market-share"),
            ("analysis", "get-market-transition", "/stellar-skills:get-market-transition"),
            ("development", "grill", "/stellar-skills:grill"),
        ]
        report = plugin_skills.deliver()
        (delivered,) = report["plugins"]
        assert delivered["names"] == [
            "stellar-skills:get-market-share",
            "stellar-skills:get-market-transition",
            "stellar-skills:grill",
        ]
        assert self._tree(repo) == before
        managed = home / ".doggies" / "injections" / "husky" / "stellar-skills"
        assert (managed / "skills" / "grill" / "SKILL.md").is_file()
        code, out, _ = _invoke("remove", "stellar-skills", "--purge")
        assert code == 0
        assert out[-1]["payload"]["managed"]["outcome"] == "purged"
        assert not managed.exists() and not (plugins_root(home) / "stellar-skills").exists()

    def test_root_plugin_json_alone_is_refused(self, tmp_path: Path, home: Path) -> None:
        """[LOGIC] AC-2: root の ``plugin.json`` だけの repo は宣言が無いとして拒否し、置き場に入らない。"""
        repo = self._claude_code_repo(tmp_path)
        (repo / "plugin.json").write_text(
            json.dumps({"name": "stellar_skills", "version": "1", "requires": {"doggies": ">=0.14", "plugin_api": 2}}),
            encoding="utf-8",
        )
        code, out, _ = _invoke("add", "--link", str(repo))
        assert code == 1
        assert out[-1]["payload"]["detail_code"] == "manifest_missing"
        assert MANIFEST_PATH in out[-1]["payload"]["errors"][0]["message"]
        assert not plugins_root(home).exists() or list(plugins_root(home).iterdir()) == []

    def test_same_skill_in_two_families_is_refused(self, tmp_path: Path, home: Path) -> None:
        """[LOGIC] AC-5: family をまたいで同じ名前の skill があれば拒否し、理由に名前が出る。置き場には何も入らない。"""
        repo = self._claude_code_repo(tmp_path)
        write_skill(repo / "skills" / "development", "get-market-share")
        write_manifest(
            repo,
            {
                "name": "stellar-skills",
                "version": "1.0.0",
                "requires": {"doggies": ">=0.14", "plugin_api": 3},
                "families": [
                    {"name": "analysis", "skills": "skills/analysis"},
                    {"name": "development", "skills": "skills/development"},
                ],
            },
        )
        code, out, _ = _invoke("add", "--link", str(repo))
        assert code == 1
        assert out[-1]["payload"]["detail_code"] == "manifest_invalid"
        assert "get-market-share" in out[-1]["payload"]["errors"][0]["message"]
        assert not plugins_root(home).exists() or list(plugins_root(home).iterdir()) == []


_TOKEN = "ghp_FAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKE0000"
_TOKEN_URL = f"https://{_TOKEN}@github.com/example/private-plugin.git"


class TestSourceRedaction:
    """取得元の URL に埋めた token を list・doctor・plugin_lifecycle・失敗の出力に出さない（#2511）。"""

    def _placed_with_token_origin(self, source: Path, home: Path) -> None:
        code, _, _ = _invoke("add", str(source))
        assert code == 0
        placement = home / ".doggies" / "plugins" / "duediligence"
        _git(placement, "remote", "set-url", "origin", _TOKEN_URL)

    def test_list_and_doctor_env_show_masked_source(self, source: Path, home: Path) -> None:
        """[LOGIC] AC-1: ``plugin list --json`` と ``doctor env`` の source は userinfo が ``***``。"""
        self._placed_with_token_origin(source, home)
        code, out, _ = _invoke("list")
        assert code == 0
        assert _TOKEN not in json.dumps(out)
        (item,) = out[-1]["payload"]["plugins"]
        assert item["source"] == "https://***@github.com/example/private-plugin.git"
        from doggies.commands import doctor_env

        section = doctor_env.collect()["plugins"]
        assert _TOKEN not in json.dumps(section)
        assert section["plugins"][0]["source"] == item["source"]

    def test_lifecycle_requested_is_masked_and_readd_is_still_already_installed(self, source: Path, home: Path) -> None:
        """[LOGIC] AC-1・AC-3: 記録の requested.repo は伏せ字。比較は生の値なので再 add は already_installed。"""
        self._placed_with_token_origin(source, home)
        code, out, err = _invoke("add", _TOKEN_URL)
        assert code == 0
        assert out[-1]["payload"]["outcome"] == "already_installed"
        assert err[0]["payload"]["requested"]["repo"] == "https://***@github.com/example/private-plugin.git"
        assert _TOKEN not in json.dumps(out) + json.dumps(err)

    def test_failed_add_leaks_nothing(self) -> None:
        """[LOGIC] AC-2: token 入りの URL で add が失敗しても、stdout・stderr に token が出ない。"""
        url = f"https://{_TOKEN}@127.0.0.1:1/no-such.git"
        result = CliRunner().invoke(cli, ["plugin", "add", url, "--json"])
        assert result.exit_code == 1
        assert _TOKEN not in result.stdout + result.stderr
        human = CliRunner().invoke(cli, ["plugin", "add", url])
        assert human.exit_code == 1
        assert _TOKEN not in human.stdout + human.stderr


class TestObservability:
    def test_doctor_env_reports_manifest_invalid_with_key(self, home: Path) -> None:
        """[LOGIC] AC-2: ``doctor env --json`` の plugins 節に detail_code とキー名が出る。"""
        broken = home / ".doggies" / "plugins" / "duediligence"
        broken.mkdir(parents=True)
        data = copy.deepcopy(REAL_MANIFEST)
        data["families"][0]["cards"][0]["colour"] = "red"
        write_manifest(broken, data)
        from doggies.commands import doctor_env

        section = doctor_env.collect()["plugins"]
        (item,) = section["plugins"]
        assert (item["status"], item["detail_code"]) == ("invalid", "manifest_invalid")
        assert [e["key"] for e in item["errors"]] == ["families.0.cards.0.colour"]

    def test_runlog_summary_build_carries_plugins(self, source: Path, tmp_path: Path) -> None:
        """[LOGIC] AC-7: 全 run の summary.json の build.plugins に同定子が載る。"""
        assert _invoke("add", str(source))[0] == 0
        build_identity.probe_build.cache_clear()
        try:
            project = tmp_path / "project"
            project.mkdir()
            with RunLog(cwd=project, dog="husky", run_kind="chat") as log:
                pass
            summary = json.loads(log.summary_path.read_text(encoding="utf-8"))
        finally:
            build_identity.probe_build.cache_clear()
        assert summary["build"]["plugins"] == [
            {
                "name": "duediligence",
                "version": "0.2.0",
                "revision": _git(source, "rev-parse", "HEAD"),
                "plugin_api": 3,
                "kind": "clone",
            }
        ]
        assert summary["build"]["plugins_error"] is None

    def test_repo_spec_parsing(self) -> None:
        from doggies.commands.plugin import parse_repo_spec

        # owner/repo と <host>/<owner>/<repo> は正規の形にする（clone が ssh → https に展開する。#2561）。
        assert parse_repo_spec("stellar-aiz/doggies-duediligence-plugin@v1") == (
            "github.com/stellar-aiz/doggies-duediligence-plugin",
            "v1",
        )
        assert parse_repo_spec("github.com/org/repo@v0.1.0") == ("github.com/org/repo", "v0.1.0")
        assert parse_repo_spec("github.com/org/repo.git") == ("github.com/org/repo", None)
        assert parse_repo_spec("git@github.com:org/repo.git") == ("git@github.com:org/repo.git", None)
        assert parse_repo_spec("git@github.com:org/repo.git@feature/x") == ("git@github.com:org/repo.git", "feature/x")
        assert parse_repo_spec("https://user@host.test/org/repo.git") == ("https://user@host.test/org/repo.git", None)
        assert parse_repo_spec("https://host.test/org/repo.git@main") == ("https://host.test/org/repo.git", "main")


class TestHostedSource:
    """``<host>/<owner>/<repo>`` を ssh → https の順に取りに行く（#2561 AC-7）。ネットワークには出ない。"""

    @pytest.fixture()
    def attempts(self, source: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
        """clone の試行を記録する。ssh を落とす指定があれば落とし、それ以外は手元の取得元から作って
        origin を試行した URL に付け替える（本物の取得元を指していたように見せる）。"""
        from doggies.services import plugin_git

        tried: list[str] = []

        def fake(url: str, dest: Path, env_extra: dict[str, str] | None) -> None:
            tried.append(url)
            if url in os.environ.get("TEST_FAIL_URLS", "").split():
                (dest / "partial").write_text("x")  # 中途半端な中身が残っても次の試行は空から始まる
                raise plugin_git.GitError(
                    "git_clone_failed", "git clone が失敗しました（exit 128）", stderr=f"denied {url}"
                )
            assert not any(dest.iterdir())
            subprocess.run(["git", "clone", "-q", str(source), str(dest)], check=True, capture_output=True)
            _git(dest, "remote", "set-url", "origin", url)

        monkeypatch.setattr(plugin_git, "_clone_one", fake)
        return tried

    def test_ssh_first(self, attempts: list[str]) -> None:
        code, out, err = _invoke("add", "github.com/org/repo")
        assert code == 0 and out[-1]["payload"]["outcome"] == "installed"
        assert attempts == ["git@github.com:org/repo.git"]
        assert err[0]["payload"]["requested"] == {
            "repo": "github.com/org/repo",
            "ref": None,
            "fetch": {"url": "git@github.com:org/repo.git", "failed": []},
        }

    def test_falls_back_to_https_and_records_why(self, attempts: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("TEST_FAIL_URLS", "git@github.com:org/repo.git")
        code, out, err = _invoke("add", "org/repo")
        assert code == 0 and out[-1]["payload"]["outcome"] == "installed"
        assert attempts == ["git@github.com:org/repo.git", "https://github.com/org/repo.git"]
        fetch = err[0]["payload"]["requested"]["fetch"]
        assert fetch["url"] == "https://github.com/org/repo.git"
        assert fetch["failed"] == [
            {
                "url": "git@github.com:org/repo.git",
                "message": "git clone が失敗しました（exit 128）",
                "stderr": "denied git@github.com:org/repo.git",
            }
        ]

    def test_both_fail_with_both_reasons(self, attempts: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("TEST_FAIL_URLS", "git@github.com:org/repo.git https://github.com/org/repo.git")
        code, out, _ = _invoke("add", "github.com/org/repo")
        assert code == 1
        payload = out[-1]["payload"]
        assert payload["detail_code"] == "git_clone_failed"
        assert "ssh でも https でも" in payload["message"]
        assert "denied git@github.com:org/repo.git" in payload["stderr"]
        assert "denied https://github.com/org/repo.git" in payload["stderr"]

    def test_readd_by_other_transport_is_already_installed(self, attempts: list[str]) -> None:
        assert _invoke("add", "github.com/org/repo")[0] == 0
        for spec in ("https://github.com/org/repo.git", "git@github.com:org/repo.git", "org/repo"):
            code, out, _ = _invoke("add", spec)
            assert (code, out[-1]["payload"]["outcome"]) == (0, "already_installed"), spec
        assert attempts == ["git@github.com:org/repo.git"]  # 2 回目以降は取得しない

    def test_explicit_url_is_tried_once_as_is(self, attempts: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("TEST_FAIL_URLS", "https://github.com/org/repo.git")
        assert _invoke("add", "https://github.com/org/repo.git")[0] == 1
        assert attempts == ["https://github.com/org/repo.git"]


_REPO_ROOT = Path(__file__).resolve().parents[2]


class TestSchema:
    """``doggies plugin schema``（#3282）: 宣言の仕様を同梱の schema から出す。"""

    def test_human_output_lists_version_api_place_and_keys(self) -> None:
        """[LOGIC] AC-1: 本体の版・plugin_api 3・置き場・families/cards/tools/actions の各キーと説明が出る。"""
        from doggies import __version__
        from doggies.services.plugin_store import schema_path

        result = CliRunner().invoke(cli, ["plugin", "schema"])
        assert result.exit_code == 0, result.output
        out = result.stdout
        assert f"doggies {__version__}" in out
        assert "plugin_api: 3" in out
        assert ".doggies-plugin/manifest.json" in out
        schema = json.loads(schema_path().read_text(encoding="utf-8"))
        for key, description in (
            ("families", schema["properties"]["families"]["description"]),
            ("families[].cards", schema["$defs"]["family"]["properties"]["cards"]["description"]),
            ("tools", schema["properties"]["tools"]["description"]),
            ("actions", schema["properties"]["actions"]["description"]),
        ):
            assert f"- {key} " in out or f"- {key}\n" in out, key
            assert description in out, key

    def test_ref_siblings_and_named_keys_are_shown(self) -> None:
        """[LOGIC] $ref と並んだ説明・pattern は参照先と両方出る。名前を自由に付ける object は ``<name>``。"""
        result = CliRunner().invoke(cli, ["plugin", "schema"])
        out = result.stdout
        assert "- families[].skills *" in out
        assert "skill の葉を並べたディレクトリ" in out and "絶対パスと .. を含むものは受け付けない" in out
        run_line = next(line for line in out.splitlines() if line.startswith("- tools.<name>.run *"))
        assert "pattern \\.py$" in run_line and "pattern ^(?!" in run_line

    def test_json_schema_equals_bundled_file(self) -> None:
        """[LOGIC] AC-2: ``--json`` の ``schema`` が同梱の ``core/schema/plugin.schema.json`` と一致する。"""
        from doggies import __version__

        code, out, _ = _invoke("schema")
        assert code == 0
        assert out[-1]["event"] == "plugin_schema"
        payload = out[-1]["payload"]
        bundled = json.loads((_REPO_ROOT / "core" / "schema" / "plugin.schema.json").read_text(encoding="utf-8"))
        assert payload["schema"] == bundled
        assert (payload["doggies_version"], payload["plugin_api"], payload["manifest_path"]) == (
            __version__,
            3,
            ".doggies-plugin/manifest.json",
        )

    def test_json_core_dir_is_the_core_this_doggies_reads(self) -> None:
        """[LOGIC] #3704 AC-1: ``--json`` の ``core_dir`` は ``assets.CORE_DIR`` の絶対パスで dogs/・skills/ を持つ。"""
        from doggies.assets import CORE_DIR

        code, out, _ = _invoke("schema")
        assert code == 0
        core_dir = out[-1]["payload"]["core_dir"]
        assert core_dir == str(CORE_DIR) and Path(core_dir).is_absolute()
        assert (Path(core_dir) / "dogs").is_dir() and (Path(core_dir) / "skills").is_dir()

    def test_core_dir_is_null_without_core(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """[LOGIC] #3704 AC-2・AC-3: core/ が無い入れ方では ``core_dir`` が null で exit 0。人向けにも出る。"""
        import doggies.assets

        monkeypatch.setattr(doggies.assets, "CORE_DIR", tmp_path / "missing" / "core")
        code, out, _ = _invoke("schema")
        assert (code, out[-1]["payload"]["core_dir"]) == (0, None)
        result = CliRunner().invoke(cli, ["plugin", "schema"])
        assert result.exit_code == 0
        assert "core: （この doggies には core/ がありません）" in result.stdout

    def test_human_output_shows_core_dir(self) -> None:
        """[LOGIC] #3704 AC-3: 人向けの表示の冒頭付近に core/ の場所が出る。"""
        from doggies.assets import CORE_DIR

        result = CliRunner().invoke(cli, ["plugin", "schema"])
        assert f"core: {CORE_DIR}" in result.stdout.splitlines()[:3]

    def test_description_change_shows_in_output(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """[LOGIC] AC-3: schema の description を書き換えると表示も変わる（説明の文章を別に持たない）。"""
        from doggies.services import plugin_store

        schema = json.loads(plugin_store.schema_path().read_text(encoding="utf-8"))
        old = schema["$defs"]["card"]["properties"]["hint"]["description"]
        schema["$defs"]["card"]["properties"]["hint"]["description"] = "書き換えたカードの説明 XYZZY"
        patched = tmp_path / "plugin.schema.json"
        patched.write_text(json.dumps(schema, ensure_ascii=False), encoding="utf-8")
        monkeypatch.setattr("doggies.commands.plugin.schema_path", lambda: patched)
        result = CliRunner().invoke(cli, ["plugin", "schema"])
        assert result.exit_code == 0
        assert "書き換えたカードの説明 XYZZY" in result.stdout
        assert old not in result.stdout


def _two_family_repo(tmp_path: Path, *, doggies: str = ">=0.14") -> Path:
    """通る checkout（family 2 つ）。宣言の ``name`` と dir 名は違う（add と同じく宣言の名前で判定される）。"""
    repo = tmp_path / "checkout-dir"
    write_skill(repo / "skills" / "analysis", "market-share", "市場シェアを調べる")
    write_skill(repo / "skills" / "analysis", "market-size", "市場規模を調べる")
    write_skill(repo / "skills" / "development", "grill", "Issue の曖昧さを解消する")
    write_manifest(
        repo,
        {
            "name": "sample-plugin",
            "version": "1.0.0",
            "requires": {"doggies": doggies, "plugin_api": 3},
            "families": [
                {"name": "analysis", "title": "分析", "skills": "skills/analysis"},
                {
                    "name": "development",
                    "skills": "skills/development",
                    "cards": [{"skill": "grill", "title": "Issue を詰める"}],
                },
            ],
        },
    )
    return repo


def _root_plugin_json_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "legacy"
    write_skill(repo / "skills", "prep")
    (repo / "plugin.json").write_text(
        json.dumps({"name": "legacy", "version": "1", "requires": {"doggies": ">=0.14", "plugin_api": 2}}),
        encoding="utf-8",
    )
    return repo


def _same_skill_repo(tmp_path: Path) -> Path:
    repo = _two_family_repo(tmp_path)
    write_skill(repo / "skills" / "development", "market-share")
    return repo


def _tree(path: Path) -> list[str]:
    return sorted(str(p.relative_to(path)) for p in path.rglob("*")) if path.exists() else []


class TestValidate:
    """``doggies plugin validate <path>``（#3282）: 導入せずに add と同じ判定で検査する。"""

    def test_valid_checkout_exits_zero_with_cards_and_skills(self, tmp_path: Path) -> None:
        """[LOGIC] AC-4: 通る checkout は exit 0 で、family ごとのカードと配送される skill の名前が出る。"""
        repo = _two_family_repo(tmp_path)
        code, out, err = _invoke("validate", str(repo))
        assert code == 0, out
        assert out[-1]["event"] == "plugin_validated"
        payload = out[-1]["payload"]
        assert payload["outcome"] == "valid"
        assert payload["checked_phases"] == ["discover", "manifest", "dependency"]
        assert payload["plugin"]["name"] == "sample-plugin"
        assert [(f["name"], f["title"], f["delivered"], f["refused"]) for f in payload["families"]] == [
            ("analysis", "分析", ["market-share", "market-size"], []),
            ("development", "development", ["grill"], []),
        ]
        # カードは family の並び 1 つに載る（list の suggestions と同じ中身）
        assert payload["plugin"]["suggestions"]["husky"] == [
            {k: f[k] for k in ("name", "title", "cards")} for f in payload["families"]
        ]
        cards = [(f["name"], c["title"], c["prompt"]) for f in payload["families"] for c in f["cards"]]
        assert cards == [
            ("analysis", "market-share", "/sample-plugin:market-share"),
            ("analysis", "market-size", "/sample-plugin:market-size"),
            ("development", "Issue を詰める", "/sample-plugin:grill"),
        ]
        assert [(r["payload"]["phase"], r["payload"]["outcome"]) for r in err] == [
            ("discover", "succeeded"),
            ("manifest", "succeeded"),
            ("dependency", "succeeded"),
        ]
        human = CliRunner().invoke(cli, ["plugin", "validate", str(repo)])
        assert human.exit_code == 0
        assert "family 分析（analysis）" in human.stdout
        assert "カード: market-share — 市場シェアを調べる  → /sample-plugin:market-share" in human.stdout
        assert "配送する skill: grill" in human.stdout

    def test_validate_writes_nothing_under_home(self, tmp_path: Path, home: Path) -> None:
        """[LOGIC] AC-5: validate の後、``~/.doggies``（plugins・injections を含む全体）に何も増えていない。"""
        repo = _two_family_repo(tmp_path)
        before = _tree(home / ".doggies")
        code, _, _ = _invoke("validate", str(repo))
        assert code == 0
        CliRunner().invoke(cli, ["plugin", "validate", str(_same_skill_repo(tmp_path / "bad"))])
        assert _tree(home / ".doggies") == before
        assert not (home / ".doggies" / "plugins").exists()
        assert not (home / ".doggies" / "injections").exists()

    def test_root_plugin_json_only_fails_with_move_hint(self, tmp_path: Path) -> None:
        """[LOGIC] AC-6: root の ``plugin.json`` だけなら exit≠0 で、宣言の置き場へ移す案内が出る。"""
        code, out, _ = _invoke("validate", str(_root_plugin_json_repo(tmp_path)))
        assert code != 0
        assert out[-1]["event"] == "error"
        assert out[-1]["payload"]["detail_code"] == "manifest_missing"
        message = out[-1]["payload"]["errors"][0]["message"]
        assert "plugin.json" in message and f"{MANIFEST_PATH} に移してください" in message
        human = CliRunner().invoke(cli, ["plugin", "validate", str(_root_plugin_json_repo(tmp_path / "h"))])
        assert human.exit_code != 0
        assert f"{MANIFEST_PATH}に移してください" in "".join(human.stdout.split())

    def test_same_skill_in_two_families_fails_with_names(self, tmp_path: Path) -> None:
        """[LOGIC] AC-7: family をまたいだ同名の skill は exit≠0 で、skill と 2 つの family の名前が出る。"""
        code, out, _ = _invoke("validate", str(_same_skill_repo(tmp_path)))
        assert code != 0
        assert out[-1]["payload"]["detail_code"] == "manifest_invalid"
        (error,) = out[-1]["payload"]["errors"]
        assert error["key"] == "families.1.skills"
        assert all(word in error["message"] for word in ("market-share", "analysis", "development"))

    def test_symlinked_skill_is_refused_not_carded(self, tmp_path: Path) -> None:
        """[LOGIC] AC-8: リンクの skill はカードに出ず、写さない skill として理由つきで出る。"""
        repo = _two_family_repo(tmp_path)
        outside = write_skill(tmp_path / "outside", "leak").parent
        make_dir_link(repo / "skills" / "analysis" / "leak", outside / "leak")
        code, out, _ = _invoke("validate", str(repo))
        assert code == 0, out
        payload = out[-1]["payload"]
        analysis = payload["families"][0]
        assert analysis["delivered"] == ["market-share", "market-size"]
        assert analysis["refused"] == [{"leaf": "leak", "reason": "symlink:skills/analysis/leak"}]
        prompts = [c["prompt"] for f in payload["families"] for c in f["cards"]]
        assert "/sample-plugin:leak" not in prompts
        human = CliRunner().invoke(cli, ["plugin", "validate", str(repo)])
        assert "写さない skill: leak（symlink:skills/analysis/leak）" in human.stdout

    @pytest.mark.parametrize(
        "make",
        [
            _two_family_repo,
            _root_plugin_json_repo,
            _same_skill_repo,
            lambda tmp: _two_family_repo(tmp, doggies=">=999"),
            lambda tmp: tmp / "no-such-dir",
        ],
        ids=["valid", "root-plugin-json", "same-skill", "doggies-too-old", "missing-path"],
    )
    def test_validate_agrees_with_add_link(self, make: Any, tmp_path: Path) -> None:
        """[LOGIC] AC-9: 同じ checkout で、validate が通ることと ``plugin add --link`` が通ることが一致する。"""
        repo = make(tmp_path)
        v_code, v_out, _ = _invoke("validate", str(repo))
        a_code, a_out, _ = _invoke("add", "--link", str(repo))
        assert (v_code == 0) == (a_code == 0)
        if v_code == 0:
            assert v_out[-1]["payload"]["plugin"]["name"] == a_out[-1]["payload"]["plugin"]["name"]
        else:
            keys = ("detail_code", "errors")
            assert {k: v_out[-1]["payload"][k] for k in keys} == {k: a_out[-1]["payload"][k] for k in keys}

    def test_failure_lifecycle_matches_add(self, tmp_path: Path) -> None:
        """[LOGIC] 失敗は add と同じ ``plugin_lifecycle`` の failed（manifest の phase）として stderr に出る。"""
        _, _, err = _invoke("validate", str(_same_skill_repo(tmp_path)))
        failed = [r for r in err if r["payload"]["outcome"] == "failed"]
        assert (failed[-1]["payload"]["phase"], failed[-1]["payload"]["detail_code"]) == (
            "manifest",
            "manifest_invalid",
        )


class TestSameJudgementAsList:
    """add・validate・list は同じ 3 段（discover → manifest → dependency）で判定する（#3282）。"""

    def test_unsatisfied_doggies_requirement_is_refused_by_validate_and_add(self, tmp_path: Path, home: Path) -> None:
        """[LOGIC] 宣言の ``requires.doggies`` を本体の版が満たさなければ、validate も add も dependency で断る
        （通した後に list で invalid になる食い違いを作らない）。置き場には何も入らない。"""
        repo = _two_family_repo(tmp_path, doggies=">=999")
        for args in (("validate", str(repo)), ("add", "--link", str(repo))):
            code, out, err = _invoke(*args)
            assert code == 1, out
            assert out[-1]["payload"]["detail_code"] == "doggies_version_mismatch"
            assert [e["key"] for e in out[-1]["payload"]["errors"]] == ["requires.doggies"]
            failed = [r["payload"] for r in err if r["payload"]["outcome"] == "failed"]
            assert [(r["phase"], r["detail_code"]) for r in failed] == [("dependency", "doggies_version_mismatch")]
        assert not (plugins_root(home) / "sample-plugin").exists()

    def test_missing_path_is_not_a_directory(self, tmp_path: Path) -> None:
        """[LOGIC] 手元のパスが無いときの語は ``not_a_directory``（``link_target_missing`` は導入済みの link の先が
        消えたときの語）。validate と add --link で同じ。"""
        for args in (("validate", str(tmp_path / "none")), ("add", "--link", str(tmp_path / "none"))):
            code, out, err = _invoke(*args)
            assert (code, out[-1]["payload"]["detail_code"]) == (1, "not_a_directory")
            assert err[-1]["payload"]["phase"] == "discover"


def test_doctor_persona_knows_plugin_schema_and_validate() -> None:
    """[LOGIC] 憲章 5: validate / schema の語彙が 共有の診断の手引きにある。"""
    from doggies.assets import DOCTOR_DIR

    doctor = (DOCTOR_DIR / "shared" / "build.md").read_text(encoding="utf-8")
    for needle in (
        "plugin add / update / list / validate / scaffold",
        "plugin_validated",
        "plugin_schema",
        "checked_phases",
        "plugin_scaffolded",
        "scaffold_target_exists",
        "scaffold_write_failed",
        "core_dir",
    ):
        assert needle in doctor, needle


def _stat_tree(path: Path) -> dict[str, tuple[bytes, int]]:
    return {str(p.relative_to(path)): (p.read_bytes(), p.stat().st_mtime_ns) for p in path.rglob("*") if p.is_file()}


class TestScaffold:
    """``doggies plugin scaffold <path>``（#3664）: 今の本体で validate を通る最小の plugin を作る。"""

    def test_new_path_passes_validate(self, tmp_path: Path) -> None:
        """[LOGIC] AC-1・AC-2: 無いパスに作ると、validate が通り、作るのは宣言と skill の 2 ファイルだけ。"""
        target = tmp_path / "my-plugin"
        code, out, _ = _invoke("scaffold", str(target))
        assert code == 0, out
        assert out[-1]["event"] == "plugin_scaffolded"
        assert out[-1]["payload"]["files"] == [MANIFEST_PATH, "skills/hello/SKILL.md"]
        assert sorted(Path(p).as_posix() for p in _tree(target)) == sorted(
            [".doggies-plugin", MANIFEST_PATH, "skills", "skills/hello", "skills/hello/SKILL.md"]
        )
        manifest = json.loads((target / MANIFEST_PATH).read_text(encoding="utf-8"))
        assert "tools" not in manifest and "actions" not in manifest
        code, out, _ = _invoke("validate", str(target))
        assert code == 0, out
        [family] = out[-1]["payload"]["families"]
        assert (len(family["cards"]), family["delivered"]) == (1, ["hello"])

    def test_manifest_follows_constants(self, tmp_path: Path) -> None:
        """[LOGIC] AC-3: 宣言の plugin_api と requires.doggies は本体の定数から取る。"""
        from doggies import __version__
        from doggies.services.plugin_store import MANIFEST_API_VERSION

        target = tmp_path / "my-plugin"
        assert _invoke("scaffold", str(target))[0] == 0
        manifest = json.loads((target / MANIFEST_PATH).read_text(encoding="utf-8"))
        assert manifest["name"] == "my-plugin"
        assert manifest["requires"] == {"doggies": f">={__version__}", "plugin_api": MANIFEST_API_VERSION}

    @pytest.mark.parametrize("existing", [MANIFEST_PATH, "skills/hello/SKILL.md"])
    def test_refuses_when_target_files_exist(self, tmp_path: Path, existing: str) -> None:
        """[LOGIC] AC-4: 宣言か skill の葉が既にあれば exit 1 で、既存のファイルは変わらず、何も増えない。"""
        target = tmp_path / "my-plugin"
        (target / existing).parent.mkdir(parents=True)
        (target / existing).write_text("mine", encoding="utf-8")
        before = (_tree(target), _stat_tree(target))
        code, out, err = _invoke("scaffold", str(target))
        assert (code, out[-1]["payload"]["detail_code"]) == (1, "scaffold_target_exists")
        assert [e["key"] for e in out[-1]["payload"]["errors"]] == [existing.removesuffix("/SKILL.md")]
        assert err[-1]["payload"]["phase"] == "discover"
        assert (_tree(target), _stat_tree(target)) == before

    def test_dot_in_git_repo_keeps_existing_files(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """[LOGIC] AC-5: git init と README だけのディレクトリで ``scaffold .`` が通り、既存は変わらない。"""
        target = tmp_path / "my-plugin"
        target.mkdir()
        subprocess.run(["git", "init", "-q", str(target)], check=True, capture_output=True)
        (target / "README.md").write_text("# mine\n", encoding="utf-8")
        before = _stat_tree(target)
        monkeypatch.chdir(target)
        code, out, _ = _invoke("scaffold", ".")
        assert code == 0, out
        assert out[-1]["payload"]["plugin"]["name"] == "my-plugin"
        after = _stat_tree(target)
        assert {k: v for k, v in after.items() if k in before} == before
        assert _invoke("validate", ".")[0] == 0

    def test_trailing_slash_names_plugin(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """[LOGIC] AC-6: 末尾に / があっても名前はディレクトリ名になる。"""
        monkeypatch.chdir(tmp_path)
        code, out, _ = _invoke("scaffold", "./my-plugin/")
        assert code == 0, out
        assert out[-1]["payload"]["plugin"]["name"] == "my-plugin"

    @pytest.mark.parametrize("dirname", ["My Plugin", "1plugin"])
    def test_invalid_name_writes_nothing(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dirname: str) -> None:
        """[LOGIC] AC-7: 末尾が名前の規則に合わなければ exit 1 で、無いパスも既存のパス（``.``）も何も作らない。"""
        code, out, _ = _invoke("scaffold", str(tmp_path / "new" / dirname))
        assert (code, out[-1]["payload"]["detail_code"]) == (1, "invalid_name")
        assert not (tmp_path / "new").exists()
        existing = tmp_path / dirname
        existing.mkdir()
        monkeypatch.chdir(existing)
        code, out, _ = _invoke("scaffold", ".")
        assert (code, out[-1]["payload"]["detail_code"]) == (1, "invalid_name")
        assert _tree(existing) == []

    def test_json_is_single_envelope(self, tmp_path: Path) -> None:
        """[LOGIC] AC-8: --json の stdout は 1 envelope。失敗は error envelope に detail_code。"""
        target = tmp_path / "my-plugin"
        code, out, _ = _invoke("scaffold", str(target))
        assert (code, [o["event"] for o in out]) == (0, ["plugin_scaffolded"])
        assert out[0]["payload"]["outcome"] == "scaffolded"
        code, out, _ = _invoke("scaffold", str(target))
        assert (code, [o["event"] for o in out]) == (1, ["error"])
        assert out[0]["payload"]["detail_code"] == "scaffold_target_exists"

    def test_file_path_is_not_a_directory(self, tmp_path: Path) -> None:
        """[LOGIC] パスがファイルなら not_a_directory で、ファイルは変わらない。"""
        target = tmp_path / "my-plugin"
        target.write_text("x", encoding="utf-8")
        code, out, _ = _invoke("scaffold", str(target))
        assert (code, out[-1]["payload"]["detail_code"]) == (1, "not_a_directory")
        assert target.read_text(encoding="utf-8") == "x"

    def test_failed_judgement_removes_only_own_files(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """[LOGIC] AC-9: 直後の判定で落ちたら作った物だけを消す。無かったパスは丸ごと、既存の .git と README は残す。"""
        from doggies.commands import plugin as plugin_cmd
        from doggies.services.plugin_store import PluginError

        def refuse(_checkout: Path) -> None:
            raise PluginError("manifest_invalid", "test", errors=[{"key": "name", "message": "test"}], phase="manifest")

        monkeypatch.setattr(plugin_cmd, "_validated", refuse)
        fresh = tmp_path / "a" / "b" / "my-plugin"
        code, out, _ = _invoke("scaffold", str(fresh))
        assert (code, out[-1]["payload"]["detail_code"]) == (1, "manifest_invalid")
        assert not (tmp_path / "a").exists()

        existing = tmp_path / "my-plugin"
        existing.mkdir()
        subprocess.run(["git", "init", "-q", str(existing)], check=True, capture_output=True)
        (existing / "README.md").write_text("# mine\n", encoding="utf-8")
        before = (_tree(existing), _stat_tree(existing))
        code, _, _ = _invoke("scaffold", str(existing))
        assert code == 1
        assert (_tree(existing), _stat_tree(existing)) == before

    def test_link_add_after_scaffold(self, tmp_path: Path) -> None:
        """[LOGIC] AC-10: 作った plugin は add --link で導入でき、list に出る。"""
        target = tmp_path / "my-plugin"
        assert _invoke("scaffold", str(target))[0] == 0
        code, out, _ = _invoke("add", "--link", str(target))
        assert code == 0, out
        code, out, _ = _invoke("list")
        assert code == 0
        assert "my-plugin" in json.dumps(out[-1]["payload"], ensure_ascii=False)

    def test_human_output_shows_next_commands(self, tmp_path: Path) -> None:
        """[LOGIC] 人間向けには作ったファイルと次に打つコマンドを出す。"""
        target = tmp_path / "my-plugin"
        result = CliRunner().invoke(cli, ["plugin", "scaffold", str(target)])
        assert result.exit_code == 0, result.output
        assert "skills/hello/SKILL.md" in result.stdout
        assert "doggies plugin validate" in result.stdout and "doggies plugin add --link" in result.stdout
