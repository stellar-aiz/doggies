"""confinement seam（enforcement 非依存 dispatch）のテスト（#913 S1a/S1b → #939 → #981 S5b → #1494）。

- is_confined: sentinel の真偽
- active_enforcement_name: sys.platform 分岐 / env override / 未対応 platform の fail-closed
- run_confined / launch_confined: run/launch を持たない enforcement を集中的に fail-closed で弾く
- reexec_confined: 既に confined なら再帰しない / 未 confined なら 1 回だけ confined 実行する
- child_env / grants_egress_credential: 子へ渡す env の allowlist とその導出（#1598）

docker 専用の設定 mount（``_mount_settings``/``_docker_args``）・OneDrive hydration
（``_pre_hydrate``）・persistent container（``PersistentContainer``/``launch_persistent_container``）は
S5b/#981 で docker compute 経路が完全退役したため削除済み（テストも削除）。各 enforcement 固有の
起動テストは test_bwrap.py / test_seatbelt.py / test_windows_tool_gate.py 側にある。shepherd
固有の join docker helper（auth 検出等）は ``tests/commands/test_shepherd_runner.py`` に残る。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import click
import pytest

from doggies.services import confinement
from doggies.services.confinement import bwrap, seatbelt, windows_tool_gate
from doggies.services.runlog import RunLog

from tests.link_fixtures import make_dir_link, make_symlink


# ---------------------------------------------------------------------------
# is_confined: sentinel
# ---------------------------------------------------------------------------


def test_is_confined_true_when_env_set(monkeypatch):
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    assert confinement.is_confined() is True


def test_is_confined_false_when_env_unset(monkeypatch):
    monkeypatch.delenv(confinement.IN_CONTAINER_ENV, raising=False)
    assert confinement.is_confined() is False


def test_is_confined_false_when_env_empty(monkeypatch):
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "")
    assert confinement.is_confined() is False


# ---------------------------------------------------------------------------
# active_enforcement_name: sys.platform 分岐（S5a/#980）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("platform", "expected"),
    # win32 の既定は windows-tool-gate。
    [("darwin", "seatbelt"), ("linux", "bwrap"), ("win32", "windows-tool-gate")],
)
def test_active_enforcement_name_defaults_by_platform(monkeypatch, platform, expected):
    monkeypatch.delenv(confinement.CONFINEMENT_ENV, raising=False)
    monkeypatch.setattr(confinement.sys, "platform", platform)
    assert confinement.active_enforcement_name() == expected


def test_active_enforcement_name_env_overrides_platform_default(monkeypatch):
    monkeypatch.setattr(confinement.sys, "platform", "darwin")
    monkeypatch.setenv(confinement.CONFINEMENT_ENV, "bwrap")
    assert confinement.active_enforcement_name() == "bwrap"


def test_active_enforcement_name_unmapped_platform_fails_closed(monkeypatch):
    """未対応 platform（マッピング表に無い）は unsandboxed に落とさず fail-closed。"""
    monkeypatch.delenv(confinement.CONFINEMENT_ENV, raising=False)
    monkeypatch.setattr(confinement.sys, "platform", "freebsd")
    with pytest.raises(click.ClickException, match="freebsd"):
        confinement.active_enforcement_name()


# ---------------------------------------------------------------------------
# run_confined / launch_confined: run/launch を持たない enforcement の fail-closed 集中ガード
# ---------------------------------------------------------------------------
#
# run/launch の Optional 契約を検証する。
# 実 enforcement に依存せず、スタブの Enforcement を直接 _resolve_enforcement へ差し込んで検証する。


def test_run_confined_rejects_enforcement_without_run(monkeypatch):
    stub = confinement.Enforcement(name="stub", plan=lambda **_kw: None, run=None)
    monkeypatch.setattr(confinement, "_resolve_enforcement", lambda enforcement: stub)
    with pytest.raises(click.ClickException, match="同期実行"):
        confinement.run_confined(["shepherd", "lead"], project_dir="/proj")


async def test_launch_confined_rejects_enforcement_without_launch(monkeypatch):
    stub = confinement.Enforcement(name="stub", plan=lambda **_kw: None, launch=None)
    monkeypatch.setattr(confinement, "_resolve_enforcement", lambda enforcement: stub)
    with pytest.raises(click.ClickException, match="persistent worker"):
        await confinement.launch_confined(["shepherd", "listen-worker"], project_dir="/proj", name="cn")


# ---------------------------------------------------------------------------
# reexec_confined（#1494 AC-3/AC-4）
# ---------------------------------------------------------------------------
#
# 犬ごとの confined 化（#1492）は「CLI 入口で reexec_confined を呼ぶ」だけの差分で済ませたい。
# その前提は「confined 子の中で同じ入口へ再入しても再帰しない」ことなので、sentinel の分岐と
# run_confined へ 1 回だけ委譲することの両方をここで固定する。


def test_reexec_confined_returns_none_when_already_confined(monkeypatch):
    """既に confined の中なら再実行せず None（呼び出し側が in-process 続行する合図）を返す。"""
    monkeypatch.setenv(confinement.IN_CONTAINER_ENV, "1")
    monkeypatch.setattr(
        confinement,
        "run_confined",
        lambda *_a, **_kw: pytest.fail("confined の中で run_confined を呼んではならない（無限再帰）"),
    )
    assert confinement.reexec_confined(["husky", "chat"], project_dir="/proj") is None


def test_reexec_confined_delegates_once_and_returns_exit_code(monkeypatch):
    monkeypatch.delenv(confinement.IN_CONTAINER_ENV, raising=False)
    calls: list[tuple[tuple, dict]] = []

    def _fake_run_confined(*args, **kwargs) -> int:
        calls.append((args, kwargs))
        return 7

    monkeypatch.setattr(confinement, "run_confined", _fake_run_confined)

    rc = confinement.reexec_confined(
        ["husky", "chat", confinement.PROJECT_PLACEHOLDER],
        project_dir="/proj",
        backend_name="codex",
        hydrate_globs=("*.md",),
    )

    assert rc == 7
    assert len(calls) == 1
    args, kwargs = calls[0]
    assert args == (["husky", "chat", "/work"],)
    assert kwargs["project_dir"] == "/proj"
    assert kwargs["backend_name"] == "codex"
    assert kwargs["hydrate_globs"] == ("*.md",)


def _stub_plan(**_kw: object) -> confinement.ConfinementPlan:
    """``Enforcement.plan`` の型を満たすだけの空 plan（seam の dispatch を見るテスト用）。"""
    return confinement.ConfinementPlan(
        project=Path("/proj"),
        read_roots=(),
        write_roots=(),
        settings_scrubbed=True,
        grants_egress_credential=False,
    )


class _StubWorker:
    """``ConfinedWorker`` の型を満たすだけのハンドル（停止規律は各 enforcement のテストが見る）。"""

    name = "stub"

    async def astop(self) -> None: ...

    async def kill(self) -> None: ...

    async def wait(self) -> int:
        return 0


def test_tool_roots_reach_the_enforcement_through_the_seam(monkeypatch):
    """#1733: verb の ``tool_roots`` 宣言が ``reexec_confined`` → ``run_confined`` → run まで届く。

    seam のどこか 1 段で落とすと、宣言は書かれているのに grant が出ず、confined 子は本番で
    初めて自分の tool を読めずに落ちる（#1733 の障害そのもの）。3 段まとめてここで固定する。
    """
    monkeypatch.delenv(confinement.IN_CONTAINER_ENV, raising=False)
    seen: list[dict] = []

    def _run(*_a, **kwargs) -> int:
        seen.append(kwargs)
        return 0

    stub = confinement.Enforcement(name="stub", plan=_stub_plan, run=_run)
    monkeypatch.setattr(confinement, "_resolve_enforcement", lambda enforcement: stub)
    tool_roots = (Path("/opt/managed-tool"),)

    assert confinement.reexec_confined(["husky", "chat"], project_dir="/proj", tool_roots=tool_roots) == 0
    assert seen[0]["tool_roots"] == tool_roots


async def test_tool_roots_reach_the_enforcement_on_the_launch_path(monkeypatch):
    """#1733: ``launch_confined``（persistent worker）も同じ宣言を運ぶ。"""
    seen: list[dict] = []

    async def _launch(*_a, **kwargs) -> confinement.ConfinedWorker:
        seen.append(kwargs)
        return _StubWorker()

    stub = confinement.Enforcement(name="stub", plan=_stub_plan, launch=_launch)
    monkeypatch.setattr(confinement, "_resolve_enforcement", lambda enforcement: stub)
    tool_roots = (Path("/opt/managed-tool"),)

    await confinement.launch_confined(
        ["shepherd", "listen-worker"], project_dir="/proj", name="cn", tool_roots=tool_roots
    )
    assert seen[0]["tool_roots"] == tool_roots


