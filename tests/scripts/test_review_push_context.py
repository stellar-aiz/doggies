"""``scripts/review_push_context.py`` の契約（#111）。

本物の ``claude`` は呼ばない。決まった JSON を返す偽の ``claude`` を PATH に置き、一時 repo から
bare のリモートへ実際に ``git push`` して、止まる・通るを確かめる。push は制御端末を外して
（``start_new_session``）起動し、非対話の push（AI のセッションなど）として扱わせる。
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "review_push_context.py"

_spec = importlib.util.spec_from_file_location("review_push_context", SCRIPT)
assert _spec and _spec.loader
rpc = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = rpc  # dataclass が自分のモジュールを sys.modules から引く
_spec.loader.exec_module(rpc)

# 偽の claude。受け取った標準入力と引数を FAKE_DIR に残し、FAKE_MODE の答えを返す。
FAKE_CLAUDE = """#!{python}
import json, os, sys, time
d = os.environ["FAKE_DIR"]
open(os.path.join(d, "stdin.txt"), "w", encoding="utf-8").write(sys.stdin.read())
open(os.path.join(d, "argv.json"), "w", encoding="utf-8").write(json.dumps(sys.argv[1:]))
open(os.path.join(d, "cwd.txt"), "w", encoding="utf-8").write(os.getcwd())
mode = os.environ.get("FAKE_MODE", "clean")
if mode == "slow":
    time.sleep(30)
if mode == "garbage":
    print("not json")
    sys.exit(0)
if mode == "crash":
    print("boom", file=sys.stderr)
    sys.exit(2)
findings = []
if mode == "finding":
    findings = [{{"commit": "abc1234567", "file": "notes.md", "line": 2, "reason": "非公開の Issue への参照"}}]
