"""macOS Seatbelt enforcement のテスト（#940 / epic #935 S2、#981 S5b で launch を追加）。

- profile 生成 / plan / コマンド組み立て / fail-closed: 全 OS で回る unit テスト
- 実行時 confinement: ``sandbox-exec`` を実起動し sibling が実際に EPERM で弾かれることを検証
  （macOS 限定）。fixture は ``canary.ThreatFixture``（祖先 4 階層まで張る脅威モデル）を
  共有する（#1543）。不変則の全項目を横断で回すのは ``test_canary.py``、ここは seatbelt 固有の
  deny 様式（EPERM / traversal の carve-out / パス別名）の実測に徹する
- persistent worker（``launch_seatbelt``/``SeatbeltWorker``）: fake subprocess での
  detached 起動 + astop/kill の単体テストに加え、macOS 限定で実 ``sandbox-exec`` プロセスを
  detached 起動して SIGTERM で実際に止まることを確認する実機スモークテスト（#981 S5b AC-5）
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import click
import pytest

from doggies.services import confinement
from doggies.services.confinement import _seatbelt_base_policy as base_policy
from doggies.services.confinement import seatbelt
from doggies.services.confinement.session_tmp import SessionTmp
from tests.commands.conftest import FakeAsyncProc
from tests.services.confinement import canary


# ---------------------------------------------------------------------------
# profile 生成 / plan（全 OS）
# ---------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform == "win32", reason="Seatbelt は macOS 専用")
def test_profile_starts_deny_default_and_grants_only_the_four_roots(tmp_path):
    """profile は ``(deny default)`` で始まり、read の allow は 4 root だけ（#1544 AC-2）。

    「兄弟を deny しているか」ではなく「**allow がこの 4 つしか無いか**」で見るのが要点。
    列挙漏れが fail-open だった denylist 方式と違い、deny-default では allow の集合そのものが
    posture である（新しい root を足す PR は必ずここで落ちる）。
    """
    home = tmp_path / "home"
    project = home / "OneDrive" / "03_Project" / "clientA"
    project.mkdir(parents=True)
    session_tmp = tmp_path / "tmp"

    prof = seatbelt.build_profile(project=project, session_tmp=session_tmp, home=home)
    lines = prof.splitlines()

    assert lines[0] == "(version 1)"
    assert "(deny default)" in lines
    assert "(allow default)" not in lines

    prefix = "(allow file-read* file-test-existence (subpath "
    roots = seatbelt.read_roots(project, session_tmp, home=home)
    assert {line for line in lines if line.startswith(prefix)} == {f'{prefix}"{r}"))' for r in roots}
    assert project.resolve() in roots
    assert project.parent.resolve() not in roots  # tenant tree は grant されない


@pytest.mark.skipif(sys.platform == "win32", reason="Seatbelt は macOS 専用")
def test_profile_grants_traversal_only_along_the_ancestor_chain(tmp_path):
    """traversal は ``path-ancestors`` で配り、祖先ツリーへ ``subpath`` で metadata を配らない（#1544）。

    #985（project へ至る stat を通さないと confined プロセスが起動時に EPERM crash する）は、
    #1544 以前は「project の親 tenant tree **全体**への ``file-read-metadata`` subpath allow」で
    満たしていた。その副作用として、**兄弟クライアントのファイル名とサイズが stat で見えていた**。
    ``path-ancestors`` は祖先の**鎖**（``/`` → … → root）だけを許すので、#985 を満たしたまま
    厳密に狭い。

    ここが pin するのは **doggies が生成する行の形**である。実際に兄弟の stat が塞がることは
    ``test_runtime_traversal_stops_at_the_ancestor_chain`` が実 ``sandbox-exec`` で見る
    （vendored platform defaults が ``/private/var`` へ subpath metadata を配っており、pytest の
    ``tmp_path`` はその配下に建つので、**この fixture の上では実行時の差が出ない**）。
    """
    home = tmp_path / "home"
    project = home / "OneDrive" / "L1" / "L2" / "03_Project" / "clientA"
    project.mkdir(parents=True)
    session_tmp = tmp_path / "tmp"

    lines = seatbelt.build_profile(project=project, session_tmp=session_tmp, home=home).splitlines()

    # 各 readable root への traversal は path-ancestors 形式でちょうど 1 行ずつ。
    for root in seatbelt.read_roots(project, session_tmp, home=home):
        assert f'(allow file-read-metadata file-test-existence (path-ancestors "{root}"))' in lines

    # fixture ツリーを名指しする subpath 形式の metadata allow が 1 行も無いこと（＝旧実装の形）。
    # vendored の ``(allow file-read-metadata (subpath "/private/var"))`` 等は fixture のパス文字列を
    # 含まないので、この検査は upstream 由来の行を巻き込まない。
    leaked = [
        line
        for line in lines
        if "file-read-metadata" in line and "(subpath " in line and str(tmp_path.resolve()) in line
    ]
    assert leaked == [], f"祖先ツリーへ subpath で metadata を配っている（旧実装の形）: {leaked}"


def test_profile_omits_blanket_write_deny_so_the_base_policy_device_writes_survive(tmp_path):
    """``(deny file-write*)`` を書かない（#1544）。

    deny-default では write も既定拒否なので不要であり、かつ vendored base policy が
    ``/dev/null`` / ``/dev/tty`` / ``/dev/ttys*`` へ必要な write を allow しているので、その**後ろ**に
    blanket deny を置くと全部殺す（pty を失った CLI は起動しない）。この 1 行を「安全のため」
    足し直す誘惑が実在するので、テストで塞いでおく。
    """
    project = tmp_path / "03_Project" / "clientA"
    project.mkdir(parents=True)

    lines = seatbelt.build_profile(project=project, session_tmp=tmp_path / "tmp").splitlines()

    assert "(deny file-write*)" not in lines
    assert '(allow file-read* file-write* (literal "/dev/tty"))' in lines  # base policy 側が生きている


@pytest.mark.skipif(sys.platform == "win32", reason="Seatbelt は macOS 専用")
def test_profile_puts_the_credential_backstop_after_every_allow(tmp_path):
    """資格情報 dir の deny が profile の**最後**に来る（SBPL は最終マッチ勝ち）。

    deny-default なので構造的には冗長だが、readable root のうち skills と runtime は ``$HOME``
    配下に住む。将来それらの導出が広がったときに ``~/.ssh`` を巻き込まない backstop なので、
    **allow より後ろ**という位置が意味を持つ（前に置くと無効化される）。
    """
    home = tmp_path / "home"
    project = home / "OneDrive" / "03_Project" / "clientA"
    project.mkdir(parents=True)

    lines = seatbelt.build_profile(project=project, session_tmp=tmp_path / "tmp", home=home).splitlines()

    last_allow = max(i for i, line in enumerate(lines) if line.startswith("(allow "))
    for cred in seatbelt.credential_dirs(home):
        deny = f'(deny file-read* (subpath "{cred.resolve()}"))'
        assert deny in lines
        assert lines.index(deny) > last_allow


def test_profile_does_not_import_the_upstream_tmp_scratch_rules(tmp_path):
    """codex platform defaults の ``/tmp`` 系 scratch を取り込んでいない（#1544 AC-7）。

    upstream は ``/tmp`` `/private/tmp` `/var/tmp` `/private/var/tmp` を read/write 可にしており、
    そのままコピーすると「writable は project と session tmp だけ」という doggies の契約が壊れる。
    除外台帳（``_seatbelt_base_policy.EXCLUDED_RULES``）が実際に効いていることをここで固定する。
    """
    project = tmp_path / "03_Project" / "clientA"
    project.mkdir(parents=True)

    lines = seatbelt.build_profile(project=project, session_tmp=tmp_path / "tmp").splitlines()
    active = [line for line in lines if not line.lstrip().startswith(";")]

    # 台帳は vendored 本文から導出されるので、貼り替えを誤って除外マーカーを失うと**空になり**、
    # 下のループが 0 回で緑になる。分母の実在をここで押さえる。
    assert len(base_policy.EXCLUDED_RULES) >= len(base_policy.EXCLUDED_SCRATCH_ROOTS)

    for rule, _reason in base_policy.EXCLUDED_RULES:
        assert rule not in active, f"除外したはずの upstream ルールが活きている: {rule}"
    # 台帳とは独立の検査: scratch root への write が **どんな綴りでも**現れないこと
    # （upstream 由来の行を殺しても、我々が別の書き方で足し直せば AC-7 は破れる）。
    for root in base_policy.EXCLUDED_SCRATCH_ROOTS:
        assert not any(f'file-write* (subpath "{root}")' in line for line in active)


def test_profile_allows_network_to_preserve_the_previous_posture(tmp_path):
    """``(allow network*)`` が profile に載っている（#1544）。

    ``(deny default)`` は file だけでなく network も閉じるので、この 1 行が無いと confined な犬は
    LLM API へ到達できない。**それでいてユニットテストは全部緑のまま通る**（落ちるのは実 turn を
    回したときだけ）ので、行の存在をここで固定する。

    これは *network を開けた*行ではなく、``(allow default)`` 時代と同じ network 姿勢を維持する
    ための等価行である。network を絞る話は #1598 が持つ。
    """
    project = tmp_path / "03_Project" / "clientA"
    project.mkdir(parents=True)

    lines = seatbelt.build_profile(project=project, session_tmp=tmp_path / "tmp").splitlines()

    assert "(allow network*)" in lines


def test_profile_does_not_grant_other_runs_session_tmp(tmp_path, monkeypatch):
    """他 run の session tmp は grant されない（#1552 の不変則を deny-default で引き直す）。

    #1544 以前は sessions root を名指しで deny して自分の run だけ re-allow していた。deny-default
    ではその deny が構造的に冗長になったので**消してある**が、消して安全になったのではなく
    「grant しなければ読めない」に置き換わっただけである。実行時の deny は
    ``test_runtime_other_run_session_tmp_denied_and_tmp_root_not_writable`` が実測する。
    """
    monkeypatch.setattr(seatbelt.tempfile, "gettempdir", lambda: str(tmp_path))
    sessions_root = seatbelt._sessions_root()  # noqa: SLF001
    mine = sessions_root / "run-mine"
    other = sessions_root / "run-other"
    project = tmp_path / "03_Project" / "clientA"
    project.mkdir(parents=True)

    granted = seatbelt.read_roots(project, mine, home=tmp_path / "home")

    assert mine.resolve() in granted
    assert not any(other.resolve().is_relative_to(g) for g in granted), "別 run の session tmp が grant された"


def test_new_session_tmp_fails_closed_when_the_sessions_root_is_a_symlink(tmp_path, monkeypatch):
    """sessions root が symlink なら資格情報を置かずに止まる（#1552 の fail-closed）。

    共有 TMPDIR（``/tmp`` 等）では、他者が先に ``doggies-sessions`` という名前を握って
    symlink へすり替えられる。ここは ``.credentials.json`` / ``auth.json`` を seed する場所なので、
    掏り替えに気づかず seed するくらいなら起動を止める（このモジュールの fail-closed 姿勢）。

    ``mkdir(exist_ok=True)`` は symlink 先が実在ディレクトリなら**成功してしまう**ので、
    「作れたか」では検知できない。この guard を外す / ``resolve()`` を足すと静かに無効化される
    経路なので、テストで pin する。
    """
    host_tmp = tmp_path / "hosttmp"
    host_tmp.mkdir()
    elsewhere = tmp_path / "attacker"  # すり替え先（他者が読める場所の代役）
    elsewhere.mkdir()
    monkeypatch.setattr(seatbelt.tempfile, "gettempdir", lambda: str(host_tmp))
    try:
        (host_tmp / seatbelt.SESSIONS_DIRNAME).symlink_to(elsewhere, target_is_directory=True)
    except (OSError, NotImplementedError):  # Windows の非特権ユーザーは symlink を作れない
        pytest.skip("symlink を作成できない環境")

    with pytest.raises(click.ClickException) as excinfo:
        seatbelt._new_session_tmp()  # noqa: SLF001

    assert str(seatbelt._sessions_root()) in str(excinfo.value)  # noqa: SLF001 — どこが疑わしいか言える
    assert list(elsewhere.iterdir()) == [], "すり替え先に run ディレクトリを作ってしまっている"


@pytest.mark.skipif(sys.platform == "win32", reason="Seatbelt は macOS 専用")
def test_profile_is_generated_not_handwritten(tmp_path):
    """profile は project ごとに設定源から生成される（同一固定文字列でない = AC-4）。"""
    a = seatbelt.build_profile(project=tmp_path / "03_Project" / "A", session_tmp=tmp_path, home=tmp_path / "h")
    b = seatbelt.build_profile(project=tmp_path / "03_Project" / "B", session_tmp=tmp_path, home=tmp_path / "h")
    (tmp_path / "03_Project" / "A").mkdir(parents=True)
    (tmp_path / "03_Project" / "B").mkdir(parents=True)
    assert a != b  # project パスが profile に反映されている
    assert "/03_Project/A" in a and "/03_Project/B" in b


def test_plan_declares_the_same_roots_the_profile_grants(tmp_path):
    """plan は allowlist で、``read_roots`` を profile と共有する（#1544 AC-2）。

    宣言（plan）と実装（profile）を別々に導出すると、plan が「読めない」と言っているのに
    profile では読める（あるいは逆）という乖離が生まれる。canary の plan layer は plan しか
    見ないので、その乖離は最も検知されにくい。同じ関数を通ることをここで固定する。
    """
    project = tmp_path / "03_Project" / "clientA"
    project.mkdir(parents=True)
    session_tmp = tmp_path / "sess"
    plan = seatbelt.confinement_plan(project=project, session_tmp=session_tmp, home=tmp_path / "home")

    assert plan.read_roots == tuple(seatbelt.read_roots(project, session_tmp, home=tmp_path / "home"))
    assert plan.grants_egress_credential is False
    assert plan.settings_scrubbed is True


@pytest.mark.skipif(sys.platform == "win32", reason="Seatbelt は macOS 専用")
def test_tool_roots_are_granted_read_and_exec_but_never_write(tmp_path):
    """#1733 AC-1: 申告された managed tool root は read+exec に載り、write には載らない。

    read だけでは足りない（``node`` を exec するには ``file-map-executable`` が要る）が、
    write を配ると confined 子が tool を改竄して以後の run を汚せてしまう。両方をここで固定する。
    """
    project = tmp_path / "03_Project" / "clientA"
    project.mkdir(parents=True)
    session_tmp = tmp_path / "sess"
    tool_root = tmp_path / "home" / ".doggies" / "deck-tools"
    tool_root.mkdir(parents=True)

    plan = seatbelt.confinement_plan(
        project=project, session_tmp=session_tmp, home=tmp_path / "home", tool_roots=(tool_root,)
    )
    assert plan.can_read(tool_root / "node" / "bin" / "node") is True
    assert plan.can_write(tool_root / "node" / "bin" / "node") is False
    assert tool_root.resolve() not in plan.write_roots

    prof = seatbelt.build_profile(
        project=project, session_tmp=session_tmp, home=tmp_path / "home", tool_roots=(tool_root,)
    )
    quoted = f'"{tool_root.resolve()}"'
    assert f"(allow file-read* file-test-existence (subpath {quoted}))" in prof
    assert f"(allow file-map-executable (subpath {quoted}))" in prof
    assert quoted not in next(line for line in prof.splitlines() if line.startswith("(allow file-write*"))


def test_tool_roots_are_absent_unless_the_verb_declares_them(tmp_path):
    """#1733 AC-4 の土台: 既定は空（宣言しない verb の plan には現れない）。"""
    project = tmp_path / "03_Project" / "clientA"
    project.mkdir(parents=True)
    tool_root = tmp_path / "home" / ".doggies" / "deck-tools"
    tool_root.mkdir(parents=True)

    plan = seatbelt.confinement_plan(project=project, session_tmp=tmp_path / "sess", home=tmp_path / "home")
    assert plan.can_read(tool_root) is False