def test_child_owns_user_scope_resolves_from_active_enforcement(monkeypatch):
    """解決ヘルパは ``DOGGIES_CONFINEMENT`` 経由で現在の enforcement の宣言を返す（#1565）。

    confined 子はこの env（seatbelt/bwrap は ``os.environ`` を引き継ぐ）と ``sys.platform`` だけで
    判定できる必要がある — 子は ``ConfinementPlan`` を再構成しないため。real の登録済み enforcement
    はすべて ``False``（退役済みの専用ユーザー方式（windows.py。〜#1767 S5b）だけが ``True`` を
    宣言していた）ので、``True`` 側はスタブ enforcement で検証する。
    """
    monkeypatch.setenv(confinement.CONFINEMENT_ENV, "seatbelt")
    assert confinement.child_owns_user_scope() is False

    # plan はこのテストでは呼ばれない。型を合わせるためだけに既存の実装を再利用する。
    stub = confinement.Enforcement(name="stub", plan=seatbelt.confinement_plan, child_owns_user_scope=True)
    monkeypatch.setattr(confinement, "_resolve_enforcement", lambda name: stub)
    assert confinement.child_owns_user_scope() is True


def test_child_owns_user_scope_falls_back_to_false_when_unresolvable(monkeypatch):
    """未知の enforcement 名では ``False``（= user scope へ書かない安全側）に倒す（#1565）。

    read-only な問い合わせなので ``run_confined`` のような fail-closed 例外は投げない。
    """
    monkeypatch.setenv(confinement.CONFINEMENT_ENV, "no-such-enforcement")
    assert confinement.child_owns_user_scope() is False


