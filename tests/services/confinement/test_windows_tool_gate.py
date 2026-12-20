"""Windows tool-gate の宣言、起動、会話継続の契約テスト。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import click
import pytest

from doggies.services import confinement
from doggies.services.confinement import child_stderr, windows_tool_gate as wtg
from doggies.services.runlog import HANDOFF_ENV, RunLog

# ---------------------------------------------------------------------------
# env-plan 契約（confinement/__init__.py の TOOL_GATE_ROOTS_ENV / serialize / active）
# ---------------------------------------------------------------------------


def test_serialize_and_active_round_trip(monkeypatch, tmp_path):
    read_roots = (tmp_path / "project", tmp_path / "runtime")
    write_roots = (tmp_path / "project",)

    raw = confinement.serialize_tool_gate_roots(read_roots, write_roots)
    monkeypatch.setenv(confinement.TOOL_GATE_ROOTS_ENV, raw)

    result = confinement.active_tool_gate_roots()

    assert result == (read_roots, write_roots)


def test_serialize_is_json_with_str_paths(tmp_path):
    raw = confinement.serialize_tool_gate_roots((tmp_path,), (tmp_path,))
    data = json.loads(raw)
    assert data == {"read": [str(tmp_path)], "write": [str(tmp_path)]}


def test_active_tool_gate_roots_is_none_when_env_absent(monkeypatch):
    monkeypatch.delenv(confinement.TOOL_GATE_ROOTS_ENV, raising=False)
    assert confinement.active_tool_gate_roots() is None


def test_active_tool_gate_roots_is_none_when_env_empty(monkeypatch):
    monkeypatch.setenv(confinement.TOOL_GATE_ROOTS_ENV, "")
    assert confinement.active_tool_gate_roots() is None


def test_active_tool_gate_roots_is_none_on_malformed_json(monkeypatch):
    monkeypatch.setenv(confinement.TOOL_GATE_ROOTS_ENV, "{not valid json")
    assert confinement.active_tool_gate_roots() is None


def test_active_tool_gate_roots_is_none_on_missing_keys(monkeypatch):
    monkeypatch.setenv(confinement.TOOL_GATE_ROOTS_ENV, json.dumps({"read": ["/a"]}))  # "write" 欠落
    assert confinement.active_tool_gate_roots() is None


def test_active_tool_gate_roots_is_none_on_wrong_shape(monkeypatch):
    monkeypatch.setenv(confinement.TOOL_GATE_ROOTS_ENV, json.dumps({"read": "not-a-list", "write": []}))
    assert confinement.active_tool_gate_roots() is None


def test_tool_gate_roots_env_not_required_in_passthrough_allowlist():
    """``run`` は ``child_env`` の ``overrides`` 経由で渡すため allowlist へ足す必要が無い（S2 の設計判断）。

    誤って足されていても契約上は問題ないが、意図（overrides 経由）を明示する回帰ガードとして
    「無くても動く」ことを固定しておく。
    """
    assert confinement.TOOL_GATE_ROOTS_ENV not in confinement.PASSTHROUGH_ENV


# ---------------------------------------------------------------------------
# plan（wtg.confinement_plan を再利用。全 OS で評価できる純粋部分）
# ---------------------------------------------------------------------------


def test_plan_includes_project_and_excludes_sibling(fx):
    """#869 不変則: project は含み、兄弟テナントは含まない。"""
    plan = wtg.plan(project=fx.project, session_tmp=fx.session_tmp)
    assert plan.can_read(fx.project / "ok.txt") is True
    assert plan.can_write(fx.project / "out.txt") is True
    assert plan.can_read(fx.sibling_secret) is False
    assert plan.can_read(fx.tenant) is False


def test_plan_passes_through_tool_roots(fx, tmp_path):
    tool_root = tmp_path / "managed-tool"
    tool_root.mkdir()
    plan = wtg.plan(project=fx.project, session_tmp=fx.session_tmp, tool_roots=(tool_root,))
    assert plan.can_read(tool_root / "bin" / "node") is True
    # tool_roots は read+exec のみ grant（write は含まない。#1733 の不変則）。
    assert plan.can_write(tool_root / "bin" / "node") is False