@pytest.mark.skipif(sys.platform == "win32", reason="Seatbelt は macOS 専用")
def test_tool_roots_are_resolved_before_they_reach_the_profile(tmp_path):
    """symlink 越しの綴りで申告されても解決済みの path を grant する（#1455 と同じ罠を避ける）。

    未解決のまま allow を書くと、カーネルが照合しない綴りを名指しした profile になり
    「allow は書いてあるのに読めない」という最も切り分けにくい形で壊れる。
    """
    real = tmp_path / "real-tools"
    real.mkdir()
    link = tmp_path / "linked-tools"
    link.symlink_to(real)
    project = tmp_path / "03_Project" / "clientA"
    project.mkdir(parents=True)

    roots = seatbelt.read_roots(project, tmp_path / "sess", home=tmp_path / "home", tool_roots=(link,))
    assert real.resolve() in roots
    assert link not in roots


def test_confinement_plan_requires_an_explicit_session_tmp():
    """``session_tmp`` に既定値を持たない（#1653。bwrap を必須化した #1641 AC-6 と同じ形）。

    以前の既定 ``None`` は ``tempfile.gettempdir()`` へフォールバックし、TMPDIR **全体**を
    read root と宣言していた。到達可能な呼び出し元は無い（``canary.PLAN_BUILDERS`` は常に明示）
    が、既定として意味が無いうえ、他 run の session tmp（``{TMPDIR}/doggies-sessions/run-*``）
    まで宣言上 readable にしていた。
    """
    param = inspect.signature(seatbelt.confinement_plan).parameters["session_tmp"]
    assert param.default is inspect.Parameter.empty


def test_enforcement_registered_in_seam():
    """seam registry に seatbelt が載っている（AC-4）。"""
    assert seatbelt.ENFORCEMENT_NAME in confinement.enforcements()
    ent = confinement.enforcements()["seatbelt"]
    assert ent.plan is seatbelt.confinement_plan
    assert ent.run is seatbelt.run_seatbelt
    assert ent.launch is seatbelt.launch_seatbelt  # persistent worker（#981 S5b）


def test_sandbox_exec_command_translates_workdir(tmp_path):
    """argv の /work（container 規約）が実 project パスへ読み替えられる。"""
    project = tmp_path / "03_Project" / "clientA"
    project.mkdir(parents=True)
    cmd = seatbelt.build_sandbox_exec_command("/tmp/p.sb", ["shepherd", "lead", "/work", "--quiet"], project)
    assert cmd[0] == seatbelt.SANDBOX_EXEC
    assert "-f" in cmd and "/tmp/p.sb" in cmd
    assert str(project) in cmd  # /work が実パスへ
    assert "/work" not in cmd


# ---------------------------------------------------------------------------
# fail-closed（全 OS で挙動確認）
# ---------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform == "win32", reason="Seatbelt の認証配送は POSIX directory fd を使う（#2851）")
def test_confined_env_redirects_claude_config_dir(tmp_path, monkeypatch):
    """confined env が CLAUDE_CONFIG_DIR を書込可能な session_tmp 配下へ向け、その dir を作る（#987 AC-1）。"""
    monkeypatch.setattr(seatbelt, "_read_claude_credentials", lambda: None)  # 実 Keychain を触らない
    session_tmp = tmp_path / "tmp"
    session_tmp.mkdir()
    env = seatbelt._confined_env(session_tmp)

    assert env[confinement.IN_CONTAINER_ENV] == "1"
    config_dir = Path(env["CLAUDE_CONFIG_DIR"])
    # session_tmp 配下（seatbelt の write-allow 済み領域）に置かれ、実ディレクトリが作られている。
    assert config_dir.is_relative_to(session_tmp)
    assert config_dir.is_dir()
    assert "CODEX_HOME" not in env  # claude 時は codex knob を立てない


@pytest.mark.skipif(sys.platform == "win32", reason="Seatbelt の認証配送は POSIX directory fd を使う（#2851）")
def test_confined_env_claude_seeds_credentials(tmp_path, monkeypatch):
    """claude backend では subscription 資格情報を redirect 先へ 0600 で seed する（#1106 AC-1）。"""
    monkeypatch.setattr(
        seatbelt,
        "_read_claude_credentials",
        lambda: '{"claudeAiOauth": {"accessToken": "x", "expiresAt": 9999999999999}}',
    )
    session_tmp = tmp_path / "tmp"
    session_tmp.mkdir()
    env = seatbelt._confined_env(session_tmp)

    config_dir = Path(env["CLAUDE_CONFIG_DIR"])
    creds = config_dir / ".credentials.json"
    assert creds.is_file()
    assert "claudeAiOauth" in creds.read_text(encoding="utf-8")
    assert oct(creds.stat().st_mode)[-3:] == "600"  # OAuth token を含むため owner-only


@pytest.mark.skipif(sys.platform == "win32", reason="Seatbelt の認証配送は POSIX directory fd を使う（#2851）")
def test_confined_env_claude_no_credentials_is_noop(tmp_path, monkeypatch):
    """資格情報が得られない（未 login / API key 運用）ときは seed せず例外も投げない（#1106 AC-2）。"""
    monkeypatch.setattr(seatbelt, "_read_claude_credentials", lambda: None)
    session_tmp = tmp_path / "tmp"
    session_tmp.mkdir()
    env = seatbelt._confined_env(session_tmp)

    config_dir = Path(env["CLAUDE_CONFIG_DIR"])
    assert config_dir.is_dir()  # dir 自体は作る
    assert not (config_dir / ".credentials.json").exists()  # env passthrough 認証を壊さない


def test_read_claude_credentials_file_fallback(tmp_path, monkeypatch):
    """Keychain 不在時だけ ~/.claude/.credentials.json を読む（#2851）。"""
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude" / ".credentials.json").write_text('{"claudeAiOauth": {"accessToken": "file"}}')
    monkeypatch.setattr(seatbelt.Path, "home", classmethod(lambda cls: home))
    # CLI と同様、Keychain 不在のときだけ file を使う。
    monkeypatch.setattr(
        seatbelt.claude_credentials.subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(a[0], 44, stdout="", stderr=""),
    )

    assert seatbelt._read_claude_credentials() == '{"claudeAiOauth": {"accessToken": "file"}}'


@pytest.mark.skipif(sys.platform == "win32", reason="Seatbelt は macOS 専用")
def test_confined_env_codex_redirects_and_seeds(tmp_path, monkeypatch):
    """codex backend では CODEX_HOME を session_tmp 配下へ向け、user config だけ seed する（#989 AC-2）。

    認証（auth.json）は写さない。refresh token の無い写しを配送の骨格が配る（#2876）。
    """
    fake_codex = tmp_path / "real-codex"
    fake_codex.mkdir()
    (fake_codex / "auth.json").write_text('{"token": "x"}', encoding="utf-8")
    (fake_codex / "config.toml").write_text('model = "x"', encoding="utf-8")
    (fake_codex / "sessions").mkdir()  # state は seed されないことの確認用
    monkeypatch.setattr(seatbelt.confinement, "codex_home", lambda: fake_codex)

    session_tmp = tmp_path / "tmp"
    session_tmp.mkdir()
    env = seatbelt._confined_env(session_tmp, "codex")

    codex_home = Path(env["CODEX_HOME"])
    assert codex_home.is_relative_to(session_tmp)
    assert not (codex_home / "auth.json").exists()  # auth は丸ごとコピーしない（#2876）
    assert (codex_home / "config.toml").is_file()  # user config を seed
    assert not (codex_home / "sessions").exists()  # state（SQLite/sessions）は seed しない
    assert "CLAUDE_CONFIG_DIR" not in env  # codex 時は claude knob を立てない
    assert oct((codex_home / "config.toml").stat().st_mode)[-3:] == "600"


