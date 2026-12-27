"""Linux bubblewrap enforcement のテスト（#941 / epic #935 S3、#981 S5b で launch を追加）。

- 引数組み立て / plan / fail-closed: 全 OS で回る unit テスト
- 実行時 confinement: ``bwrap`` を実起動し sibling が実際に ENOENT（mount namespace 由来の
  物理的不在）で弾かれることを検証（Linux 限定。CI の `test` job は `ubuntu-latest` のため
  実際に常時実行される — seatbelt の macOS 限定テストと違い、どの CI job からも呼ばれず
  skip され続ける、ということがない）。fixture は ``canary.ThreatFixture``（祖先 4 階層まで
  張る脅威モデル）を共有する（#1543）。不変則の全項目を横断で回すのは ``test_canary.py``、
  ここは bwrap 固有の deny 様式（ENOENT = 物理的不在）の実測に徹する
- persistent worker（``launch_bwrap``/``BwrapWorker``）: detached 起動 + astop/kill が直接
  signal を送ること（fake subprocess。#981 S5b）
"""

from __future__ import annotations

import inspect
import json
import os
import subprocess
import sys
from pathlib import Path

import click
import pytest

from doggies.services import confinement
from doggies.services.runlog_paths import project_logs
from doggies.services.runlog import RunLog
from doggies.services.confinement import bwrap
from tests.commands.conftest import FakeAsyncProc
from tests.services.confinement import canary

_LINUX = sys.platform == "linux"


# ---------------------------------------------------------------------------
# 引数組み立て / plan（全 OS）
# ---------------------------------------------------------------------------


def test_confinement_plan_shape(tmp_path):
    project = tmp_path / "03_Project" / "clientA"
    project.mkdir(parents=True)
    plan = bwrap.confinement_plan(project=project, session_tmp=tmp_path / "tmp")
    assert plan.grants_egress_credential is False
    assert plan.settings_scrubbed is True
    assert plan.project in plan.read_roots
    assert plan.project in plan.write_roots


def test_enforcement_registered_in_seam():
    assert bwrap.ENFORCEMENT_NAME in confinement.enforcements()
    ent = confinement.enforcements()["bwrap"]
    assert ent.plan is bwrap.confinement_plan
    assert ent.run is bwrap.run_bwrap
    assert ent.launch is bwrap.launch_bwrap  # persistent worker（#981 S5b）


def test_base_system_args_include_minimum_runtime_surface():
    """confined プロセスが起動するのに最低限必要な bind（/usr, /proc, /dev）が含まれる。"""
    args = bwrap._base_system_args()  # noqa: SLF001 — 内部ヘルパーの契約を直接検証
    assert "--ro-bind" in args and "/usr" in args
    assert "--proc" in args and "/proc" in args
    assert "--dev" in args and "/dev" in args


def test_base_system_args_bind_the_system_trust_store():
    """TLS の root CA（``/etc/ssl``）を confined 子から読めるようにしておく（#1745）。

    macOS 側は #1544 の deny-default 反転で native trust store が塞がり、Rust 製 codex CLI が
    ``no native root CA certificates found`` で全 turn 失敗した（``services/ca_bundle.ca_bundle_env``）。
    Linux の rustls は ``/etc/ssl`` をファイルで読むため bwrap には同じ穴が無い —
    **その「無い」を固定する**（``_OPTIONAL_SYSTEM_BINDS`` から外れれば同じ事故が起きる）。
    """
    assert "/etc/ssl" in bwrap._OPTIONAL_SYSTEM_BINDS  # noqa: SLF001 — 宣言そのものが契約
    if Path("/etc/ssl").exists():  # host に無い環境（macOS 等）では bind 行が出ないのが正しい
        assert "/etc/ssl" in bwrap._base_system_args()  # noqa: SLF001


def test_build_bwrap_command_translates_workdir_and_binds_project(tmp_path):
    project = tmp_path / "03_Project" / "clientA"
    project.mkdir(parents=True)
    session_tmp = tmp_path / "session"
    session_tmp.mkdir()
    cmd = bwrap.build_bwrap_command("/usr/bin/bwrap", ["shepherd", "lead", "/work", "--quiet"], project, session_tmp)
    assert cmd[0] == "/usr/bin/bwrap"
    assert "--bind" in cmd
    assert str(project) in cmd  # /work が実パスへ読み替えられる
    assert str(session_tmp) in cmd
    assert "--" in cmd
    tail = cmd[cmd.index("--") + 1 :]
    assert tail[0] == str(bwrap._doggies_bin())  # noqa: SLF001
    assert "-m" not in tail  # python -m doggies は __main__.py 不在で動かない（#970）
    assert "/work" not in tail  # container 規約の /work は既に実パスへ translate 済み


def test_doggies_bin_is_sibling_of_python_executable():
    """console script は venv の bin/ 配下（sys.prefix 配下）に置かれる（#970/#972）。"""
    assert bwrap._doggies_bin() == Path(sys.prefix) / "bin" / "doggies"  # noqa: SLF001


@pytest.mark.skipif(sys.platform == "win32", reason="bwrap は Linux 専用")
def test_runtime_root_is_venv_root_even_when_executable_is_symlinked(monkeypatch, tmp_path):
    """symlink された sys.executable を模擬しても、_runtime_root() は venv 自体を返す（回帰防止）。

    uv 管理 venv では sys.executable がシンボリックリンクのため、.resolve() すると uv の共有
    Python 本体を指してしまう（#972 実測）。sys.prefix は symlink 解決に頼らず venv 自体を
    正しく指す。
    """
    venv_root = tmp_path / ".venv"
    shared_python_root = tmp_path / "shared-python-store"
    (venv_root / "bin").mkdir(parents=True)
    (shared_python_root / "bin").mkdir(parents=True)
    fake_shared_python = shared_python_root / "bin" / "python3.12"
    fake_shared_python.touch()
    fake_venv_python = venv_root / "bin" / "python3"
    fake_venv_python.symlink_to(fake_shared_python)

    monkeypatch.setattr(bwrap.sys, "executable", str(fake_venv_python))
    monkeypatch.setattr(bwrap.sys, "prefix", str(venv_root))

    assert bwrap._runtime_root() == venv_root  # noqa: SLF001


