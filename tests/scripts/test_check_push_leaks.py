"""``scripts/check_push_leaks.py`` の契約（#110）。

前半は純粋な関数、中ほどは偽の ``gitleaks`` で ``main`` の分岐を押さえる（常に走る）。後半は
本物の gitleaks を入れた hook で、一時 repo から bare のリモートへ実際に ``git push`` し、
止まる・通るを確かめる。

偽の鍵はソースに書かず実行時に組み立てる。書くと、このリポジトリ自身の push の検査と
GitHub の push protection がこのファイルに反応する。
"""

from __future__ import annotations

import importlib.util
import json
import os
import secrets
import shutil
import string
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "check_push_leaks.py"
ZERO = "0" * 40
A, B, C = "a" * 40, "b" * 40, "c" * 40
TERM = "ZZTESTCLIENT"
TERM_JA = "ＺＺ試験顧客"
RULES_TOML = f"""
[extend]
useDefault = true

[[rules]]
id = "test-client-name"
description = "試験用の架空の顧客名"
regex = '''{TERM}|{TERM_JA}'''
keywords = ["{TERM.lower()}", "{TERM_JA}"]
"""

_spec = importlib.util.spec_from_file_location("check_push_leaks", SCRIPT)
assert _spec and _spec.loader
cpl = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = cpl  # dataclass が自分のモジュールを sys.modules から引く
_spec.loader.exec_module(cpl)


def _skip_without_posix_git() -> None:
    if sys.platform == "win32" or shutil.which("git") is None:
        pytest.skip("POSIX の git が要る（Windows 実機の確認は別 Issue）")


# --- 範囲の組み立て -----------------------------------------------------------------


def test_revs_exclude_what_the_push_remote_has() -> None:
    stdin = f"refs/heads/x {A} refs/heads/x {C}\nrefs/heads/y {B} refs/heads/y {ZERO}\n"
    revs = cpl.push_revs(stdin, [C, B], commit_exists=lambda _s: True)
    assert revs == [A, B, "--not", C, B]


def test_revs_skip_unknown_remote_tip() -> None:
    stdin = f"refs/heads/x {A} refs/heads/x {C}\n"
    assert cpl.push_revs(stdin, [B], commit_exists=lambda _s: False) == [A, "--not", B]


def test_revs_without_remote_name_scan_everything_reachable() -> None:
    stdin = f"refs/heads/x {A} refs/heads/x {ZERO}\n"
    assert cpl.push_revs(stdin, [], commit_exists=lambda _s: True) == [A]


def test_revs_branch_deletion_needs_no_scan() -> None:
    stdin = f"(delete) {ZERO} refs/heads/x {C}\n"
    assert cpl.push_revs(stdin, [], commit_exists=lambda _s: True) is None


# --- 追加ルールの解決と表示 -----------------------------------------------------------


def test_rules_unset_means_defaults_only() -> None:
    assert cpl.resolve_rules(None) is None


def test_rules_missing_file_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(cpl.LeakCheckError, match="読めません"):
        cpl.resolve_rules(str(tmp_path / "nope.toml"))


def test_rules_without_use_default_is_an_error(tmp_path: Path) -> None:
    rules = tmp_path / "rules.toml"
    rules.write_text(RULES_TOML.replace("useDefault = true", "useDefault = false"), encoding="utf-8")
    with pytest.raises(cpl.LeakCheckError, match="useDefault"):
        cpl.resolve_rules(str(rules))


def test_format_findings_shows_location_not_value() -> None:
    text = cpl.format_findings([cpl.Finding("abc1234567", "a.txt", 3, "rule-x", "a.txt:rule-x:3")])
    assert "abc1234567 a.txt:3" in text and "rule-x" in text and "a.txt:rule-x:3" in text


# --- 偽の gitleaks で main を通す ------------------------------------------------------

