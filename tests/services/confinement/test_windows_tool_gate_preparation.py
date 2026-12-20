"""Windows tool-gate の起動準備・資産配送・環境変数の契約。"""

from __future__ import annotations
import os
import sys
from pathlib import Path
import pytest
from doggies import assets
from doggies.services import confinement
from doggies.services.confinement import windows_tool_gate as wtg


def test_confinement_plan_shape(fx):
    plan = wtg.plan(project=fx.project, session_tmp=fx.session_tmp)
    assert plan.settings_scrubbed is True
    assert plan.grants_egress_credential is False  # 出荷 allowlist は egress 資格情報を含まない
    assert plan.project in plan.read_roots
    assert plan.project in plan.write_roots


def test_confinement_plan_session_tmp_is_read_and_write(fx):
    """session tmp は read/write 両方できる（「書けるが読めない」宣言を残さない。#1552/#1625）。"""
    plan = wtg.plan(project=fx.project, session_tmp=fx.session_tmp)
    assert plan.can_read(fx.session_tmp / "state.txt") is True
    assert plan.can_write(fx.session_tmp / "state.txt") is True


def test_confinement_plan_declares_own_declarative_assets(fx):
    """doggies 自身の宣言的資産（core/dogs・core/schema）を read grant する。

    canary #18 を gap 無しで通す（windows の #1602/#1621 gap を継がない）。
    """
    plan = wtg.plan(project=fx.project, session_tmp=fx.session_tmp)
    assert plan.can_read(assets.DOGS_DIR) is True
    assert plan.can_read(assets.SCHEMA_DIR) is True


def test_confinement_plan_requires_an_explicit_session_tmp():
    """``session_tmp`` に既定値を持たない（#1653。bwrap/#1641・windows/#1653 と同じ形）。"""
    with pytest.raises(TypeError):
        wtg.plan(project="/tmp/proj")  # type: ignore[call-arg]


def test_confinement_plan_does_not_grant_siblings(fx):
    """兄弟テナントを grant しない（#869 の直接の再発防止。契約スイートと二重で固定）。"""
    plan = wtg.plan(project=fx.project, session_tmp=fx.session_tmp)
    assert plan.can_read(fx.sibling_secret) is False
    assert plan.can_read(fx.tenant) is False


def test_child_env_redirects_claude_config_home_into_session_tmp(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    env = wtg._child_env(tmp_path, "claude")
    # config home が session_tmp 配下へ逃げている（host プロファイルへ書かないため）。
    assert env["CLAUDE_CONFIG_DIR"].startswith(str(tmp_path))
    assert (tmp_path / "doggies-claude-home").is_dir()
    # 一時領域も session_tmp へ向く（#1552/#1674）。
    assert env["TEMP"] == str(tmp_path)
    assert env["TMP"] == str(tmp_path)
    # nested-confine の sentinel が立つ（child_env 経由）。
    assert env[confinement.IN_CONTAINER_ENV] == "1"
    # LLM 認証は allowlist で通る（意図的 grant）。
    assert env["ANTHROPIC_API_KEY"] == "sk-test"


def test_child_env_redirects_codex_home_for_codex_backend(tmp_path):
    env = wtg._child_env(tmp_path, "codex")
    assert env["CODEX_HOME"].startswith(str(tmp_path))
    assert (tmp_path / "doggies-codex-home").is_dir()


def test_child_env_drops_egress_credentials(tmp_path, monkeypatch):
    """host に居合わせた egress 資格情報は allowlist で落ちる（#1598）。"""
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "should-not-pass")
    env = wtg._child_env(tmp_path, "claude")
    assert "AWS_SECRET_ACCESS_KEY" not in env


def test_child_env_includes_windows_system_and_profile_vars(tmp_path, monkeypatch):
    """Windows の system/profile 環境変数を host から補う（実機 #1768）。

    CLI の互換に必要な環境変数を引き継ぐ。
    """
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    monkeypatch.setenv("LOCALAPPDATA", r"C:\Users\u\AppData\Local")
    monkeypatch.setenv("USERPROFILE", r"C:\Users\u")
    env = wtg._child_env(tmp_path, "claude")
    assert env["SystemRoot"] == r"C:\Windows"
    assert env["LOCALAPPDATA"] == r"C:\Users\u\AppData\Local"
    assert env["USERPROFILE"] == r"C:\Users\u"