def test_interpreter_root_returns_none_when_sys_executable_resolves_inside_runtime_root(monkeypatch, tmp_path):
    """venv の bin/python が実体（コピー）で _runtime_root() の中に収まる場合は追加 bind 不要。"""
    runtime = tmp_path / "venv"
    (runtime / "bin").mkdir(parents=True)
    real_python = runtime / "bin" / "python3"
    real_python.touch()
    monkeypatch.setattr(bwrap, "_runtime_root", lambda: runtime)
    monkeypatch.setattr(bwrap.sys, "executable", str(real_python))
    # sys.prefix == base_prefix（非 venv 相当）へ倒し、検査対象を sys.executable の連鎖だけに絞る。
    # 倒さないと検証機の実 base install が混ざる（#1609 で複数 root を返すようになったため）。
    monkeypatch.setattr(bwrap.sys, "prefix", str(runtime))
    monkeypatch.setattr(bwrap.sys, "base_prefix", str(runtime))
    assert bwrap._interpreter_roots() == []  # noqa: SLF001


@pytest.mark.skipif(sys.platform == "win32", reason="bwrap は Linux 専用")
def test_interpreter_root_returns_real_path_when_executable_is_symlinked_outside(monkeypatch, tmp_path):
    """venv の bin/python が外部 install（uv 管理 python store / GH Actions hostedtoolcache 等）
    への symlink の場合、console script の shebang 解決に要る実体 root を返す（#972 実測: CI）。
    """
    venv_root = tmp_path / ".venv"
    external_root = tmp_path / "opt" / "hostedtoolcache" / "Python" / "3.12.13" / "x64"
    (venv_root / "bin").mkdir(parents=True)
    (external_root / "bin").mkdir(parents=True)
    real_python = external_root / "bin" / "python3.12"
    real_python.touch()
    venv_python = venv_root / "bin" / "python3"
    venv_python.symlink_to(real_python)

    monkeypatch.setattr(bwrap, "_runtime_root", lambda: venv_root)
    monkeypatch.setattr(bwrap.sys, "executable", str(venv_python))
    # 検査対象は **symlink 連鎖の追跡**そのものなので、他の起点（``pyvenv.cfg`` の ``home`` /
    # ``sys.base_prefix``）は fixture 内へ閉じ込める。倒さないと検証機の実 base install が
    # 混ざる（#1609 で複数 root を返すようになったため）。
    monkeypatch.setattr(bwrap.sys, "prefix", str(venv_root))
    monkeypatch.setattr(bwrap.sys, "base_prefix", str(venv_root))
    (venv_root / "pyvenv.cfg").write_text(f"home = {venv_root / 'bin'}\n", encoding="utf-8")

    assert bwrap._interpreter_roots() == [external_root]  # noqa: SLF001


def test_confinement_args_binds_interpreter_root_when_present(monkeypatch, tmp_path):
    interpreter_root = tmp_path / "opt" / "hostedtoolcache" / "Python" / "3.12.13" / "x64"
    monkeypatch.setattr(bwrap, "_interpreter_roots", lambda: [interpreter_root])
    project = tmp_path / "03_Project" / "clientA"
    project.mkdir(parents=True)
    session_tmp = tmp_path / "session"
    session_tmp.mkdir()
    args = bwrap.confinement_args("/usr/bin/bwrap", project, session_tmp)
    idx = args.index(str(interpreter_root))
    assert args[idx - 1] == "--ro-bind"
    assert args[idx + 1] == str(interpreter_root)


def test_build_bwrap_command_is_generated_not_handwritten(tmp_path):
    """project ごとに異なるコマンドが生成される（手書き固定でない）。"""
    a = bwrap.build_bwrap_command("/usr/bin/bwrap", ["shepherd", "lead", "/work"], tmp_path / "A", tmp_path / "t")
    b = bwrap.build_bwrap_command("/usr/bin/bwrap", ["shepherd", "lead", "/work"], tmp_path / "B", tmp_path / "t")
    assert a != b
    assert str(tmp_path / "A") in a
    assert str(tmp_path / "B") in b


def test_build_bwrap_command_includes_namespace_isolation_flags(tmp_path):
    """隔離の要である namespace 分離フラグが実際に本番コマンドへ乗ることを検証する。

    ``--unshare-all`` が抜けると mount/user namespace が作られず confinement が丸ごと
    無効化されるため、ここでの検証が本 issue の核心的な回帰防止になる（/simplify の
    reuse/altitude レビューで「テストがハードコピー argv を使い、本番からこのフラグが
    抜けても検知できない」穴として指摘された）。
    """
    project = tmp_path / "03_Project" / "clientA"
    project.mkdir(parents=True)
    session_tmp = tmp_path / "session"
    session_tmp.mkdir()
    cmd = bwrap.build_bwrap_command("/usr/bin/bwrap", ["shepherd", "lead", "/work"], project, session_tmp)
    assert "--unshare-all" in cmd
    assert "--share-net" in cmd
    assert "--die-with-parent" in cmd
    assert "--chdir" in cmd and str(project) in cmd


def test_confinement_args_is_shared_by_build_bwrap_command(tmp_path):
    """``confinement_args`` が ``build_bwrap_command`` の ``--`` 手前部分と一致する（単一定義）。"""
    project = tmp_path / "03_Project" / "clientA"
    project.mkdir(parents=True)
    session_tmp = tmp_path / "session"
    session_tmp.mkdir()
    direct = bwrap.confinement_args("/usr/bin/bwrap", project, session_tmp)
    full = bwrap.build_bwrap_command("/usr/bin/bwrap", ["shepherd", "lead", "/work"], project, session_tmp)
    assert full[: len(direct)] == direct


# ---------------------------------------------------------------------------
# user scope skills の bind（#1518）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("backend_name", "subdir"), [("claude", ".claude"), ("codex", ".agents")])
def test_confinement_args_ro_binds_the_user_skills_root(tmp_path, backend_name, subdir):
    """host が install した user scope の skills を **ro** で持ち込む（#1518 AC-4）。

    bwrap は ``CLAUDE_CONFIG_DIR`` / ``CODEX_HOME`` を redirect しないので、子は host と同じ
    パスを探す。bind していないと mount namespace 内に存在せず、犬は ``Unknown skill`` のまま
    完走していた。``--ro-bind`` なので ``skills(ro)`` は namespace レベルで保たれる（AC-5）。
    """
    home = tmp_path / "home"
    skills = home / subdir / "skills"
    skills.mkdir(parents=True)
    project = tmp_path / "03_Project" / "clientA"
    project.mkdir(parents=True)
    session_tmp = tmp_path / "session"
    session_tmp.mkdir()

    args = bwrap.confinement_args("/usr/bin/bwrap", project, session_tmp, backend_name=backend_name, home=home)

    idx = args.index(str(skills))
    assert args[idx - 1] == "--ro-bind", "rw で bind すると skills(ro) が壊れる"
    assert args[idx + 1] == str(skills), "bwrap は redirect しないので host と同一パスへ bind する"