FAKE_GITLEAKS = """#!{python}
import json, os, sys
argv = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(json.dumps(argv) + "\\n")
mode = os.environ.get("FAKE_MODE", "clean")
report = argv[argv.index("--report-path") + 1]
if mode == "crash":
    sys.stderr.write("boom\\n"); sys.exit(2)
if mode == "garbage":
    open(report, "w").write("not json"); sys.exit(1)
if mode == "warn":
    sys.stderr.write("ERR fatal: bad object\\n"); open(report, "w").write("[]"); sys.exit(0)
if argv[0] == "dir" and mode != "nocanary":
    open(report, "w").write(json.dumps([{{
        "Commit": "", "File": os.path.join(argv[1], "canary.txt"), "StartLine": 1,
        "RuleID": "github-pat", "Fingerprint": "x"}}]))
    sys.exit(1)
if mode == "found" and argv[0] == "git":
    open(report, "w").write(json.dumps([{{
        "Commit": "abcdef1234567890", "File": "a.txt", "StartLine": 2,
        "RuleID": "rule-x", "Fingerprint": "abcdef:a.txt:rule-x:2",
        "Secret": "REDACTED", "Match": "REDACTED"}}]))
    sys.exit(1)
open(report, "w").write("[]")
"""


def _git_env() -> dict[str, str]:
    # GIT_* は tests/conftest.py の isolate_git_env が剥がしてある。利用者の global config を拾わせない。
    env = dict(os.environ)
    env.update(
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_AUTHOR_NAME="t",
        GIT_AUTHOR_EMAIL="t@example.invalid",
        GIT_COMMITTER_NAME="t",
        GIT_COMMITTER_EMAIL="t@example.invalid",
    )
    return env


def _run(args: list[str], cwd: Path, env: dict[str, str], stdin: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, cwd=cwd, env=env, input=stdin, capture_output=True, text=True, check=False)


def _commit(work: Path, env: dict[str, str], name: str, text: str, message: str | None = None) -> str:
    (work / name).write_text(text, encoding="utf-8")
    assert _run(["git", "add", name], work, env).returncode == 0
    assert _run(["git", "commit", "-q", "-m", message or f"edit {name}"], work, env).returncode == 0
    return _run(["git", "rev-parse", "HEAD"], work, env).stdout.strip()


@pytest.fixture
def fake(tmp_path: Path) -> tuple[Path, dict[str, str], Path, str]:
    _skip_without_posix_git()
    env = _git_env()
    bindir = tmp_path / "bin"
    bindir.mkdir()
    gl = bindir / "gitleaks"
    gl.write_text(FAKE_GITLEAKS.format(python=sys.executable), encoding="utf-8")
    gl.chmod(0o755)
    log = tmp_path / "gitleaks.log"
    env["PATH"] = f"{bindir}{os.pathsep}/usr/bin{os.pathsep}/bin"
    env["FAKE_LOG"] = str(log)
    work = tmp_path / "repo"
    assert _run(["git", "init", "-q", "-b", "main", str(work)], tmp_path, env).returncode == 0
    sha = _commit(work, env, "a.txt", "hello\n")
    return work, env, log, f"refs/heads/main {sha} refs/heads/main {ZERO}\n"


def _check(work: Path, env: dict[str, str], stdin: str) -> subprocess.CompletedProcess[str]:
    # fixture の repo にはリモートが無いので、範囲は先端から辿れる履歴すべてになる
    return _run([sys.executable, str(SCRIPT), "origin", "url"], work, env, stdin)


def test_main_clean_passes_and_warns_without_rules(fake) -> None:
    work, env, log, stdin = fake
    proc = _check(work, env, stdin)
    assert proc.returncode == 0, proc.stderr
    assert "顧客名は検査していません" in proc.stderr
    calls = log.read_text(encoding="utf-8").splitlines()
    assert len(calls) == 2  # 差分（git）とコミットメッセージ（dir）
    argv = json.loads(calls[0])
    assert argv[:3] == ["git", "--log-opts", f"--remerge-diff --no-textconv {stdin.split()[1]}"]
    assert "--redact" in argv and "--ignore-gitleaks-allow" in argv
    # 外のルールが無くても、既定のルールだけの設定を明示して渡す（.gitleaks.toml や環境変数に探させない）
    assert Path(argv[argv.index("--config") + 1]).name == "default.toml"
    assert json.loads(calls[1])[0] == "dir"


def test_main_passes_rules_when_configured(fake, tmp_path: Path) -> None:
    work, env, log, stdin = fake
    rules = tmp_path / "rules.toml"
    rules.write_text(RULES_TOML, encoding="utf-8")
    _run(["git", "config", "doggies.leakRules", str(rules)], work, env)
    proc = _check(work, env, stdin)
    assert proc.returncode == 0, proc.stderr
    assert "顧客名は検査していません" not in proc.stderr
    argv = json.loads(log.read_text(encoding="utf-8").splitlines()[0])
    assert argv[argv.index("--config") + 1] == str(rules)