def test_user_skills_dir_resolves_a_symlinked_home(tmp_path):
    """symlink 配下の $HOME でも **解決済み**パスを返す（#1518 / #1455 と同型の正規化差）。

    macOS の ``/tmp`` は ``/private/tmp`` への symlink で、UAT の fixture HOME はそこに建つ。
    未解決のまま返すと seatbelt の allow / bwrap の bind が**カーネルが照合しないパス**を
    名指しし、skills が読めない = #1518 の症状が「allow は書いてあるのに効かない」形で再発する。
    """
    real = tmp_path / "real"
    (real / ".claude" / "skills").mkdir(parents=True)
    link = tmp_path / "link"
    make_dir_link(link, real)

    got = confinement.user_skills_dir("claude", home=link)

    assert got == real.resolve() / ".claude" / "skills"
    assert link.resolve() not in got.parents or got.is_absolute()  # 解決済みの絶対パス
    assert str(link) not in str(got), "未解決の symlink パスを名指ししている"


def test_user_skills_dir_is_resolved_for_the_real_home():
    """``home`` 省略（本番経路）でも解決済み。``ConfinementPlan.can_read`` の前提と揃える。"""
    for backend in ("claude", "codex"):
        got = confinement.user_skills_dir(backend)
        assert got == got.resolve()


