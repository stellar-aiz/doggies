"""実行コードの同定子（``build``、#2232）。

``doctor_env.snapshot()``（RunLog の ``env_snapshot``）が「どの版の doggies が走ったか」を
events.jsonl だけで確定できるようにする probe。editable install の版ずれ（#2230）を
「同じ症状の前回 run と版が同じか」だけで判定できるようにするのが目的。取得はすべて
best-effort（欠落・失敗は ``None``）で、``snapshot()`` の速度契約（run 開始を遅くしない）を
崩さない。``doctor_env.py`` からの統合（``snapshot()`` に ``build`` が載ること・例外を
畳むこと）は ``tests/commands/test_doctor_env.py`` の ``TestBuildProbeIntegration`` を見る。
"""

from __future__ import annotations

import importlib.metadata
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import doggies
from doggies.services import build_identity


class _FakeDistribution:
    """``importlib.metadata.Distribution`` の最小 fake（#2232 のテストだけに使う）。"""

    version = "0.0.0-test"

    def __init__(self, *, direct_url: str | None = None, pth_path: Path | None = None):
        self._direct_url = direct_url
        self._pth_path = pth_path

    def read_text(self, filename: str) -> str | None:
        if filename == "direct_url.json" and self._direct_url is not None:
            return self._direct_url
        raise OSError("not found")

    def locate_file(self, name: str) -> Path:
        if self._pth_path is not None:
            return self._pth_path
        return Path("/nonexistent") / name