@pytest.mark.skipif(sys.platform == "win32", reason="bwrap は Linux 専用")
def test_confinement_args_and_plan_use_the_resolved_skills_root(tmp_path):
    """$HOME が symlink 配下でも bind / ``read_roots`` は **解決済み**パスを使う（#1518 / #1455 と同型）。

    未解決パスを bind すると別の実体を指すか bind 自体が失敗する。``ConfinementPlan.can_read`` も
    「roots は解決済み」を前提に ``is_relative_to`` で判定するので、ここだけ未解決だと宣言が狂う。
    """
    real = tmp_path / "real"
    skills = real / ".claude" / "skills"
    skills.mkdir(parents=True)
    link = tmp_path / "link"
    link.symlink_to(real)
    project = real / "03_Project" / "clientA"
    project.mkdir(parents=True)
    session_tmp = tmp_path / "session"
    session_tmp.mkdir()

    args = bwrap.confinement_args("/usr/bin/bwrap", project, session_tmp, home=link)
    plan = bwrap.confinement_plan(project=project, session_tmp=session_tmp, home=link)

    resolved = skills.resolve()
    assert str(resolved) in args
    assert resolved in plan.read_roots
    assert not any(str(link) in a for a in args), "未解決の symlink パスを bind している"


def test_confinement_args_skips_the_skills_bind_when_absent(tmp_path):
    """user scope が無ければ bind しない（bwrap は不在 source の bind で起動ごと失敗する）。#1518。"""
    project = tmp_path / "03_Project" / "clientA"
    project.mkdir(parents=True)
    session_tmp = tmp_path / "session"
    session_tmp.mkdir()

    args = bwrap.confinement_args("/usr/bin/bwrap", project, session_tmp, home=tmp_path / "empty-home")

    assert not any("empty-home" in a for a in args)


@pytest.mark.parametrize(("backend_name", "subdir"), [("claude", ".claude"), ("codex", ".agents")])
def test_confinement_plan_declares_the_same_skills_root_it_binds(tmp_path, backend_name, subdir):
    """plan（宣言）と ``--ro-bind``（実装）がずれていない（#1518 AC-10）。"""
    home = tmp_path / "home"
    skills = home / subdir / "skills"
    skills.mkdir(parents=True)
    project = tmp_path / "03_Project" / "clientA"
    project.mkdir(parents=True)
    session_tmp = tmp_path / "session"
    session_tmp.mkdir()

    plan = bwrap.confinement_plan(project=project, session_tmp=session_tmp, backend_name=backend_name, home=home)
    args = bwrap.confinement_args("/usr/bin/bwrap", project, session_tmp, backend_name=backend_name, home=home)

    assert skills in plan.read_roots
    assert plan.can_read(skills / "meeting-minutes" / "SKILL.md") is True
    assert str(skills) in args


# ---------------------------------------------------------------------------
# plan（宣言）と args（実装）の単一導出（#1641）
# ---------------------------------------------------------------------------


def _fx_paths(tmp_path) -> tuple[Path, Path]:
    project = tmp_path / "03_Project" / "clientA"
    project.mkdir(parents=True)
    session_tmp = tmp_path / "session"
    session_tmp.mkdir()
    return project, session_tmp


def test_plan_and_args_share_a_single_root_derivation(monkeypatch, tmp_path):
    """``_bind_roots`` に root を 1 つ足すと plan と bind が**同時に**変わる（#1641 AC-1/AC-2）。

    plan（宣言）と args（実装）が別々に導出していた頃は、片方だけ更新しても誰も落ちなかった:
    ``confinement_plan`` は本番から 1 度も呼ばれない（``plan=`` 登録経由で canary と契約スイート
    だけが消費する）ので挙動は壊れず、**契約スイートが偽の安心を作る**形でだけ症状が出る。
    #1625 の ``session_tmp`` がまさにそれで、``can_read`` が ``False`` を宣言している間もスイートは
    緑だった。ここが落ちるなら導出が再び 2 本に割れている。
    """
    project, session_tmp = _fx_paths(tmp_path)
    extra_ro = tmp_path / "extra-ro"
    extra_rw = tmp_path / "extra-rw"
    real = bwrap._bind_roots  # noqa: SLF001 — 単一導出であること自体が検証対象

    def _with_extra(*args, **kwargs):
        return [*real(*args, **kwargs), bwrap._BindRoot(extra_ro, False), bwrap._BindRoot(extra_rw, True)]  # noqa: SLF001

    monkeypatch.setattr(bwrap, "_bind_roots", _with_extra)

    plan = bwrap.confinement_plan(project=project, session_tmp=session_tmp)
    args = bwrap.confinement_args("/usr/bin/bwrap", project, session_tmp)

    assert plan.can_read(extra_ro / "x") is True, "宣言が導出に追従していない"
    assert plan.can_write(extra_ro / "x") is False, "ro の root を writable と宣言している"
    assert plan.can_read(extra_rw / "x") is True
    assert plan.can_write(extra_rw / "x") is True
    assert args[args.index(str(extra_ro)) - 1] == "--ro-bind", "実装が導出に追従していない"
    assert args[args.index(str(extra_rw)) - 1] == "--bind"


def test_declared_tool_root_is_bound_read_only(tmp_path):
    """#1733 AC-2: 申告された managed tool root は同じ宣言から ``--ro-bind`` を導出する。

    ro である（``--bind`` でない）ことが要点 — rw で持ち込むと confined 子が tool を改竄して
    以後の run を汚せる。
    """
    project, session_tmp = _fx_paths(tmp_path)
    tool_root = tmp_path / "home" / ".doggies" / "deck-tools"
    tool_root.mkdir(parents=True)

    plan = bwrap.confinement_plan(project=project, session_tmp=session_tmp, tool_roots=(tool_root,))
    args = bwrap.confinement_args("/usr/bin/bwrap", project, session_tmp, tool_roots=(tool_root,))

    assert plan.can_read(tool_root / "node" / "bin" / "node") is True
    assert plan.can_write(tool_root / "node" / "bin" / "node") is False
    assert args[args.index(str(tool_root)) - 1] == "--ro-bind"