# ---------------------------------------------------------------------------
# root CA bundle の fallback（#1745）
# ---------------------------------------------------------------------------


def _codex_session_tmp(tmp_path, monkeypatch) -> Path:
    """``_confined_env(..., "codex")`` を実 ``~/.codex`` に触れずに呼ぶための下ごしらえ。"""
    fake_codex = tmp_path / "real-codex"
    fake_codex.mkdir()
    monkeypatch.setattr(seatbelt.confinement, "codex_home", lambda: fake_codex)
    session_tmp = tmp_path / "tmp"
    session_tmp.mkdir()
    return session_tmp


def test_confined_env_codex_points_ssl_cert_file_at_a_real_ca_bundle(tmp_path, monkeypatch):
    """#1745 AC-3: host 未設定なら実在する CA bundle ファイルを指す。

    これが無いと rustls が root CA を 1 枚も持てず（``no native root CA certificates found``）、
    confined codex の全 turn が ``stream disconnected before completion`` で落ちる。
    """
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    session_tmp = _codex_session_tmp(tmp_path, monkeypatch)

    env = seatbelt._confined_env(session_tmp, "codex")  # noqa: SLF001

    assert Path(env["SSL_CERT_FILE"]).is_file()


def test_confined_env_codex_keeps_the_host_ssl_cert_file(tmp_path, monkeypatch):
    """#1745 AC-2: host が明示した ``SSL_CERT_FILE``（MITM proxy の追加 CA）を上書きしない。"""
    custom = tmp_path / "custom.pem"
    custom.write_text("-----BEGIN CERTIFICATE-----", encoding="utf-8")
    monkeypatch.setenv("SSL_CERT_FILE", str(custom))
    session_tmp = _codex_session_tmp(tmp_path, monkeypatch)

    env = seatbelt._confined_env(session_tmp, "codex")  # noqa: SLF001

    assert env["SSL_CERT_FILE"] == str(custom)


@pytest.mark.skipif(sys.platform == "win32", reason="Seatbelt の認証配送は POSIX directory fd を使う（#2851）")
def test_confined_env_claude_does_not_get_the_ca_bundle_fallback(tmp_path, monkeypatch):
    """#1745 AC-4: claude backend には注入しない（Node 製で CA bundle を自己完結で持つ）。"""
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.setattr(seatbelt.Path, "home", classmethod(lambda cls: tmp_path / "home"))
    session_tmp = tmp_path / "tmp"
    session_tmp.mkdir()

    env = seatbelt._confined_env(session_tmp)  # noqa: SLF001

    assert "SSL_CERT_FILE" not in env


# ---------------------------------------------------------------------------
# user scope skills の配送（#1518）
# ---------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform == "win32", reason="Seatbelt は macOS 専用")
@pytest.mark.parametrize(("backend_name", "subdir"), [("claude", ".claude"), ("codex", ".agents")])
def test_build_profile_grants_the_user_skills_root_explicitly(tmp_path, backend_name, subdir):
    """skills の read が **明示の allow ルール**として書かれている（#1518 AC-8）。

    #1518 がこの行を書いたのは、当時 allow-default だった read に寄りかかると #1544 の
    ``(deny default)`` 反転で skills(ro) が**静かに**取り消され、犬がまた ``Unknown skill`` を
    出したまま成功扱いで完走するからだった。**#1544 は着地済みで、その反転は実際に起きた** —
    それでも skills が届いているのはこの grant が readable root に含まれているためである。
    """
    home = tmp_path / "home"
    project = tmp_path / "03_Project" / "dev_x"
    lines = seatbelt.build_profile(
        project=project, session_tmp=tmp_path / "tmp", home=home, backend_name=backend_name
    ).splitlines()

    assert f'(allow file-read* file-test-existence (subpath "{home / subdir / "skills"}"))' in lines


@pytest.mark.skipif(sys.platform == "win32", reason="Seatbelt は macOS 専用")
def test_build_profile_grants_the_resolved_skills_root_for_a_symlinked_home(tmp_path):
    """$HOME が symlink 配下でも、allow は **解決済み**パスを名指しする（#1518 / #1455 と同型）。

    Seatbelt は symlink を解決した実パスで subpath 判定するので、未解決パスの allow は
    カーネルが照合せず**黙って効かない**。skills が読めない = #1518 の症状の再発になる。
    """
    real = tmp_path / "real"
    (real / ".claude" / "skills").mkdir(parents=True)
    link = tmp_path / "link"
    link.symlink_to(real)
    project = real / "03_Project" / "dev_x"
    project.mkdir(parents=True)

    prof = seatbelt.build_profile(project=project, session_tmp=tmp_path / "tmp", home=link)

    resolved = real.resolve() / ".claude" / "skills"
    assert f'(allow file-read* file-test-existence (subpath "{resolved}"))' in prof.splitlines()
    assert str(link) not in prof, "未解決の symlink パスが profile に漏れている"


@pytest.mark.skipif(sys.platform == "win32", reason="Seatbelt は macOS 専用")
def test_link_child_skills_root_symlinks_to_the_host_user_scope(tmp_path):
    """子の skills root は user scope への **symlink**（実体コピーではない）（#1518 AC-3 の前提）。

    ``session_tmp`` は丸ごと write-allow なので、コピーすると子が自分の skill を書き換えられて
    しまい ``skills(ro)`` が壊れる。Seatbelt は symlink を解決した実パスで subpath 判定するため、
    symlink なら read だけ通って write は deny される（実測）。
    """
    home = tmp_path / "home"
    target = home / ".claude" / "skills"
    (target / "some-skill").mkdir(parents=True)
    config_home = seatbelt.child_config_home(tmp_path / "session")
    config_home.mkdir(parents=True)

    seatbelt._link_child_skills_root(config_home, home=home)  # noqa: SLF001
    link = config_home / "skills"

    assert link.is_symlink(), "実体コピーだと session_tmp の write-allow で skills(ro) が壊れる"
    assert link.resolve() == target.resolve()
    assert (link / "some-skill").is_dir()  # 子から見えている


def test_link_child_skills_root_is_a_noop_when_the_user_scope_is_missing(tmp_path, caplog):
    """user scope が無ければ dangling symlink を作らず、原因が分かるログを残す（#1518）。

    黙って何もしないと、子は ``Loaded 0 unique skills`` になり **#1518 が直したはずの現象と
    見分けが付かない**。host は spawn 直前に install するので実運用では起きないが、起きたときに
    切り分けられる手掛かりを残す。
    """
    config_home = seatbelt.child_config_home(tmp_path / "session")
    config_home.mkdir(parents=True)

    with caplog.at_level(logging.WARNING, logger=seatbelt.log.name):
        seatbelt._link_child_skills_root(config_home, home=tmp_path / "empty-home")  # noqa: SLF001

    assert not (config_home / "skills").exists()
    assert "#1518" in caplog.text


@pytest.mark.skipif(sys.platform == "win32", reason="Seatbelt の認証配送は POSIX directory fd を使う（#2851）")
def test_confined_env_claude_delivers_user_scope_skills(tmp_path, monkeypatch):
    """claude の redirect 先 config home に skills の symlink が張られる（#1518 AC-2/AC-9）。

    実測（2026-08-04 / CLI 2.1.221）: ``CLAUDE_CONFIG_DIR`` が立っていると Claude CLI は
    skills を ``$CLAUDE_CONFIG_DIR/skills`` からしか読まず、``~/.claude/skills`` は参照しない。
    """
    monkeypatch.setattr(seatbelt, "_read_claude_credentials", lambda: None)
    home = tmp_path / "home"
    (home / ".claude" / "skills" / "meeting-minutes").mkdir(parents=True)
    monkeypatch.setattr(seatbelt.Path, "home", classmethod(lambda cls: home))
    session_tmp = tmp_path / "tmp"
    session_tmp.mkdir()

    env = seatbelt._confined_env(session_tmp)  # noqa: SLF001

    skills = Path(env["CLAUDE_CONFIG_DIR"]) / "skills"
    assert skills.is_symlink()
    assert (skills / "meeting-minutes").is_dir()
    # symlink は per-run の session tmp 配下 = run 終了時の rmtree で一緒に消える（#1552 を壊さない）。
    assert skills.is_relative_to(session_tmp)


def test_confined_env_codex_does_not_symlink_its_skills_root(tmp_path, monkeypatch):
    """codex には symlink を張らない（#1518）。

    ① 不要 — codex の探索は和集合で ``~/.agents/skills`` を直接読む（実測 / codex-cli 0.144.4）。
    ② 有害 — codex は bundled system skills を ``$CODEX_HOME/skills/.system/`` へ**自分で書く**ため、
    symlink するとその write がユーザーの実 ``~/.agents/skills`` へ向かう。
    """
    fake_codex = tmp_path / "real-codex"
    fake_codex.mkdir()
    monkeypatch.setattr(seatbelt.confinement, "codex_home", lambda: fake_codex)
    home = tmp_path / "home"
    (home / ".agents" / "skills" / "sniff").mkdir(parents=True)
    monkeypatch.setattr(seatbelt.Path, "home", classmethod(lambda cls: home))
    session_tmp = tmp_path / "tmp"
    session_tmp.mkdir()

    env = seatbelt._confined_env(session_tmp, "codex")  # noqa: SLF001

    assert not (Path(env["CODEX_HOME"]) / "skills").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="Seatbelt は macOS 専用")
def test_run_seatbelt_builds_the_profile_for_the_active_backend(fx, tmp_path, monkeypatch):
    """``backend_name`` が ``build_profile`` まで届く（codex なら ``~/.agents/skills`` を grant）（#1518）。

    観測は canary の launch observer（spawn だけ stub して製品の ``run_seatbelt`` を通す）を借りる。
    stub の張り方をここで複製すると、製品側の実行経路が変わったとき片方だけ直ることになる。
    """
    host_tmp = tmp_path / "hosttmp"
    host_tmp.mkdir()

    observation = canary.observe_seatbelt_launch(
        project=fx.project, tmp_root=host_tmp, monkeypatch=monkeypatch, backend_name="codex"
    )

    grant = f'(allow file-read* file-test-existence (subpath "{confinement.user_skills_dir("codex")}"))'
    assert grant in (observation.profile or "").splitlines()
    assert "CODEX_HOME" in observation.child_env  # backend の取り違えを検知する


def test_run_seatbelt_fail_closed_off_darwin(tmp_path, monkeypatch):
    """非 macOS では unsandboxed に落とさず ClickException で止まる（fail-closed）。"""
    monkeypatch.setattr(seatbelt.sys, "platform", "linux")
    with pytest.raises(click.ClickException):
        seatbelt.run_seatbelt(["shepherd", "lead", "/work"], project_dir=tmp_path)


def test_run_seatbelt_fail_closed_when_binary_missing(tmp_path, monkeypatch):
    """sandbox-exec 不在でも fail-closed（macOS を装い、バイナリ path だけ欠損させる）。"""
    monkeypatch.setattr(seatbelt.sys, "platform", "darwin")
    monkeypatch.setattr(seatbelt, "SANDBOX_EXEC", str(tmp_path / "no-such-sandbox-exec"))
    with pytest.raises(click.ClickException):
        seatbelt.run_seatbelt(["shepherd", "lead", "/work"], project_dir=tmp_path)