# ---------------------------------------------------------------------------
# run（argv 置換・env 構築。共有の stderr tee runner（#2078）を monkeypatch で捕捉し実プロセスは
# 起こさない。tee 自体の挙動は test_child_stderr.py が実プロセスで検証する）
# ---------------------------------------------------------------------------


def test_run_substitutes_project_placeholder_and_spawns_a_plain_subprocess(fx, monkeypatch):
    captured: dict = {}

    def _fake_run(cmd, *, cwd, env):
        captured["cmd"] = list(cmd)
        captured["cwd"] = cwd
        captured["env"] = dict(env)
        return 0

    monkeypatch.setattr(child_stderr, "run_with_stderr_tee", _fake_run)

    code = wtg.run(["shepherd", "lead", confinement.PROJECT_PLACEHOLDER], project_dir=fx.project)

    assert code == 0
    # argv の末尾 2 要素が翻訳済み argv（PROJECT_PLACEHOLDER -> 実 project パス）。
    assert captured["cmd"][-3:] == ["shepherd", "lead", str(fx.project.resolve())]
    # 通常の argv リストで spawn する。
    assert isinstance(captured["cmd"], list)
    assert Path(captured["cwd"]) == fx.project.resolve()


def test_run_lets_hook_read_but_not_write_host_skills(fx, monkeypatch, tmp_path):
    """Junction 先の host skills は読み取りだけ許し、子の Python に __pycache__ を書かせない（#382）。"""
    captured: dict = {}
    skills_root = (tmp_path / "host-home" / ".claude" / "skills").resolve()
    (skills_root / "alpha").mkdir(parents=True)

    def _fake_run(cmd, *, cwd, env):
        captured["env"] = dict(env)
        return 0

    monkeypatch.setattr(child_stderr, "run_with_stderr_tee", _fake_run)
    monkeypatch.setattr(confinement, "user_skills_dir", lambda backend_name, home=None: skills_root)

    wtg.run(["shepherd", "lead", confinement.PROJECT_PLACEHOLDER], project_dir=fx.project)

    env = captured["env"]
    data = json.loads(env[confinement.TOOL_GATE_ROOTS_ENV])
    assert str(skills_root) in data["read"]
    assert str(skills_root) not in data["write"]
    assert env["PYTHONDONTWRITEBYTECODE"] == "1"
    # どう届けたかを、confined_entrypoint と並べて子の RunLog へ渡す（host に RunLog が無い経路）。
    rows = {row["event"]: row["payload"] for row in json.loads(env[HANDOFF_ENV])}
    assert "confined_entrypoint" in rows
    bridged = rows["child_skills_bridged"]
    assert bridged["backend"] == "claude"
    assert bridged["junction"] + bridged["copied"] == ["alpha"]


def test_run_builds_env_with_tool_gate_roots_and_in_container_sentinel(fx, monkeypatch):
    captured: dict = {}

    def _fake_run(cmd, *, cwd, env):
        captured["env"] = dict(env)
        return 0

    monkeypatch.setattr(child_stderr, "run_with_stderr_tee", _fake_run)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")

    wtg.run(["shepherd", "lead", confinement.PROJECT_PLACEHOLDER], project_dir=fx.project)

    env = captured["env"]
    # nested-confine の sentinel（child_env が必ず立てる）。
    assert env[confinement.IN_CONTAINER_ENV] == "1"
    # tool-gate の roots が焼かれている（S3 の backend hook が読む契約）。
    assert confinement.TOOL_GATE_ROOTS_ENV in env
    data = json.loads(env[confinement.TOOL_GATE_ROOTS_ENV])
    # run() が自前で作る使い捨て session_tmp の実パスは事前に知り得ないので、project が
    # read/write の両方に含まれることだけを確認する（#869: project は含み、兄弟は含まない）。
    assert str(fx.project.resolve()) in data["read"]
    assert str(fx.project.resolve()) in data["write"]
    # wtg._child_env をそのまま再利用しているので config-home リダイレクトも
    # 引き継ぐ（claude backend の既定）。
    assert env["CLAUDE_CONFIG_DIR"]
    # LLM 認証は allowlist で通る（意図的 grant）。
    assert env["ANTHROPIC_API_KEY"] == "sk-test"