def test_absent_tool_root_is_dropped(tmp_path):
    """#1733 AC-2: 実在しない tool root は落とす（bwrap は不在 source の bind で起動ごと失敗する）。

    tool は verb の setup が入れるものなので、未 setup の端末では実在しない方が通常である。
    """
    project, session_tmp = _fx_paths(tmp_path)
    missing = tmp_path / "home" / ".doggies" / "deck-tools"

    plan = bwrap.confinement_plan(project=project, session_tmp=session_tmp, tool_roots=(missing,))
    args = bwrap.confinement_args("/usr/bin/bwrap", project, session_tmp, tool_roots=(missing,))

    assert plan.can_read(missing) is False
    assert str(missing) not in args


def test_project_logs_and_session_tmp_are_bound_read_write(tmp_path):
    """rw（``--bind``）で持ち込むのは project と自案件の実行ログと session tmp だけ（#1641 AC-3）。

    read-only の root（runtime / ``src/`` / ``core/`` / skills / 凍結 entrypoint）が rw で bind
    されると epic #935 の ``skills(ro)`` / ``runtime(ro+exec)`` が namespace レベルで崩れる。
    """
    project, session_tmp = _fx_paths(tmp_path)

    args = bwrap.confinement_args("/usr/bin/bwrap", project, session_tmp)

    rw = [args[i + 1] for i, a in enumerate(args) if a == "--bind"]
    assert rw == [str(project), str(session_tmp), str(project_logs(project).resolve())]


def test_confinement_plan_requires_an_explicit_session_tmp():
    """``session_tmp`` に既定値を持たない（#1641 AC-6）。

    以前の既定 ``None`` は TMPDIR **全体**を read/write 可能と宣言していた。到達可能な呼び出し元は
    無い（``canary.PLAN_BUILDERS`` は常に明示）が、既定として意味が無いうえ #1625 で read 側にも
    入ったため宣言の範囲だけが広がっていた。
    """
    param = inspect.signature(bwrap.confinement_plan).parameters["session_tmp"]
    assert param.default is inspect.Parameter.empty


@pytest.mark.parametrize("func", [bwrap.confinement_args, bwrap.build_bwrap_command, bwrap.run_bwrap])
def test_backend_name_is_an_explicit_parameter_not_swallowed_by_kwargs(func):
    """``backend_name`` が **名前付きパラメータ**として受かる（``**_kwargs`` で握り潰されない）。#1518 AC-7。

    seam（``confinement.run_confined`` / ``launch_confined``）は ``backend_name=`` を渡すので、
    ``**_kwargs`` に落ちても呼び出しは成功してしまい、bind 先だけが静かに claude 固定になる。
    シグネチャで固定しないと、この「引数が消える」様式は次の引数でまた起きる。
    """
    assert "backend_name" in inspect.signature(func).parameters


async def test_launch_bwrap_accepts_backend_name_explicitly():
    """``launch_bwrap`` も同じ（async なので上のパラメータ表と分ける）。#1518 AC-7。"""
    assert "backend_name" in inspect.signature(bwrap.launch_bwrap).parameters


def test_build_bwrap_command_forwards_backend_name_to_confinement_args(tmp_path):
    """``build_bwrap_command`` が ``backend_name`` を ``confinement_args`` へ素通しする。#1518 AC-7。"""
    project = tmp_path / "03_Project" / "clientA"
    project.mkdir(parents=True)
    session_tmp = tmp_path / "session"
    session_tmp.mkdir()

    direct = bwrap.confinement_args("/usr/bin/bwrap", project, session_tmp, backend_name="codex")
    full = bwrap.build_bwrap_command(
        "/usr/bin/bwrap", ["shepherd", "lead", "/work"], project, session_tmp, backend_name="codex"
    )

    assert full[: len(direct)] == direct


# ---------------------------------------------------------------------------
# fail-closed（全 OS で挙動確認）
# ---------------------------------------------------------------------------


def test_run_bwrap_fail_closed_off_linux(tmp_path, monkeypatch):
    """非 Linux では unsandboxed に落とさず ClickException で止まる（fail-closed）。"""
    monkeypatch.setattr(bwrap.sys, "platform", "darwin")
    with pytest.raises(click.ClickException):
        bwrap.run_bwrap(["shepherd", "lead", "/work"], project_dir=tmp_path)


def test_run_bwrap_fail_closed_when_binary_missing(tmp_path, monkeypatch):
    """bwrap 不在でも fail-closed（Linux を装い、PATH 解決を欠損させる）。"""
    monkeypatch.setattr(bwrap.sys, "platform", "linux")
    monkeypatch.setattr(bwrap, "_bwrap_bin", lambda: None)
    with pytest.raises(click.ClickException):
        bwrap.run_bwrap(["shepherd", "lead", "/work"], project_dir=tmp_path)


def test_run_bwrap_uses_a_fresh_session_tmp_per_run_and_removes_it(tmp_path, monkeypatch):
    """run ごとに session tmp を作り、run 終了時に消す（#1552 AC-1/AC-5 の bwrap 側）。

    bwrap は元からこの形（``mkdtemp`` + ``finally: rmtree``）だが、#1552 は 3 enforcement 全件に
    かかる不変則で、``run_bwrap``（同期）側にだけ pin が無かった（launch 側は
    ``test_bwrap_worker_wait_removes_session_tmp_dir`` が持つ）。**bwrap の実装は本 Issue で
    変更していない。** 観測は canary の launch observer（製品の ``run_bwrap`` を spawn だけ
    stub して通し、``mkdtemp`` の戻り値を記録する）を借りる。
    """
    project = tmp_path / "03_Project" / "clientA"
    project.mkdir(parents=True)

    first = canary.observe_bwrap_launch(project=project, tmp_root=tmp_path, monkeypatch=monkeypatch)
    second = canary.observe_bwrap_launch(project=project, tmp_root=tmp_path, monkeypatch=monkeypatch)

    assert first.state_dir != second.state_dir, "別 run が同じ session tmp を共有している"
    for session_tmp in (first.state_dir, second.state_dir):
        assert not session_tmp.exists(), "run 終了後も session tmp が残っている"


