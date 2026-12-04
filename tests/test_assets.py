"""Tests for assets.py — user-scope skill install and project-scope sweep."""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from doggies import assets
from doggies import paths
from doggies.assets import (
    DOGS_DIR,
    _install_skills,
    dog_md_paths,
    effective_project_type,
    install_user_skills,
    skills_root_subdir,
    sweep_project_skills,
    user_skills_root,
)
from doggies.models.settings import ProjectScope, ProjectType
from doggies.services import confinement
from doggies.services.confinement import CONFINEMENT_ENV, IN_CONTAINER_ENV

from tests.link_fixtures import make_dir_link


class TestInstallSkills:
    def test_flattens_shepherd_skills(self, tmp_path):
        skills_dir = tmp_path / "skills"
        _install_skills(skills_dir, "shepherd-pre-meeting", "strategy")
        # shepherd のネスト構造 (pre-meeting/load-context, post-meeting/meeting-minutes)
        # が第一階層にフラット化されて配置されていること
        assert (skills_dir / "load-context" / "SKILL.md").is_file()
        assert (skills_dir / "meeting-minutes" / "SKILL.md").is_file()
        # ネストしたままの配置は残らないこと
        assert not (skills_dir / "shepherd-pre-meeting").exists()
        assert not (skills_dir / "strategy").exists()

    def test_overwrites_existing_owned_leaf(self, tmp_path):
        """同名 owned leaf は上書きされる (stale 内容を残さない)。"""
        skills_dir = tmp_path / "skills"
        # owned leaf 名と同じディレクトリを stale 内容で先置き
        stale_leaf = skills_dir / "load-context"
        stale_leaf.mkdir(parents=True)
        (stale_leaf / "STALE.txt").write_text("stale")
        _install_skills(skills_dir, "shepherd-pre-meeting", "strategy")
        # stale 内容は消え、SKILL.md が入る
        assert not (stale_leaf / "STALE.txt").exists()
        assert (stale_leaf / "SKILL.md").is_file()

    def test_install_preserves_user_owned_sibling(self, tmp_path):
        """skills/ 直下にユーザーが置いた sibling leaf は保全される。"""
        skills_dir = tmp_path / "skills"
        (skills_dir / "user-curated").mkdir(parents=True)
        (skills_dir / "user-curated" / "SKILL.md").write_text("user content")
        _install_skills(skills_dir, "shepherd-pre-meeting", "strategy")
        # ユーザー所有 leaf が残る
        assert (skills_dir / "user-curated" / "SKILL.md").read_text() == "user content"
        # owned leaf も install されている
        assert (skills_dir / "load-context" / "SKILL.md").is_file()

    def test_unknown_agent_creates_empty_skills(self, tmp_path):
        skills_dir = tmp_path / "skills"
        _install_skills(skills_dir, "nonexistent_agent", "strategy")
        assert skills_dir.is_dir()

    def test_unknown_project_type_falls_back_to_basic(self, tmp_path):
        """``skills/{agent}/{project_type}/`` が存在しない project_type を渡しても、
        basic 層は常に install される (software_dev 等のプロジェクトでも husky の
        運用機構 skill が降ってくる、というのが basic 層導入の肝)。"""
        skills_dir = tmp_path / "skills"
        _install_skills(skills_dir, "husky-chat", "software_dev")
        # basic 層の代表 skill が降ってくる
        assert (skills_dir / "data-to-chart" / "SKILL.md").is_file()
        assert (skills_dir / "consulting-slides" / "SKILL.md").is_file()

    def test_strategy_husky_injects_husky_skills(self, tmp_path):
        """project_type=strategy で husky の skill が flatten 配置されること。
        現状 husky/strategy/ 層は空のため basic 層がそのまま降る。"""
        skills_dir = tmp_path / "skills"
        _install_skills(skills_dir, "husky-chat", "strategy")
        assert (skills_dir / "data-to-chart" / "SKILL.md").is_file()
        assert (skills_dir / "consulting-slides" / "SKILL.md").is_file()

    def test_husky_chat_injects_analysis_skills(self, tmp_path):
        """#1003 AC-1: 継続対話で使う分析系スキルが basic 層から install されること（#2652・#3371 で各 2 つ削除）。"""
        skills_dir = tmp_path / "skills"
        _install_skills(skills_dir, "husky-chat", "strategy")
        for name in (
            "bpmn-flow-chart",
            "business-structuring",
            "consulting-slides",
            "data-to-chart",
            "project-knowledge",
        ):
            assert (skills_dir / name / "SKILL.md").is_file(), f"missing skill: {name}"

    # 廃止して配らなくなった skill。#3213 で data-list、#3371 で consulting-slides に寄せた 2 つ、
    # #8 でプラグインへ移した as-is-flow と、それと一緒に廃止した as-is-system-map。
    _RETIRED = ("data-list", "ppt-comment-review", "storyline", "as-is-flow", "as-is-system-map")

    @pytest.mark.parametrize("name", _RETIRED)
    def test_retired_skill_is_not_distributed(self, tmp_path, name):
        """#3213 AC-5・#3371 AC-1: 廃止した skill は新規セットアップでも配らない。"""
        skills_dir = tmp_path / "skills"
        _install_skills(skills_dir, "husky-chat", "strategy")
        assert name not in assets._distributable_leaf_names()
        assert name not in assets.declared_skill_names("husky-chat")
        assert not (skills_dir / name).exists()
        assert (skills_dir / "consulting-slides" / "SKILL.md").is_file()

    @pytest.mark.parametrize("name", _RETIRED)
    def test_prunes_pristine_retired_skill_left_by_older_version(self, tmp_path, name):
        """#3213 AC-6・#3371 AC-1: 前の版が配った手つかずの廃止 skill は、入れ直すと消える（本物の core で）。"""
        skills_dir = tmp_path / "skills"
        stale = skills_dir / name
        stale.mkdir(parents=True)
        (stale / "SKILL.md").write_text(f"---\nname: {name}\n---\n", encoding="utf-8")
        manifest_path = skills_dir / ".doggies" / "manifest.json"
        manifest_path.parent.mkdir(parents=True)
        manifest_path.write_text(json.dumps({name: assets._hash_leaf(stale)}), encoding="utf-8")
        _install_skills(skills_dir, "husky-chat", "strategy")
        assert not stale.exists()
        assert name not in json.loads(manifest_path.read_text(encoding="utf-8"))
        assert (skills_dir / "consulting-slides" / "SKILL.md").is_file()

    def test_raises_on_cross_subdir_collision(self, tmp_path, monkeypatch):
        # 同名 leaf が複数 agent から (= cross-subdir) 現れるダミー skills ツリーを
        # 用意し、_install_skills の RuntimeError 検出を検証する。
        # basic ↔ project_type 間の同名衝突は override されるため別テスト参照。
        fake_skills = tmp_path / "core_skills"
        (fake_skills / "agentA" / "basic" / "dup").mkdir(parents=True)
        (fake_skills / "agentA" / "basic" / "dup" / "SKILL.md").write_text("a")
        (fake_skills / "agentB" / "basic" / "dup").mkdir(parents=True)
        (fake_skills / "agentB" / "basic" / "dup" / "SKILL.md").write_text("b")

        monkeypatch.setattr(assets, "SKILLS_DIR", fake_skills)
        monkeypatch.setattr(assets, "AGENT_SKILL_DIRS", {"dummy": ["agentA", "agentB"]})

        with pytest.raises(RuntimeError, match="Skill name collision"):
            _install_skills(tmp_path / "skills", "dummy", "strategy")

    def test_project_type_overrides_basic(self, tmp_path, monkeypatch):
        """basic と project_type の両層に同名 SKILL がある場合、project_type 側が
        採用される (specialization の許容)。"""
        fake_skills = tmp_path / "core_skills"
        (fake_skills / "husky" / "basic" / "foo").mkdir(parents=True)
        (fake_skills / "husky" / "basic" / "foo" / "SKILL.md").write_text("basic version")
        (fake_skills / "husky" / "strategy" / "foo").mkdir(parents=True)
        (fake_skills / "husky" / "strategy" / "foo" / "SKILL.md").write_text("strategy version")

        monkeypatch.setattr(assets, "SKILLS_DIR", fake_skills)
        monkeypatch.setattr(assets, "AGENT_SKILL_DIRS", {"husky-chat": ["husky"]})

        skills_dir = tmp_path / "skills"
        _install_skills(skills_dir, "husky-chat", "strategy")
        # strategy 側の foo が採用されている (basic を override)
        assert (skills_dir / "foo" / "SKILL.md").read_text() == "strategy version"

    def test_basic_fallback_when_project_type_dir_absent(self, tmp_path, monkeypatch):
        """basic のみ存在し project_type 層が無い場合、basic が採用される
        (software_dev のような未整備 project_type でも basic は降る)。"""
        fake_skills = tmp_path / "core_skills"
        (fake_skills / "husky" / "basic" / "foo").mkdir(parents=True)
        (fake_skills / "husky" / "basic" / "foo" / "SKILL.md").write_text("basic only")

        monkeypatch.setattr(assets, "SKILLS_DIR", fake_skills)
        monkeypatch.setattr(assets, "AGENT_SKILL_DIRS", {"husky-chat": ["husky"]})

        skills_dir = tmp_path / "skills"
        _install_skills(skills_dir, "husky-chat", "software_dev")
        assert (skills_dir / "foo" / "SKILL.md").read_text() == "basic only"


