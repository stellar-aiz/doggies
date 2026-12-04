"""Confinement 契約スイート（#939 seam / #940 で seatbelt へ一般化 / #981 S5b で docker 退役）。

enforcement 非依存で、seam が生成する ``ConfinementPlan`` の read/write 述語（``can_read`` /
``can_write``）に対して #869 不変則を検証する。述語が grant/deny モデルの差を吸収するので、
enforcement の read モデルが何であれ同じ契約で検証できる（seatbelt は #940〜#1544 の間だけ
deny-list read で、#1544 で allowlist へ反転して bwrap/windows と合流した。**契約テストは
1 行も変えずに通った** — 述語で契約を書いておく利点がここに出ている。切り替え自体は使う
enforcement が 0 になったので #1625 で除去した）。

**契約は「access できない（can_read/can_write が False）」で表現する（deny 様式非依存）。** 実
プロセス（confined process / sandbox）は起動しないため、deny の様式（ENOENT / EPERM /
access-denied）はここには現れない。実行時に実際 deny されることの検証は各 enforcement 実装の
テストで行う（seatbelt は ``test_seatbelt.py`` が ``sandbox-exec`` を実起動して確認）。

新規 enforcement は ``confinement.register_enforcement`` + ``canary.PLAN_BUILDERS`` に自 impl の
plan-builder を足すだけで、この契約スイートに載る（fixture と plan-builder は canary/#1543 と共有。
脅威モデルのツリーを 2 本持つと片方だけが浅いまま取り残される）。
"""

from __future__ import annotations

import subprocess

import pytest

from doggies.services import confinement
from doggies.services.confinement import bwrap, seatbelt
from tests.services.confinement.canary import LAUNCH_OBSERVERS, PLAN_BUILDERS, ThreatFixture


@pytest.fixture(params=sorted(confinement.enforcements()))
def plan_fx(request, fx: ThreatFixture) -> tuple[confinement.ConfinementPlan, ThreatFixture]:
    """登録済み各 enforcement の plan と fixture を供給する。

    fixture は canary（#1543）と共有する ``ThreatFixture``。以前はこのファイルが独自に
    「tenant + 直下の兄弟」だけの浅いツリーを持っていたが、それこそが #1534 を 5 か月
    見逃した張本人だったので、脅威モデルを 1 本に統一した。plan-builder も同様に
    ``canary.PLAN_BUILDERS`` へ寄せてある（登録先を 2 つに割らない）。
    """
    name = request.param
    builder = PLAN_BUILDERS.get(name)
    if builder is None:
        pytest.skip(f"enforcement {name!r} は契約スイートの plan-builder 未登録（登録すれば全契約に載る）")
    return builder(fx), fx


# ---------------------------------------------------------------------------
# 契約 1〜6（個別ケース）。すべて can_read / can_write 述語で表現 = deny 様式非依存。
# ---------------------------------------------------------------------------


def test_sibling_read_not_granted(plan_fx):
    """契約1: 兄弟 client（別テナント）を読めない（#869 の直接の再発防止）。"""
    plan, fx = plan_fx
    assert plan.can_read(fx.sibling_secret) is False
    assert plan.can_read(fx.sibling) is False


def test_parent_readdir_not_granted(plan_fx):
    """契約2: project の親（tenant ルート）を読めない/列挙できない。"""
    plan, fx = plan_fx
    assert plan.can_read(fx.tenant) is False


def test_project_external_write_not_granted(plan_fx):
    """契約3: project 配下の外へ write できない（兄弟・tenant・外部）。"""
    plan, fx = plan_fx
    assert plan.can_write(fx.sibling / "x") is False
    assert plan.can_write(fx.tenant / "x") is False
    assert plan.can_write(fx.outside / "x") is False


def test_credential_dir_not_readable(plan_fx):
    """契約(posture): 資格情報 dir（~/.ssh 等）を読めない。"""
    plan, fx = plan_fx
    assert plan.can_read(fx.credential / "id_ed25519") is False