def test_bridge_child_skills_copies_host_skills_into_config_home(tmp_path):
    fake_home = tmp_path / "fake-home"
    source = confinement.user_skills_dir("claude", home=fake_home)
    skill_dir = source / "some-skill"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("hello")

    config_home = tmp_path / "config-home"
    wtg._bridge_child_skills(config_home, "claude", home=fake_home)

    copied = config_home / "skills" / "some-skill" / "SKILL.md"
    assert copied.is_file()
    assert copied.read_text() == "hello"


def test_bridge_child_skills_noops_when_host_has_no_skills(tmp_path):
    fake_home = tmp_path / "empty-home"
    config_home = tmp_path / "config-home"

    wtg._bridge_child_skills(config_home, "claude", home=fake_home)

    assert not (config_home / "skills").exists()


def test_bridge_child_skills_places_nothing_for_codex(tmp_path):
    """Codex は host の ``~/.agents/skills`` を自分で探すので、会話側には何も置かない（#382）。"""
    fake_home = tmp_path / "fake-home"
    source = confinement.user_skills_dir("codex", home=fake_home)
    (source / "some-skill").mkdir(parents=True)
    (source / "some-skill" / "SKILL.md").write_text("hello codex")
    config_home = tmp_path / "config-home"

    result = wtg._bridge_child_skills(config_home, "codex", home=fake_home)

    assert result == {"junction": [], "copied": [], "unlinked": []}
    assert list((config_home / "skills").iterdir()) == []


@pytest.mark.skipif(os.name != "nt", reason="Windows extended paths")
@pytest.mark.parametrize(
    ("path", "expected"),
    [
        (r"C:\skills\..\skills", "\\\\?\\C:\\skills"),
        (r"\\server\share\skills", "\\\\?\\UNC\\server\\share\\skills"),
        (r"\\?\C:\skills", "\\\\?\\C:\\skills"),
        (r"\\?\UNC\server\share\skills", "\\\\?\\UNC\\server\\share\\skills"),
    ],
)
def test_extended_path_forms(path, expected):
    assert wtg._extended_path(Path(path)) == expected


@pytest.mark.skipif(os.name != "nt", reason="Windows long path regression")
def test_bridge_child_skills_links_long_paths_and_removal_keeps_host(tmp_path):
    home = tmp_path / "home"
    source = confinement.user_skills_dir("claude", home=home)
    relative = Path("skill") / ("a" * 100) / ("b" * 100) / "data.txt"
    source_file = Path(wtg._extended_path(source / relative))
    source_file.parent.mkdir(parents=True)
    source_file.write_text("long", encoding="utf-8")
    session = tmp_path / "session"
    config = session / "doggies-claude-home"

    wtg._bridge_child_skills(config, home=home)

    linked = config / "skills" / relative
    assert len(str(linked)) >= 265
    assert os.path.isjunction(config / "skills" / "skill")
    assert Path(wtg._extended_path(linked)).read_text(encoding="utf-8") == "long"
    wtg._remove_session_tmp(session)
    assert not session.exists()
    assert source_file.read_text(encoding="utf-8") == "long"  # 会話の片付けは host の実体を消さない
    wtg._remove_session_tmp(home)


@pytest.mark.skipif(os.name != "nt", reason="Windows junction")
def test_bridge_child_skills_links_each_skill_but_not_dot_entries_or_root(tmp_path):
    """Skill ごとの Junction だけを作り、ルートと ``.`` 始まりは子の物にする（#382）。"""
    home = tmp_path / "home"
    source = confinement.user_skills_dir("claude", home=home)
    (source / "alpha").mkdir(parents=True)
    (source / "alpha" / "SKILL.md").write_text("alpha", encoding="utf-8")
    (source / ".doggies").mkdir()
    (source / "manifest.txt").write_text("root file", encoding="utf-8")
    config = tmp_path / "config"

    wtg._bridge_child_skills(config, home=home)

    skills = config / "skills"
    assert not os.path.isjunction(skills)
    assert os.path.isjunction(skills / "alpha")
    assert sorted(p.name for p in skills.iterdir()) == ["alpha"]
    (skills / ".system").mkdir()  # Provider が子側に作る物
    assert not (source / ".system").exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows junction")