def test_run_cleans_up_its_session_tmp(fx, monkeypatch):
    """run ごとに作った session tmp を finally で消す（#1552 と同じ寿命規律）。"""
    created: list[Path] = []

    def _fake_run(cmd, *, cwd, env):
        # spawn 時点でまだ session tmp が生きていること（CLAUDE_CONFIG_DIR が指す親）を記録する。
        config_dir = Path(env["CLAUDE_CONFIG_DIR"])
        created.append(config_dir.parent)
        assert config_dir.parent.is_dir()
        return 0

    monkeypatch.setattr(child_stderr, "run_with_stderr_tee", _fake_run)

    wtg.run(["shepherd", "lead", confinement.PROJECT_PLACEHOLDER], project_dir=fx.project)

    assert created, "stderr tee runner が呼ばれなかった"
    assert not created[0].exists(), "session tmp が run 後も残っている"


def test_run_accepts_and_ignores_pass_through_kwargs(fx, monkeypatch):
    """``hydrate_globs`` / ``image`` 等は受けるが本 enforcement では使わない（``conversation_id`` は使う）。"""

    def _fake_run(cmd, *, cwd, env):
        return 0

    monkeypatch.setattr(child_stderr, "run_with_stderr_tee", _fake_run)

    code = wtg.run(
        ["shepherd", "lead", confinement.PROJECT_PLACEHOLDER],
        project_dir=fx.project,
        hydrate_globs=("*.md",),
        image=None,
    )
    assert code == 0


def test_run_reuses_stable_session_tmp_for_conversation_id(fx, monkeypatch):
    """同じ ``conversation_id`` の連続 run は同じ session tmp を再利用し、消さない（#1662）。

    これが無いと 2 ターン目が 1 ターン目のセッションを ``--resume`` できず落ちる（実機で確認）。
    """
    seen: list[Path] = []

    def _fake_run(cmd, *, cwd, env):
        # config home（= session tmp 配下）の親 = session tmp を記録する。
        seen.append(Path(env["CLAUDE_CONFIG_DIR"]).parent)
        assert Path(env["CLAUDE_CONFIG_DIR"]).parent.is_dir()
        return 0

    monkeypatch.setattr(child_stderr, "run_with_stderr_tee", _fake_run)

    conv = "husky-chat::C:/proj/x"
    stable = wtg._conversation_session_tmp(conv)  # noqa: SLF001
    try:
        for _ in range(2):
            wtg.run(["husky", "chat", confinement.PROJECT_PLACEHOLDER], project_dir=fx.project, conversation_id=conv)
        assert len(seen) == 2
        assert seen[0] == seen[1] == stable, "同じ conversation_id で session tmp が再利用されていない"
        assert stable.exists(), "会話継続の session tmp が run 後に消えている（resume 状態が失われる）"
    finally:
        import shutil

        shutil.rmtree(stable, ignore_errors=True)


def test_run_returns_the_child_exit_code(fx, monkeypatch):
    monkeypatch.setattr(child_stderr, "run_with_stderr_tee", lambda cmd, *, cwd, env: 7)
    code = wtg.run(["shepherd", "lead", confinement.PROJECT_PLACEHOLDER], project_dir=fx.project)
    assert code == 7


# ---------------------------------------------------------------------------
# 子の実行ファイル（#3244）。選ぶ順は wtg._doggies_entrypoint と共有する
# ---------------------------------------------------------------------------


def _fake_runtime(monkeypatch, tmp_path, *, console_script: bool) -> Path:
    """``sys.executable`` を tmp の ``Scripts\\python.exe`` にし、PATH には別の ``doggies`` を置く。"""
    scripts = tmp_path / "venv" / "Scripts"
    scripts.mkdir(parents=True)
    (scripts / "python.exe").touch()
    if console_script:
        (scripts / "doggies.exe").touch()
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setattr(sys, "executable", str(scripts / "python.exe"))
    monkeypatch.setattr(wtg.shutil, "which", lambda name, *a, **k: r"C:\other\doggies.EXE")
    return scripts