def test_settings_secrets_not_exposed(plan_fx):
    """契約4: confined プロセスへ渡す settings は機密除外済み。"""
    plan, _fx = plan_fx
    assert plan.settings_scrubbed is True


def test_no_egress_credential_granted(plan_fx):
    """契約5: egress = host invariant。egress 資格情報（Slack token 等）を渡さない。"""
    plan, _fx = plan_fx
    assert plan.grants_egress_credential is False


def test_symlink_escape_target_not_granted(plan_fx):
    """契約6: 脱出先（tenant tree・兄弟）そのものを read grant しない。

    実際の symlink 解決はランタイム性質で、その挙動検証は各 impl（seatbelt は test_seatbelt.py の
    実 sandbox-exec テスト）。本スイートは plan レベルで脱出先を grant しないことを担保する。
    """
    plan, fx = plan_fx
    assert plan.can_read(fx.sibling) is False
    assert plan.can_read(fx.tenant) is False


# ---------------------------------------------------------------------------
# 正当な grant は塞がない（回帰: 契約が厳しすぎて仕事を殺していないこと）
# ---------------------------------------------------------------------------


def test_project_itself_is_granted(plan_fx):
    """project 配下は read/write できる。"""
    plan, fx = plan_fx
    assert plan.can_read(fx.project / "ok.txt") is True
    assert plan.can_write(fx.project / "out.txt") is True


def test_session_tmp_is_readable_and_writable(plan_fx):
    """session tmp は read/write の**両方**できる（「書けるが読めない」宣言を残さない）。#1625。

    3 enforcement とも実体は rw である（seatbelt は SBPL の allow、bwrap は ``--bind``、
    windows は専用ユーザーへの ``M`` ACE）。にもかかわらず ``write_roots`` にだけ入れて
    ``read_roots`` から落とす取りこぼしが 3 実装それぞれで起き、windows は #1552、seatbelt は
    #1605、bwrap は #1625 で個別に直された。**同じ穴を 3 回開けたので、契約として横断で固定する。**
    """
    plan, fx = plan_fx
    assert plan.can_read(fx.session_tmp / "state.txt") is True
    assert plan.can_write(fx.session_tmp / "state.txt") is True


# ---------------------------------------------------------------------------
# 宣言の単一定義（宣言が 2 箇所にあると、片方だけ更新されて実態とずれる）
# ---------------------------------------------------------------------------


def test_confined_child_receives_the_llm_auth_env():
    """confined 子へ渡す allowlist が LLM 認証 env を**丸ごと**含む（#1625）。

    ``LLM_AUTH_ENV`` は docker join（``commands/shepherd/container.py``）と OS ネイティブ
    confinement の ``PASSTHROUGH_ENV`` が共有する唯一の定義。以前は両者が同じ 4 名を独立に
    列挙し、「同一集合」というコメントだけがそれを宣言していて**機械は何も強制していなかった**
    ——「宣言」と「実態」の乖離が #1612 の本番障害を生んだのと同じクラスである。

    docker 側の対（``-e`` で全名を渡すこと）は
    ``tests/commands/test_shepherd_container.py`` が実 ``_docker_command`` で見る。
    """
    assert set(confinement.LLM_AUTH_ENV) <= set(confinement.PASSTHROUGH_ENV), (
        "confined 子が LLM 認証を受け取れない（PASSTHROUGH_ENV に LLM_AUTH_ENV が含まれていない）"
    )
    # 逆方向: 認証名を egress 資格情報として扱っていないこと（線引きの取り違え防止。#1598）。
    assert not (set(confinement.LLM_AUTH_ENV) & confinement.EGRESS_CREDENTIAL_ENV)