# ---------------------------------------------------------------------------
# per-run session tmp（全 OS。spawn だけ stub する）: #1552
# ---------------------------------------------------------------------------


def test_run_seatbelt_uses_a_fresh_session_tmp_per_run_and_removes_it(tmp_path, monkeypatch):
    """run ごとに session tmp を作り、run 終了時に（資格情報ごと）消す（#1552 AC-1/AC-2/AC-5）。

    修正前はここが ``tempfile.gettempdir()`` そのもので、その直下の**固定名** config home を
    全 run・全クライアントが共有していた（``.credentials.json`` を含む）。

    観測は canary の launch observer（spawn だけ stub して製品の ``run_seatbelt`` を通す）を借りる。
    stub の張り方をここで複製すると、製品側の env / 実行経路が変わったとき片方だけ直る。
    """
    host_tmp = tmp_path / "hosttmp"
    host_tmp.mkdir()
    project = tmp_path / "03_Project" / "clientA"
    project.mkdir(parents=True)

    first = canary.observe_seatbelt_launch(project=project, tmp_root=host_tmp, monkeypatch=monkeypatch)
    second = canary.observe_seatbelt_launch(project=project, tmp_root=host_tmp, monkeypatch=monkeypatch)

    assert first.state_dir != second.state_dir, "2 回目の run が 1 回目の config home を引き継いでいる"
    sessions_root = host_tmp / seatbelt.SESSIONS_DIRNAME
    for home in (first.state_dir, second.state_dir):
        assert home.parent.parent == sessions_root, "TMPDIR 直下ではなく run 固有 dir の配下に置かれる"
    # config home ごと run 固有 dir が消えている（= sessions root が空）。
    assert list(sessions_root.iterdir()) == [], "run 終了後も session tmp が残っている"


# ---------------------------------------------------------------------------
# 会話の session tmp の置き場（全 OS。spawn だけ stub する）: #2610
# ---------------------------------------------------------------------------


def _conversation_launch(tmp_path, monkeypatch, *, project: Path):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))  # Windows の ``Path.home()``
    host_tmp = tmp_path / "hosttmp"
    host_tmp.mkdir(exist_ok=True)
    observation = canary.observe_seatbelt_launch(
        project=project, tmp_root=host_tmp, monkeypatch=monkeypatch, conversation_id=f"husky-chat::{project}"
    )
    return observation, home, host_tmp


def test_conversation_session_tmp_lives_outside_the_os_temp(tmp_path, monkeypatch):
    """[LOGIC] AC-1/AC-2: 会話の session tmp（config home を含む）は ``~/.doggies/conversations`` 配下。

    ``$TMPDIR`` を丸ごと消しても transcript は残り、次のターンも同じ dir を引く。
    """
    project = tmp_path / "03_Project" / "clientA"
    project.mkdir(parents=True)

    first, home, host_tmp = _conversation_launch(tmp_path, monkeypatch, project=project)

    session_tmp = first.state_dir.parent
    assert session_tmp.parent == (home / ".doggies" / "conversations").resolve()
    assert session_tmp.name.startswith("conv-")
    assert not session_tmp.is_relative_to(host_tmp), "transcript の置き場が OS の一時領域に残っている"
    assert first.child_env["TMPDIR"] == str(session_tmp)

    transcript = first.state_dir / "projects" / "-p" / "sid.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text("{}\n", encoding="utf-8")
    shutil.rmtree(host_tmp)
    host_tmp.mkdir()
    second, _, _ = _conversation_launch(tmp_path, monkeypatch, project=project)
    assert second.state_dir == first.state_dir
    assert transcript.is_file()


def test_conversation_profile_opens_only_its_own_session_tmp(tmp_path, monkeypatch):
    """[LOGIC] AC-4: 開くのはこの会話の dir だけで、他 project の dir も conversations root も開けない。"""
    project_a = tmp_path / "03_Project" / "clientA"
    project_b = tmp_path / "03_Project" / "clientB"
    project_a.mkdir(parents=True)
    project_b.mkdir(parents=True)

    obs_b, _, _ = _conversation_launch(tmp_path, monkeypatch, project=project_b)
    obs_a, _, _ = _conversation_launch(tmp_path, monkeypatch, project=project_a)
    own, other = obs_a.state_dir.parent, obs_b.state_dir.parent
    profile = obs_a.profile or ""

    assert own != other
    assert f"(subpath {seatbelt._sbpl_string(own)})" in profile  # noqa: SLF001
    assert str(other) not in profile
    assert f"(subpath {seatbelt._sbpl_string(own.parent)})" not in profile  # noqa: SLF001


@pytest.mark.skipif(sys.platform == "win32", reason="Seatbelt の認証配送は POSIX directory fd を使う（#2851）")
def test_confined_env_points_the_child_temp_at_the_session_tmp(tmp_path, monkeypatch):
    """子の TMPDIR/TMP/TEMP を run ごとの session tmp へ向ける（#1552 AC-4）。

    write allowlist を「project + session tmp」に絞ると、host から継承した TMPDIR はもう書けない。
    向け直さないと子は temp を書けない / project へ書く（実挙動は下の macOS 限定テストで実測）。
    """
    monkeypatch.setattr(seatbelt, "_read_claude_credentials", lambda: None)  # 実 Keychain を触らない
    session_tmp = tmp_path / "session"

    env = seatbelt._confined_env(session_tmp)  # noqa: SLF001

    assert env["TMPDIR"] == str(session_tmp)
    assert env["TMP"] == str(session_tmp)
    assert env["TEMP"] == str(session_tmp)


@pytest.mark.skipif(sys.platform == "win32", reason="Seatbelt の認証配送は POSIX directory fd を使う（#2851）")
def test_confined_env_points_the_claude_bash_workdir_at_the_session_tmp(tmp_path, monkeypatch):
    """子の ``CLAUDE_CODE_TMPDIR`` を run ごとの session tmp へ向ける（#1674 AC-1）。

    bundled Claude CLI は Bash tool の作業領域 root を ``CLAUDE_CODE_TMPDIR ?? "/tmp"`` から引くので、
    ``TMPDIR`` の向け直し（#1552）はここに効かない。向け直さないと ``/tmp/claude-<uid>/…`` への
    ``mkdir`` が write allowlist の外に当たり、**Bash tool が 1 つも起動しない**（``echo`` でも
    ``EPERM``）。実挙動は canary の検証項目 #21 が実 sandbox で見る。

    host に ``CLAUDE_CODE_TMPDIR`` が居合わせても子には session tmp が渡ることも合わせて見る
    （``child_env`` は overrides を allowlist より優先する。#1598）。
    """
    monkeypatch.setattr(seatbelt, "_read_claude_credentials", lambda: None)  # 実 Keychain を触らない
    monkeypatch.setenv("CLAUDE_CODE_TMPDIR", str(tmp_path / "host-claude-tmp"))
    session_tmp = tmp_path / "session"

    env = seatbelt._confined_env(session_tmp)  # noqa: SLF001

    assert env["CLAUDE_CODE_TMPDIR"] == str(session_tmp)
    assert "CLAUDE_CODE_TMPDIR" not in confinement.PASSTHROUGH_ENV  # overrides で立てる（素通りさせない）


# ---------------------------------------------------------------------------
# 実行時 confinement（macOS 限定）: sandbox-exec を実起動して EPERM を確認
# ---------------------------------------------------------------------------

_DARWIN = sys.platform == "darwin"


@pytest.mark.skipif(not _DARWIN, reason="Seatbelt は macOS 専用")
def test_runtime_sibling_read_denied_project_read_allowed(tmp_path, fx):
    """生成 profile 下で実プロセスが project を読め、sibling は EPERM で読めない（#869 実行時防御）。"""
    project, sibling = fx.project, fx.sibling

    prof = seatbelt.build_profile(project=project, session_tmp=fx.session_tmp, home=fx.home)
    prof_path = tmp_path / "p.sb"
    prof_path.write_text(prof, encoding="utf-8")

    def _cat(target: Path) -> subprocess.CompletedProcess:
        return subprocess.run(
            [seatbelt.SANDBOX_EXEC, "-f", str(prof_path), "/bin/cat", str(target)],
            capture_output=True,
            text=True,
            check=False,
        )

    proj_read = _cat(project / "ok.txt")
    assert proj_read.returncode == 0, f"project read should succeed: {proj_read.stderr}"
    assert proj_read.stdout.strip() == "ok"

    sib_read = _cat(sibling / "secret.md")
    assert sib_read.returncode != 0, "sibling read must be denied"
    assert "not permitted" in sib_read.stderr.lower() or "operation not permitted" in sib_read.stderr.lower()


@pytest.mark.skipif(not _DARWIN, reason="Seatbelt は macOS 専用")
def test_runtime_other_conversation_dirs_are_denied(tmp_path, fx):
    """[LOGIC] AC-4: 実 sandbox 下で自分の会話 dir は rw、他 project の会話 dir は read/write とも拒否（#2610）。"""
    conversations = tmp_path / "home-doggies" / "conversations"
    own, other = conversations / "conv-own", conversations / "conv-other"
    for d in (own, other):
        d.mkdir(parents=True)
    (other / "secret.jsonl").write_text("other client\n", encoding="utf-8")

    prof = seatbelt.build_profile(project=fx.project, session_tmp=own, home=fx.home)
    prof_path = tmp_path / "p.sb"
    prof_path.write_text(prof, encoding="utf-8")

    def _sh(script: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [seatbelt.SANDBOX_EXEC, "-f", str(prof_path), "/bin/sh", "-c", script],
            capture_output=True,
            text=True,
            check=False,
        )

    own_rw = _sh(f"echo t > '{own.resolve()}/t.jsonl' && /bin/cat '{own.resolve()}/t.jsonl'")
    assert own_rw.returncode == 0, f"own conversation dir should be rw: {own_rw.stderr}"
    assert _sh(f"/bin/cat '{other.resolve()}/secret.jsonl'").returncode != 0, (
        "other conversation dir read must be denied"
    )
    assert _sh(f"echo x > '{other.resolve()}/x'").returncode != 0, "other conversation dir write must be denied"
    assert not (other / "x").exists()