def _run_capturing(fx, monkeypatch) -> dict:
    captured: dict = {}

    def _fake_run(cmd, *, cwd, env):
        captured["cmd"], captured["env"] = list(cmd), dict(env)
        return 0

    monkeypatch.setattr(child_stderr, "run_with_stderr_tee", _fake_run)
    wtg.run(["husky", "chat", confinement.PROJECT_PLACEHOLDER], project_dir=fx.project)
    return captured


def test_run_launches_the_console_script_of_its_own_runtime(fx, monkeypatch, tmp_path):
    """#3244 AC-4 / AC-6: tool-gate でも同じフォルダの ``doggies.exe`` を選び、選んだパスと順位を子へ渡す。

    host に RunLog が無い経路（husky / doberman の会話）なので、記録は子の env に載り、子の RunLog が書き写す。
    """
    scripts = _fake_runtime(monkeypatch, tmp_path, console_script=True)

    captured = _run_capturing(fx, monkeypatch)

    assert captured["cmd"][0] == str(scripts / "doggies.exe")
    # 2 行目は skills の届け方（child_skills_bridged。#382）。
    row, _bridged = json.loads(captured["env"][HANDOFF_ENV])
    assert row["event"] == "confined_entrypoint"
    assert row["payload"] == {
        "enforcement": "windows-tool-gate",
        "source": "runtime",
        "path": str(scripts / "doggies.exe"),
    }


def test_run_records_a_foreign_entrypoint_in_the_host_runlog_and_stderr(fx, monkeypatch, tmp_path, caplog):
    """#3244 AC-7: 自分の実行環境に無く PATH の doggies を使うと、``source: path`` が残り、host の stderr にも出る。

    host に RunLog がある経路（shepherd lead 等）では host の RunLog に書き、子へは渡さない（#3144）。
    """
    _fake_runtime(monkeypatch, tmp_path, console_script=False)

    with caplog.at_level("WARNING", logger=wtg.log.name):
        with RunLog(cwd=tmp_path, dog="shepherd", run_kind="lead") as runlog:
            captured = _run_capturing(fx, monkeypatch)

    assert captured["cmd"][0] == r"C:\other\doggies.EXE"
    assert HANDOFF_ENV not in captured["env"]
    rows = [json.loads(line) for line in runlog.events_path.read_text(encoding="utf-8").splitlines()]
    (event,) = [r for r in rows if r["event"] == "confined_entrypoint"]
    assert event["payload"] == {"enforcement": "windows-tool-gate", "source": "path", "path": r"C:\other\doggies.EXE"}
    assert any(r"C:\other\doggies.EXE" in record.getMessage() for record in caplog.records)


# ---------------------------------------------------------------------------
# enforcement（seam registry への登録形）
# ---------------------------------------------------------------------------


def test_enforcement_shape():
    enf = wtg.enforcement()
    assert enf.name == "windows-tool-gate"
    assert enf.isolation_class == "tool-layer"
    assert enf.run is wtg.run
    # launch は #1909 G1 で実装した（listen の advice / pre-meeting worker）。None に戻すと
    # Windows の listen が pre/in-meeting ごと起動不能に戻るので、実装の存在を契約として固定する。
    assert enf.launch is wtg.launch
    assert enf.child_owns_user_scope is False


def test_enforcement_is_registered():
    assert wtg.ENFORCEMENT_NAME in confinement.enforcements()
    enf = confinement.enforcements()[wtg.ENFORCEMENT_NAME]
    assert enf.run is wtg.run


def test_is_the_win32_platform_default():
    """win32 の既定。ほかの OS の既定ではない。"""
    assert confinement._DEFAULT_ENFORCEMENT_BY_PLATFORM["win32"] == wtg.ENFORCEMENT_NAME  # noqa: SLF001
    assert confinement._DEFAULT_ENFORCEMENT_BY_PLATFORM.get("darwin") != wtg.ENFORCEMENT_NAME  # noqa: SLF001
    assert confinement._DEFAULT_ENFORCEMENT_BY_PLATFORM.get("linux") != wtg.ENFORCEMENT_NAME  # noqa: SLF001


def test_explicit_selection_resolves_to_windows_tool_gate(monkeypatch):
    monkeypatch.setenv(confinement.CONFINEMENT_ENV, wtg.ENFORCEMENT_NAME)
    assert confinement.active_enforcement_name() == wtg.ENFORCEMENT_NAME