class TestProbeBuild:
    @pytest.fixture(autouse=True)
    def _clear_build_cache(self, monkeypatch):
        build_identity.probe_build.cache_clear()
        build_identity._probe_git_commit.cache_clear()
        # このクラスは helper で生の git subprocess を回す（``_init_git_repo`` 等）。
        # ``GIT_DIR`` / ``GIT_WORK_TREE`` が継承されていると（worktree 経由の ``git push``
        # pre-push hook から pytest が起動されたときに実際に発生する）、tmp の git repo への
        # 呼び出しがこの worktree の repo を指してしまい git 操作自体が壊れる
        # （``_probe_git_commit`` と同じ理由・同じ対策。#2232 実装時に実測）。
        monkeypatch.delenv("GIT_DIR", raising=False)
        monkeypatch.delenv("GIT_WORK_TREE", raising=False)
        yield
        build_identity.probe_build.cache_clear()
        build_identity._probe_git_commit.cache_clear()

    @staticmethod
    def _init_git_repo(root: Path) -> None:
        for args in (
            ["git", "init", "-q"],
            ["git", "config", "user.email", "t@example.com"],
            ["git", "config", "user.name", "t"],
        ):
            subprocess.run(args, cwd=root, check=True, capture_output=True)
        (root / "README.md").write_text("hello", encoding="utf-8")
        subprocess.run(["git", "add", "README.md"], cwd=root, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=root, check=True, capture_output=True)

    @staticmethod
    def _head_short_sha(repo: Path) -> str:
        return subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "--short=7", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()

    @classmethod
    def _make_editable(
        cls, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, via: str
    ) -> tuple[Path, "_FakeDistribution"]:
        """editable install を偽装する（#2232）。

        ``probe_build`` は editable のとき ``doggies.__file__`` を git 対象にする
        （``doggies.build_info()`` の editable dev fallback と同じ前提）ので、ここでは
        ``doggies.__file__`` を tmp の git repo 配下へ差し替える。``via`` は editable の
        **判定経路**だけを切り替える（``"direct_url"`` / ``"pth"``）。
        """
        repo = tmp_path / "repo"
        repo.mkdir()
        cls._init_git_repo(repo)
        fake_init = repo / "src" / "doggies" / "__init__.py"
        fake_init.parent.mkdir(parents=True)
        fake_init.write_text("", encoding="utf-8")
        monkeypatch.setattr(doggies, "__file__", str(fake_init))

        if via == "direct_url":
            direct_url = json.dumps({"url": f"file://{repo}", "dir_info": {"editable": True}})
            dist = _FakeDistribution(direct_url=direct_url)
        elif via == "pth":
            pth = tmp_path / "_editable_impl_doggies.pth"
            pth.write_text("marker only, content unused", encoding="utf-8")
            dist = _FakeDistribution(pth_path=pth)
        else:
            raise ValueError(via)
        return repo, dist

    # --- AC-1: editable / git commit --------------------------------------------------

    def test_editable_via_pth_fallback_reports_short_sha_and_clean(self, tmp_path, monkeypatch):
        """direct_url.json が無くても ``.pth`` の実在で editable と判定し、commit を取る。 # [LOGIC] AC-1"""
        repo, dist = self._make_editable(tmp_path, monkeypatch, via="pth")
        with patch.object(build_identity.importlib.metadata, "distribution", return_value=dist):
            build = build_identity.probe_build()

        assert build["editable"] is True
        assert build["git"]["dirty"] is False
        assert build["git"]["commit"] == self._head_short_sha(repo)

    def test_dirty_working_tree_is_reported(self, tmp_path, monkeypatch):
        """未コミットの変更があれば ``dirty: true``。 # [LOGIC] AC-1"""
        repo, dist = self._make_editable(tmp_path, monkeypatch, via="pth")
        (repo / "README.md").write_text("changed", encoding="utf-8")

        with patch.object(build_identity.importlib.metadata, "distribution", return_value=dist):
            build = build_identity.probe_build()

        assert build["git"]["dirty"] is True

    def test_direct_url_json_signals_editable_without_pth(self, tmp_path, monkeypatch):
        """``direct_url.json`` の ``dir_info.editable`` だけでも editable と判定する。 # [LOGIC] AC-1"""
        repo, dist = self._make_editable(tmp_path, monkeypatch, via="direct_url")
        with patch.object(build_identity.importlib.metadata, "distribution", return_value=dist):
            build = build_identity.probe_build()

        assert build["editable"] is True
        assert build["git"]["commit"] == self._head_short_sha(repo)

    def test_tagged_repo_still_reports_plain_short_sha(self, tmp_path):
        """タグ付きリポジトリでも `git describe` のタグ相対記述ではなく HEAD の short sha を返す。 # [LOGIC] AC-1

        ``--exclude '*'`` 無しで実装すると、doggies 自身のようにタグがある repo で
        ``v0.12.2-61-gde0835d`` のような文字列になり「HEAD の short sha」という契約を破る。
        """
        repo = tmp_path / "repo"
        repo.mkdir()
        self._init_git_repo(repo)
        subprocess.run(["git", "tag", "v9.9.9"], cwd=repo, check=True, capture_output=True)

        commit, _error = build_identity._probe_git_commit(repo)

        assert commit is not None
        assert commit["commit"] == self._head_short_sha(repo)
        assert commit["dirty"] is False

    def test_non_editable_reports_no_git(self, tmp_path):
        """editable でなければ ``git`` は ``null``（git を一切呼ばない）。 # [LOGIC] AC-1"""
        dist = _FakeDistribution()  # direct_url.json 無し・pth 無し
        with (
            patch.object(build_identity.importlib.metadata, "distribution", return_value=dist),
            patch.object(build_identity.subprocess, "run") as mock_run,
        ):
            build = build_identity.probe_build()

        assert build["editable"] is False
        assert build["git"] is None
        assert build["git_error"] is None  # 取りにいかないので理由も無い（#3707 AC-4）
        mock_run.assert_not_called()

    def test_package_not_found_does_not_crash(self):
        """``doggies`` の distribution 自体が見つからない場合も例外を投げない。 # [LOGIC] AC-1"""
        with patch.object(
            build_identity.importlib.metadata,
            "distribution",
            side_effect=importlib.metadata.PackageNotFoundError,
        ):
            build = build_identity.probe_build()
        assert build["editable"] is False
        assert build["git"] is None

    def test_git_absent_reports_null_with_reason(self, tmp_path):
        """git バイナリが無い端末では ``git`` は ``null`` で、理由は ``git_missing``。 # [LOGIC] AC-1 / #3707 AC-3"""
        with patch.object(build_identity.shutil, "which", return_value=None):
            assert build_identity._probe_git_commit(tmp_path) == (None, "git_missing")

    def test_git_timeout_does_not_crash(self, tmp_path):
        """git 呼び出しが timeout しても run を止めず ``null`` に畳み、理由を残す。 # [LOGIC] AC-1 / #3707 AC-3"""
        with patch.object(
            build_identity.subprocess, "run", side_effect=subprocess.TimeoutExpired(cmd="git", timeout=2.0)
        ):
            assert build_identity._probe_git_commit(tmp_path) == (None, "timeout")

    def test_non_repo_reports_exit_code_and_first_stderr_line(self, tmp_path):
        """リポジトリでない場所は終了コードと git の stderr の 1 行目を理由に残す。 # [LOGIC] #3707 AC-3"""
        git, error = build_identity._probe_git_commit(tmp_path)
        assert git is None
        assert error is not None
        assert error.startswith("exit_128: fatal:")
        assert "\n" not in error

    def test_probe_build_reports_git_error_when_git_is_missing(self, tmp_path, monkeypatch):
        """editable で git が無ければ ``build.git_error`` が ``git_missing``。 # [LOGIC] #3707 AC-3"""
        _repo, dist = self._make_editable(tmp_path, monkeypatch, via="pth")
        with (
            patch.object(build_identity.importlib.metadata, "distribution", return_value=dist),
            patch.object(build_identity.shutil, "which", return_value=None),
        ):
            build = build_identity.probe_build()

        assert build["git"] is None
        assert build["git_error"] == "git_missing"

    def test_git_call_happens_exactly_once(self, tmp_path):
        """git 呼び出しは 1 回のみ（commit と dirty を同時に取る）。 # [LOGIC] AC-1"""
        repo = tmp_path / "repo"
        repo.mkdir()
        self._init_git_repo(repo)
        with patch.object(build_identity.subprocess, "run", wraps=subprocess.run) as spy:
            build_identity._probe_git_commit(repo)
        assert spy.call_count == 1
        args = spy.call_args.args[0]
        assert "describe" in args
        assert "--exclude" in args

    # --- AC-2: playwright / browser ----------------------------------------------------

    def test_playwright_not_installed_reports_null_without_crashing(self):
        """playwright 未導入なら ``playwright`` / ``browser`` とも ``null``。 # [LOGIC] AC-2"""

        def _version(name: str) -> str:
            if name == "playwright":
                raise importlib.metadata.PackageNotFoundError(name)
            return "0.0.0"

        dist = _FakeDistribution()  # doggies 自体も非 editable 扱いにして git 呼び出しを避ける
        with (
            patch.object(build_identity.importlib.metadata, "version", side_effect=_version),
            patch.object(build_identity.importlib.metadata, "distribution", return_value=dist),
        ):
            build = build_identity.probe_build()
        assert build["playwright"] is None
        assert build["browser"] is None

    def test_playwright_installed_reports_headless_shell_revision(self, tmp_path):
        """導入済みなら ``chromium-headless-shell`` の revision を返す。 # [LOGIC] AC-2"""
        driver_dir = tmp_path / "playwright" / "driver" / "package"
        driver_dir.mkdir(parents=True)
        (driver_dir / "browsers.json").write_text(
            json.dumps({"browsers": [{"name": "chromium-headless-shell", "revision": 1223}]}), encoding="utf-8"
        )
        fake_spec = SimpleNamespace(submodule_search_locations=[str(tmp_path / "playwright")])
        with patch.object(build_identity.importlib.util, "find_spec", return_value=fake_spec):
            browser = build_identity._probe_playwright_browser()
        assert browser == {"name": "chromium-headless-shell", "revision": "1223"}

    def test_browser_not_downloaded_reports_null(self, tmp_path):
        """``browsers.json`` に revision が無い（未ダウンロード）場合は ``null``。 # [LOGIC] AC-2"""
        driver_dir = tmp_path / "playwright" / "driver" / "package"
        driver_dir.mkdir(parents=True)
        (driver_dir / "browsers.json").write_text(json.dumps({"browsers": []}), encoding="utf-8")
        fake_spec = SimpleNamespace(submodule_search_locations=[str(tmp_path / "playwright")])
        with patch.object(build_identity.importlib.util, "find_spec", return_value=fake_spec):
            assert build_identity._probe_playwright_browser() is None

    def test_playwright_spec_missing_reports_null(self):
        """``find_spec`` が ``None`` を返す（パッケージが見つからない）場合も ``null``。 # [LOGIC] AC-2"""
        with patch.object(build_identity.importlib.util, "find_spec", return_value=None):
            assert build_identity._probe_playwright_browser() is None