# ---------------------------------------------------------------------------
# child_env: 子へ渡す env の allowlist（#1598）
# ---------------------------------------------------------------------------
#
# 実行時の不変則（egress 資格情報が実際に子へ渡らない）は canary の launch layer #15 が
# 製品の run 経路を 1 往復させて見る。ここが固定するのは、その経路が乗っている**規則そのもの**
# — 何を通し、何を落とし、宣言（plan）がどこから導かれるか。


def test_child_env_keeps_only_allowlisted_names(monkeypatch):
    """host に何が居合わせても、``PASSTHROUGH_ENV`` に無い名前は子へ届かない（#1598 AC-5）。

    allowlist が denylist へ退化していないことの検査でもある。引き算で実装すると、ここで
    立てている「誰も知らない名前」が素通りする。
    """
    monkeypatch.setenv("PATH", "/usr/bin")
    monkeypatch.setenv("DOGGIES_CANARY_UNKNOWN_ENV", "should-not-pass")
    monkeypatch.setenv("SLACK_BOT_USER_OAUTH_TOKEN", "xoxb-secret")

    env = confinement.child_env({})

    assert env["PATH"] == "/usr/bin"
    assert "DOGGIES_CANARY_UNKNOWN_ENV" not in env
    assert "SLACK_BOT_USER_OAUTH_TOKEN" not in env


def test_child_env_hands_the_host_build_without_widening_the_allowlist(monkeypatch):
    """host の版は doggies 自身が足す値として渡り、``PASSTHROUGH_ENV`` には無い（#3707 AC-5）。"""
    from doggies.services import build_identity

    value = {build_identity.BUILD_GIT_ENV: '{"root": "/r", "git": null, "git_error": "timeout"}'}
    monkeypatch.setattr(confinement, "build_git_handoff", lambda: value)

    env = confinement.child_env({})

    assert env[build_identity.BUILD_GIT_ENV] == value[build_identity.BUILD_GIT_ENV]
    assert build_identity.BUILD_GIT_ENV not in confinement.PASSTHROUGH_ENV


def test_child_env_survives_a_failing_build_probe(monkeypatch):
    """host で版の取得が例外で落ちても、子の env は組み立てる（犬の起動を止めない。#3707 AC-9）。"""
    from doggies.services import build_identity

    def boom() -> dict[str, str]:
        raise RuntimeError("broken metadata")

    monkeypatch.setattr(confinement, "build_git_handoff", boom)

    env = confinement.child_env({})

    assert env[confinement.IN_CONTAINER_ENV] == "1"
    assert build_identity.BUILD_GIT_ENV not in env


#: 落とすと壊れる（あるいは静かに劣化する）ので **必ず子へ渡す**名前と、その理由。
#:
#: - LLM 認証 4 つは意図的な grant（#1598 AC-4 / #886 / #862）。とくに ``OPENAI_*`` の 2 つは
#:   #1598 以前 ``_confined_env`` に一度も現れず ``{**os.environ}`` の副産物として渡っていたため、
#:   allowlist 化で最も落としやすい。落とすと codex backend だけが静かに壊れる
#: - ``DOGGIES_CONFINEMENT`` は confined 子**自身**の ``child_owns_user_scope()`` が読む
#:   （#1598 AC-9 / #1565）。子は plan を再構成せず この env と ``sys.platform`` だけで判定するので、
#:   落とすと host の明示 override が子で失われる
#: - ``PATH`` は Step 0 の実測で唯一 fail-loud だったもの（codex CLI が shebang の ``node`` を
#:   PATH 解決する）
_MUST_REACH_THE_CHILD = (
    "PATH",
    "ANTHROPIC_API_KEY",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
    confinement.CONFINEMENT_ENV,
)