class TestInstallManifest:
    """content-hash manifest による冪等 install / refresh (#757 AC-3)。"""

    def _fake_tree(self, tmp_path, monkeypatch, content):
        fake_skills = tmp_path / "core_skills"
        leaf = fake_skills / "husky" / "basic" / "foo"
        leaf.mkdir(parents=True)
        (leaf / "SKILL.md").write_text(content)
        monkeypatch.setattr(assets, "SKILLS_DIR", fake_skills)
        monkeypatch.setattr(assets, "AGENT_SKILL_DIRS", {"husky-chat": ["husky"]})
        return leaf / "SKILL.md"

    def test_writes_manifest(self, tmp_path, monkeypatch):
        self._fake_tree(tmp_path, monkeypatch, "v1")
        skills_dir = tmp_path / "skills"
        _install_skills(skills_dir, "husky-chat", "strategy")
        manifest = skills_dir / ".doggies" / "manifest.json"
        assert manifest.is_file()
        assert "foo" in manifest.read_text()

    def test_second_install_is_noop(self, tmp_path, monkeypatch):
        """hash 一致時は leaf を再コピーしない (churn ゼロ)。"""
        self._fake_tree(tmp_path, monkeypatch, "v1")
        skills_dir = tmp_path / "skills"
        _install_skills(skills_dir, "husky-chat", "strategy")
        # 再コピーされたら消える sentinel を installed leaf に置く
        sentinel = skills_dir / "foo" / "SENTINEL"
        sentinel.write_text("x")
        _install_skills(skills_dir, "husky-chat", "strategy")
        assert sentinel.exists(), "hash 一致なのに再コピーされた (no-op になっていない)"

    def test_changed_source_refreshes(self, tmp_path, monkeypatch):
        """source の中身が変われば hash 差で refresh される (= update 経路)。"""
        src = self._fake_tree(tmp_path, monkeypatch, "v1")
        skills_dir = tmp_path / "skills"
        _install_skills(skills_dir, "husky-chat", "strategy")
        assert (skills_dir / "foo" / "SKILL.md").read_text() == "v1"
        # source を更新 → 再 install で refresh される
        src.write_text("v2")
        sentinel = skills_dir / "foo" / "SENTINEL"
        sentinel.write_text("x")
        _install_skills(skills_dir, "husky-chat", "strategy")
        assert (skills_dir / "foo" / "SKILL.md").read_text() == "v2"
        assert not sentinel.exists(), "refresh 時は atomic 差し替えで旧内容が消える"

    def test_corrupt_manifest_recovers(self, tmp_path, monkeypatch):
        """manifest が壊れていても落ちず、全 leaf を install し直す。"""
        self._fake_tree(tmp_path, monkeypatch, "v1")
        skills_dir = tmp_path / "skills"
        (skills_dir / ".doggies").mkdir(parents=True)
        (skills_dir / ".doggies" / "manifest.json").write_text("{not json")
        _install_skills(skills_dir, "husky-chat", "strategy")
        assert (skills_dir / "foo" / "SKILL.md").read_text() == "v1"