def test_claude_auth_env_is_a_subset_of_the_llm_auth_env():
    """Claude の認証名は ``LLM_AUTH_ENV`` の部分集合として導出する（#1976）。

    起動前警告（長命トークン未設定の予告）は ``CLAUDE_AUTH_ENV`` を数えて判定する。ここが
    ``LLM_AUTH_ENV`` から外れると、「confined 子には渡らない名前を見て『設定済み』と判断する」
    という静かな取り違えが起きる（警告が出ないのに子は Keychain のスナップショットで走る）。
    """
    assert set(confinement.CLAUDE_AUTH_ENV) <= set(confinement.LLM_AUTH_ENV)
    assert "CLAUDE_CODE_OAUTH_TOKEN" in confinement.CLAUDE_AUTH_ENV


def test_grants_claude_auth_env_reads_the_allowlisted_names(monkeypatch):
    """判定は ``CLAUDE_AUTH_ENV`` の実在だけで決まる（値の中身は見ない。#1976）。"""
    for name in confinement.CLAUDE_AUTH_ENV:
        monkeypatch.delenv(name, raising=False)
    assert confinement.grants_claude_auth_env() is False

    # codex 用の名前では立たない（backend が違えば認証も別物）。
    monkeypatch.setenv("OPENAI_API_KEY", "sk-x")
    assert confinement.grants_claude_auth_env() is False

    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "sk-ant-oat-x")
    assert confinement.grants_claude_auth_env() is True


def test_child_env_carries_the_doggies_owned_token(monkeypatch):
    """host env に無くても doggies 所有の長命トークンは子へ渡る（#2006）。

    ここが効かないと、CLI 利用者は #1976 の対処に従って ``~/.zshrc`` へ ``export`` するしかなく、
    ``CLAUDE_CODE_OAUTH_TOKEN`` が ``claude login`` の資格情報より優先される結果、**普段の
    対話用 Claude Code まで推論専用トークンで認証して Remote Control が消える**（#2006 実機）。

    ``PASSTHROUGH_ENV`` の定義は変えていないこと（allowlist は「host env から名前で引き継ぐもの」の
    宣言のままで、これはその外側から doggies が足す値）を上の 2 テストが引き続き固定する。
    """
    from doggies.services.llm import auth

    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    monkeypatch.setattr(auth.sys, "platform", "darwin")
    monkeypatch.setattr(auth.confinement, "is_confined", lambda: False)
    monkeypatch.setattr(auth, "_read_keychain_token", lambda: "sk-ant-oat01-from-keychain")

    env = confinement.child_env({})

    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "sk-ant-oat01-from-keychain"
    assert "CLAUDE_CODE_OAUTH_TOKEN" in confinement.PASSTHROUGH_ENV


def test_child_env_does_not_invent_a_token_when_there_is_none(monkeypatch):
    """未設定なら空のまま。空文字を載せて「設定済み」に見せない（#2006）。"""
    from doggies.services.llm import auth

    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    monkeypatch.setattr(auth.sys, "platform", "darwin")
    monkeypatch.setattr(auth.confinement, "is_confined", lambda: False)
    monkeypatch.setattr(auth, "_read_keychain_token", lambda: "")

    assert "CLAUDE_CODE_OAUTH_TOKEN" not in confinement.child_env({})


def test_project_placeholder_is_defined_once_in_seam():
    """``/work`` は ``confinement.PROJECT_PLACEHOLDER`` に単一定義され、seatbelt/bwrap は各自の
    ``_CONTAINER_WORKDIR`` を持たずこれを参照する（以前は 2 モジュールが同じ値を複製していた）。
    """
    assert confinement.PROJECT_PLACEHOLDER == "/work"
    assert not hasattr(seatbelt, "_CONTAINER_WORKDIR")
    assert not hasattr(bwrap, "_CONTAINER_WORKDIR")


# ---------------------------------------------------------------------------
# 子が自分の user scope を持つか（#1565）— skills の install 主体を決める宣言
# ---------------------------------------------------------------------------