@pytest.mark.parametrize("name", _MUST_REACH_THE_CHILD)
def test_child_env_passes_the_names_the_child_needs(name, monkeypatch):
    """子が必要とする env は allowlist を通る（理由は ``_MUST_REACH_THE_CHILD`` を参照）。"""
    monkeypatch.setenv(name, f"value-of-{name}")
    backend = "codex" if name.startswith("OPENAI_") else "claude"
    assert confinement.child_env({}, backend)[name] == f"value-of-{name}", f"{name} が子へ渡らない"


def test_child_env_never_reads_or_passes_claude_credentials_to_codex(monkeypatch, tmp_path):
    from doggies.services.llm import auth

    monkeypatch.setenv("ANTHROPIC_API_KEY", "claude-secret")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "claude-token")
    monkeypatch.setenv("OPENAI_API_KEY", "codex-secret")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://openai.invalid")
    monkeypatch.setattr(auth, "claude_oauth_token_env", lambda: pytest.fail("Codex must not read Claude Keychain"))

    env = confinement.child_env({}, "codex")
    assert env["OPENAI_API_KEY"] == "codex-secret"
    assert env["OPENAI_BASE_URL"] == "https://openai.invalid"
    assert "ANTHROPIC_API_KEY" not in env
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in env
    assert "ANTHROPIC_API_KEY" not in bwrap._confined_env(tmp_path, "codex")  # noqa: SLF001


def test_child_env_filters_codex_credentials_from_claude(monkeypatch):
    from doggies.services.llm import auth

    monkeypatch.setenv("ANTHROPIC_API_KEY", "claude-secret")
    monkeypatch.setenv("OPENAI_API_KEY", "codex-secret")
    monkeypatch.setattr(auth, "claude_oauth_token_env", lambda: {})

    env = confinement.child_env({}, "claude")
    assert env["ANTHROPIC_API_KEY"] == "claude-secret"
    assert "OPENAI_API_KEY" not in env


def test_child_env_rejects_unknown_backend_before_resolving_credentials(monkeypatch):
    from doggies.services.llm import auth

    monkeypatch.setattr(auth, "claude_oauth_token_env", lambda: pytest.fail("must not read secrets"))
    with pytest.raises(ValueError, match="unsupported backend"):
        confinement.child_env({}, "unknown")


def test_child_env_overrides_win_over_the_host_value(monkeypatch):
    """enforcement が自分で決める値（redirect 先等）は host の同名 env より優先する。"""
    monkeypatch.setenv("HOME", "/host/home")
    assert confinement.child_env({"HOME": "/child/home"})["HOME"] == "/child/home"


def test_child_env_always_sets_the_confinement_sentinel(monkeypatch, tmp_path):
    """``IN_CONTAINER_ENV`` は呼び出し側の申告ではなく ``child_env`` が立てる。

    enforcement によらず必ず要る不変則（nested confine の fail-fast 安全弁）なので、
    呼び出し側に任せると新しい enforcement が忘れても誰も気づかない。
    """
    monkeypatch.delenv(confinement.IN_CONTAINER_ENV, raising=False)
    assert confinement.child_env({})[confinement.IN_CONTAINER_ENV] == "1"
    assert bwrap._confined_env(tmp_path / "session")[confinement.IN_CONTAINER_ENV] == "1"  # noqa: SLF001


def test_child_env_records_dropped_names_without_values(tmp_path, monkeypatch):
    """落とした env の **名前** が RunLog に残り、**値はどこにも現れない**（#1598 AC-10）。

    目的は検知ではなく相関 — 後から「env が原因かもしれない不具合」が報告されたとき、その run で
    何が落ちていたかを追えるようにする（#1568 の ``skill_unresolved`` と同型の位置づけ）。
    """
    monkeypatch.setenv("DOGGIES_CANARY_UNKNOWN_ENV", "top-secret-value")

    with RunLog(cwd=tmp_path, dog="shepherd", run_kind="lead") as runlog:
        confinement.child_env({})

    rows = [json.loads(line) for line in runlog.events_path.read_text(encoding="utf-8").splitlines()]
    filtered = [r for r in rows if r["event"] == "confined_env_filtered"]
    assert len(filtered) == 1, "落とした env の記録が 1 行だけ残る"
    assert "DOGGIES_CANARY_UNKNOWN_ENV" in filtered[0]["payload"]["dropped"]
    assert "top-secret-value" not in runlog.events_path.read_text(encoding="utf-8"), "値を記録している"