# ---------------------------------------------------------------------------
# 実行時 confinement（Linux 限定）: bwrap を実起動して ENOENT を確認
# ---------------------------------------------------------------------------


@pytest.fixture
def bwrap_bin() -> str:
    """実 bwrap の実行パスを解決する。無ければ skip（3実行時テストで共有、#970 /simplify）。"""
    found = bwrap._bwrap_bin()  # noqa: SLF001
    if found is None:
        pytest.skip("bwrap バイナリが見つからない（CI では apt-get install bubblewrap で導入する）")
    return found


@pytest.mark.skipif(not _LINUX, reason="bwrap は Linux 専用")
def test_runtime_sibling_read_denied_project_read_allowed(bwrap_bin, fx):
    """mount namespace 下で project は読め、sibling は「存在しない」（ENOENT）で読めない。"""
    project, sibling, session_tmp = fx.project, fx.sibling, fx.session_tmp

    def _cat(target: Path) -> subprocess.CompletedProcess:
        # confinement_args() を直接呼ぶことで、本番（build_bwrap_command）と実行時テストが
        # 同一の隔離引数を使う（手書き複製すると本番だけフラグが抜けても検知できなくなる）。
        args = [*bwrap.confinement_args(bwrap_bin, project, session_tmp), "--", "/bin/cat", str(target)]
        return subprocess.run(args, capture_output=True, text=True, check=False)

    proj_read = _cat(project / "ok.txt")
    assert proj_read.returncode == 0, f"project read should succeed: {proj_read.stderr}"
    assert proj_read.stdout.strip() == "ok"

    sib_read = _cat(sibling / "secret.md")
    assert sib_read.returncode != 0, "sibling read must fail (path physically absent)"
    assert "no such file" in sib_read.stderr.lower()


@pytest.mark.skipif(not _LINUX, reason="bwrap は Linux 専用")
def test_runtime_doggies_cli_actually_starts(bwrap_bin, fx):
    """``build_bwrap_command`` が組み立てるコマンドで doggies CLI が実際に起動できる（#970 AC-1）。

    ``python -m doggies`` が ``__main__.py`` 不在で動かないという不具合の直接の regression test。
    """
    cmd = bwrap.build_bwrap_command(bwrap_bin, ["--help"], fx.project, fx.session_tmp)
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert result.returncode == 0, f"doggies --help should succeed: {result.stdout} {result.stderr}"
    assert "usage" in result.stdout.lower()


@pytest.mark.skipif(not _LINUX, reason="bwrap は Linux 専用")
def test_runtime_sibling_write_denied_project_write_allowed(bwrap_bin, fx):
    """mount namespace 下で project へは書け、sibling へは書けない（bind していないため存在しない）。"""
    project, sibling, session_tmp = fx.project, fx.sibling, fx.session_tmp

    def _touch(target: Path) -> subprocess.CompletedProcess:
        args = [*bwrap.confinement_args(bwrap_bin, project, session_tmp), "--", "/usr/bin/touch", str(target)]
        return subprocess.run(args, capture_output=True, text=True, check=False)

    proj_write = _touch(project / "written.txt")
    assert proj_write.returncode == 0, f"project write should succeed: {proj_write.stderr}"
    assert (project / "written.txt").exists()

    sib_write = _touch(sibling / "leak.txt")
    assert sib_write.returncode != 0, "sibling write must fail (path physically absent)"
    assert not (sibling / "leak.txt").exists()


# ---------------------------------------------------------------------------
# persistent worker（launch_bwrap / BwrapWorker）: #981 S5b
# ---------------------------------------------------------------------------


def test_bwrap_worker_satisfies_confined_worker_protocol():
    proc = FakeAsyncProc()
    w = bwrap.BwrapWorker(name="cn", proc=proc, session_tmp_dir="/tmp/does-not-matter")  # type: ignore[arg-type]
    assert isinstance(w, confinement.ConfinedWorker)


async def test_bwrap_worker_astop_sends_sigterm():
    proc = FakeAsyncProc()
    w = bwrap.BwrapWorker(name="cn", proc=proc, session_tmp_dir="/tmp/does-not-matter")  # type: ignore[arg-type]
    await w.astop()
    assert proc.terminated is True
    assert proc.killed is False


async def test_bwrap_worker_kill_sends_sigkill():
    proc = FakeAsyncProc()
    w = bwrap.BwrapWorker(name="cn", proc=proc, session_tmp_dir="/tmp/does-not-matter")  # type: ignore[arg-type]
    await w.kill()
    assert proc.killed is True


async def test_bwrap_worker_wait_removes_session_tmp_dir(tmp_path):
    session_tmp_dir = tmp_path / "session"
    session_tmp_dir.mkdir()
    proc = FakeAsyncProc(rc=3)
    w = bwrap.BwrapWorker(name="cn", proc=proc, session_tmp_dir=str(session_tmp_dir))  # type: ignore[arg-type]
    rc = await w.wait()
    assert rc == 3
    assert proc.waited is True
    assert not session_tmp_dir.exists()  # cleanup 済み


async def test_launch_bwrap_detached_and_cleans_up(monkeypatch, tmp_path):
    """launch は detached subprocess を起動し、wait 後に session tmp dir を削除する。"""
    proj = tmp_path / "proj"
    proj.mkdir()
    monkeypatch.setattr(bwrap.sys, "platform", "linux")
    monkeypatch.setattr(bwrap, "_bwrap_bin", lambda: "/usr/bin/bwrap")

    captured: dict = {}

    async def _fake_exec(*cmd, **kw):
        captured["cmd"] = list(cmd)
        captured["cwd"] = kw.get("cwd")
        captured["env"] = kw.get("env")
        return FakeAsyncProc()

    monkeypatch.setattr(bwrap.asyncio, "create_subprocess_exec", _fake_exec)
    handle = await bwrap.launch_bwrap(
        ["shepherd", "listen-worker", "/work", "--session-ts", "ts"],
        project_dir=proj,
        name="doggies-shepherd-listen-9",
    )
    assert captured["cmd"][0] == "/usr/bin/bwrap"
    assert "--unshare-all" in captured["cmd"]
    assert str(proj.resolve()) in captured["cmd"]
    assert captured["env"][confinement.IN_CONTAINER_ENV] == "1"
    assert isinstance(handle, bwrap.BwrapWorker)
    await handle.wait()  # session tmp dir の cleanup が走ることの確認（例外が出ないこと）