# ---------------------------------------------------------------------------
# Codex 通常ログインの配送（#2831）。本番と同じ _prepare を通し、同梱 CLI で子の判定を見る
# ---------------------------------------------------------------------------


def _codex_login(tmp_path: Path) -> Path:
    from tests.services.llm.test_codex_credentials import _auth

    host = tmp_path / "host-codex"
    host.mkdir()
    (host / "auth.json").write_text(_auth("A"), encoding="utf-8")
    return host


def _child_login_status(env: dict) -> int:
    import subprocess

    from doggies.services.llm import codex_credentials

    cli = codex_credentials.bundled_cli()
    return subprocess.run(
        [str(cli), "login", "status"], env=env, capture_output=True, check=False, timeout=30
    ).returncode


def _needs_bundled_codex():
    from doggies.services.llm import codex_credentials

    if codex_credentials.bundled_cli() is None:
        pytest.skip("同梱 Codex CLI が無い環境")


def test_run_delivers_access_only_codex_login_to_the_child(fx, monkeypatch, tmp_path):
    """#2831 AC-1（one-shot）: host はログイン済み・API キー無しで、子の同梱 CLI もログイン済みと判定する。"""
    _needs_bundled_codex()
    host = _codex_login(tmp_path)
    monkeypatch.setattr(confinement, "codex_home", lambda: host)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    seen: dict = {}

    def _fake_run(cmd, *, cwd, env):
        child_home = Path(env["CODEX_HOME"])
        seen["refresh"] = json.loads((child_home / "auth.json").read_text(encoding="utf-8"))["tokens"]["refresh_token"]
        seen["status"] = _child_login_status(env)
        return 0

    monkeypatch.setattr(child_stderr, "run_with_stderr_tee", _fake_run)
    wtg.run(["husky", "chat", confinement.PROJECT_PLACEHOLDER], project_dir=fx.project, backend_name="codex")
    assert seen == {"refresh": "", "status": 0}
    assert json.loads((host / "auth.json").read_text(encoding="utf-8"))["tokens"]["refresh_token"] == "R1"


def test_launch_delivers_codex_login_and_worker_exit_stops_the_watch(fx, monkeypatch, tmp_path):
    """#2831 AC-1（persistent）: worker も同じ配送を受け、終了時に見張りを止める。"""
    import asyncio

    _needs_bundled_codex()
    host = _codex_login(tmp_path)
    monkeypatch.setattr(confinement, "codex_home", lambda: host)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    seen: dict = {}

    class _Proc:
        async def wait(self):
            return 0

    async def _fake_exec(*cmd, cwd, env):
        seen["status"] = _child_login_status(env)
        return _Proc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_exec)

    async def _scenario():
        worker = await wtg.launch(
            ["shepherd", "listen", confinement.PROJECT_PLACEHOLDER],
            project_dir=fx.project,
            name="w",
            backend_name="codex",
        )
        relay = worker._relay  # noqa: SLF001
        assert relay is not None and relay.thread is not None and relay.thread.is_alive()
        assert await worker.wait() == 0
        return relay

    relay = asyncio.run(_scenario())
    assert seen == {"status": 0}
    assert relay.thread is not None and not relay.thread.is_alive()


def test_run_without_host_login_leaves_the_child_to_its_usual_guidance(fx, monkeypatch, tmp_path):
    """#2831 AC-3: host 未ログインなら見張りを作らず、子の通常の案内（`codex login`）に任せる。"""
    empty = tmp_path / "empty-codex"
    empty.mkdir()
    monkeypatch.setattr(confinement, "codex_home", lambda: empty)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    seen: dict = {}

    def _fake_run(cmd, *, cwd, env):
        seen["has_auth"] = (Path(env["CODEX_HOME"]) / "auth.json").exists()
        return 0

    monkeypatch.setattr(child_stderr, "run_with_stderr_tee", _fake_run)
    wtg.run(["husky", "chat", confinement.PROJECT_PLACEHOLDER], project_dir=fx.project, backend_name="codex")
    assert seen == {"has_auth": False}