class TestUnifiedGitCall:
    """git 呼び出しの統合（#2238 AC-2）。

    ``doggies._git_sha_and_date``（``--version`` 用）と ``_probe_git_commit``（RunLog 用）の
    2 本を ``_run_git`` 1 本に統合した。ここで固定するのは**規律が 1 箇所にあること** ——
    ``GIT_DIR`` / ``GIT_WORK_TREE`` の除去と timeout が、どの経路から呼んでも必ず効くこと。
    「呼び出し回数を 1 回に揃える」ことは目的にしない（必要情報が違う。意思決定 3）。

    git 不在・timeout の畳み込みは統合後 ``_run_git`` 1 箇所なので、``TestProbeBuild`` の
    既存ケース（``test_git_absent_reports_null`` / ``test_git_timeout_does_not_crash``）が
    そのまま両経路の guard を通す。ここでは重複させない。
    """

    @pytest.fixture(autouse=True)
    def _clean_git_env(self, monkeypatch):
        build_identity.git_sha_and_date.cache_clear()
        # ``TestProbeBuild`` と同じ理由（worktree の pre-push hook 経由で pytest が起動された
        # 場合に継承される）。ここでは「除去されているか」を見るテストなので、意図的に
        # 壊れた値を積んでから呼ぶケースも下で作る。
        monkeypatch.delenv("GIT_DIR", raising=False)
        monkeypatch.delenv("GIT_WORK_TREE", raising=False)
        yield
        build_identity.git_sha_and_date.cache_clear()

    def test_version_sha_and_date_come_from_the_repo(self, tmp_path):
        """``--version`` 用の 12 桁 sha と ISO 日時が引ける（従来の出力契約）。 # [LOGIC] AC-2"""
        repo = tmp_path / "repo"
        repo.mkdir()
        TestProbeBuild._init_git_repo(repo)

        sha, commit_date = build_identity.git_sha_and_date(repo)

        assert sha is not None and len(sha) == 12
        assert commit_date is not None and commit_date.startswith("20")
        expected = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "--short=12", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
        assert sha == expected

    def test_non_repo_returns_none_pair(self, tmp_path):
        """git repo でない dir では ``(None, None)``（``build_info()`` の ``unknown`` 経路）。 # [LOGIC] AC-2"""
        assert build_identity.git_sha_and_date(tmp_path) == (None, None)

    def test_all_git_calls_strip_git_dir_and_carry_a_timeout(self, tmp_path, monkeypatch):
        """版数取得も probe も ``GIT_DIR``/``GIT_WORK_TREE`` を落とし timeout を付ける。 # [LOGIC] AC-2

        worktree から起動した hook の子プロセスでは ``GIT_DIR`` が注入され、``-C root`` を
        無視して親の repo を指してしまう（#2232 で実測）。統合後もこの対策が**両経路に**
        効いていることを、実際に汚染した env から呼んで確かめる。
        """
        repo = tmp_path / "repo"
        repo.mkdir()
        TestProbeBuild._init_git_repo(repo)
        monkeypatch.setenv("GIT_DIR", str(tmp_path / "bogus" / ".git"))
        monkeypatch.setenv("GIT_WORK_TREE", str(tmp_path / "bogus"))

        with patch.object(build_identity.subprocess, "run", wraps=subprocess.run) as spy:
            sha, _date = build_identity.git_sha_and_date(repo)
            commit, _error = build_identity._probe_git_commit(repo)

        assert sha is not None  # 汚染された GIT_DIR を辿っていたら引けない
        assert commit is not None
        assert spy.call_count == 3  # rev-parse + show + describe（回数の統合は目的にしない）
        for call in spy.call_args_list:
            assert call.kwargs["timeout"] > 0
            assert "GIT_DIR" not in call.kwargs["env"]
            assert "GIT_WORK_TREE" not in call.kwargs["env"]

    def test_result_is_cached_per_root(self, tmp_path):
        """同じ root への再呼び出しは git を起こさない（cache の規律）。 # [LOGIC] AC-2"""
        repo = tmp_path / "repo"
        repo.mkdir()
        TestProbeBuild._init_git_repo(repo)
        build_identity.git_sha_and_date(repo)

        with patch.object(build_identity.subprocess, "run") as spy:
            build_identity.git_sha_and_date(repo)

        spy.assert_not_called()