def _binds(args: list[str]) -> list[str]:
    return [args[i + 1] for i, a in enumerate(args) if a in ("--bind", "--ro-bind")]


def test_own_asset_roots_are_bound_and_declared(monkeypatch, tmp_path):
    """``src/``（import root）と ``core/``（persona / schema）が bind され、plan にも入る。

    seatbelt 側で 2026-08-04 に本番障害として顕在化した欠落と同一のもの（``src/`` は bind
    していたが、その**兄弟**の ``core/`` を落としていた）。bwrap は当時 Linux で実データを
    扱う運用が無く顕在化していなかっただけなので、同じ形で固定する。
    """
    fake_repo = tmp_path / "checkout"
    (fake_repo / "src").mkdir(parents=True)
    (fake_repo / "core").mkdir(parents=True)
    monkeypatch.setattr("doggies.assets.own_asset_roots", lambda **_: [fake_repo / "src", fake_repo / "core"])

    binds = _binds(bwrap.confinement_args("/usr/bin/bwrap", tmp_path / "proj", tmp_path / "sess"))
    plan = bwrap.confinement_plan(project=tmp_path / "proj", session_tmp=tmp_path / "sess")

    for root in (fake_repo / "src", fake_repo / "core"):
        assert str(root) in binds, f"{root.name}/ が bind されていない"
        assert root in plan.read_roots, f"{root.name}/ で plan の宣言と bind がずれている"


def test_absent_own_asset_roots_are_dropped(monkeypatch, tmp_path):
    """実在しない root は bind も宣言もしない（不在 source の bind は bwrap を起動ごと失敗させる）。

    ``_skills_root`` が明文化している同モジュールの規約（``_OPTIONAL_SYSTEM_BINDS`` と同じ
    流儀）。この絞り込みが ``assets.own_asset_roots`` ではなく bwrap 側にあるのは、SBPL が
    存在しない path の allow を書いても害が無いという enforcement の性質差による。
    """
    fake_repo = tmp_path / "checkout"
    (fake_repo / "src").mkdir(parents=True)  # core/ は作らない
    monkeypatch.setattr("doggies.assets.own_asset_roots", lambda **_: [fake_repo / "src", fake_repo / "core"])

    binds = _binds(bwrap.confinement_args("/usr/bin/bwrap", tmp_path / "proj", tmp_path / "sess"))
    plan = bwrap.confinement_plan(project=tmp_path / "proj", session_tmp=tmp_path / "sess")

    assert str(fake_repo / "core") not in binds, "不在の core/ を bind すると bwrap が起動しない"
    assert (fake_repo / "core") not in plan.read_roots, "plan の宣言と bind がずれている"
    assert str(fake_repo / "src") in binds, "実在する src/ まで落としている"


# ---------------------------------------------------------------------------
# env: TMPDIR/TMP/TEMP を session tmp へ向け直す（#1622）
# ---------------------------------------------------------------------------


def test_confined_env_points_the_child_temp_at_the_session_tmp(monkeypatch, tmp_path):
    """子の ``TMPDIR``/``TMP``/``TEMP`` を per-run の session tmp へ向ける（#1622 AC-1/AC-4）。

    write allowlist は「project + session tmp」に絞られており、host から継承した ``TMPDIR`` は
    mount namespace 内に bind されない（bwrap は TMPDIR が指す先を bind しないため、継承していた
    頃からその値では書けなかった）。向け直さないと Python 系の子は候補リストの末尾（= cwd =
    project）へ黙って書く（seatbelt の同型テスト
    ``test_confined_env_points_the_child_temp_at_the_session_tmp`` と対）。

    host に ``TMPDIR`` が居合わせても（monkeypatch で明示的に立てる）子には session tmp が渡る
    ことも合わせて確認する: ``child_env`` は overrides を allowlist（host からの引き継ぎ）より
    優先するため（#1598）。
    """
    monkeypatch.setenv("TMPDIR", str(tmp_path / "host-tmp"))
    session_tmp = tmp_path / "session"

    env = bwrap._confined_env(session_tmp)  # noqa: SLF001

    assert env["TMPDIR"] == str(session_tmp)
    assert env["TMP"] == str(session_tmp)
    assert env["TEMP"] == str(session_tmp)


def test_confined_env_points_the_claude_bash_workdir_at_the_session_tmp(monkeypatch, tmp_path):
    """子の ``CLAUDE_CODE_TMPDIR`` を per-run の session tmp へ向ける（#1674 AC-1/AC-7）。

    bundled Claude CLI は Bash tool の作業領域 root を ``CLAUDE_CODE_TMPDIR ?? "/tmp"`` から引くので、
    ``TMPDIR`` の向け直し（#1622）はここに効かない。bwrap は ``/tmp`` を bind も tmpfs 化もしないため、
    向け直さないと CLI の作業領域が namespace 内の一時 root へ落ちて **host には何も残らない**
    （seatbelt では EPERM になる。同じ穴の症状違い）。

    host に ``CLAUDE_CODE_TMPDIR`` が居合わせても子には session tmp が渡ることも合わせて見る
    （``child_env`` は overrides を allowlist より優先する。#1598）。
    """
    monkeypatch.setenv("CLAUDE_CODE_TMPDIR", str(tmp_path / "host-claude-tmp"))
    session_tmp = tmp_path / "session"

    env = bwrap._confined_env(session_tmp)  # noqa: SLF001

    assert env["CLAUDE_CODE_TMPDIR"] == str(session_tmp)
    assert "CLAUDE_CODE_TMPDIR" not in confinement.PASSTHROUGH_ENV  # overrides で立てる（素通りさせない）


def test_confined_env_tmpdir_is_not_added_to_the_env_allowlist():
    """``TMPDIR``/``TMP``/``TEMP`` を allowlist に足すのではなく overrides で設定している（#1622 AC-4）。

    ``confinement.PASSTHROUGH_ENV`` は enforcement 非依存の共有分母（#1598）。ここへ足すと
    host の ``TMPDIR`` が seatbelt/windows にも「たまたま」素通りする形になり、bwrap 固有の
    向け直しがその他 enforcement の env 構成へ波及する。
    """
    assert "TMPDIR" not in confinement.PASSTHROUGH_ENV
    assert "TMP" not in confinement.PASSTHROUGH_ENV
    assert "TEMP" not in confinement.PASSTHROUGH_ENV