class TestPruneOrphanSkills:
    """core から消えた doggies 所有 leaf を user scope から取り下げる (#1479)。"""

    def _fake_core(self, tmp_path, monkeypatch, layout):
        """``{subdir: [leaf, ...]}`` の core/skills を組み、AGENT_SKILL_DIRS を差し替える。"""
        fake_skills = tmp_path / "core_skills"
        for subdir, leaves in layout.items():
            for leaf_name in leaves:
                leaf = fake_skills / subdir / "basic" / leaf_name
                leaf.mkdir(parents=True)
                (leaf / "SKILL.md").write_text(leaf_name)
        monkeypatch.setattr(assets, "SKILLS_DIR", fake_skills)
        monkeypatch.setattr(assets, "AGENT_SKILL_DIRS", {f"{s}-chat": [s] for s in layout})
        return fake_skills

    def test_removes_orphan_pristine_leaf(self, tmp_path, monkeypatch):
        """core から消えた leaf は実体も manifest エントリも消える。"""
        core = self._fake_core(tmp_path, monkeypatch, {"husky": ["foo", "stale-pptx"]})
        skills_dir = tmp_path / "skills"
        _install_skills(skills_dir, "husky-chat", "strategy")
        assert (skills_dir / "stale-pptx" / "SKILL.md").is_file()

        shutil.rmtree(core / "husky" / "basic" / "stale-pptx")
        _install_skills(skills_dir, "husky-chat", "strategy")
        assert not (skills_dir / "stale-pptx").exists()
        assert "stale-pptx" not in json.loads((skills_dir / ".doggies" / "manifest.json").read_text())
        assert (skills_dir / "foo" / "SKILL.md").is_file(), "現行 leaf を巻き添えにしてはならない"

    def test_keeps_other_dogs_leaf(self, tmp_path, monkeypatch):
        """manifest は犬をまたいで共有される。起動した犬以外の leaf を消さない。"""
        self._fake_core(tmp_path, monkeypatch, {"husky": ["foo"], "doberman": ["bar"]})
        skills_dir = tmp_path / "skills"
        _install_skills(skills_dir, "doberman-chat", "strategy")
        _install_skills(skills_dir, "husky-chat", "strategy")
        assert (skills_dir / "bar" / "SKILL.md").is_file()
        assert "bar" in json.loads((skills_dir / ".doggies" / "manifest.json").read_text())

    def test_ignores_leaf_absent_from_manifest(self, tmp_path, monkeypatch):
        """manifest 外 (ユーザーが自分で置いた leaf) は削除も追記もしない。"""
        self._fake_core(tmp_path, monkeypatch, {"husky": ["foo"]})
        skills_dir = tmp_path / "skills"
        mine = skills_dir / "mine"
        mine.mkdir(parents=True)
        (mine / "SKILL.md").write_text("user owned")
        _install_skills(skills_dir, "husky-chat", "strategy")
        assert (mine / "SKILL.md").read_text() == "user owned"
        assert "mine" not in json.loads((skills_dir / ".doggies" / "manifest.json").read_text())

    def test_disowns_user_modified_orphan(self, tmp_path, monkeypatch):
        """孤児をユーザーが書き換えていれば実体は残し manifest からだけ外す。"""
        core = self._fake_core(tmp_path, monkeypatch, {"husky": ["foo", "stale-pptx"]})
        skills_dir = tmp_path / "skills"
        _install_skills(skills_dir, "husky-chat", "strategy")

        (skills_dir / "stale-pptx" / "SKILL.md").write_text("手で直した版")
        shutil.rmtree(core / "husky" / "basic" / "stale-pptx")
        _install_skills(skills_dir, "husky-chat", "strategy")
        assert (skills_dir / "stale-pptx" / "SKILL.md").read_text() == "手で直した版"
        assert "stale-pptx" not in json.loads((skills_dir / ".doggies" / "manifest.json").read_text())

    def test_noop_when_nothing_orphaned(self, tmp_path, monkeypatch):
        """孤児が無ければ manifest を書き直さない (churn ゼロを維持)。"""
        self._fake_core(tmp_path, monkeypatch, {"husky": ["foo"]})
        skills_dir = tmp_path / "skills"
        _install_skills(skills_dir, "husky-chat", "strategy")
        manifest_path = skills_dir / ".doggies" / "manifest.json"
        before = manifest_path.stat().st_mtime_ns
        _install_skills(skills_dir, "husky-chat", "strategy")
        assert manifest_path.stat().st_mtime_ns == before

    def test_skips_prune_when_core_unresolvable(self, tmp_path, monkeypatch):
        """core/skills を解決できないときは prune ごと skip する (全削除の安全ヒューズ)。"""
        self._fake_core(tmp_path, monkeypatch, {"husky": ["foo"]})
        skills_dir = tmp_path / "skills"
        _install_skills(skills_dir, "husky-chat", "strategy")

        monkeypatch.setattr(assets, "SKILLS_DIR", tmp_path / "does-not-exist")
        _install_skills(skills_dir, "husky-chat", "strategy")
        assert (skills_dir / "foo" / "SKILL.md").is_file()
        assert "foo" in json.loads((skills_dir / ".doggies" / "manifest.json").read_text())

    def test_logs_on_removal(self, tmp_path, monkeypatch, caplog):
        """AC-1: 手つかずの孤児 leaf が削除されたとき、leaf 名を含む log レコードが 1 件出る。"""
        core = self._fake_core(tmp_path, monkeypatch, {"husky": ["foo", "stale-pptx"]})
        skills_dir = tmp_path / "skills"
        _install_skills(skills_dir, "husky-chat", "strategy")

        shutil.rmtree(core / "husky" / "basic" / "stale-pptx")
        with caplog.at_level("INFO", logger="doggies.assets"):
            _install_skills(skills_dir, "husky-chat", "strategy")
        records = [r for r in caplog.records if "stale-pptx" in r.message]
        assert len(records) == 1
        assert "削除" in records[0].message

    def test_logs_on_disown(self, tmp_path, monkeypatch, caplog):
        """AC-2: ユーザー書き換え済みの孤児が disown されたとき、削除と区別できる log が出る。"""
        core = self._fake_core(tmp_path, monkeypatch, {"husky": ["foo", "stale-pptx"]})
        skills_dir = tmp_path / "skills"
        _install_skills(skills_dir, "husky-chat", "strategy")

        (skills_dir / "stale-pptx" / "SKILL.md").write_text("手で直した版")
        shutil.rmtree(core / "husky" / "basic" / "stale-pptx")
        with caplog.at_level("INFO", logger="doggies.assets"):
            _install_skills(skills_dir, "husky-chat", "strategy")
        records = [r for r in caplog.records if "stale-pptx" in r.message]
        assert len(records) == 1
        assert "削除" not in records[0].message
        assert "実体は保持" in records[0].message

    def test_logs_warning_when_core_unresolvable(self, tmp_path, monkeypatch, caplog):
        """AC-3: 分母 (core/skills/) が空で prune を skip したとき、warning レベルの log が出る。"""
        self._fake_core(tmp_path, monkeypatch, {"husky": ["foo"]})
        skills_dir = tmp_path / "skills"
        _install_skills(skills_dir, "husky-chat", "strategy")

        monkeypatch.setattr(assets, "SKILLS_DIR", tmp_path / "does-not-exist")
        with caplog.at_level("INFO", logger="doggies.assets"):
            _install_skills(skills_dir, "husky-chat", "strategy")
        warnings = [r for r in caplog.records if r.levelname == "WARNING"]
        assert len(warnings) == 1
        assert "skip" in warnings[0].message

    def test_no_log_when_nothing_orphaned(self, tmp_path, monkeypatch, caplog):
        """AC-4: prune 対象が無い通常起動では log が出ない (毎回の起動でノイズを出さない)。"""
        self._fake_core(tmp_path, monkeypatch, {"husky": ["foo"]})
        skills_dir = tmp_path / "skills"
        _install_skills(skills_dir, "husky-chat", "strategy")

        with caplog.at_level("INFO", logger="doggies.assets"):
            _install_skills(skills_dir, "husky-chat", "strategy")
        assert caplog.records == []