class TestBuildGitHandoff:
    """confined 子へ host の版を渡す（#3707）。子は ``.git/`` を読めないので、隔離の前に host が取る。"""

    @pytest.fixture(autouse=True)
    def _clear_caches(self, monkeypatch):
        monkeypatch.delenv(build_identity.BUILD_GIT_ENV, raising=False)
        build_identity.probe_build.cache_clear()
        build_identity._probe_git_commit.cache_clear()
        yield
        build_identity.probe_build.cache_clear()
        build_identity._probe_git_commit.cache_clear()

    def _host_value(self, tmp_path, monkeypatch) -> tuple[Path, str]:
        repo, dist = TestProbeBuild._make_editable(tmp_path, monkeypatch, via="pth")
        with patch.object(build_identity.importlib.metadata, "distribution", return_value=dist):
            handoff = build_identity.build_git_handoff()
        return repo, handoff[build_identity.BUILD_GIT_ENV]

    def test_host_hands_its_commit_and_the_child_uses_it_without_git(self, tmp_path, monkeypatch):
        """同じ checkout の子は、git を呼ばずに host の commit を載せる。 # [LOGIC] #3707 AC-1"""
        repo, value = self._host_value(tmp_path, monkeypatch)
        monkeypatch.setenv(build_identity.BUILD_GIT_ENV, value)
        dist = _FakeDistribution(pth_path=tmp_path / "_editable_impl_doggies.pth")

        with (
            patch.object(build_identity.importlib.metadata, "distribution", return_value=dist),
            patch.object(build_identity.subprocess, "run") as mock_run,
        ):
            build = build_identity.probe_build()

        mock_run.assert_not_called()
        assert build["git"] == {"commit": TestProbeBuild._head_short_sha(repo), "dirty": False}
        assert build["git_error"] is None

    def test_host_failure_reason_reaches_the_child(self, tmp_path, monkeypatch):
        """host で取れなかった理由は、子の ``git_error`` に残る。 # [LOGIC] #3707 AC-3"""
        _repo, dist = TestProbeBuild._make_editable(tmp_path, monkeypatch, via="pth")
        with (
            patch.object(build_identity.importlib.metadata, "distribution", return_value=dist),
            patch.object(build_identity.shutil, "which", return_value=None),
        ):
            value = build_identity.build_git_handoff()[build_identity.BUILD_GIT_ENV]
        monkeypatch.setenv(build_identity.BUILD_GIT_ENV, value)

        with patch.object(build_identity.importlib.metadata, "distribution", return_value=dist):
            build = build_identity.probe_build()

        assert build["git"] is None
        assert build["git_error"] == "git_missing"

    def test_child_of_another_checkout_does_not_take_the_host_commit(self, tmp_path, monkeypatch):
        """子の ``doggies`` の場所が host と違えば、host の版を使わず自分で取る。 # [LOGIC] #3707 AC-8"""
        (tmp_path / "host").mkdir()
        _repo, value = self._host_value(tmp_path / "host", monkeypatch)
        monkeypatch.setenv(build_identity.BUILD_GIT_ENV, value)
        other = tmp_path / "other" / "src" / "doggies" / "__init__.py"
        other.parent.mkdir(parents=True)
        other.write_text("", encoding="utf-8")
        monkeypatch.setattr(doggies, "__file__", str(other))
        dist = _FakeDistribution(pth_path=tmp_path / "host" / "_editable_impl_doggies.pth")

        with patch.object(build_identity.importlib.metadata, "distribution", return_value=dist):
            build = build_identity.probe_build()

        assert build["git"] is None
        assert build["git_error"] is not None
        assert build["git_error"].startswith("exit_128")

    def test_broken_value_is_ignored(self, tmp_path, monkeypatch):
        """壊れた値は使わず、自分で取りにいく。 # [LOGIC] #3707"""
        repo, dist = TestProbeBuild._make_editable(tmp_path, monkeypatch, via="pth")
        monkeypatch.setenv(build_identity.BUILD_GIT_ENV, "not-json")
        with patch.object(build_identity.importlib.metadata, "distribution", return_value=dist):
            build = build_identity.probe_build()

        assert build["git"]["commit"] == TestProbeBuild._head_short_sha(repo)

    def test_host_ignores_a_leftover_value_in_its_own_env(self, tmp_path, monkeypatch):
        """host は起動元に残った値を配らず、自分で取る。 # [LOGIC] #3707"""
        repo, dist = TestProbeBuild._make_editable(tmp_path, monkeypatch, via="pth")
        root = str(Path(doggies.__file__).resolve().parent)
        stale = json.dumps({"root": root, "git": {"commit": "0000000", "dirty": False}, "git_error": None})
        monkeypatch.setenv(build_identity.BUILD_GIT_ENV, stale)

        with patch.object(build_identity.importlib.metadata, "distribution", return_value=dist):
            handed = json.loads(build_identity.build_git_handoff()[build_identity.BUILD_GIT_ENV])

        assert handed["git"]["commit"] == TestProbeBuild._head_short_sha(repo)

    def test_non_editable_hands_nothing(self):
        """配布版は版を git で取らないので、何も渡さない。 # [LOGIC] #3707 AC-4"""
        with (
            patch.object(build_identity.importlib.metadata, "distribution", return_value=_FakeDistribution()),
            patch.object(build_identity.subprocess, "run") as mock_run,
        ):
            assert build_identity.build_git_handoff() == {}
        mock_run.assert_not_called()