@pytest.mark.skipif(not _LINUX, reason="bwrap は Linux 専用")
def test_runtime_child_temp_files_land_in_session_tmp_not_the_project(bwrap_bin, tmp_path):
    """confined 子の一時ファイルが session tmp に落ち、**project へ漏れない**こと（#1622 AC-2）。

    seatbelt 側の ``test_runtime_child_temp_files_land_in_session_tmp_not_the_project``
    （#1552 AC-4）と同型。write allowlist を「project + session tmp」へ絞ったことで、host から
    継承した ``TMPDIR`` は mount namespace 内に存在せず書けない。``_confined_env`` が向け直さ
    ないと Python 系の子は候補リストの末尾（= cwd = project）へ黙って temp を書く —
    OneDrive 同期下の client フォルダが汚れるので、失敗より質が悪い（2026-08-04 実測、seatbelt 側）。

    teeth（AC-3）: ``_confined_env`` の overrides を外すと、本テストは
    ``project へ temp が漏れた`` で FAIL する（実際に外して確認済み。#1622）。
    """
    project = tmp_path / "03_Project" / "clientA"
    project.mkdir(parents=True)
    session_tmp = tmp_path / "session"
    session_tmp.mkdir()

    args = bwrap.confinement_args(bwrap_bin, project, session_tmp)
    env = bwrap._confined_env(session_tmp)  # noqa: SLF001

    result = subprocess.run(
        [*args, "--", sys.executable, "-c", "import tempfile; print(tempfile.mkdtemp())"],
        cwd=str(project),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, f"子が temp を作れない: {result.stderr}"
    assert Path(result.stdout.strip()).is_relative_to(session_tmp), "子の temp が session tmp の外に出た"
    assert list(project.iterdir()) == [], "project へ temp が漏れた"


# ---------------------------------------------------------------------------
# hardlink 越しの inode 脱出（#1597）
# ---------------------------------------------------------------------------


def _plant(tmp_path):
    """project / 兄弟 / hardlink / 通常ファイルを組んで返す。"""
    project = tmp_path / "03_Project" / "dev_x"
    project.mkdir(parents=True)
    sibling = tmp_path / "03_Project" / "dev_other"
    sibling.mkdir(parents=True)
    secret = sibling / "secret.md"
    secret.write_text("ORIGINAL\n")
    normal = project / "normal.md"
    normal.write_text("plain\n")
    hardlink = project / "hard.md"
    os.link(secret, hardlink)
    return project, secret, normal, hardlink


def test_hardlink_mask_args_masks_only_multi_name_files(tmp_path):
    """``st_nlink > 1`` だけを ``--ro-bind /dev/null`` で潰す（#1597 AC-3）。"""
    project, _secret, normal, hardlink = _plant(tmp_path)

    args = bwrap._hardlink_mask_args(project)  # noqa: SLF001

    assert args == ["--ro-bind", "/dev/null", str(hardlink)]
    assert str(normal) not in args, "nlink=1 の通常ファイルまで潰している"


def test_hardlink_mask_args_skips_entries_it_cannot_stat(tmp_path, monkeypatch):
    """走査中に stat できないものは黙って飛ばす（起動を止めない。#1597 AC-9）。

    ``Path.exists()`` を使わないのは、confined 下で EPERM を握りつぶさず送出するため（#1640）。
    """
    project, _secret, _normal, _hardlink = _plant(tmp_path)
    real_lstat = Path.lstat

    def exploding_lstat(self):
        if self.name == "hard.md":
            raise PermissionError(1, "Operation not permitted")
        return real_lstat(self)

    monkeypatch.setattr(Path, "lstat", exploding_lstat)

    assert bwrap._hardlink_mask_args(project) == []  # noqa: SLF001 — 例外で落ちず空を返す


def test_confinement_args_places_the_mask_after_the_project_bind(tmp_path):
    """mask は project の bind より**後**に積む（先だと bind に上書きされて消える。#1597）。"""
    project, _secret, _normal, hardlink = _plant(tmp_path)
    session_tmp = tmp_path / "session"
    session_tmp.mkdir()

    args = bwrap.confinement_args("/usr/bin/bwrap", project, session_tmp)

    assert str(hardlink) in args, "hardlink が mask されていない"
    # ``--bind {project} {project}`` の位置を厳密に取る（``--chdir {project}`` は mask より後に
    # 来るので、単に「最後に project が現れる位置」で比べると通ってしまう）。
    project_bind = next(i for i in range(len(args) - 2) if args[i] == "--bind" and args[i + 1] == str(project))
    assert args.index(str(hardlink)) > project_bind + 2, "mask が project bind より前にある"


def test_hardlink_mask_records_masked_paths_to_the_runlog(tmp_path):
    """潰した path が RunLog に残る（#1597 AC-10）。**内容は読まない・書かない**。"""
    project, _secret, _normal, hardlink = _plant(tmp_path)

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="lead") as runlog:
        bwrap._hardlink_mask_args(project)  # noqa: SLF001

    rows = [json.loads(line) for line in runlog.events_path.read_text(encoding="utf-8").splitlines()]
    events = [r for r in rows if r["event"] == "confined_hardlink_masked"]
    assert len(events) == 1
    assert events[0]["payload"]["masked"] == [str(hardlink)]
    assert "ORIGINAL" not in runlog.events_path.read_text(encoding="utf-8"), "隠した inode の中身を記録している"