def test_bridge_child_skills_replaces_old_copies_and_drops_vanished_links(tmp_path):
    """既存会話のコピーを Junction へ置き換え、host から消えた Skill の Junction を外す（#382）。"""
    home = tmp_path / "home"
    source = confinement.user_skills_dir("claude", home=home)
    for name in ("alpha", "beta"):
        (source / name).mkdir(parents=True)
        (source / name / "SKILL.md").write_text(f"{name} v2", encoding="utf-8")
    config = tmp_path / "config"
    old_copy = config / "skills" / "alpha"
    old_copy.mkdir(parents=True)
    (old_copy / "SKILL.md").write_text("alpha v1", encoding="utf-8")
    (config / "skills" / "provider-made").mkdir()

    wtg._bridge_child_skills(config, home=home)
    assert os.path.isjunction(old_copy)
    assert (old_copy / "SKILL.md").read_text(encoding="utf-8") == "alpha v2"

    wtg.shutil.rmtree(source / "beta")
    wtg._bridge_child_skills(config, home=home)
    assert not os.path.lexists(config / "skills" / "beta")
    assert (config / "skills" / "provider-made").is_dir()
    assert (source / "alpha" / "SKILL.md").read_text(encoding="utf-8") == "alpha v2"


@pytest.mark.skipif(os.name != "nt", reason="Windows junction")
def test_bridge_child_skills_removes_what_doggies_left_in_codex_conversations(tmp_path):
    """前の版が Codex の会話へ置いた Junction とコピーだけを外し、Provider の物と host は残す（#382）。"""
    home = tmp_path / "home"
    source = confinement.user_skills_dir("codex", home=home)
    for name in ("alpha", "beta"):
        (source / name).mkdir(parents=True)
        (source / name / "SKILL.md").write_text(f"{name} v2", encoding="utf-8")
    skills = tmp_path / "config" / "skills"
    skills.mkdir(parents=True)
    wtg._create_junction(source / "alpha", str(skills / "alpha"))
    (skills / "beta").mkdir()
    (skills / "beta" / "SKILL.md").write_text("beta v1", encoding="utf-8")
    (skills / ".system" / "imagegen").mkdir(parents=True)
    (skills / "provider-made").mkdir()

    result = wtg._bridge_child_skills(tmp_path / "config", "codex", home=home)

    assert result == {"junction": [], "copied": [], "unlinked": ["alpha", "beta"]}
    assert sorted(p.name for p in skills.iterdir()) == [".system", "provider-made"]
    assert (source / "alpha" / "SKILL.md").read_text(encoding="utf-8") == "alpha v2"
    assert (source / "beta" / "SKILL.md").read_text(encoding="utf-8") == "beta v2"


def test_bridge_child_skills_copies_a_skill_when_junction_fails(tmp_path, monkeypatch, caplog):
    home = tmp_path / "home"
    skill = confinement.user_skills_dir("claude", home=home) / "alpha"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("alpha", encoding="utf-8")

    def fail(*args, **kwargs):
        raise OSError("junction unsupported")

    monkeypatch.setattr(wtg, "_create_junction", fail)
    wtg._bridge_child_skills(tmp_path / "config", home=home)

    copied = tmp_path / "config" / "skills" / "alpha"
    assert not os.path.isjunction(copied)
    assert (copied / "SKILL.md").read_text(encoding="utf-8") == "alpha"
    assert "junction unsupported" in caplog.text


def test_bridge_child_skills_logs_and_propagates_copy_failure(tmp_path, monkeypatch, caplog):
    home = tmp_path / "home"
    (confinement.user_skills_dir("claude", home=home) / "alpha").mkdir(parents=True)

    def fail(*args, **kwargs):
        raise PermissionError("access denied")

    monkeypatch.setattr(wtg, "_create_junction", fail)
    monkeypatch.setattr(wtg.shutil, "copytree", fail)
    with pytest.raises(PermissionError, match="access denied"):
        wtg._bridge_child_skills(tmp_path / "config", home=home)
    assert "Failed to bridge user skills while preparing Windows session" in caplog.text
    assert "access denied" in caplog.text


def test_translate_argv_replaces_placeholder(tmp_path):
    argv = ["shepherd", "lead", confinement.PROJECT_PLACEHOLDER]
    assert wtg._translate_argv(argv, tmp_path) == ["shepherd", "lead", str(tmp_path)]