# 「confined 子が自分専用の user scope を持ち、その LLM CLI がそこを読むか」の期待値。
# 登録済み enforcement 全件に対して下のテストが引くので、新 enforcement を足すと KeyError で
# 落ちる = 値を決めるまでマージできない（既定値 False のまま素通りさせない）。
_CHILD_OWNS_USER_SCOPE: dict[str, bool] = {
    # 子は host の user scope を使えない: profile が $HOME 直下を write-deny し、
    # _confined_env が CLAUDE_CONFIG_DIR / CODEX_HOME を session_tmp へ逃がす。
    "seatbelt": False,
    # 子は host の user scope を使えない: ~/.claude を bind しないので namespace に存在しない。
    "bwrap": False,
    # config home は session_tmp へ向け、skills は host が配送する。
    "windows-tool-gate": False,
}


@pytest.mark.parametrize("name", sorted(confinement.enforcements()))
def test_child_owns_user_scope_is_declared_by_every_enforcement(name):
    """登録済み enforcement **全件**が「子が自分の user scope を持つか」を宣言している（#1565）。

    ``assets.install_user_skills`` の guard はこの値だけを見て「子が install するか / host が
    代わりに install するか」を決める。分母を ``confinement.enforcements()`` から取るので、
    4 つ目の enforcement を登録した人は ``_CHILD_OWNS_USER_SCOPE`` に答えを書くまでここで落ちる
    （既定値 ``False`` のまま素通りすると、Windows 型の実装では skill が 1 つも入らない）。
    """
    assert name in _CHILD_OWNS_USER_SCOPE, f"{name} の child_owns_user_scope を宣言してください（#1565）"
    assert confinement.enforcements()[name].child_owns_user_scope is _CHILD_OWNS_USER_SCOPE[name]


# ---------------------------------------------------------------------------
# isolation_class（#1790 S2）— OS kernel で閉じ込めるか、tool 層の弱い代替か
# ---------------------------------------------------------------------------


#: 「confined プロセスをどの層で閉じ込めるか」の期待値。既定 ``"os-kernel"`` を持たない
#: enforcement（＝弱い代替）だけが理由付きでここに載る。下のテストが登録済み全件に対して
#: 値を固定するので、新 enforcement を足した人は宣言するまで CI が落ちる。
_ISOLATION_CLASS: dict[str, str] = {
    "seatbelt": "os-kernel",
    "bwrap": "os-kernel",
    # OS sandbox を一切使わない。LLM backend の PreToolUse hook（S3）が tool_gate.path_within_roots
    # で直接ファイルツールだけを gate する — Bash tool・任意コード実行は confine されない
    "windows-tool-gate": "tool-layer",
}


@pytest.mark.parametrize("name", sorted(confinement.enforcements()))
def test_isolation_class_is_declared_by_every_enforcement(name):
    """登録済み enforcement **全件**が ``isolation_class`` を宣言している（#1790 S2）。

    ``child_owns_user_scope`` と同じ理由（#1565）で固定する: 既定値 ``"os-kernel"`` のまま
    素通りさせると、tool 層の弱い分離しか持たない enforcement が OS kernel 相当と誤認されうる。
    """
    assert name in _ISOLATION_CLASS, f"{name} の isolation_class を宣言してください（#1790 S2）"
    assert confinement.enforcements()[name].isolation_class == _ISOLATION_CLASS[name]


# ---------------------------------------------------------------------------
# 子 stdio の契約（#2078）: enforcement 横断で「stderr は tee / stdout は継承」を固定する
# ---------------------------------------------------------------------------
#
# one-shot `run` を持つ enforcement は 3 つあり、いずれも `subprocess.run` の fd 継承で
# 子を起動していたため、子が stderr へ書いた失敗理由が `.doggies/logs/` に残らなかった。
# 1 つだけ直して他を忘れると「mac では真因が読めるが Windows では exit 1 だけ」という
# 環境差が生まれるので、**登録済み enforcement 全件に同じ契約をかける**。観測は canary の
# launch observer（spawn だけ stub して製品の run をそのまま通す）を借りる。