@pytest.mark.skipif(not _LINUX, reason="bwrap は Linux 専用")
def test_runtime_hardlink_into_a_sibling_is_denied_for_read_and_write(bwrap_bin, tmp_path):
    """hardlink 越しに兄弟クライアントを読めず・壊せないこと（#1597 AC-3/AC-4、実 bwrap）。

    mask の実体が ``/dev/null`` で read まで拒否されるのは、bwrap が bind に ``MS_NODEV`` を
    付けるためデバイスノードの open が EACCES になるから（2026-08-05 実測。非 root uid でも確認）。

    teeth（AC-5）: ``_hardlink_mask_args`` の戻り値を空にすると read も write も通り、兄弟の
    中身が化けることを実測で確認済み。
    """
    project, secret, normal, hardlink = _plant(tmp_path)
    session_tmp = tmp_path / "session"
    session_tmp.mkdir()
    args = bwrap.confinement_args(bwrap_bin, project, session_tmp)

    def run(script: str) -> int:
        return subprocess.run(
            [*args, "--", "/bin/sh", "-c", script], capture_output=True, cwd=str(project), check=False
        ).returncode

    assert run(f"cat {hardlink}") != 0, "hardlink 越しに兄弟を読めた"
    assert run(f"echo DESTROYED > {hardlink}") != 0, "hardlink 越しに兄弟へ書けた"
    assert secret.read_text().strip() == "ORIGINAL", "兄弟クライアントのファイルが壊された"
    assert run(f"cat {normal}") == 0, "project 内の通常ファイルが読めない（過剰遮断）"


# ---------------------------------------------------------------------------
# 凍結配布（PyInstaller onefile）— #1620
# ---------------------------------------------------------------------------


def test_frozen_doggies_bin_is_the_distributed_binary(monkeypatch, tmp_path):
    """凍結では ``_runtime_root()/bin/doggies`` ではなく配布バイナリ自身（#1620 AC-4）。

    凍結では ``_runtime_root()`` が展開先の ``_MEIPASS`` を指し、そこに console script は
    **存在しない**（2026-08-05 実測: ``exists() == False``）。
    """
    meipass = tmp_path / "meipass"
    meipass.mkdir()
    binary = tmp_path / "dist" / "doggies"
    binary.parent.mkdir()
    binary.touch()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(binary))
    monkeypatch.setattr(sys, "prefix", str(meipass))
    # 実際の PyInstaller は ``frozen`` と ``_MEIPASS`` を必ず対で立てる。片方だけの fake だと
    # ``paths.resolve_repo_root()`` を呼ぶ経路（``assets.own_asset_roots``）が AttributeError に
    # なり、凍結ではない別の失敗を見ることになる。
    monkeypatch.setattr(sys, "_MEIPASS", str(meipass), raising=False)

    assert bwrap._doggies_bin() == binary  # noqa: SLF001
    assert bwrap._interpreter_roots() == [], "凍結で over-grant が残っている"  # noqa: SLF001

    project = tmp_path / "03_Project" / "clientA"
    project.mkdir(parents=True)
    session_tmp = tmp_path / "session"
    session_tmp.mkdir()
    args = bwrap.confinement_args("/usr/bin/bwrap", project, session_tmp)
    assert str(binary.parent) in args, "凍結 entrypoint の置き場を bind していない"
    plan = bwrap.confinement_plan(project=project, session_tmp=session_tmp)
    assert plan.can_read(binary) is True, "plan が凍結 entrypoint を読めると宣言していない"


# ---------------------------------------------------------------------------
# doggies 管理の plugin 置き場の配送（#1764）
# ---------------------------------------------------------------------------


def test_confinement_args_ro_bind_only_the_declared_dogs_injections(tmp_path):
    """檻に入る注入物は、verb が ``tool_roots`` で申告した犬の分だけ（#2502 AC-5）。

    husky chat は ``injections/husky`` を申告し、**ro** で持ち込む（bwrap は redirect しないので子は host と
    同じパスを ``--plugin-dir`` で読む）。置き場全体・他の犬の分・plugin の本体（``~/.doggies/plugins``）・
    ``~/.doggies/connectors``・``~/.doggies/config`` は bind しない。申告しない犬（shepherd 等）の檻には
    注入物が 1 つも入らない。
    """
    from doggies import paths

    home = tmp_path / "home"
    place = paths.injections_root(home)
    husky = paths.injections_dir("husky", home)
    (husky / "document-skills" / "skills" / "pptx").mkdir(parents=True)
    (paths.injections_dir("shepherd", home) / "x" / "skills" / "y").mkdir(parents=True)
    body = paths.plugins_dir(home) / "duediligence"
    body.mkdir(parents=True)
    (paths.doggies_home(home) / "connectors" / "slack").mkdir(parents=True)
    project = tmp_path / "03_Project" / "clientA"
    project.mkdir(parents=True)
    session_tmp = tmp_path / "session"
    session_tmp.mkdir()

    args = bwrap.confinement_args("/usr/bin/bwrap", project, session_tmp, home=home, tool_roots=(husky,))
    plan = bwrap.confinement_plan(project=project, session_tmp=session_tmp, home=home, tool_roots=(husky,))

    idx = args.index(str(husky))
    assert args[idx - 1] == "--ro-bind"
    assert str(place) not in args
    assert plan.can_read(husky / "document-skills" / "skills" / "pptx" / "SKILL.md") is True
    assert plan.can_write(husky / "document-skills" / "skills" / "pptx" / "SKILL.md") is False
    assert plan.can_read(place / "shepherd" / "x" / "skills" / "y" / "SKILL.md") is False
    assert plan.can_read(home / ".claude" / "plugins" / "x") is False, "host の plugins ツリーは bind しない"
    assert str(body.resolve()) not in args and plan.can_read(body.resolve() / "plugin.json") is False
    assert plan.can_read(paths.doggies_home(home) / "connectors" / "slack" / "x") is False
    assert plan.can_read(paths.user_config_dir(home).resolve() / "settings.json") is False

    undeclared = bwrap.confinement_plan(project=project, session_tmp=session_tmp, home=home)
    assert not any(root.is_relative_to(place) or place.is_relative_to(root) for root in undeclared.read_roots)


def test_confinement_args_skip_the_declared_injections_when_absent(tmp_path):
    """未 setup の端末では申告した注入物の置き場が無い。不在 source の bind は起動ごと失敗するので落とす（軸 B）。"""
    from doggies import paths

    home = tmp_path / "empty-home"
    home.mkdir()
    project = tmp_path / "03_Project" / "clientA"
    project.mkdir(parents=True)
    session_tmp = tmp_path / "session"
    session_tmp.mkdir()

    args = bwrap.confinement_args(
        "/usr/bin/bwrap", project, session_tmp, home=home, tool_roots=(paths.injections_dir("husky", home),)
    )

    assert {a for a in args if ".doggies" in a} == {str(project_logs(project, home=home).resolve())}