def test_main_unusable_rules_blocks(fake, tmp_path: Path) -> None:
    work, env, log, stdin = fake
    _run(["git", "config", "doggies.leakRules", str(tmp_path / "gone.toml")], work, env)
    proc = _check(work, env, stdin)
    assert proc.returncode == 1
    assert "検査できなかったため push を止めました" in proc.stderr
    assert not log.exists()


def test_main_finding_blocks_with_location(fake) -> None:
    work, env, _log, stdin = fake
    env["FAKE_MODE"] = "found"
    proc = _check(work, env, stdin)
    assert proc.returncode == 1
    assert "a.txt:2" in proc.stderr and "rule-x" in proc.stderr
    assert "指紋: a.txt:rule-x:2" in proc.stderr  # コミットに結びつかない形（rebase しても効く）


@pytest.mark.parametrize("mode", ["crash", "garbage", "warn", "nocanary"])
def test_main_gitleaks_failure_blocks(fake, mode: str) -> None:
    work, env, _log, stdin = fake
    env["FAKE_MODE"] = mode
    proc = _check(work, env, stdin)
    assert proc.returncode == 1
    assert "検査できなかったため push を止めました" in proc.stderr


def test_main_without_gitleaks_blocks_with_hint(fake) -> None:
    work, env, _log, stdin = fake
    env["PATH"] = f"/usr/bin{os.pathsep}/bin"
    if shutil.which("gitleaks", path=env["PATH"]):
        pytest.skip("gitleaks がシステムの PATH にあるため、無い状態を作れない")
    proc = _check(work, env, stdin)
    assert proc.returncode == 1
    assert "brew install gitleaks" in proc.stderr


# --- 本物の gitleaks で実際に push する -----------------------------------------------

REAL_GITLEAKS = shutil.which("gitleaks")


def _fake_token() -> str:
    alphabet = string.ascii_letters + string.digits
    return "ghp" + "_" + "".join(secrets.choice(alphabet) for _ in range(36))