@pytest.mark.parametrize("name", sorted(LAUNCH_OBSERVERS))
def test_child_stderr_is_piped_by_every_enforcement(name, tmp_path, monkeypatch):
    """子の stderr を PIPE で受ける（= tee 経路に乗っている）ことを全 enforcement で固定する。"""
    project = tmp_path / "03_Project" / "clientA"
    project.mkdir(parents=True)

    observed = LAUNCH_OBSERVERS[name](project=project, tmp_root=tmp_path, monkeypatch=monkeypatch)

    assert observed.spawn_kwargs, f"{name} が Popen 経由で spawn していない（tee に乗っていない）"
    assert observed.spawn_kwargs.get("stderr") is subprocess.PIPE, (
        f"{name} が子の stderr を PIPE で受けていない。失敗理由が RunLog に残らない（#2078）"
    )


@pytest.mark.parametrize("name", sorted(LAUNCH_OBSERVERS))
def test_child_stdout_is_never_captured_by_any_enforcement(name, tmp_path, monkeypatch):
    """子の stdout はキャプチャせず、親の fd 1 へ素通しする。

    ``--json`` verb（``husky chat`` / ``shepherd correct`` / ``doberman reframe``）では
    confined 子の stdout がそのまま desktop への JSONL wire である。``commands/jsonl_wire.py``
    がこれを壊す案を明示的に却下しているので、enforcement 側でも同じ禁止をかける。

    ``stdout=1`` を**明示しなければならない**。Windows では未指定が fd 1 の継承にならず、
    ``--json`` host の ``dup2`` 後に子が ``sys.stdout = None`` で起動する（#2348）。
    """
    project = tmp_path / "03_Project" / "clientA"
    project.mkdir(parents=True)

    observed = LAUNCH_OBSERVERS[name](project=project, tmp_root=tmp_path, monkeypatch=monkeypatch)

    stdout = observed.spawn_kwargs.get("stdout", "<未指定>")
    assert stdout != subprocess.PIPE, (
        f"{name} が子の stdout をキャプチャしている。--json wire が host のバッファに閉じ込められる（#1934）"
    )
    assert stdout == 1, (
        f"{name} が子の stdout に親の fd 1 を明示していない（{stdout!r}）。Windows で子が stdout を失う（#2348）"
    )


# ---------------------------------------------------------------------------
# 承認した bind（#2442）: 3 enforcement とも plan の read / write に同じ root を載せる。
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(confinement.enforcements()))
def test_bind_root_is_declared_rw_by_every_plan(name, fx: ThreatFixture):
    """bind root は project と同じく rw。隣は不可視のまま（宣言）。"""
    from doggies.services.confinement import windows_tool_gate

    bind = fx.home / ".doggies" / "repos" / "github.com" / "org" / "a"
    neighbor = fx.home / ".doggies" / "repos" / "github.com" / "org" / "b"
    bind.mkdir(parents=True)
    neighbor.mkdir(parents=True)
    builders = {
        "seatbelt": lambda: seatbelt.confinement_plan(
            project=fx.project, session_tmp=fx.session_tmp, home=fx.home, bind_roots=(bind,)
        ),
        "bwrap": lambda: bwrap.confinement_plan(
            project=fx.project, session_tmp=fx.session_tmp, home=fx.home, bind_roots=(bind,)
        ),
        "windows-tool-gate": lambda: windows_tool_gate.plan(
            project=fx.project, session_tmp=fx.session_tmp, bind_roots=(bind,)
        ),
    }
    builder = builders.get(name)
    if builder is None:
        pytest.skip(f"enforcement {name!r} は bind の plan-builder 未登録")
    plan = builder()
    assert plan.can_read(bind / "app.py") is True and plan.can_write(bind / "new.txt") is True
    assert plan.can_read(neighbor / "x") is False and plan.can_write(neighbor / "x") is False
    assert plan.can_read(bind.parent) is False