print(json.dumps({{"type": "result", "is_error": False, "structured_output": {{"findings": findings}}}}))
"""


def _skip_without_posix_git() -> None:
    if sys.platform == "win32" or shutil.which("git") is None:
        pytest.skip("POSIX の git が要る（Windows 実機の確認は別 Issue）")


def _git_env() -> dict[str, str]:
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


def _run(args: list[str], cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    # 制御端末を外す: hook は /dev/tty を開けず、非対話として扱う
    return subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, check=False, start_new_session=True)


def _commit(work: Path, env: dict[str, str], name: str, text: str, message: str | None = None) -> str:
    (work / name).write_text(text)
    assert _run(["git", "add", "-A"], work, env).returncode == 0
    assert _run(["git", "commit", "-q", "-m", message or f"edit {name}"], work, env).returncode == 0
    return _run(["git", "rev-parse", "HEAD"], work, env).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> tuple[Path, dict[str, str], Path]:
    """bare のリモートへ 1 回 push 済みの repo。hook はこの検査だけ。"""
    _skip_without_posix_git()
    env = _git_env()
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake = bindir / "claude"
    fake.write_text(FAKE_CLAUDE.format(python=sys.executable))
    fake.chmod(0o755)
    record = tmp_path / "record"
    record.mkdir()
    env["PATH"] = f"{bindir}{os.pathsep}/usr/bin{os.pathsep}/bin"
    env["FAKE_DIR"] = str(record)
    remote = tmp_path / "remote.git"
    work = tmp_path / "repo"
    assert _run(["git", "init", "-q", "--bare", str(remote)], tmp_path, env).returncode == 0
    assert _run(["git", "init", "-q", "-b", "main", str(work)], tmp_path, env).returncode == 0
    assert _run(["git", "remote", "add", "origin", str(remote)], work, env).returncode == 0
    hook = work / ".git" / "hooks" / "pre-push"
    hook.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{SCRIPT}" "$@"\n')
    hook.chmod(0o755)
    _commit(work, env, "notes.md", "already public line\nsecond public line\n", "first commit")
    assert _run(["git", "push", "-q", "--no-verify", "origin", "main"], work, env).returncode == 0
    return work, env, record


def _push(work: Path, env: dict[str, str], mode: str) -> subprocess.CompletedProcess[str]:
    return _run(["git", "push", "origin", "main"], work, {**env, "FAKE_MODE": mode})


# --- push で確かめる（AC-1〜AC-5） ----------------------------------------------------


def test_finding_blocks_noninteractive_push_and_shows_where_and_why(repo) -> None:
    work, env, _ = repo
    _commit(work, env, "notes.md", "already public line\nsee the internal tracker\n")
    proc = _push(work, env, "finding")
    assert proc.returncode != 0
    assert "abc1234567 notes.md:2  非公開の Issue への参照" in proc.stderr
    assert "端末で確認できないため push を止めました" in proc.stderr


def test_no_finding_lets_push_through(repo) -> None:
    work, env, _ = repo
    _commit(work, env, "notes.md", "already public line\nharmless\n")
    proc = _push(work, env, "clean")
    assert proc.returncode == 0, proc.stderr
    assert "指摘はありませんでした" in proc.stderr


@pytest.mark.parametrize("mode", ["garbage", "crash"])
def test_unreadable_answer_blocks_noninteractive_push(repo, mode: str) -> None:
    work, env, _ = repo
    _commit(work, env, "notes.md", "already public line\nharmless\n")
    proc = _push(work, env, mode)
    assert proc.returncode != 0
    assert "確認できませんでした" in proc.stderr


def test_missing_claude_skips_with_notice(repo) -> None:
    work, env, _ = repo
    (Path(env["PATH"].split(os.pathsep)[0]) / "claude").unlink()
    _commit(work, env, "notes.md", "already public line\nharmless\n")
    proc = _push(work, env, "finding")
    assert proc.returncode == 0, proc.stderr
    assert "claude が見つからないため" in proc.stderr


def test_input_has_only_added_lines_of_unpushed_commits(repo) -> None:
    work, env, record = repo
    _commit(work, env, "notes.md", "already public line\nfresh added line\n", "replace the second line")
    proc = _push(work, env, "clean")
    assert proc.returncode == 0, proc.stderr
    sent = (record / "stdin.txt").read_text(encoding="utf-8")
    assert "--- notes.md\nL2: fresh added line\n" in sent
    assert "replace the second line" in sent
    assert "second public line" not in sent  # 削除行
    assert "already public line" not in sent and "first commit" not in sent  # push 先にあるコミット
    argv = json.loads((record / "argv.json").read_text(encoding="utf-8"))
    assert argv[:3] == ["-p", "--tools", ""] and "--no-session-persistence" in argv
    # Windows の claude.cmd は cmd.exe を通るので、引数に改行と cmd.exe の特殊文字を入れない
    assert not any(ch in arg for arg in argv for ch in "\n\r&|<>^%")
    assert sent.startswith(rpc.INSTRUCTIONS) and rpc.INPUT_MARKER in sent
    assert Path((record / "cwd.txt").read_text(encoding="utf-8")) != work  # repo の CLAUDE.md を読ませない


def test_context_file_is_added_to_the_instructions(repo, tmp_path: Path) -> None:
    work, env, record = repo
    context = tmp_path / "context.md"
    context.write_text("ZZ-internal-repo は非公開\n")
    assert _run(["git", "config", "doggies.leakReviewContext", str(context)], work, env).returncode == 0
    _commit(work, env, "notes.md", "already public line\nharmless\n")
    assert _push(work, env, "clean").returncode == 0
    sent = (record / "stdin.txt").read_text(encoding="utf-8")
    assert "ZZ-internal-repo は非公開" in sent.rsplit(f"\n{rpc.INPUT_MARKER}\n", 1)[0]


def test_push_of_already_public_commits_is_not_reviewed(repo) -> None:
    work, env, record = repo
    proc = _run(["git", "push", "origin", "main:side"], work, {**env, "FAKE_MODE": "finding"})
    assert proc.returncode == 0, proc.stderr
    assert "確認を飛ばしました" in proc.stderr
    assert not (record / "stdin.txt").exists()


def test_branch_deletion_is_not_reviewed(repo) -> None:
    work, env, record = repo
    assert _run(["git", "push", "-q", "--no-verify", "origin", "main:side"], work, env).returncode == 0
    proc = _run(["git", "push", "origin", ":side"], work, {**env, "FAKE_MODE": "finding"})
    assert proc.returncode == 0, proc.stderr
    assert not (record / "stdin.txt").exists()


# --- main を直接呼ぶ（時間切れ・大きすぎる入力） -------------------------------------------


def _call_main(work: Path, env: dict[str, str], monkeypatch, answer: bool | None) -> int:
    """hook と同じ引数で main を直接呼ぶ。端末の答えは ``answer``（None は非対話）。"""
    for key in ("PATH", "FAKE_DIR", "FAKE_MODE"):
        if key in env:
            monkeypatch.setenv(key, env[key])
    monkeypatch.chdir(work)
    monkeypatch.setattr(rpc, "ask_tty", lambda _q: answer)
    sha = _run(["git", "rev-parse", "HEAD"], work, env).stdout.strip()
    stdin = f"refs/heads/main {sha} refs/heads/main {'0' * 40}\n"
    return rpc.main(stdin, ["origin", str(work.parent / "remote.git")])


def test_timeout_blocks_when_noninteractive(repo, monkeypatch, capsys) -> None:
    work, env, _ = repo
    _commit(work, env, "notes.md", "already public line\nharmless\n")
    monkeypatch.setattr(rpc, "CLAUDE_TIMEOUT", 0.5)
    assert _call_main(work, {**env, "FAKE_MODE": "slow"}, monkeypatch, None) == 1
    assert "0.5 秒で終わりませんでした" in capsys.readouterr().err


@pytest.mark.parametrize(("answer", "code"), [(True, 0), (False, 1)])
def test_oversized_input_goes_to_the_person(repo, monkeypatch, capsys, answer: bool, code: int) -> None:
    work, env, record = repo
    _commit(work, env, "big.txt", "x\n" * 1000)
    monkeypatch.setattr(rpc, "MAX_INPUT_CHARS", 100)
    assert _call_main(work, env, monkeypatch, answer) == code
    assert "大きすぎて読ませませんでした" in capsys.readouterr().err
    assert not (record / "stdin.txt").exists()


# --- 差分の読み取り ------------------------------------------------------------------


def test_added_lines_track_new_line_numbers_and_skip_headers() -> None:
    diff = (
        "diff --git a/x.txt b/x.txt\n"
        "--- a/x.txt\n"
        "+++ b/x.txt\n"
        "@@ -3,0 +4,2 @@\n"
        "+four\n"
        "++++ looks like a header\n"
        "@@ -9 +10 @@\n"
        "-old\n"
        "+ten\n"
        "diff --git a/gone.txt b/gone.txt\n"
        "deleted file mode 100644\n"
        "--- a/gone.txt\n"
        "+++ /dev/null\n"
        "@@ -1 +0,0 @@\n"
        "-bye\n"
        "diff --git a/img.png b/img.png\n"
        "Binary files /dev/null and b/img.png differ\n"
    )
    assert rpc._added_lines(diff) == ["--- x.txt", "L4: four", "L5: +++ looks like a header", "L10: ten"]


# --- 端末での確認 --------------------------------------------------------------------


@pytest.mark.parametrize(("typed", "expected", "asked"), [("y\ny\n", True, 2), ("y\nn\n", False, 2), ("\n", False, 1)])
def test_push_needs_two_yes_on_the_terminal(
    tmp_path: Path, monkeypatch, typed: str, expected: bool, asked: int
) -> None:
    tty_in, tty_out = tmp_path / "in", tmp_path / "out"
    tty_in.write_text(typed, encoding="utf-8")
    monkeypatch.setattr(rpc, "TTY", (str(tty_in), str(tty_out)))
    assert rpc.ask_tty(rpc.CONFIRM_QUESTIONS) is expected
    assert tty_out.read_text(encoding="utf-8").count("[y/N]") == asked


def test_no_terminal_means_noninteractive(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(rpc, "TTY", (str(tmp_path / "missing"), str(tmp_path / "out")))
    assert rpc.ask_tty(rpc.CONFIRM_QUESTIONS) is None