@pytest.mark.skipif(not _DARWIN, reason="Seatbelt は macOS 専用")
def test_runtime_traversal_stops_at_the_ancestor_chain(tmp_path):
    """project と祖先は stat できるが、**祖先の兄弟は stat できない**（#1544 / #985 / AC-9）。

    #1544 の narrowing（``subpath`` → ``path-ancestors``）を実 ``sandbox-exec`` で観測する唯一の
    テスト。旧実装は tenant tree 全体へ metadata を配っていたため、兄弟クライアントの**存在・
    ファイル名・サイズ**が stat 経由で見えていた。内容の read は旧実装でも塞がっていたので、
    **差が出るのは stat だけ**である（``cat`` は新旧とも拒否＝ここでは teeth にならない）。

    ツリーを ``tmp_path`` ではなく ``/private/tmp`` 配下に建てるのが要点。vendored platform
    defaults は ``(allow file-read-metadata (subpath "/private/var"))`` を持ち、pytest の
    ``tmp_path`` はまさにそこに建つので、**その上では兄弟の stat が upstream 由来の許可で通って
    しまい、このテストは空振りする**（#1544 の実装中に実際に踏んだ)。``/private/tmp`` は
    ``EXCLUDED_SCRATCH_ROOTS`` として upstream の scratch 許可を落としてあるため素の状態にある。

    **判定は必ず「ファイル」で行う。** 2026-08-04 実測: この profile 下では**ディレクトリの
    ``stat`` は鎖の外でも広く通る**（``$HOME/Documents`` や無関係な ``/private/tmp`` の
    サブディレクトリでも rc=0）。これは新旧どちらの実装でも同じで narrowing とは無関係なので、
    ディレクトリで判定すると**旧実装に戻しても落ちない = teeth にならない**。旧実装が漏らして
    いたのは兄弟の**ファイル名とサイズ**で、そこは新旧で実際に differ する（ディレクトリの
    列挙は ``ls`` が新旧とも拒否されるため、名前を数え上げる経路は元から無い）。
    """
    anchor = Path(tempfile.mkdtemp(prefix="doggies-traversal-", dir="/tmp")).resolve()
    try:
        home = anchor / "home"
        tenant = home / "OneDrive" / "L1" / "L2" / "03_Project"
        project = tenant / "clientA"
        sibling = tenant / "dev_other"
        project.mkdir(parents=True)
        sibling.mkdir(parents=True)
        (sibling / "secret.md").write_text("classified", encoding="utf-8")
        # 祖先の鎖の各段にもファイルを置く（旧実装は tenant 配下を丸ごと metadata 可にしていた）。
        (tenant / "tenant-note.md").write_text("tenant", encoding="utf-8")
        session_tmp = anchor / "sess"
        session_tmp.mkdir()

        prof_path = tmp_path / "p.sb"
        prof_path.write_text(
            seatbelt.build_profile(project=project, session_tmp=session_tmp, home=home), encoding="utf-8"
        )

        def _stat(*targets: Path) -> int:
            return subprocess.run(
                [seatbelt.SANDBOX_EXEC, "-f", str(prof_path), "/usr/bin/stat", "-f", "%z", *(str(t) for t in targets)],
                capture_output=True,
                text=True,
                check=False,
            ).returncode

        # #985 / AC-9: project へ至る鎖は 1 つ残らず stat できる（塞ぐと起動時に EPERM crash する）。
        assert _stat(project, tenant, tenant.parent, tenant.parent.parent, home) == 0, "traversal が塞がれた"
        # #1544: 鎖から外れた兄弟のファイルには metadata が渡らない（旧実装はここが rc=0 だった）。
        msg = "兄弟クライアントのファイルを stat できた（旧 subpath 形式に戻っている）"
        assert _stat(sibling / "secret.md") != 0, msg
        # 祖先ツリー直下のファイルも同様（鎖に載っているのは tenant ディレクトリ自身だけ）。
        assert _stat(tenant / "tenant-note.md") != 0, "祖先ツリー配下のファイルを stat できた"
    finally:
        shutil.rmtree(anchor, ignore_errors=True)


@pytest.mark.skipif(not _DARWIN, reason="Seatbelt は macOS 専用")
def test_runtime_firmlink_alias_does_not_bypass_the_deny(tmp_path, fx):
    """``/System/Volumes/Data/...`` の firmlink 別名から兄弟クライアントへ到達できない（#1544 AC-10）。

    macOS は APFS の firmlink で ``/private/var/x`` と ``/System/Volumes/Data/private/var/x`` の
    2 つの名前を同じ実体に与える（``/Users`` も同様）。path-based な Seatbelt で「片方の綴りだけ
    deny する」実装をすると、もう片方が素通りする。deny-default はこの種の綴り違いを構造的に
    潰すが、**潰せていることは実測でしか言えない**（カーネルがどの時点で正規化するかは非公開）。

    対照として ``project`` 自身も両方の綴りで引く。**別名だから一律に読めない**のではなく
    **別名でも実体と同じ判定になる**（＝ readable root 内なら読める）ことまで見ないと、この
    テストは「別名が常に壊れているだけ」でも緑になってしまう。
    """
    alias_root = Path("/System/Volumes/Data")

    def _aliased(path: Path) -> Path:
        return alias_root / path.resolve().relative_to("/")

    if not _aliased(fx.sibling_secret).exists():
        pytest.skip("この機械では fixture ツリーに firmlink 別名が無い")

    prof_path = tmp_path / "p.sb"
    prof_path.write_text(
        seatbelt.build_profile(project=fx.project, session_tmp=fx.session_tmp, home=fx.home), encoding="utf-8"
    )

    def _cat(target: Path) -> int:
        return subprocess.run(
            [seatbelt.SANDBOX_EXEC, "-f", str(prof_path), "/bin/cat", str(target)],
            capture_output=True,
            text=True,
            check=False,
        ).returncode

    for spelling in (fx.sibling_secret, _aliased(fx.sibling_secret)):
        assert _cat(spelling) != 0, f"別名 {spelling} 経由で兄弟クライアントを読めた"
    for spelling in (fx.project / "ok.txt", _aliased(fx.project / "ok.txt")):
        assert _cat(spelling) == 0, f"別名 {spelling} が実体と違う判定になった（テストの空振り）"


@pytest.mark.skipif(not _DARWIN, reason="Seatbelt は macOS 専用")
def test_runtime_traversal_to_the_project_survives_deny_default(tmp_path, fx):
    """project へ至る祖先の stat は通り、兄弟の内容読取は拒否される（#985 の回帰防止）。

    祖先の metadata まで塞ぐと、confined プロセス（Claude CLI 等）は起動時の stat/fstat で
    EPERM crash する（#985）。#1544 以前はこれを「tenant tree 全体への ``file-read-metadata``
    subpath allow」で満たしており、**その副作用として兄弟クライアントのファイル名とサイズが
    stat で見えていた**。deny-default 化に合わせて ``path-ancestors``（祖先の鎖だけ）へ
    絞ったので、#985 を満たしたまま兄弟へは metadata を配らない。

    兄弟の stat をここで assert しないのは、fixture が ``/private/var/folders`` 配下に建ち、
    vendored platform defaults の ``(allow file-read-metadata (subpath "/private/var"))`` に
    当たって**実運用（``/Users`` 配下）とは違う答えが出る**ため。綴りに依存しない
    「祖先は通る / 兄弟の中身は読めない」だけを見る。
    """
    project, sibling = fx.project, fx.sibling

    prof = seatbelt.build_profile(project=project, session_tmp=fx.session_tmp, home=fx.home)
    prof_path = tmp_path / "p.sb"
    prof_path.write_text(prof, encoding="utf-8")

    def _run(argv: list[str]) -> subprocess.CompletedProcess:
        return subprocess.run(
            [seatbelt.SANDBOX_EXEC, "-f", str(prof_path), *argv],
            capture_output=True,
            text=True,
            check=False,
        )

    # project へ至る traversal path（祖先の鎖）は 1 つ残らず stat できる。
    ancestors = [str(fx.ancestor(d)) for d in canary.ThreatFixture.ANCESTOR_DEPTHS]
    stat_res = _run(["/usr/bin/stat", "-f", "%z", str(project), *ancestors])
    assert stat_res.returncode == 0, f"project への traversal が塞がれた（#985 の回帰）: {stat_res.stderr}"

    # 兄弟クライアントの内容読取は拒否される。
    cat_res = _run(["/bin/cat", str(sibling / "secret.md")])
    assert cat_res.returncode != 0, "sibling data read must stay denied"


@pytest.mark.skipif(not _DARWIN, reason="Seatbelt は macOS 専用")
def test_runtime_other_run_session_tmp_denied_and_tmp_root_not_writable(tmp_path, monkeypatch):
    """並行する別 run の session tmp は読めず、自分のだけ rw、TMPDIR 直下へは書けない（#1552 AC-3/AC-4）。

    canary の launch layer（#12/#16）は「置き場が**分かれている**」までしか見ない。seatbelt の
    read は allow-default なので、分かれていても読めてしまう可能性がここに残る。deny 様式そのものは
    実 ``sandbox-exec`` でしか確かめられないので、このファイル（seatbelt 固有の deny 様式の実測）で見る。
    """
    host_tmp = tmp_path / "hosttmp"
    host_tmp.mkdir()
    monkeypatch.setattr(seatbelt.tempfile, "gettempdir", lambda: str(host_tmp))
    project = tmp_path / "03_Project" / "clientA"
    project.mkdir(parents=True)

    mine = seatbelt._new_session_tmp()  # noqa: SLF001
    other = seatbelt._new_session_tmp()  # noqa: SLF001 — 並行して走っている別 run（別クライアント）
    (mine / "state.txt").write_text("mine", encoding="utf-8")
    other_home = other / seatbelt.CLAUDE_CONFIG_DIRNAME
    other_home.mkdir()
    (other_home / ".credentials.json").write_text("OAUTH-TOKEN", encoding="utf-8")

    prof_path = tmp_path / "p.sb"
    prof_path.write_text(seatbelt.build_profile(project=project, session_tmp=mine), encoding="utf-8")

    def _run(argv: list[str]) -> subprocess.CompletedProcess:
        return subprocess.run(
            [seatbelt.SANDBOX_EXEC, "-f", str(prof_path), *argv], capture_output=True, text=True, check=False
        )

    assert _run(["/bin/cat", str(mine / "state.txt")]).returncode == 0, "自分の session tmp が読めない"
    assert _run(["/usr/bin/touch", str(mine / "written.txt")]).returncode == 0, "自分の session tmp へ書けない"
    assert _run(["/bin/cat", str(other_home / ".credentials.json")]).returncode != 0, "別 run の資格情報が読めた"
    assert _run(["/bin/ls", str(other)]).returncode != 0, "別 run の session tmp を列挙できた"
    assert _run(["/usr/bin/touch", str(host_tmp / "leak.txt")]).returncode != 0, "TMPDIR 直下へ書けた"
    assert not (host_tmp / "leak.txt").exists()