# ---------------------------------------------------------------------------
# grants_egress_credential: allowlist からの導出（#1598 AC-8）
# ---------------------------------------------------------------------------

#: enforcement 名 → ``ConfinementPlan.grants_egress_credential`` を allowlist から**導出するか**。
#:
#: ``Enforcement.child_owns_user_scope`` を ``test_contract.py`` が全登録 enforcement について
#: 固定しているのと同じ趣旨で、**4 つ目の enforcement を足す人に必ず答えさせる**ための表。
#: これが無いと、新しい enforcement がリテラル ``False`` を書いてもスイートは緑のままになる
#: — #1598 が潰そうとしている「宣言と実態の乖離」そのものである。
#:
#: 退役済みの専用ユーザー方式（windows.py。〜#1767 S5b）は ``False``（＝導出しない）を宣言して
#: いた。env を暗黙に継承せず ``build_inner_command`` が base64 PowerShell へ 2 つだけ埋め込む
#: 別機構だったため（#1555 / #1602）、リテラル ``False`` が実態と食い違っていなかった。
#: windows-tool-gate は子へ渡す env を child_env（allowlist）で組むので導出が効く。
_DERIVES_EGRESS_FLAG: dict[str, bool] = {
    "seatbelt": True,
    "bwrap": True,
    "windows-tool-gate": True,
}


def test_every_registered_enforcement_declares_whether_it_derives_the_flag():
    """登録済み enforcement **全件**が導出の有無を宣言している（宣言漏れで CI を止める）。"""
    assert set(_DERIVES_EGRESS_FLAG) == set(confinement.enforcements())


def test_grants_egress_credential_is_false_for_the_shipped_allowlist():
    """出荷している allowlist は egress 資格情報を 1 つも含まない。"""
    assert confinement.grants_egress_credential() is False


def test_deriving_enforcements_follow_the_allowlist_into_their_plan(monkeypatch, tmp_path):
    """**導出であってリテラルではない**ことの検査（#1598 AC-6 / AC-8）。

    #1598 以前は 3 実装とも ``grants_egress_credential=False`` のハードコードで、テストも
    ``assert ... is False`` を見るだけだったので、env 構築の実態と無関係に常に自明に通っていた。
    allowlist を汚したとき、導出すると宣言した enforcement の plan が**全て** ``True`` へ動くことを
    固定する（片方だけ導出に切り替えても、もう片方がリテラルのまま残れば落ちる）。
    """
    monkeypatch.setattr(confinement, "PASSTHROUGH_ENV", (*confinement.PASSTHROUGH_ENV, "AWS_SECRET_ACCESS_KEY"))
    builders = {
        "seatbelt": seatbelt.confinement_plan,
        "bwrap": bwrap.confinement_plan,
        "windows-tool-gate": windows_tool_gate.plan,
    }
    for name, derives in _DERIVES_EGRESS_FLAG.items():
        if not derives:
            continue
        plan = builders[name](project=tmp_path, session_tmp=tmp_path)
        assert plan.grants_egress_credential is True, f"{name} が allowlist から導出していない"


# ---------------------------------------------------------------------------
# interpreter_roots: uv の別名ディレクトリを落とさない（#1609）
# ---------------------------------------------------------------------------