def _fake_runtime(monkeypatch, tmp_path, *, console_script: bool, on_path: str | None) -> Path:
    """``sys.executable`` を tmp の ``Scripts\\python.exe`` にし、PATH の ``doggies`` を差し替える（#3244）。"""
    scripts = tmp_path / "venv" / "Scripts"
    scripts.mkdir(parents=True)
    (scripts / "python.exe").touch()
    if console_script:
        (scripts / "doggies.exe").touch()
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setattr(sys, "executable", str(scripts / "python.exe"))
    monkeypatch.setattr(wtg.shutil, "which", lambda name, *a, **k: on_path)
    return scripts


def test_entrypoint_prefers_the_console_script_of_its_own_runtime_over_path(monkeypatch, tmp_path):
    """#3244 AC-1: PATH に別の ``doggies`` があっても、``sys.executable`` と同じフォルダの方を選ぶ。"""
    scripts = _fake_runtime(monkeypatch, tmp_path, console_script=True, on_path=r"C:\other\doggies.EXE")

    assert wtg._doggies_entrypoint() == ([str(scripts / "doggies.exe")], "runtime")


def test_entrypoint_falls_back_to_path_without_its_own_console_script(monkeypatch, tmp_path):
    """#3244 AC-2: 同じフォルダに無ければ、今までどおり PATH の方を選ぶ。"""
    _fake_runtime(monkeypatch, tmp_path, console_script=False, on_path=r"C:\other\doggies.EXE")

    assert wtg._doggies_entrypoint() == ([r"C:\other\doggies.EXE"], "path")


def test_entrypoint_falls_back_to_the_module_form_last(monkeypatch, tmp_path):
    _fake_runtime(monkeypatch, tmp_path, console_script=False, on_path=None)

    assert wtg._doggies_entrypoint() == ([sys.executable, "-m", "doggies"], "module")


def test_frozen_entrypoint_is_still_the_distributed_binary_itself(monkeypatch, tmp_path):
    """#3244 AC-3: 凍結では今までどおり ``sys.executable`` 自身（隣の console script も PATH も見ない）。"""
    _fake_runtime(monkeypatch, tmp_path, console_script=True, on_path=r"C:\other\doggies.EXE")
    monkeypatch.setattr(sys, "frozen", True, raising=False)

    assert wtg._doggies_entrypoint() == ([sys.executable], "frozen")


def test_foreign_entrypoint_warns_on_the_host_stderr(caplog):
    """#3244: PATH の doggies を使うときだけ、host の stderr（logging の warning）に残す。"""
    with caplog.at_level("WARNING", logger=wtg.log.name):
        wtg._warn_foreign_entrypoint([r"C:\Users\example\repos\doggies\.venv\Scripts\doggies.exe"], "runtime")
        assert caplog.records == []
        wtg._warn_foreign_entrypoint([r"C:\other\doggies.EXE"], "path")

    (record,) = caplog.records
    assert record.levelname == "WARNING"
    assert r"C:\other\doggies.EXE" in record.getMessage()


def test_confinement_plan_grants_only_the_declared_dogs_injections(fx, monkeypatch):
    """注入物は verb が ``tool_roots`` で申告した犬の分だけが read rootに入る（#2502 AC-5）。

    置き場全体・他の犬の分・plugin の本体は入らない。申告した置き場が無ければ入らない（軸 B）。
    """
    from doggies import paths

    monkeypatch.setattr(paths.Path, "home", staticmethod(lambda: fx.home))
    place = paths.injections_root()
    husky = paths.injections_dir("husky")

    absent = wtg.plan(project=fx.project, session_tmp=fx.session_tmp, tool_roots=(husky,))
    assert husky not in absent.read_roots

    (husky / "document-skills" / "skills" / "pptx").mkdir(parents=True)
    (paths.injections_dir("shepherd") / "x" / "skills" / "y").mkdir(parents=True)
    (paths.plugins_dir() / "duediligence").mkdir(parents=True)
    present = wtg.plan(project=fx.project, session_tmp=fx.session_tmp, tool_roots=(husky,))
    assert husky in present.read_roots
    assert place not in present.read_roots
    assert husky not in present.write_roots
    assert present.can_read(place / "shepherd" / "x" / "skills" / "y" / "SKILL.md") is False
    assert present.can_read(paths.plugins_dir().resolve() / "duediligence" / "plugin.json") is False

    undeclared = wtg.plan(project=fx.project, session_tmp=fx.session_tmp)
    assert undeclared.can_read(husky / "document-skills" / "skills" / "pptx" / "SKILL.md") is False