@pytest.fixture
def pushrepo(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    _skip_without_posix_git()
    if REAL_GITLEAKS is None:
        # stellar:debt(test) CI に gitleaks が無く、本物での push の試験は手元でしか走らない。
        # upgrade: CI に gitleaks を入れる
        pytest.skip("gitleaks が PATH に無い")
    env = _git_env()
    env["PATH"] = f"{Path(REAL_GITLEAKS).parent}{os.pathsep}/usr/bin{os.pathsep}/bin"
    remote = tmp_path / "remote.git"
    work = tmp_path / "repo"
    assert _run(["git", "init", "-q", "--bare", str(remote)], tmp_path, env).returncode == 0
    assert _run(["git", "init", "-q", "-b", "main", str(work)], tmp_path, env).returncode == 0
    assert _run(["git", "remote", "add", "origin", str(remote)], work, env).returncode == 0
    hook = work / ".git" / "hooks" / "pre-push"
    hook.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{SCRIPT}" "$@"\n', encoding="utf-8")
    hook.chmod(0o755)
    rules = tmp_path / "rules.toml"
    rules.write_text(RULES_TOML, encoding="utf-8")
    assert _run(["git", "config", "doggies.leakRules", str(rules)], work, env).returncode == 0
    _commit(work, env, "readme.txt", "start\n")
    assert _push(work, env, "--no-verify", "main").returncode == 0
    return work, env


def _push(work: Path, env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return _run(["git", "push", "origin", *args], work, env)


def test_push_with_client_name_is_blocked_without_showing_it(pushrepo) -> None:
    work, env = pushrepo
    _commit(work, env, "notes.md", f"meeting with {TERM} tomorrow\n")
    proc = _push(work, env, "main")
    assert proc.returncode != 0
    assert "notes.md:1" in proc.stderr and "test-client-name" in proc.stderr
    assert TERM not in proc.stderr


def test_push_that_only_removes_client_name_passes(pushrepo) -> None:
    work, env = pushrepo
    _commit(work, env, "notes.md", f"{TERM}\n")
    assert _push(work, env, "--no-verify", "main").returncode == 0
    (work / "notes.md").write_text("cleaned\n", encoding="utf-8")
    _run(["git", "commit", "-q", "-am", "remove"], work, env)
    proc = _push(work, env, "main")
    assert proc.returncode == 0, proc.stderr


def test_push_checks_only_commits_not_on_remote(pushrepo) -> None:
    work, env = pushrepo
    _commit(work, env, "old.md", f"{TERM}\n")
    assert _push(work, env, "--no-verify", "main").returncode == 0
    _commit(work, env, "new.md", "unrelated\n")
    proc = _push(work, env, "main")
    assert proc.returncode == 0, proc.stderr


def test_new_branch_and_deletion(pushrepo) -> None:
    work, env = pushrepo
    _commit(work, env, "old.md", f"{TERM}\n")
    assert _push(work, env, "--no-verify", "main").returncode == 0
    _run(["git", "checkout", "-q", "-b", "topic"], work, env)
    _commit(work, env, "topic.md", "fine\n")
    proc = _push(work, env, "topic")
    assert proc.returncode == 0, proc.stderr  # push 済みの main の語は、新しいブランチでは見ない
    assert "問題は見つかりませんでした" in proc.stderr
    _commit(work, env, "topic2.md", f"{TERM}\n")
    bad = _run(["git", "rev-parse", "HEAD"], work, env).stdout.strip()
    proc = _push(work, env, "topic")
    assert proc.returncode != 0
    assert f"{bad[:10]} topic2.md:1" in proc.stderr and "old.md" not in proc.stderr
    proc = _push(work, env, "--delete", "topic")
    assert proc.returncode == 0, proc.stderr
    assert "check_push_leaks" not in proc.stderr


def test_push_with_secret_is_blocked_by_default_rules(pushrepo) -> None:
    work, env = pushrepo
    _run(["git", "config", "--unset", "doggies.leakRules"], work, env)
    token = _fake_token()
    _commit(work, env, "config.txt", f"token = {token}\n")
    proc = _push(work, env, "main")
    assert proc.returncode != 0
    assert "config.txt:1" in proc.stderr
    assert token not in proc.stderr


def test_commit_on_another_remote_is_still_checked(pushrepo, tmp_path: Path) -> None:
    work, env = pushrepo
    other = tmp_path / "private.git"
    assert _run(["git", "init", "-q", "--bare", str(other)], tmp_path, env).returncode == 0
    assert _run(["git", "remote", "add", "private", str(other)], work, env).returncode == 0
    _commit(work, env, "notes.md", f"{TERM}\n")
    assert _run(["git", "push", "-q", "--no-verify", "private", "main"], work, env).returncode == 0
    proc = _push(work, env, "main")
    assert proc.returncode != 0
    assert "notes.md:1" in proc.stderr


def test_repo_config_and_env_cannot_replace_default_rules(pushrepo, tmp_path: Path) -> None:
    work, env = pushrepo
    _run(["git", "config", "--unset", "doggies.leakRules"], work, env)
    no_defaults = '[[rules]]\nid = "only"\nregex = "NEVERMATCHES"\n'
    (work / ".gitleaks.toml").write_text(no_defaults, encoding="utf-8")  # コミットしなくても gitleaks は読む
    env_config = tmp_path / "env.toml"
    env_config.write_text(no_defaults, encoding="utf-8")
    env["GITLEAKS_CONFIG"] = str(env_config)
    _commit(work, env, "config.txt", f"token = {_fake_token()}\n")
    proc = _push(work, env, "main")
    assert proc.returncode != 0
    assert "config.txt:1" in proc.stderr


def test_secret_added_while_resolving_a_merge_is_blocked(pushrepo) -> None:
    work, env = pushrepo
    _run(["git", "checkout", "-q", "-b", "side"], work, env)
    _commit(work, env, "side.md", "side\n")
    _run(["git", "checkout", "-q", "main"], work, env)
    _commit(work, env, "main.md", "main\n")
    assert _run(["git", "merge", "-q", "--no-commit", "--no-ff", "side"], work, env).returncode == 0
    (work / "merged.md").write_text(f"{TERM}\n", encoding="utf-8")
    _run(["git", "add", "merged.md"], work, env)
    assert _run(["git", "commit", "-q", "-m", "merge side"], work, env).returncode == 0
    proc = _push(work, env, "main")
    assert proc.returncode != 0
    assert "merged.md:1" in proc.stderr


def test_client_name_in_commit_message_is_blocked(pushrepo) -> None:
    work, env = pushrepo
    _commit(work, env, "fine.md", "fine\n", message=f"follow up with {TERM}")
    proc = _push(work, env, "main")
    assert proc.returncode != 0
    assert "(コミットメッセージ)" in proc.stderr and "test-client-name" in proc.stderr
    assert "canary" not in proc.stderr
    assert TERM not in proc.stderr


def test_inline_allow_comment_does_not_bypass(pushrepo) -> None:
    work, env = pushrepo
    _commit(work, env, "notes.md", f"{TERM} # gitleaks:allow\n")
    proc = _push(work, env, "main")
    assert proc.returncode != 0
    assert "notes.md:1" in proc.stderr


def test_message_that_looks_like_an_archive_is_still_checked(pushrepo) -> None:
    work, env = pushrepo
    _commit(work, env, "fine.md", "fine\n", message=f"%PDF-1.4 {TERM}")
    proc = _push(work, env, "main")
    assert proc.returncode != 0
    assert "(コミットメッセージ)" in proc.stderr


def test_client_name_in_file_path_is_blocked(pushrepo) -> None:
    work, env = pushrepo
    _commit(work, env, f"{TERM}_report.md", "hi\n")
    proc = _push(work, env, "main")
    assert proc.returncode != 0
    assert "(ファイルのパス)" in proc.stderr and TERM not in proc.stderr


def test_client_name_in_author_email_is_blocked(pushrepo) -> None:
    work, env = pushrepo
    env = {**env, "GIT_AUTHOR_EMAIL": f"me@{TERM}.example"}
    _commit(work, env, "fine.md", "fine\n")
    proc = _push(work, env, "main")
    assert proc.returncode != 0
    assert "(作者)" in proc.stderr


def test_remote_whose_name_extends_the_push_remote_is_not_trusted(pushrepo, tmp_path: Path) -> None:
    work, env = pushrepo
    nested = tmp_path / "nested.git"
    assert _run(["git", "init", "-q", "--bare", str(nested)], tmp_path, env).returncode == 0
    assert _run(["git", "remote", "add", "origin/priv", str(nested)], work, env).returncode == 0
    _commit(work, env, "notes.md", f"{TERM}\n")
    assert _run(["git", "push", "-q", "--no-verify", "origin/priv", "main"], work, env).returncode == 0
    proc = _push(work, env, "main")
    assert proc.returncode != 0
    assert "notes.md:1" in proc.stderr


def test_pushurl_means_tracking_refs_are_not_trusted(pushrepo, tmp_path: Path) -> None:
    work, env = pushrepo
    other = tmp_path / "other.git"
    assert _run(["git", "init", "-q", "--bare", str(other)], tmp_path, env).returncode == 0
    _commit(work, env, "notes.md", f"{TERM}\n")
    assert _push(work, env, "--no-verify", "main").returncode == 0  # origin の追跡ブランチに載る
    assert _run(["git", "config", "remote.origin.pushurl", str(other)], work, env).returncode == 0
    proc = _push(work, env, "main")
    assert proc.returncode != 0
    assert "notes.md:1" in proc.stderr


def test_user_git_config_cannot_hide_the_diff(pushrepo) -> None:
    work, env = pushrepo
    for key, value in (("color.ui", "always"), ("color.diff", "always"), ("log.showRoot", "false")):
        assert _run(["git", "config", key, value], work, env).returncode == 0
    _commit(work, env, "notes.md", f"{TERM}\n")
    proc = _push(work, env, "main")
    assert proc.returncode != 0
    assert "notes.md:1" in proc.stderr


def test_root_commit_is_checked_even_with_show_root_off(tmp_path: Path) -> None:
    _skip_without_posix_git()
    if REAL_GITLEAKS is None:
        pytest.skip("gitleaks が PATH に無い")
    env = _git_env()
    env["PATH"] = f"{Path(REAL_GITLEAKS).parent}{os.pathsep}/usr/bin{os.pathsep}/bin"
    work = tmp_path / "repo"
    assert _run(["git", "init", "-q", "-b", "main", str(work)], tmp_path, env).returncode == 0
    assert _run(["git", "config", "log.showRoot", "false"], work, env).returncode == 0
    rules = tmp_path / "rules.toml"
    rules.write_text(RULES_TOML, encoding="utf-8")
    _run(["git", "config", "doggies.leakRules", str(rules)], work, env)
    sha = _commit(work, env, "root.md", f"{TERM}\n")
    proc = _run([sys.executable, str(SCRIPT)], work, env, f"refs/heads/main {sha} refs/heads/main {ZERO}\n")
    assert proc.returncode == 1
    assert "root.md:1" in proc.stderr


def test_japanese_name_in_message_survives_log_output_encoding(pushrepo) -> None:
    work, env = pushrepo
    assert _run(["git", "config", "i18n.logOutputEncoding", "Shift_JIS"], work, env).returncode == 0
    _commit(work, env, "fine.md", "fine\n", message=f"{TERM_JA} 向けの修正")
    proc = _push(work, env, "main")
    assert proc.returncode != 0
    assert "(コミットメッセージ)" in proc.stderr and TERM_JA not in proc.stderr


def test_set_url_to_a_new_remote_checks_everything(pushrepo, tmp_path: Path) -> None:
    work, env = pushrepo
    _commit(work, env, "notes.md", f"{TERM}\n")
    assert _push(work, env, "--no-verify", "main").returncode == 0  # 旧 URL の追跡ブランチに載る
    fresh = tmp_path / "fresh.git"
    assert _run(["git", "init", "-q", "--bare", str(fresh)], tmp_path, env).returncode == 0
    assert _run(["git", "remote", "set-url", "origin", str(fresh)], work, env).returncode == 0
    proc = _push(work, env, "main")
    assert proc.returncode != 0
    assert "notes.md:1" in proc.stderr


def test_path_added_in_a_merge_is_checked(pushrepo) -> None:
    work, env = pushrepo
    _run(["git", "checkout", "-q", "-b", "side"], work, env)
    _commit(work, env, "side.md", "side\n")
    _run(["git", "checkout", "-q", "main"], work, env)
    _commit(work, env, "main.md", "main\n")
    assert _run(["git", "merge", "-q", "--no-commit", "--no-ff", "side"], work, env).returncode == 0
    (work / f"{TERM}_x.md").write_text("unrelated\n", encoding="utf-8")
    _run(["git", "add", "."], work, env)
    assert _run(["git", "commit", "-q", "-m", "merge side"], work, env).returncode == 0
    proc = _push(work, env, "main")
    assert proc.returncode != 0
    assert "(ファイルのパス)" in proc.stderr


def test_removing_a_published_path_passes(pushrepo) -> None:
    work, env = pushrepo
    _commit(work, env, f"{TERM}_x.md", "unrelated\n")
    assert _push(work, env, "--no-verify", "main").returncode == 0
    assert _run(["git", "rm", "-q", f"{TERM}_x.md"], work, env).returncode == 0
    assert _run(["git", "commit", "-q", "-m", "remove"], work, env).returncode == 0
    proc = _push(work, env, "main")
    assert proc.returncode == 0, proc.stderr


def test_git_c_on_push_cannot_override_the_pinned_config(pushrepo) -> None:
    work, env = pushrepo
    _commit(work, env, "notes.md", f"{TERM}\n")
    cmd = [
        "git",
        "-c",
        "color.ui=always",
        "-c",
        "color.diff=always",
        "-c",
        "log.showRoot=false",
        "push",
        "origin",
        "main",
    ]
    proc = _run(cmd, work, env)
    assert proc.returncode != 0
    assert "notes.md:1" in proc.stderr


def test_japanese_file_name_is_checked(pushrepo) -> None:
    work, env = pushrepo
    _commit(work, env, f"{TERM_JA}_報告.md", "hi\n")
    proc = _push(work, env, "main")
    assert proc.returncode != 0
    assert "(ファイルのパス)" in proc.stderr and TERM_JA not in proc.stderr


def test_textconv_cannot_hide_the_diff(pushrepo) -> None:
    work, env = pushrepo
    (work / ".git" / "info").mkdir(exist_ok=True)
    (work / ".git" / "info" / "attributes").write_text("*.md diff=hide\n", encoding="utf-8")
    assert _run(["git", "config", "diff.hide.textconv", "true"], work, env).returncode == 0
    _commit(work, env, "notes.md", f"{TERM}\n")
    proc = _push(work, env, "main")
    assert proc.returncode != 0
    assert "notes.md:1" in proc.stderr