def plant_aliased_interpreter(tmp_path: Path, monkeypatch) -> tuple[Path, Path, Path]:
    """uv が作る「minor 版の別名ディレクトリ」経由の venv を模す（#1609）。

    実測した連鎖（``uv 0.12.1`` の新規インストール）をそのまま再現する::

        {venv}/bin/python3  ->  python                                  (相対・同一 dir)
        {venv}/bin/python   ->  {store}/cpython-3.12-{arch}/bin/python3.12
        {store}/cpython-3.12-{arch}  ->  {store}/cpython-3.12.13-{arch}  (dir symlink)

    ``pyvenv.cfg`` の ``home`` は**別名側**を指す（実測）。これが windows で別名を拾う唯一の
    経路である（``Scripts\\python.exe`` は実体コピーで symlink 連鎖が無く、``sys.base_prefix``
    は正規化された綴りを返すため）。

    戻り値は ``(venv_root, alias_root, resolved_root)``。
    """
    store = tmp_path / "store"
    resolved_root = store / "cpython-3.12.13-macos-aarch64-none"
    (resolved_root / "bin").mkdir(parents=True)
    (resolved_root / "bin" / "python3.12").touch()
    alias_root = store / "cpython-3.12-macos-aarch64-none"
    make_dir_link(alias_root, resolved_root)

    venv_root = tmp_path / ".venv"
    (venv_root / "bin").mkdir(parents=True)
    make_symlink(venv_root / "bin" / "python", alias_root / "bin" / "python3.12")
    make_symlink(venv_root / "bin" / "python3", "python")  # 相対 symlink（uv の実際の形）
    (venv_root / "pyvenv.cfg").write_text(f"home = {alias_root / 'bin'}\n", encoding="utf-8")

    monkeypatch.setattr(sys, "executable", str(venv_root / "bin" / "python3"))
    monkeypatch.setattr(sys, "prefix", str(venv_root))
    monkeypatch.setattr(sys, "base_prefix", str(resolved_root))  # Python は正規化した綴りを返す
    return venv_root, alias_root, resolved_root


def test_interpreter_roots_include_the_alias_hop_not_just_the_resolved_root(tmp_path, monkeypatch):
    """別名ディレクトリの綴りが root 集合に入る（#1609 AC-1 の土台）。

    ``.resolve()`` 1 発だと末端（``3.12.13``）まで畳むので別名が落ち、カーネルが exec の過程で
    別名を stat したときに seatbelt は EPERM、bwrap は ENOENT になる。
    """
    venv_root, alias_root, resolved_root = plant_aliased_interpreter(tmp_path, monkeypatch)

    roots = confinement.interpreter_roots(runtime_root=venv_root)

    assert alias_root in roots, "別名 hop が落ちている（これが #1609 の穴）"
    assert resolved_root in roots, "解決済み root が落ちている"
    assert venv_root not in roots, "runtime_root 配下を返している"


def test_interpreter_roots_reads_the_raw_pyvenv_home_for_windows(tmp_path, monkeypatch):
    """``pyvenv.cfg`` の ``home`` の**生値**から別名を拾う（#1609。windows の唯一の経路）。

    windows の venv は ``Scripts\\python.exe`` が symlink ではなく実体コピーなので
    ``sys.executable`` の連鎖が 1 hop で終わる。``sys.base_prefix`` は Python が正規化した綴りを
    返すため別名が消える。したがって ``home`` を生で読まないと別名を拾う経路が無い。
    """
    venv_root, alias_root, resolved_root = plant_aliased_interpreter(tmp_path, monkeypatch)
    # windows 相当: executable は venv 内の実体コピー（symlink ではない）
    scripts = tmp_path / ".venv" / "Scripts"
    scripts.mkdir(parents=True)
    (scripts / "python.exe").touch()
    monkeypatch.setattr(sys, "executable", str(scripts / "python.exe"))
    monkeypatch.setattr(sys, "platform", "win32")
    (venv_root / "pyvenv.cfg").write_text(f"home = {alias_root}\n", encoding="utf-8")

    roots = confinement.interpreter_roots(runtime_root=tmp_path / ".venv")

    assert alias_root in roots, "pyvenv.cfg の home 経由で別名を拾えていない"
    assert resolved_root in roots