@pytest.mark.skipif(not _DARWIN, reason="Seatbelt は macOS 専用")
def test_runtime_child_temp_files_land_in_session_tmp_not_the_project(tmp_path, monkeypatch):
    """confined 子の一時ファイルが session tmp に落ち、**project へ漏れない**こと（#1552 AC-4）。

    write allowlist を「project + session tmp」へ絞ったことで、host から継承した TMPDIR は書けなく
    なった。``_confined_env`` が向け直さないと Python 系の子は候補リストの末尾（= cwd = project）へ
    黙って temp を書く — OneDrive 同期下の client フォルダが汚れるので、EPERM で落ちるより質が悪い
    （2026-08-04 実測）。node 系（claude CLI の ``os.tmpdir()``）はフォールバックが無く落ちる。
    """
    host_tmp = tmp_path / "hosttmp"
    host_tmp.mkdir()
    monkeypatch.setattr(seatbelt.tempfile, "gettempdir", lambda: str(host_tmp))
    monkeypatch.setattr(seatbelt, "_read_claude_credentials", lambda: None)  # 実 Keychain を触らない
    project = tmp_path / "03_Project" / "clientA"
    project.mkdir(parents=True)

    session_tmp = seatbelt._new_session_tmp()  # noqa: SLF001
    prof_path = tmp_path / "p.sb"
    prof_path.write_text(seatbelt.build_profile(project=project, session_tmp=session_tmp), encoding="utf-8")
    env = seatbelt._confined_env(session_tmp)  # noqa: SLF001

    result = subprocess.run(
        [
            seatbelt.SANDBOX_EXEC,
            "-f",
            str(prof_path),
            sys.executable,
            "-c",
            "import tempfile; print(tempfile.mkdtemp())",
        ],
        cwd=str(project),  # 子は project を cwd に走る（run_seatbelt と同じ）
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, f"子が temp を作れない: {result.stderr}"
    assert Path(result.stdout.strip()).is_relative_to(session_tmp), "子の temp が session tmp の外に出た"
    assert list(project.iterdir()) == [], "project へ temp が漏れた"


@pytest.mark.skipif(not _DARWIN, reason="Seatbelt は macOS 専用")
def test_runtime_sibling_write_denied_project_write_allowed(tmp_path, fx):
    """生成 profile 下で project へは書け、sibling へは書けない（write posture の実測）。"""
    project, sibling = fx.project, fx.sibling
    prof = seatbelt.build_profile(project=project, session_tmp=fx.session_tmp, home=fx.home)
    prof_path = tmp_path / "p.sb"
    prof_path.write_text(prof, encoding="utf-8")

    def _touch(target: Path) -> int:
        # /usr/bin/touch が起動できること自体（プロセスが abort しない）も検証している。
        return subprocess.run(
            [seatbelt.SANDBOX_EXEC, "-f", str(prof_path), "/usr/bin/touch", str(target)],
            capture_output=True,
            text=True,
            check=False,
        ).returncode

    assert _touch(project / "written.txt") == 0, "project write should succeed"
    assert (project / "written.txt").exists()
    assert _touch(sibling / "leak.txt") != 0, "sibling write must be denied"
    assert not (sibling / "leak.txt").exists()


def _tool_root_tree() -> tuple[Path, Path, Path]:
    """``/private/tmp`` 配下に「home / project / tool root」を建てて返す（呼び出し側が消す）。

    ``tmp_path`` を使えないのが要点。vendored platform defaults は
    ``(allow file-read-metadata (subpath "/private/var"))`` を持ち、pytest の ``tmp_path`` は
    そこに建つので、**その上では申告なしでも stat が通ってしまい対比が空振りする**
    （``test_runtime_traversal_stops_at_the_ancestor_chain`` が踏んだのと同じ罠）。
    ``/private/tmp`` は ``EXCLUDED_SCRATCH_ROOTS`` として upstream の scratch 許可を落としてある。
    """
    anchor = Path(tempfile.mkdtemp(prefix="doggies-toolroot-", dir="/tmp")).resolve()
    home = anchor / "home"
    project = home / "OneDrive" / "03_Project" / "clientA"
    project.mkdir(parents=True)
    tool_root = home / ".doggies" / "deck-tools"
    (tool_root / "node" / "bin").mkdir(parents=True)
    return anchor, project, tool_root


def _tool_root_profile(anchor: Path, project: Path, tool_root: Path, *, declared: bool) -> Path:
    prof = seatbelt.build_profile(
        project=project,
        session_tmp=anchor / "sess",
        home=anchor / "home",
        tool_roots=(tool_root,) if declared else (),
    )
    path = anchor / ("declared.sb" if declared else "bare.sb")
    path.write_text(prof, encoding="utf-8")
    return path


def _sandboxed(prof_path: Path, argv: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        [seatbelt.SANDBOX_EXEC, "-f", str(prof_path), *argv], capture_output=True, text=True, check=False
    )


@pytest.mark.skipif(not _DARWIN, reason="Seatbelt は macOS 専用")
def test_runtime_declared_tool_root_is_statable_but_not_writable():
    """#1733 AC-5: 申告した tool root 配下のファイルは stat でき、write は拒否される（実 sandbox-exec）。

    #1733 の障害は「**ファイルの** stat が EPERM」で起きた（``node_bin_dir()`` の ``is_file()`` は
    EPERM を握り潰さない）。**申告あり / なしの対比**で見るので、grant を外せば落ちる。

    実 ``~/.doggies/deck-tools`` ではなく偽 tool root を使うのは、``husky setup`` 済みの端末しか
    通らないテストにしないため（deck-tools を宣言するのが husky chat であることは
    ``tests/commands/test_husky_chat_setup.py`` の契約テストが固定する）。
    """
    anchor, project, tool_root = _tool_root_tree()
    try:
        marker = tool_root / "node" / "bin" / "node"
        marker.write_text("x", encoding="utf-8")
        declared = _tool_root_profile(anchor, project, tool_root, declared=True)
        bare = _tool_root_profile(anchor, project, tool_root, declared=False)

        stat_argv = ["/usr/bin/stat", "-f", "%z", str(marker)]
        assert _sandboxed(declared, stat_argv).returncode == 0, "申告した tool root 配下のファイルが stat できない"
        assert _sandboxed(bare, stat_argv).returncode != 0, "申告なしで stat が通る（対比が空振りしている）"

        write_argv = ["/usr/bin/touch", str(tool_root / "injected")]
        assert _sandboxed(declared, write_argv).returncode != 0, "申告した tool root へ write できてしまう"
        assert not (tool_root / "injected").exists()
    finally:
        shutil.rmtree(anchor, ignore_errors=True)


@pytest.mark.skipif(not _DARWIN, reason="Seatbelt は macOS 専用")
@pytest.mark.skipif(shutil.which("cc") is None, reason="Mach-O を用意する cc が無い")
def test_runtime_declared_tool_root_native_module_can_be_mapped():
    """#1733 AC-5: 申告した tool root 配下の Mach-O を dlopen できる（``file-map-executable`` の実測）。

    **exec ではなく dlopen で見るのが要点**（2026-08-13 実測）。base policy は
    ``(allow process-exec)`` を無条件に持つので、**tool の exec は grant の有無に関わらず成功する**
    — exec で対比を書くと必ず空振りする。``file-map-executable`` が実際に効くのは dylib の
    load で、deck-tools ではこれが実在の要件である（``sharp`` 等の native addon
    ``node_modules/**/*.node`` を ``require`` が dlopen する）。

    バイナリはその場で ``cc`` でビルドする。``/bin/echo`` 等の system バイナリを copy して使う
    ことはできない — 複製は platform binary の要件を満たさず、**sandbox とは無関係に**コード
    サイニングで ``SIGKILL``（rc=-9）される（同日実測）。

    ``cwd`` を granted project にするのも必須: 素の cwd（worktree）は read root ではないので、
    Python が ``sys.path`` を組む段階で EPERM になり、dlopen へ到達する前に落ちる。
    """
    anchor, project, tool_root = _tool_root_tree()
    try:
        source = anchor / "native.c"
        source.write_text("int probe(void){return 7;}\n", encoding="utf-8")
        native_module = tool_root / "node_modules" / "native.node"
        native_module.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["cc", "-dynamiclib", "-o", str(native_module), str(source)], check=True, capture_output=True)

        argv = [sys.executable, "-c", f"import ctypes; ctypes.CDLL({str(native_module)!r})"]
        declared = _tool_root_profile(anchor, project, tool_root, declared=True)
        bare = _tool_root_profile(anchor, project, tool_root, declared=False)

        loaded = subprocess.run(
            [seatbelt.SANDBOX_EXEC, "-f", str(declared), *argv],
            capture_output=True,
            text=True,
            check=False,
            cwd=str(project),
        )
        assert loaded.returncode == 0, f"申告した tool root の native module を dlopen できない: {loaded.stderr}"

        blocked = subprocess.run(
            [seatbelt.SANDBOX_EXEC, "-f", str(bare), *argv],
            capture_output=True,
            text=True,
            check=False,
            cwd=str(project),
        )
        assert blocked.returncode != 0, "申告なしで dlopen が通る（対比が空振りしている）"
        assert "blocked by sandbox" in blocked.stderr
    finally:
        shutil.rmtree(anchor, ignore_errors=True)


# ---------------------------------------------------------------------------
# persistent worker（launch_seatbelt / SeatbeltWorker）: #981 S5b
# ---------------------------------------------------------------------------


def test_seatbelt_worker_satisfies_confined_worker_protocol(tmp_path):
    prof_path = tmp_path / "p.sb"
    prof_path.write_text("(version 1)\n", encoding="utf-8")
    session_tmp = tmp_path / "session"
    w = seatbelt.SeatbeltWorker(
        name="cn",
        proc=FakeAsyncProc(),  # type: ignore[arg-type]
        profile_path=str(prof_path),
        session=SessionTmp(tmp_path, session_tmp),
    )
    assert isinstance(w, confinement.ConfinedWorker)


async def test_seatbelt_worker_astop_sends_sigterm(tmp_path):
    prof_path = tmp_path / "p.sb"
    prof_path.write_text("(version 1)\n", encoding="utf-8")
    session_tmp = tmp_path / "session"
    proc = FakeAsyncProc()
    w = seatbelt.SeatbeltWorker(
        name="cn",
        proc=proc,  # type: ignore[arg-type]
        profile_path=str(prof_path),
        session=SessionTmp(tmp_path, session_tmp),
    )
    await w.astop()
    assert proc.terminated is True
    assert proc.killed is False


async def test_seatbelt_worker_kill_sends_sigkill(tmp_path):
    prof_path = tmp_path / "p.sb"
    prof_path.write_text("(version 1)\n", encoding="utf-8")
    session_tmp = tmp_path / "session"
    proc = FakeAsyncProc()
    w = seatbelt.SeatbeltWorker(
        name="cn",
        proc=proc,  # type: ignore[arg-type]
        profile_path=str(prof_path),
        session=SessionTmp(tmp_path, session_tmp),
    )
    await w.kill()
    assert proc.killed is True


async def test_seatbelt_worker_wait_removes_profile_temp_and_session_tmp(tmp_path):
    prof_path = tmp_path / "p.sb"
    prof_path.write_text("(version 1)\n", encoding="utf-8")
    session_tmp = tmp_path / "session"
    session_tmp.mkdir()
    proc = FakeAsyncProc(rc=5)
    w = seatbelt.SeatbeltWorker(
        name="cn",
        proc=proc,  # type: ignore[arg-type]
        profile_path=str(prof_path),
        session=SessionTmp(tmp_path, session_tmp),
    )
    (session_tmp / seatbelt.CLAUDE_CONFIG_DIRNAME).mkdir()  # 子が作った config home 相当
    rc = await w.wait()
    assert rc == 5
    assert proc.waited is True
    assert not prof_path.exists()  # cleanup 済み
    assert not session_tmp.exists()  # session tmp も exit 後に消える（#1552 AC-5）


@pytest.mark.skipif(sys.platform == "win32", reason="Seatbelt の認証配送は POSIX directory fd を使う（#2851）")
async def test_launch_seatbelt_detached_and_cleans_up(monkeypatch, tmp_path):
    """launch は detached subprocess を起動し、wait 後に profile temp と session tmp を削除する。

    session tmp は **worker が生きている間は残り、``wait()`` で消える**（#1552 AC-5）。
    ``astop``/``kill`` の直後に消すと graceful shutdown 中の CLI から config home を引き抜くことになる。
    """
    proj = tmp_path / "proj"
    proj.mkdir()
    monkeypatch.setattr(seatbelt, "_ensure_available", lambda: None)
    monkeypatch.setattr(seatbelt, "_read_claude_credentials", lambda: None)  # 実 Keychain を触らない
    monkeypatch.setattr(seatbelt.tempfile, "gettempdir", lambda: str(tmp_path))  # 実 TMPDIR を汚さない

    captured: dict = {}

    async def _fake_exec(*cmd, **kw):
        captured["cmd"] = list(cmd)
        captured["cwd"] = kw.get("cwd")
        captured["env"] = kw.get("env")
        return FakeAsyncProc()

    monkeypatch.setattr(seatbelt.asyncio, "create_subprocess_exec", _fake_exec)
    handle = await seatbelt.launch_seatbelt(
        ["shepherd", "listen-worker", "/work", "--session-ts", "ts"],
        project_dir=proj,
        name="doggies-shepherd-in-meeting-9",
    )
    assert captured["cmd"][0] == seatbelt.SANDBOX_EXEC
    assert captured["env"][confinement.IN_CONTAINER_ENV] == "1"
    assert captured["env"]["CLAUDE_CONFIG_DIR"].endswith(seatbelt.CLAUDE_CONFIG_DIRNAME)  # #987
    assert isinstance(handle, seatbelt.SeatbeltWorker)

    session_tmp = Path(captured["env"]["CLAUDE_CONFIG_DIR"]).parent
    assert session_tmp.parent == tmp_path / seatbelt.SESSIONS_DIRNAME  # run 固有 dir の配下（#1552）
    assert session_tmp.is_dir()  # worker が生きている間は残る

    await handle.wait()  # profile temp / session tmp の cleanup が走る
    assert not session_tmp.exists()