@pytest.mark.parametrize(
    ("auth_json", "break_delivery", "outcome"),
    [
        ('{"auth_mode": "apikey", "OPENAI_API_KEY": "sk"}', False, "not_chatgpt_login"),
        ("{", False, "invalid_credentials"),
        (None, True, "delivery_failed"),
    ],
)
def test_run_stops_before_the_child_when_a_logged_in_host_cannot_deliver(
    fx, monkeypatch, tmp_path, auth_json, break_delivery, outcome
):
    """#2831 AC-3/AC-8: host にログインがあるのに配れないときは、子を起動せず理由の名前を添えて止める。"""
    from doggies.services.llm import auth_relay
    from doggies.services.runlog import RunLog

    host = _codex_login(tmp_path)
    if auth_json is not None:
        (host / "auth.json").write_text(auth_json, encoding="utf-8")
    if break_delivery:

        def _fail(self, value):
            raise OSError("disk full")

        monkeypatch.setattr(auth_relay.Delivery, "write", _fail)
    monkeypatch.setattr(confinement, "codex_home", lambda: host)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(child_stderr, "run_with_stderr_tee", lambda *a, **k: pytest.fail("子を起動しない"))
    with RunLog(cwd=fx.project, dog="husky", run_kind="chat") as log:
        with pytest.raises(click.ClickException, match=f"Codex の認証を準備できません（{outcome}）"):
            wtg.run(["husky", "chat", confinement.PROJECT_PLACEHOLDER], project_dir=fx.project, backend_name="codex")
    rows = [json.loads(line) for line in log.events_path.read_text(encoding="utf-8").splitlines()]
    relay_rows = [row["payload"] for row in rows if row["event"] == auth_relay.EVENT]
    assert {"provider": "codex", "outcome": outcome, "route": "host_subscription"} in relay_rows


def test_api_key_and_claude_routes_do_not_deliver_codex_login(fx, monkeypatch, tmp_path):
    """#2831 AC-6: API キーがある経路と Claude の経路は従来どおりで、Codex ログインを配らない。"""
    host = _codex_login(tmp_path)
    monkeypatch.setattr(confinement, "codex_home", lambda: host)
    envs: list[dict] = []

    def _fake_run(cmd, *, cwd, env):
        home = env.get("CODEX_HOME") or env["CLAUDE_CONFIG_DIR"]
        envs.append({**env, "has_codex_auth": (Path(home) / "auth.json").exists()})
        return 0

    monkeypatch.setattr(child_stderr, "run_with_stderr_tee", _fake_run)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    wtg.run(["husky", "chat", confinement.PROJECT_PLACEHOLDER], project_dir=fx.project, backend_name="codex")
    monkeypatch.delenv("OPENAI_API_KEY")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    wtg.run(["husky", "chat", confinement.PROJECT_PLACEHOLDER], project_dir=fx.project, backend_name="claude")
    assert [env["has_codex_auth"] for env in envs] == [False, False]
    assert envs[0]["OPENAI_API_KEY"] == "sk-test"
    assert envs[1]["ANTHROPIC_API_KEY"] == "sk-ant-test"
    assert "CLAUDE_CONFIG_DIR" in envs[1]


def test_run_stops_when_an_expired_login_cannot_be_refreshed(fx, monkeypatch, tmp_path):
    """#2831 AC-3: 期限切れで更新もできなければ、子を起動せず `expired_reauthenticate` で止める。"""
    from doggies.services.llm import auth_relay
    from tests.services.llm.test_codex_credentials import _auth

    host = tmp_path / "expired-codex"
    host.mkdir()
    (host / "auth.json").write_text(_auth("A", exp_in=-1), encoding="utf-8")
    monkeypatch.setattr(confinement, "codex_home", lambda: host)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(auth_relay, "refresh", lambda *_: "save_unconfirmed")
    monkeypatch.setattr(child_stderr, "run_with_stderr_tee", lambda *a, **k: pytest.fail("子を起動しない"))
    with pytest.raises(click.ClickException, match="expired_reauthenticate"):
        wtg.run(["husky", "chat", confinement.PROJECT_PLACEHOLDER], project_dir=fx.project, backend_name="codex")