def test_interpreter_roots_is_unchanged_without_an_alias(tmp_path, monkeypatch):
    """別名が無い環境では従来と同じ 1 root を返す（#1609 AC-8 の回帰防止）。

    検証機の python store が古い uv 産で別名を持たず、#1609 が「macOS で再現しない」と見えて
    いたのはこれが理由。**別名の無い環境で root 集合が増えてはならない**（deny-default を
    無意味に広げないため）。
    """
    store = tmp_path / "store"
    real_root = store / "cpython-3.12.9-macos-aarch64-none"
    (real_root / "bin").mkdir(parents=True)
    (real_root / "bin" / "python3.12").touch()
    venv_root = tmp_path / ".venv"
    (venv_root / "bin").mkdir(parents=True)
    make_symlink(venv_root / "bin" / "python", real_root / "bin" / "python3.12")  # 別名を経由しない
    (venv_root / "pyvenv.cfg").write_text(f"home = {real_root / 'bin'}\n", encoding="utf-8")
    monkeypatch.setattr(sys, "executable", str(venv_root / "bin" / "python"))
    monkeypatch.setattr(sys, "prefix", str(venv_root))
    monkeypatch.setattr(sys, "base_prefix", str(real_root))

    assert confinement.interpreter_roots(runtime_root=venv_root) == [real_root]


def test_interpreter_roots_survives_a_symlink_loop(tmp_path, monkeypatch):
    """循環 symlink で無限ループしない（``_MAX_SYMLINK_HOPS`` の安全弁）。"""
    venv_root = tmp_path / ".venv"
    (venv_root / "bin").mkdir(parents=True)
    a = venv_root / "bin" / "a"
    b = venv_root / "bin" / "b"
    make_symlink(a, b)
    make_symlink(b, a)
    monkeypatch.setattr(sys, "executable", str(a))
    monkeypatch.setattr(sys, "prefix", str(venv_root))
    monkeypatch.setattr(sys, "base_prefix", str(venv_root))

    assert confinement.interpreter_roots(runtime_root=venv_root) == []  # 返らずに落ちないこと


def test_interpreter_roots_treats_an_unreadable_pyvenv_cfg_as_absent(tmp_path, monkeypatch):
    """``pyvenv.cfg`` が読めない場合は「無い」として扱う（#1640 の分岐と同じ姿勢）。"""
    venv_root = tmp_path / ".venv"
    (venv_root / "bin").mkdir(parents=True)
    (venv_root / "bin" / "python").touch()
    monkeypatch.setattr(sys, "executable", str(venv_root / "bin" / "python"))
    monkeypatch.setattr(sys, "prefix", str(venv_root))
    monkeypatch.setattr(sys, "base_prefix", str(venv_root))

    real_read_text = Path.read_text

    def deny(self, *args, **kwargs):
        if self.name == "pyvenv.cfg":
            raise PermissionError(1, "Operation not permitted")
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", deny)

    assert confinement.interpreter_roots(runtime_root=venv_root) == []  # 例外で落ちない


def test_conversation_session_tmp_is_declared_by_os_native_enforcements(monkeypatch):
    """#2451: seatbelt / bwrap / windows-tool-gate は会話の session tmp を host に教える。"""
    for name in ("seatbelt", "bwrap", "windows-tool-gate"):
        assert confinement.enforcements()[name].session_tmp is not None, name


@pytest.mark.parametrize("explicit", [False, True])
def test_removed_windows_enforcement_is_rejected_before_spawn(monkeypatch, tmp_path, explicit):
    """削除した方式の指定を既定方式へ黙って読み替えない。"""
    old_name = "windows-appcontainer"
    monkeypatch.setenv(confinement.CONFINEMENT_ENV, old_name)
    monkeypatch.setattr(windows_tool_gate, "_prepare", lambda *a, **kw: pytest.fail("未知の方式では起動準備しない"))
    assert old_name not in confinement.enforcements()
    with pytest.raises(click.ClickException, match="未知の confinement enforcement"):
        confinement.run_confined(["husky", "chat"], project_dir=tmp_path, enforcement=old_name if explicit else None)