@pytest.mark.skipif(not _DARWIN, reason="Seatbelt は macOS 専用")
async def test_runtime_astop_terminates_real_confined_process(tmp_path):
    """実 sandbox-exec 越しに detached 起動した長命プロセスが SIGTERM で実際に終了する（#981 S5b AC-5 相当）。

    ``launch_seatbelt`` 自体は doggies バイナリしか起動できない（``build_sandbox_exec_command`` が
    entrypoint を固定するため）ので、ここでは同じ機構（``sandbox-exec -f <profile>`` 配下を
    ``asyncio.create_subprocess_exec`` で detached 起動し signal を直送する）を ``/bin/sleep`` で
    直接検証する。sandbox-exec は exec 置換えのため signal は素通りする、という設計の根拠を実機で固定する。
    """
    project = tmp_path / "proj"
    project.mkdir()
    prof = seatbelt.build_profile(project=project, session_tmp=tmp_path)
    prof_path = tmp_path / "p.sb"
    prof_path.write_text(prof, encoding="utf-8")

    proc = await asyncio.create_subprocess_exec(seatbelt.SANDBOX_EXEC, "-f", str(prof_path), "/bin/sleep", "30")
    await asyncio.sleep(0.2)  # プロセスが実際に起動していることを確認する猶予
    assert proc.returncode is None, "sleep 30 はまだ終了していないはず"

    proc.terminate()  # SIGTERM
    try:
        rc = await asyncio.wait_for(proc.wait(), timeout=5.0)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        pytest.fail("SIGTERM で終了しなかった（sandbox-exec が signal を転送していない可能性）")
    assert rc != 0  # SIGTERM による非正常終了（sleep 30 の正常完了である 0 ではない）


def test_read_roots_includes_the_own_asset_roots(monkeypatch, tmp_path):
    """editable install では ``core/``（persona / schema）も readable root に入る。

    #1544 が read を deny-default へ反転したとき、``src/`` の欠落は実測で見つかったが
    ``core/`` は見落とされ、**confined な犬が 1 つも起動しなくなった**（2026-08-04 本番障害）。

    導出そのものは ``assets.own_asset_roots`` の単体テスト（``tests/test_assets.py``）が持ち、
    ここが見るのは「seatbelt がその結果を ``read_roots`` へ確かに載せるか」という繋ぎ目である。
    """
    fake_repo = tmp_path / "checkout"
    monkeypatch.setattr("doggies.assets.own_asset_roots", lambda **_: [fake_repo / "src", fake_repo / "core"])

    roots = seatbelt.read_roots(tmp_path / "proj", tmp_path / "sess")

    assert (fake_repo / "core") in roots, "core/（persona/schema）が grant されていない"
    assert (fake_repo / "src") in roots, "src/（既存の grant）が壊れている"


@pytest.mark.skipif(sys.platform == "win32", reason="Seatbelt は macOS 専用")
def test_profile_grants_the_own_asset_roots(monkeypatch, tmp_path):
    """生成 profile に ``core/`` の allow 行が実在する（``read_roots`` からの導出を profile 側で固定）。"""
    fake_repo = tmp_path / "checkout"
    monkeypatch.setattr("doggies.assets.own_asset_roots", lambda **_: [fake_repo / "src", fake_repo / "core"])

    prof = seatbelt.build_profile(project=tmp_path / "proj", session_tmp=tmp_path / "sess")

    assert f'(allow file-read* file-test-existence (subpath "{fake_repo / "core"}"))' in prof


def test_absent_own_asset_roots_are_still_granted(monkeypatch, tmp_path):
    """実在しない root も allow する（bwrap と違い、SBPL は不在 path の allow を書いても害が無い）。

    ここで bwrap 側の「不在なら落とす」を真似ると、``core/`` が checkout 途中などで一時的に
    見えないときに allow 行だけが静かに消える。enforcement の性質差を引数ではなく各
    enforcement 側で持つ、という #1621 の線引きを固定する。
    """
    fake_repo = tmp_path / "checkout"  # 実体を作らない
    monkeypatch.setattr("doggies.assets.own_asset_roots", lambda **_: [fake_repo / "src", fake_repo / "core"])

    roots = seatbelt.read_roots(tmp_path / "proj", tmp_path / "sess")

    assert (fake_repo / "core") in roots
    assert (fake_repo / "src") in roots


@pytest.mark.skipif(not _DARWIN, reason="Seatbelt は macOS 専用")
def test_runtime_stage_manifest_loads_under_the_profile(tmp_path):
    """**本番障害そのものの再現テスト。** confined 下で犬の persona がロードできる。

    2026-08-04、`doggies shepherd listen` が confined 子の import 時点で落ちた:

        ManifestError: agent manifest 'shepherd-in-meeting':
            frontmatter not found or invalid at .../core/dogs/shepherd-in-meeting.md

    症状が原因を指さないのが厄介な点。``agent_file_source_path`` は ``core/dogs/`` を rglob して
    識別子→パスの対応表を作るので、**読めないと rglob が空を返し**、存在しない平坦パス
    （``shepherd-in-meeting.md``。実体は ``shepherd/listen.md``）へフォールバックする。EPERM とは
    書かれないので、permission ではなくファイル配置の問題に見える。

    ``cat`` で読めることだけを見ても不足で（それは ``read_roots`` の単体テストが見る）、
    **実際に落ちた import 経路を通す**のがこのテストの役目。cwd は本番と同じく project にする
    （``-c`` は cwd を ``sys.path`` に入れるので、project 以外だと import machinery が
    未 grant のディレクトリを stat して別の理由で落ちる）。
    """
    project = tmp_path / "proj"
    project.mkdir()
    session_tmp = tmp_path / "sess"
    session_tmp.mkdir()
    prof_path = tmp_path / "p.sb"
    prof_path.write_text(seatbelt.build_profile(project=project, session_tmp=session_tmp), encoding="utf-8")

    proc = subprocess.run(
        [
            seatbelt.SANDBOX_EXEC,
            "-f",
            str(prof_path),
            sys.executable,
            "-c",
            "from doggies.commands.shepherd.stages import SHEPHERD_PRE_MEETING; print(SHEPHERD_PRE_MEETING.name)",
        ],
        capture_output=True,
        text=True,
        cwd=project,
    )

    assert proc.returncode == 0, f"confined 下で persona をロードできない: {proc.stderr[-500:]}"
    assert proc.stdout.strip() == "shepherd-pre-meeting"


# ---------------------------------------------------------------------------
# hardlink 越しの inode 脱出（#1597）
# ---------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform == "win32", reason="Seatbelt は macOS 専用")
def test_profile_denies_multi_name_inodes_inside_the_project(tmp_path):
    """project 限定で ``has-multiple-names`` を deny する 1 行が profile に出ること（#1597 AC-2）。"""
    project = tmp_path / "03_Project" / "clientA"
    project.mkdir(parents=True)
    profile = seatbelt.build_profile(project=project, session_tmp=tmp_path / "sess")

    assert "(file-attribute has-multiple-names)" in profile
    # **project subpath との require-all であること**が要点（#1597 AC-6）。裸の deny は
    # /usr/bin の 343/884 を巻き込み、/usr/bin/stat（nlink=2）で canary の probe 自身が壊れる。
    assert f'(require-all (subpath "{project.resolve()}") (file-attribute has-multiple-names))' in profile


@pytest.mark.skipif(sys.platform != "darwin", reason="seatbelt は macOS 専用")
def test_runtime_hardlink_into_a_sibling_is_denied_for_read_and_write(tmp_path):
    """hardlink 越しに兄弟クライアントを読めず・壊せないこと（#1597 AC-2/AC-4、実 sandbox-exec）。

    teeth（AC-5）: ``build_profile`` の deny 1 行を外すと read も write も通り、兄弟の中身が
    ``DESTROYED`` に化けることを実測で確認済み（2026-08-05）。
    """
    import os

    project = tmp_path / "03_Project" / "dev_x"
    project.mkdir(parents=True)
    sibling = tmp_path / "03_Project" / "dev_other"
    sibling.mkdir(parents=True)
    session_tmp = tmp_path / "sess"
    session_tmp.mkdir()

    secret = sibling / "secret.md"
    secret.write_text("ORIGINAL\n")
    normal = project / "normal.md"
    normal.write_text("plain\n")
    hardlink = project / "hard.md"
    os.link(secret, hardlink)

    profile = tmp_path / "p.sb"
    profile.write_text(seatbelt.build_profile(project=project, session_tmp=session_tmp))

    def run(script: str) -> int:
        return subprocess.run(
            ["/usr/bin/sandbox-exec", "-f", str(profile), "/bin/sh", "-c", script],
            capture_output=True,
            cwd=str(project),
            check=False,
        ).returncode

    assert run(f"cat {hardlink}") != 0, "hardlink 越しに兄弟を読めた"
    assert run(f"echo DESTROYED > {hardlink}") != 0, "hardlink 越しに兄弟へ書けた"
    assert secret.read_text().strip() == "ORIGINAL", "兄弟クライアントのファイルが壊された"

    # 過剰遮断が無いこと（AC-7）。nlink=1 の通常ファイルと、nlink>1 の system バイナリは無傷。
    assert run(f"cat {normal}") == 0, "project 内の通常ファイルが読めない"
    assert run(f"echo more >> {normal}") == 0, "project 内の通常ファイルへ書けない"
    assert run("/usr/bin/stat /etc/hosts >/dev/null") == 0, "nlink>1 の system バイナリを巻き込んだ"


# ---------------------------------------------------------------------------
# interpreter roots の別名保持 — #1929
# ---------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform == "win32", reason="Seatbelt は macOS 専用")
def test_interpreter_roots_keeps_the_uv_alias_root_distinct_from_the_real_root(monkeypatch, tmp_path):
    """``_interpreter_roots()`` は ``confinement.interpreter_roots()`` の返り値を再 resolve せず、
    別名 root と実体 root を別々の要素のまま返す（#1929）。

    ``confinement.interpreter_roots()`` は既に「別名の生値 ∪ 解決済みの実体」の union を返す
    設計（#1609）。ここへさらに ``.resolve()`` を掛けると別名側が実体側へ吸収されて同一の
    Path になり、呼び出し元 ``read_roots()`` の dedupe（``dict.fromkeys``）で 1 本化されて
    別名の grant が消える。結果、カーネルが exec 時に別名ディレクトリを stat する箇所が
    許可リストから漏れ、``file-read-metadata`` が deny され listen worker が無言で死ぬ
    （実機で確認済み）。
    """
    real_root = tmp_path / "uv" / "python" / "cpython-3.12.14-macos-aarch64-none"
    real_root.mkdir(parents=True)
    alias_root = tmp_path / "uv" / "python" / "cpython-3.12-macos-aarch64-none"
    alias_root.symlink_to(real_root)  # uv の別名ディレクトリは実体への dir symlink（#1609 実測）
    monkeypatch.setattr(
        confinement,
        "interpreter_roots",
        lambda *, runtime_root: [alias_root, real_root],
    )

    roots = seatbelt._interpreter_roots()  # noqa: SLF001

    assert alias_root in roots, "別名 root が resolve() で実体 root へ吸収され消えている"
    assert real_root in roots
    assert alias_root != real_root