class TestUserSkillsRoot:
    def test_claude_backend_uses_home_dot_claude(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        assert user_skills_root("claude") == tmp_path / ".claude"

    def test_codex_backend_uses_home_dot_agents(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        assert user_skills_root("codex") == tmp_path / ".agents"


class TestInstallUserSkills:
    def test_installs_to_user_home(self, tmp_path, monkeypatch):
        """install_user_skills は ``~/.claude/skills/`` 配下へ flatten install する。"""
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        install_user_skills("shepherd-pre-meeting", "strategy")
        assert (tmp_path / ".claude" / "skills" / "load-context" / "SKILL.md").is_file()

    def test_installs_to_codex_home_for_codex_backend(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        install_user_skills("shepherd-pre-meeting", "strategy", backend_name="codex")
        assert (tmp_path / ".agents" / "skills" / "load-context" / "SKILL.md").is_file()

    def test_does_not_write_schema(self, tmp_path, monkeypatch):
        """user scope へ install しても schema/ は生成されない (#751)。"""
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        install_user_skills("shepherd-pre-meeting", "strategy")
        assert not (tmp_path / ".claude" / "schema").exists()

    def test_prunes_orphan_and_leaves_manifest_clean(self, tmp_path, monkeypatch):
        """[AC-7] orphan がある状態で host が install すると prune が走り manifest が clean になる (#1481)。"""
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        monkeypatch.delenv(IN_CONTAINER_ENV, raising=False)
        skills_dir = tmp_path / ".claude" / "skills"
        orphan = skills_dir / "pug-tidy"  # core/skills/ に実在しない leaf（#1559 で撤去された想定）
        orphan.mkdir(parents=True)
        (orphan / "SKILL.md").write_text("stale")
        manifest_path = skills_dir / ".doggies" / "manifest.json"
        manifest_path.parent.mkdir(parents=True)
        manifest_path.write_text(json.dumps({"pug-tidy": assets._hash_leaf(orphan)}))

        install_user_skills("shepherd-pre-meeting", "strategy")

        assert not orphan.exists()  # 手つかず（hash 一致）の孤児は実体ごと削除される
        assert "pug-tidy" not in json.loads(manifest_path.read_text())
        assert (skills_dir / "load-context" / "SKILL.md").is_file()  # 通常の install は従来どおり

    def test_permission_error_propagates_on_host(self, tmp_path, monkeypatch):
        """[AC-5] host 経路で user scope へ書けないなら PermissionError は握り潰さず伝播する (#1565 意思決定 2)。

        guard で構造的に塞ぐので発生しないはずだが、握って warning に落とすと「install できていない
        のに動く」silent failure（#1518 と同型）を再生産するため、fail-fast を固定する。
        """
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        monkeypatch.delenv(IN_CONTAINER_ENV, raising=False)

        def _deny(*_args, **_kwargs):
            raise PermissionError(1, "Operation not permitted")

        monkeypatch.setattr(assets, "_write_manifest", _deny)
        with pytest.raises(PermissionError):
            install_user_skills("shepherd-pre-meeting", "strategy")


class TestInstallUserSkillsInConfinedProcess:
    """**自分の user scope を持たない** confined プロセスでは user scope へ一切書かない（#1565）。

    guard は **callee 側**（``assets.install_user_skills``）にあり、呼び出し元ごとの分岐に依存
    しない。よって本クラスは ``commands/`` を一切通さず ``install_user_skills`` を直接叩く
    （= 将来 confined 化される犬が増えても同じ guard が効くことの表明。AC-4）。

    enforcement は各テストで ``DOGGIES_CONFINEMENT`` に固定する。判定は enforcement の宣言
    （``Enforcement.child_owns_user_scope``）に依るので、固定しないと**実行 OS で結果が変わる**。
    """

    def _snapshot(self, root):
        """``root`` 配下の全ファイル（相対パスと中身）のスナップショット。"""
        if not root.exists():
            return {}
        return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}

    def _confined(self, monkeypatch, tmp_path, enforcement: str):
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        monkeypatch.setenv(IN_CONTAINER_ENV, "1")
        monkeypatch.setenv(CONFINEMENT_ENV, enforcement)

    @pytest.mark.parametrize("enforcement", ["seatbelt", "bwrap"])
    def test_confined_install_writes_nothing_to_user_scope(self, tmp_path, monkeypatch, enforcement):
        """[AC-3][AC-4] 子が user scope を持たない enforcement では、orphan を抱えていても
        user scope が 1 バイトも変わらない。"""
        self._confined(monkeypatch, tmp_path, enforcement)
        skills_dir = tmp_path / ".claude" / "skills"
        manifest_path = skills_dir / ".doggies" / "manifest.json"
        manifest_path.parent.mkdir(parents=True)
        # orphan 入り manifest = 本番で EPERM を引いた状態（#1532 / #1559 の skill 削除後）。
        manifest_path.write_text(json.dumps({"pug-tidy": "deadbeef"}))
        before = self._snapshot(tmp_path / ".claude")

        install_user_skills("shepherd-pre-meeting", "strategy")

        assert self._snapshot(tmp_path / ".claude") == before

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX の mode ビットに依存する")
    @pytest.mark.skipif(getattr(os, "geteuid", lambda: 1)() == 0, reason="root は権限チェックを素通りする")
    def test_confined_install_tolerates_read_only_skills_dir(self, tmp_path, monkeypatch):
        """[AC-3] 実際に書き込めない skills dir があっても例外を出さない（本番の EPERM 相当）。"""
        self._confined(monkeypatch, tmp_path, "seatbelt")
        skills_dir = tmp_path / ".claude" / "skills"
        skills_dir.mkdir(parents=True)
        skills_dir.chmod(0o500)  # r-x------: 直下への作成が EPERM になる
        try:
            install_user_skills("shepherd-pre-meeting", "strategy")
        finally:
            skills_dir.chmod(0o700)

    def test_confined_child_that_owns_user_scope_still_installs(self, tmp_path, monkeypatch):
        """[AC-3 の裏面] 子が自分の user scope を持つ enforcement では、confined でも install する。

        退役済みの専用ユーザー方式（windows.py。〜#1767 S5b）の子は専用ローカルユーザーの
        自プロファイルへ書き、そこから skills を読んでいた。host が install した先は ACL で
        隔てられ見えないため、ここで no-op にすると **skill が 1 つも install されない**
        （失敗ではなく無言の劣化で出る = #1518 と同じ失敗モード）。現在の登録済み enforcement は
        いずれも ``child_owns_user_scope=False`` なので、``True`` 側は
        ``confinement.child_owns_user_scope`` を直接差し替えて検証する。
        """
        self._confined(monkeypatch, tmp_path, "seatbelt")
        monkeypatch.setattr(confinement, "child_owns_user_scope", lambda: True)

        install_user_skills("shepherd-pre-meeting", "strategy")

        assert (tmp_path / ".claude" / "skills" / "load-context" / "SKILL.md").is_file()


class TestSweepProjectSkills:
    """project scope に残った旧 inject 物だけを leaf 精度で掃除する janitor。"""

    def _legacy_inject(self, project_dir, *leaf_names, root=".claude"):
        """旧 extract_assets が project scope に書いた状態を manifest 無しで模擬。"""
        skills_dir = project_dir / root / "skills"
        for name in leaf_names:
            (skills_dir / name).mkdir(parents=True)
            (skills_dir / name / "SKILL.md").write_text("legacy")
        return skills_dir

    def test_removes_owned_leaves_and_rmdirs_empty_parent(self, tmp_path):
        project = tmp_path / "proj"
        self._legacy_inject(project, "load-context", "meeting-minutes")
        # stale schema を手動作成（過去 inject 残骸を模倣）
        stale_schema = project / ".claude" / "schema"
        stale_schema.mkdir(parents=True)
        (stale_schema / "standard_folders.json").write_text("{}")

        sweep_project_skills(project, "shepherd-pre-meeting", "strategy")

        assert not (project / ".claude" / "skills").exists()
        assert not (project / ".claude" / "schema").exists()

    def test_preserves_user_owned_skill_leaf(self, tmp_path):
        project = tmp_path / "proj"
        skills_dir = self._legacy_inject(project, "load-context", "meeting-minutes")
        (skills_dir / "user-curated").mkdir()
        (skills_dir / "user-curated" / "SKILL.md").write_text("user content")

        sweep_project_skills(project, "shepherd-pre-meeting", "strategy")

        # owned leaf は消えている
        assert not (skills_dir / "load-context").exists()
        assert not (skills_dir / "meeting-minutes").exists()
        # ユーザー所有 leaf は残り、親 skills/ も残る
        assert (skills_dir / "user-curated" / "SKILL.md").read_text() == "user content"
        assert skills_dir.is_dir()

    def test_preserves_user_owned_schema_file(self, tmp_path):
        project = tmp_path / "proj"
        schema_dir = project / ".claude" / "schema"
        schema_dir.mkdir(parents=True)
        (schema_dir / "standard_folders.json").write_text("{}")
        (schema_dir / "my-custom.json").write_text('{"user": true}')

        sweep_project_skills(project, "shepherd-pre-meeting", "strategy")

        assert not (schema_dir / "standard_folders.json").exists()
        assert (schema_dir / "my-custom.json").read_text() == '{"user": true}'
        assert schema_dir.is_dir()

    def test_removes_owned_leaves_from_cloud_sync_siblings(self, tmp_path):
        """OneDrive 同期由来の `skills 2` `schema 2` 兄弟にも leaf 単位削除を適用する。"""
        project = tmp_path / "proj"
        self._legacy_inject(project, "load-context")
        (project / ".claude" / "schema").mkdir(parents=True)
        (project / ".claude" / "schema" / "standard_folders.json").write_text("{}")
        # OneDrive 残骸を模擬
        sibling_skills = project / ".claude" / "skills 2"
        (sibling_skills / "load-context").mkdir(parents=True)
        (sibling_skills / "load-context" / "SKILL.md").write_text("stale")
        sibling_schema = project / ".claude" / "schema 2"
        sibling_schema.mkdir()
        (sibling_schema / "standard_folders.json").write_text("{}")

        sweep_project_skills(project, "shepherd-pre-meeting", "strategy")

        assert not (project / ".claude" / "skills").exists()
        assert not (project / ".claude" / "skills 2").exists()
        assert not (project / ".claude" / "schema").exists()
        assert not (project / ".claude" / "schema 2").exists()

    def test_preserves_user_content_in_cloud_sync_sibling(self, tmp_path):
        project = tmp_path / "proj"
        sibling = project / ".claude" / "skills 2"
        (sibling / "load-context").mkdir(parents=True)
        (sibling / "load-context" / "SKILL.md").write_text("stale")
        (sibling / "some-user-thing").mkdir()
        (sibling / "some-user-thing" / "SKILL.md").write_text("user")

        sweep_project_skills(project, "shepherd-pre-meeting", "strategy")

        assert not (sibling / "load-context").exists()
        assert (sibling / "some-user-thing" / "SKILL.md").read_text() == "user"
        assert sibling.is_dir()

    def test_does_not_match_unrelated_siblings(self, tmp_path):
        project = tmp_path / "proj"
        claude_dir = project / ".claude"
        claude_dir.mkdir(parents=True)
        for unrelated in ("skills_legacy", "skills.bak", "skillshare", "schema-old"):
            (claude_dir / unrelated / "load-context").mkdir(parents=True)
            (claude_dir / unrelated / "load-context" / "SKILL.md").write_text("user")

        sweep_project_skills(project, "shepherd-pre-meeting", "strategy")

        for unrelated in ("skills_legacy", "skills.bak", "skillshare", "schema-old"):
            assert (claude_dir / unrelated / "load-context" / "SKILL.md").read_text() == "user"

    def test_sweeps_codex_backend_root(self, tmp_path):
        """codex backend では project の .agents/skills を sweep する。"""
        project = tmp_path / "proj"
        skills_dir = self._legacy_inject(project, "load-context", root=".agents")
        sweep_project_skills(project, "shepherd-pre-meeting", "strategy", backend_name="codex")
        assert not skills_dir.exists()

    def test_noop_when_project_dir_missing(self, tmp_path):
        sweep_project_skills(tmp_path / "absent", "shepherd-pre-meeting", "strategy")  # should not raise

    def test_noop_when_nothing_to_clean(self, tmp_path):
        project = tmp_path / "proj"
        (project / ".claude").mkdir(parents=True)
        sweep_project_skills(project, "shepherd-pre-meeting", "strategy")  # should not raise

    def test_skips_when_project_is_home(self, tmp_path, monkeypatch):
        """project_dir が ``$HOME`` のとき、install 直後の user scope skills を
        sweep が消さない (自己破壊ガード)。"""
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        install_user_skills("shepherd-pre-meeting", "strategy")
        assert (tmp_path / ".claude" / "skills" / "load-context" / "SKILL.md").is_file()
        # project_dir == $HOME で sweep しても user skills は残る
        sweep_project_skills(tmp_path, "shepherd-pre-meeting", "strategy")
        assert (tmp_path / ".claude" / "skills" / "load-context" / "SKILL.md").is_file()


class TestEffectiveProjectType:
    def test_none_falls_back_to_strategy(self):
        assert effective_project_type(None) == "strategy"

    def test_empty_scope_falls_back_to_strategy(self):
        # type 未設定の既存プロジェクトは "strategy" fallback で従来挙動を維持
        assert effective_project_type(ProjectScope()) == "strategy"

    def test_explicit_type_returned(self):
        assert effective_project_type(ProjectScope(type=ProjectType.SOFTWARE_DEV)) == "software_dev"
        assert effective_project_type(ProjectScope(type=ProjectType.STRATEGY)) == "strategy"


class TestSkillsRootSubdir:
    def test_claude_backend_uses_dot_claude(self):
        assert skills_root_subdir("claude") == ".claude"

    def test_codex_backend_uses_dot_agents(self):
        assert skills_root_subdir("codex") == ".agents"

    def test_unknown_backend_falls_back_to_dot_claude(self):
        assert skills_root_subdir("mystery") == ".claude"


class TestDogMdPaths:
    def test_all_stage_md_are_two_levels_deep(self):
        """全 stage .md が ``core/dogs/{dog}/{stage}.md`` の 2 階層に配置され、
        ``core/dogs/`` 直下に .md が無いこと (#467 再編の不変則)。"""
        assert not list(DOGS_DIR.glob("*.md")), "core/dogs/ 直下に .md があってはならない"
        all_md = list(DOGS_DIR.rglob("*.md"))
        assert all_md, "core/dogs/ 配下に stage .md が 1 つも無い"
        for md in all_md:
            rel = md.relative_to(DOGS_DIR)
            assert len(rel.parts) == 2, f"{rel} は {{dog}}/{{stage}}.md の 2 階層ではない"

    def test_dog_md_paths_indexes_known_stages(self):
        """``dog_md_paths()`` が ``{dog}-{stage}`` 識別子で各 .md を引けること。"""
        paths = dog_md_paths()
        assert paths["husky-chat"].name == "chat.md"
        assert paths["shepherd-pre-meeting"].name == "pre-meeting.md"
        assert "shepherd-in-meeting" not in paths  # 会議中の助言の stage は #3185 で削除済み
        assert paths["shepherd-post-meeting"].name == "post-meeting.md"
        # hoge は #467 で削除済み
        assert "hoge" not in paths

    def test_shared_doctor_guide_is_a_core_asset_but_not_a_stage(self):
        """共有の診断の手引き（#3355）は ``core/`` の下（``own_asset_roots`` と配布版の同梱が覆う）にあり、
        ``core/dogs/`` の外なので stage として解釈されない。"""
        guide = assets.DOCTOR_DIR / "common.md"
        assert guide.is_file()
        assert guide.is_relative_to(assets.CORE_DIR)
        assert not guide.is_relative_to(DOGS_DIR)
        assert guide not in dog_md_paths().values()


class TestResolveRepoRootFrozen:
    """PyInstaller onefile 展開後（``sys.frozen``）の repo root 解決（#947 AC-3）。"""

    def test_non_frozen_resolves_source_tree_relative(self):
        """通常実行時（frozen でない）は従来通りソースツリー相対で解決する。"""
        root = paths.resolve_repo_root()
        assert (root / "core" / "skills").is_dir()
        assert (root / "core" / "schema").is_dir()

    def test_frozen_resolves_to_sys_meipass(self, tmp_path, monkeypatch):
        """``sys.frozen`` + ``sys._MEIPASS`` 設定時は、そのパスを repo root として使う
        （PyInstaller onefile が ``--add-data`` で core/ をここへ展開する前提）。"""
        (tmp_path / "core" / "skills").mkdir(parents=True)
        (tmp_path / "core" / "schema").mkdir(parents=True)
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)

        root = paths.resolve_repo_root()

        assert root == tmp_path
        assert (root / "core" / "skills").is_dir()


class TestDeclaredSkillNames:
    """可視範囲（``declared_skill_names``）は ``core/skills/`` の自犬の leaf だけ（#1483。外部の口は #2946 で撤去）。"""

    def test_only_own_leaves_are_declared(self, tmp_path, monkeypatch):
        (tmp_path / "husky" / "basic" / "storyline").mkdir(parents=True)
        (tmp_path / "husky" / "basic" / "storyline" / "SKILL.md").write_text("x", encoding="utf-8")
        monkeypatch.setattr(assets, "SKILLS_DIR", tmp_path)

        assert assets.declared_skill_names("husky-chat") == ("storyline",)
        assert not hasattr(assets, "AGENT_EXTERNAL_SKILLS")

    def test_dogs_without_a_declaration_are_unaffected(self, tmp_path, monkeypatch):
        (tmp_path / "unused" / "basic" / "sample").mkdir(parents=True)
        (tmp_path / "unused" / "basic" / "sample" / "SKILL.md").write_text("x", encoding="utf-8")
        monkeypatch.setattr(assets, "SKILLS_DIR", tmp_path)

        assert assets.declared_skill_names("unused-stage") == ()


class TestOwnAssetRoots:
    """``own_asset_roots`` — confined 子が読む doggies 自身の資産 root の唯一の宣言（#1621）。

    2026-08-04、この導出が enforcement ごとに 4 つへ複製されていたために ``core/`` の grant が
    落ち、confined な犬が全滅した。集約先の振る舞いをここで固定し、seatbelt / bwrap 側は
    「その結果を確かに使っているか」だけを見る（``tests/services/confinement/``）。
    """

    @staticmethod
    def _install(tmp_path, monkeypatch, *, src, core):
        """``src`` / ``core`` に doggies を配置したように見せかける。戻り値は venv の root。"""
        runtime = tmp_path / "venv"
        runtime.mkdir(exist_ok=True)
        (src / "doggies").mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(assets, "__file__", str(src / "doggies" / "assets.py"))
        monkeypatch.setattr(assets, "CORE_DIR", core)
        # 同梱 rhodopsin の置き場（#2900）も ``src/`` の兄弟（``vendor/rhodopsin``）。
        monkeypatch.setattr(assets.paths, "rhodopsin_vendor_dir", lambda: src.parent / "vendor" / "rhodopsin")
        return runtime

    def test_editable_install_returns_source_and_siblings(self, tmp_path, monkeypatch):
        """editable install では ``src/`` と、その**兄弟**（``core/`` / 同梱 rhodopsin）を返す。

        deck-tools manifest（``scripts/deck-tools/``）は #2946 で外した（子の点検が読まなくなった）。
        """
        checkout = tmp_path / "checkout"
        runtime = self._install(tmp_path, monkeypatch, src=checkout / "src", core=checkout / "core")

        assert assets.own_asset_roots(runtime_root=runtime) == [
            checkout / "src",
            checkout / "core",
            checkout / "vendor" / "rhodopsin",
        ]

    def test_absent_siblings_are_still_returned(self, tmp_path, monkeypatch):
        """実在検査はしない — 落とすかどうかは enforcement の性質差なので bwrap 側が決める。"""
        checkout = tmp_path / "checkout"
        runtime = self._install(tmp_path, monkeypatch, src=checkout / "src", core=checkout / "core")
        assert not (checkout / "core").exists()

        assert assets.own_asset_roots(runtime_root=runtime) == [
            checkout / "src",
            checkout / "core",
            checkout / "vendor" / "rhodopsin",
        ]

    def test_normal_install_returns_nothing(self, tmp_path, monkeypatch):
        """通常インストールでは package も兄弟も venv 配下なので追加 grant は不要（#970）。"""
        venv = tmp_path / "venv"
        runtime = self._install(tmp_path, monkeypatch, src=venv / "site-packages", core=venv / "site-packages" / "core")

        assert assets.own_asset_roots(runtime_root=runtime) == []

    def test_core_inside_runtime_root_is_not_repeated(self, tmp_path, monkeypatch):
        """``core/`` だけが venv 配下にある構成では残り 2 本を返す（runtime root が既に覆う）。"""
        checkout = tmp_path / "checkout"
        runtime = self._install(
            tmp_path,
            monkeypatch,
            src=checkout / "src",
            core=tmp_path / "venv" / "core",
        )

        assert assets.own_asset_roots(runtime_root=runtime) == [
            checkout / "src",
            checkout / "vendor" / "rhodopsin",
        ]


class TestSyncSkillLeaves:
    """plugin の skill の配送（``sync_skill_leaves``。#2315）。"""

    @staticmethod
    def _leaf(root: Path, name: str, body: str = "x") -> Path:
        leaf = root / "basic" / name
        leaf.mkdir(parents=True)
        (leaf / "SKILL.md").write_text(f"---\nname: {name}\n---\n{body}", encoding="utf-8")
        return leaf

    def test_symlink_on_the_way_from_source_root_is_refused(self, tmp_path: Path) -> None:
        """[LOGIC] ``source_root`` から leaf までの途中の dir が symlink でも拒否する。"""
        real = tmp_path / "real"
        leaf = self._leaf(real, "a")
        root = tmp_path / "root"
        root.mkdir()
        make_dir_link(root / "basic", real / "basic")
        result = assets.sync_skill_leaves(tmp_path / "dest", {"a": root / "basic" / "a"}, keep=(), source_root=root)
        assert result.refused == (("a", "symlink:basic"),) and result.delivered == ()
        assert leaf.is_dir() and not (tmp_path / "dest" / "a").exists()

    def test_concurrent_syncs_keep_every_owner_and_leave_no_tmp(self, tmp_path: Path) -> None:
        """[LOGIC] 同じ置き場への同時の sync（同じ plugin の 2 匹の犬）が manifest を取り合わず、tmp を残さない。"""
        from concurrent.futures import ThreadPoolExecutor

        src = tmp_path / "src"
        left = {f"l{i}": self._leaf(src / "left", f"l{i}", "L" * 2000) for i in range(8)}
        right = {f"r{i}": self._leaf(src / "right", f"r{i}", "R" * 2000) for i in range(8)}
        dest = tmp_path / "dest"

        def run(args: tuple[dict, dict, Path]) -> assets.SkillSync:
            mine, other, root = args
            return assets.sync_skill_leaves(dest, mine, keep=set(other), source_root=root)

        jobs = [(left, right, src / "left"), (right, left, src / "right")] * 6
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(run, jobs))
        assert all(not r.refused for r in results)
        manifest = json.loads((dest / ".doggies" / "manifest.json").read_text(encoding="utf-8"))
        assert sorted(manifest) == sorted([*left, *right])
        assert sorted(p.name for p in dest.iterdir()) == sorted([".doggies", *left, *right])  # tmp の残骸が無い