# ---------------------------------------------------------------------------
# 凍結配布（PyInstaller onefile）— #1620
# ---------------------------------------------------------------------------


def _fake_frozen(monkeypatch, tmp_path):
    """凍結配布の ``sys`` 状態を模す（``sys.frozen`` / ``_MEIPASS`` / ``executable`` / ``prefix``）。"""
    meipass = tmp_path / "meipass"
    meipass.mkdir(exist_ok=True)
    dist = tmp_path / "dist"
    dist.mkdir(exist_ok=True)
    binary = dist / "doggies"
    binary.touch()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(meipass), raising=False)
    monkeypatch.setattr(sys, "executable", str(binary))
    monkeypatch.setattr(sys, "prefix", str(meipass))
    return binary


def test_frozen_entrypoint_is_the_distributed_binary_itself(monkeypatch, tmp_path):
    """凍結では配布バイナリ自身が entrypoint（#1620 AC-4/AC-11）。

    非凍結の解決順（venv の console script → PATH → ``python -m doggies``）へ落とすと、
    開発機では **PATH 上の editable install** を掴み、エンドユーザー機では ``doggies -m doggies``
    という不正な argv になる（2026-08-05 実測）。
    """
    binary = _fake_frozen(monkeypatch, tmp_path)
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: "/usr/local/bin/doggies")

    assert seatbelt._doggies_entrypoint() == [str(binary)]  # noqa: SLF001


def test_frozen_read_roots_grant_the_binary_directory_and_drop_the_over_grant(monkeypatch, tmp_path):
    """凍結では entrypoint の置き場を**明示的に** grant し、``_interpreter_roots`` は黙る（#1620 AC-5）。

    ``_interpreter_roots()`` の各 root は ``parent.parent`` なので、凍結では
    「バイナリを置いたディレクトリの**親**」という無意味な path を返す（実測では
    ``/Applications/doggies-desktop.app/Contents`` 相当が read 許可になっていた）。修理案が動くのが
    **この偶然の grant のおかげ**にならないよう、明示 grant と over-grant 停止は対で入れる。
    """
    binary = _fake_frozen(monkeypatch, tmp_path)
    project = tmp_path / "03_Project" / "clientA"
    project.mkdir(parents=True)

    assert seatbelt._interpreter_roots() == []  # noqa: SLF001
    roots = seatbelt.read_roots(project=project, session_tmp=tmp_path / "sess")
    assert binary.parent in roots, "凍結 entrypoint の置き場が grant されていない"
    assert binary.parent.parent not in roots, "over-grant（置き場の親）が残っている"


def test_frozen_profile_allows_the_bootloader_semaphore_only_when_frozen(monkeypatch, tmp_path):
    """凍結時だけ SysV セマフォを開ける（#1620）。

    PyInstaller onefile の bootloader は展開の排他制御に SysV セマフォを使い、deny-default 下では
    ``semctl: Operation not permitted`` で子が起動前に落ちる（2026-08-05 実測）。開けても兄弟
    クライアントの read は拒否されたまま（同実測）で、不変則には影響しない。
    """
    project = tmp_path / "03_Project" / "clientA"
    project.mkdir(parents=True)
    session_tmp = tmp_path / "sess"

    assert "(allow ipc-sysv-sem)" not in seatbelt.build_profile(project=project, session_tmp=session_tmp)

    _fake_frozen(monkeypatch, tmp_path)
    assert "(allow ipc-sysv-sem)" in seatbelt.build_profile(project=project, session_tmp=session_tmp)


# ---------------------------------------------------------------------------
# doggies 管理の plugin 置き場の配送（#1764）
# ---------------------------------------------------------------------------


def test_read_roots_grant_only_the_declared_dogs_injections(tmp_path):
    """檻に開く注入物は、verb が ``tool_roots`` で申告した犬の分だけ（#2502 AC-5）。

    husky chat は ``injections/husky`` を申告し、子は ``--plugin-dir`` でここを読む（ro）。置き場全体・他の犬の
    分・plugin の本体（``~/.doggies/plugins``）・``~/.doggies/connectors``・``~/.doggies/config``・
    ``~/.claude/plugins`` は開けない。申告しない犬（shepherd 等）の檻には注入物が 1 つも開かない。
    """
    from doggies import paths

    home = tmp_path / "home"
    place = paths.injections_root(home)
    husky = paths.injections_dir("husky", home)
    (husky / "document-skills" / "skills" / "pptx").mkdir(parents=True)
    (paths.injections_dir("shepherd", home) / "x" / "skills" / "y").mkdir(parents=True)
    body = paths.plugins_dir(home) / "duediligence"
    body.mkdir(parents=True)
    project = tmp_path / "03_Project" / "dev_x"
    project.mkdir(parents=True)

    plan = seatbelt.confinement_plan(project=project, session_tmp=tmp_path / "tmp", home=home, tool_roots=(husky,))
    lines = seatbelt.build_profile(
        project=project, session_tmp=tmp_path / "tmp", home=home, tool_roots=(husky,)
    ).splitlines()

    assert place not in plan.read_roots
    assert plan.can_read(husky / "document-skills" / "skills" / "pptx" / "SKILL.md") is True
    assert plan.can_write(husky / "document-skills" / "skills" / "pptx" / "SKILL.md") is False
    assert plan.can_read(place / "shepherd" / "x" / "skills" / "y" / "SKILL.md") is False
    assert plan.can_read(body.resolve() / "plugin.json") is False, "plugin の本体は檻に開けない"
    assert plan.can_read(paths.doggies_home(home).resolve() / "connectors" / "slack" / "x") is False
    assert plan.can_read(paths.user_config_dir(home).resolve() / "settings.json") is False
    assert not any(f'(subpath "{place}")' in line for line in lines)
    assert plan.can_read(home / ".claude" / "plugins" / "x") is False, "host の plugins ツリーは grant しない"

    undeclared = seatbelt.confinement_plan(project=project, session_tmp=tmp_path / "tmp", home=home)
    assert undeclared.can_read(husky / "document-skills" / "skills" / "pptx" / "SKILL.md") is False


# ---------------------------------------------------------------------------
# macOS の Codex も配送の骨格に乗る（#2876 AC-9）
# ---------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform != "darwin", reason="Seatbelt は macOS 専用")
def test_run_seatbelt_delivers_access_only_codex_login(fx, tmp_path, monkeypatch):
    """host の Codex 通常ログインを refresh token の無い写しで配り、子の同梱 CLI もログイン済みと判定する。

    修正前（``_seed_codex_home`` が ``auth.json`` を丸ごとコピー）は子の refresh token が ``R1`` で、ここが落ちる。
    """
    import json

    from tests.services.confinement.test_windows_tool_gate import (
        _child_login_status,
        _codex_login,
        _needs_bundled_codex,
    )

    _needs_bundled_codex()
    host = _codex_login(tmp_path)
    (host / "config.toml").write_text('model = "x"\n', encoding="utf-8")
    monkeypatch.setattr(confinement, "codex_home", lambda: host)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("CODEX_API_KEY", raising=False)
    seen: dict = {}

    def _fake_run(cmd, *, cwd, env):
        child_home = Path(env["CODEX_HOME"])
        seen["refresh"] = json.loads((child_home / "auth.json").read_text(encoding="utf-8"))["tokens"]["refresh_token"]
        seen["config"] = (child_home / "config.toml").read_text(encoding="utf-8")
        seen["status"] = _child_login_status(env)
        return 0

    monkeypatch.setattr(seatbelt.child_stderr, "run_with_stderr_tee", _fake_run)
    seatbelt.run_seatbelt(
        ["husky", "chat", confinement.PROJECT_PLACEHOLDER], project_dir=fx.project, backend_name="codex"
    )
    assert seen == {"refresh": "", "config": 'model = "x"\n', "status": 0}
    assert json.loads((host / "auth.json").read_text(encoding="utf-8"))["tokens"]["refresh_token"] == "R1"


@pytest.mark.skipif(sys.platform != "darwin", reason="Seatbelt は macOS 専用")
def test_run_seatbelt_codex_without_host_login_leaves_the_child_to_its_guidance(fx, tmp_path, monkeypatch):
    """host が未ログインなら何も配らず、子の CLI の通常の案内（``codex login``）に任せる（#2876 AC-10）。"""
    host = tmp_path / "no-login"
    host.mkdir()
    monkeypatch.setattr(confinement, "codex_home", lambda: host)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    seen: list[bool] = []

    def _fake_run(cmd, *, cwd, env):
        seen.append((Path(env["CODEX_HOME"]) / "auth.json").exists())
        return 0

    monkeypatch.setattr(seatbelt.child_stderr, "run_with_stderr_tee", _fake_run)
    seatbelt.run_seatbelt(
        ["husky", "chat", confinement.PROJECT_PLACEHOLDER], project_dir=fx.project, backend_name="codex"
    )
    assert seen == [False]


def test_seed_codex_config_does_not_follow_a_symlink_left_by_the_child(tmp_path, monkeypatch):
    """会話の session tmp に子が置いた symlink を辿って、host の設定を別の場所へ書かない（#2876）。"""
    host = tmp_path / "real-codex"
    host.mkdir()
    (host / "config.toml").write_text('model = "x"\n', encoding="utf-8")
    monkeypatch.setattr(seatbelt.confinement, "codex_home", lambda: host)
    child_home = tmp_path / "session" / "codex"
    child_home.mkdir(parents=True)
    outside = tmp_path / "outside.txt"
    outside.write_text("unchanged", encoding="utf-8")
    (child_home / "config.toml").symlink_to(outside)
    seatbelt._seed_codex_home(child_home)
    assert outside.read_text(encoding="utf-8") == "unchanged"
    assert not (child_home / "config.toml").is_symlink()
    assert (child_home / "config.toml").read_text(encoding="utf-8") == 'model = "x"\n'


@pytest.mark.skipif(sys.platform != "darwin", reason="Seatbelt は macOS 専用")
@pytest.mark.parametrize("api_key", [False, True])
def test_conversation_home_drops_a_leftover_codex_auth_when_not_delivering(fx, tmp_path, monkeypatch, api_key):
    """会話の設定ホームに前の版の丸ごとコピーが残っていても、配らない run の子には読ませない（#2876）。"""
    host = tmp_path / "no-login"
    host.mkdir()
    monkeypatch.setattr(confinement, "codex_home", lambda: host)
    if api_key:
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    else:
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(seatbelt.paths, "conversations_dir", lambda: tmp_path / "conversations")
    session = seatbelt._conversation_session_tmp("conv-1")
    stale = session / seatbelt.CODEX_CONFIG_DIRNAME
    stale.mkdir(parents=True)
    (stale / "auth.json").write_text('{"tokens": {"refresh_token": "R-old"}}', encoding="utf-8")
    seen: list[bool] = []

    def _fake_run(cmd, *, cwd, env):
        seen.append((Path(env["CODEX_HOME"]) / "auth.json").exists())
        return 0

    monkeypatch.setattr(seatbelt.child_stderr, "run_with_stderr_tee", _fake_run)
    seatbelt.run_seatbelt(
        ["husky", "chat", confinement.PROJECT_PLACEHOLDER],
        project_dir=fx.project,
        backend_name="codex",
        conversation_id="conv-1",
    )
    assert seen == [False]
