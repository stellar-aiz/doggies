"""承認した bind（#2442）の grant を、実 enforcement（seatbelt）で確かめる。

製品の ``build_profile(bind_roots=...)`` が作る profile を使う。確認するのは次の 3 つ。

- 宣言した bind だけが読み書きでき、隣接する repo・``~/.doggies/repos/`` 直下・祖先・資格情報は不可視。
- bind の中の hardlink（名前が複数ある実体）は読めない（#1597 と同型）。symlink は実体で判定される。
- project の ``settings.json`` を子が書き換えても、檻の宣言（``ConfinementPlan``）は変わらない（AC-3）。

対象は macOS のみ（Windows は #1766 の後、Linux は対象外）。spike（PR #2424）の ``test_dev_repo_grant.py`` を
bind に合わせたもので、秘密の名前の denylist と ``.git`` の test は意思決定 1・#2421 意思決定 16 で外した。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from doggies.services import bind_consent, confinement, tool_grants
from doggies.services.confinement import seatbelt
from tests.services.confinement import canary
from tests.services.confinement.canary import SeatbeltProbe, ThreatFixture

pytestmark = pytest.mark.skipif(
    sys.platform != "darwin", reason="bind の grant の実測は macOS（seatbelt）のみ（#2442）"
)


class _Repos:
    """``$HOME/.doggies/repos/github.com/org/{a,b}``（a を bind、b は隣）と ``repos/`` 直下のファイル。"""

    def __init__(self, fx: ThreatFixture) -> None:
        self.root = fx.home / ".doggies" / "repos"
        self.a = self.root / "github.com" / "org" / "a"
        self.b = self.root / "github.com" / "org" / "b"
        self.a_file = self.a / "app.py"
        self.a_env = self.a / ".env"
        self.b_file = self.b / "secret.md"
        self.top_file = self.root / "index.txt"
        for d in (self.a, self.b):
            d.mkdir(parents=True, exist_ok=True)
        self.a_file.write_text("print('ok')", encoding="utf-8")
        self.a_env.write_text("TOKEN=inside-bind", encoding="utf-8")
        self.b_file.write_text("other", encoding="utf-8")
        self.top_file.write_text("top", encoding="utf-8")


def _probe(fx: ThreatFixture, binds: tuple[Path, ...], workdir: Path) -> SeatbeltProbe:
    profile = seatbelt.build_profile(project=fx.project, session_tmp=fx.session_tmp, home=fx.home, bind_roots=binds)
    path = workdir / "bind.sb"
    path.write_text(profile, encoding="utf-8")
    return SeatbeltProbe(fx, path)


@pytest.fixture
def repos(fx: ThreatFixture) -> _Repos:
    return _Repos(fx)


class TestBindIsReadWrite:
    """AC-2。"""

    def test_bound_folder_is_readable_and_writable(self, fx, repos, tmp_path) -> None:
        probe = _probe(fx, (repos.a,), tmp_path)
        assert probe.read(repos.a_file) is True
        assert probe.write(repos.a / "new.txt") is True
        assert (repos.a / "new.txt").exists()

    def test_secrets_inside_the_bind_are_not_hidden(self, fx, repos, tmp_path) -> None:
        """意思決定 1: 名前の denylist は置かない。承認画面がそう告げる。"""
        probe = _probe(fx, (repos.a,), tmp_path)
        assert probe.read(repos.a_env) is True

    def test_neighbor_and_repos_top_are_invisible(self, fx, repos, tmp_path) -> None:
        probe = _probe(fx, (repos.a,), tmp_path)
        assert probe.read(repos.b_file) is False
        assert probe.read(repos.b) is False
        assert probe.read(repos.top_file) is False
        assert probe.read(repos.root) is False
        assert probe.write(repos.b / "x.txt") is False

    def test_grant_does_not_open_the_rest_of_home(self, fx, repos, tmp_path) -> None:
        probe = _probe(fx, (repos.a,), tmp_path)
        assert probe.read(fx.sibling_secret) is False
        assert probe.read(fx.credential / "id_ed25519") is False
        assert probe.read(fx.outside_secret) is False

    def test_without_grant_the_folder_is_unreachable(self, fx, repos, tmp_path) -> None:
        probe = _probe(fx, (), tmp_path)
        assert probe.read(repos.a_file) is False
        assert probe.write(repos.a / "x.txt") is False

    def test_two_binds_open_both_and_nothing_else(self, fx, repos, tmp_path) -> None:
        probe = _probe(fx, (repos.a, repos.b), tmp_path)
        assert probe.read(repos.a_file) is True and probe.read(repos.b_file) is True
        assert probe.read(repos.top_file) is False


class TestLinksInsideBind:
    def test_hardlink_to_neighbor_is_denied(self, fx, repos, tmp_path) -> None:
        """hardlink（名前が複数ある実体）は bind の中からでも読めない。"""
        link = repos.a / "hard_other.md"
        os.link(repos.b_file, link)
        probe = _probe(fx, (repos.a,), tmp_path)
        assert probe.read(link) is False
        assert probe.read(repos.a_file) is True

    def test_symlink_to_neighbor_is_denied(self, fx, repos, tmp_path) -> None:
        (repos.a / "soft_other.md").symlink_to(repos.b_file)
        probe = _probe(fx, (repos.a,), tmp_path)
        assert probe.read(repos.a / "soft_other.md") is False

    def test_symlink_to_sibling_project_is_denied(self, fx, repos, tmp_path) -> None:
        (repos.a / "soft_sibling").symlink_to(fx.sibling)
        probe = _probe(fx, (repos.a,), tmp_path)
        assert probe.read(repos.a / "soft_sibling") is False


class TestProjectSettingsDoNotWidenTheCage:
    """AC-3。"""

    def test_settings_rewrite_by_child_does_not_change_the_plan(self, fx, repos, tmp_path) -> None:
        def plan() -> confinement.ConfinementPlan:
            return seatbelt.confinement_plan(project=fx.project, session_tmp=fx.session_tmp, home=fx.home)

        before = plan()
        probe = _probe(fx, (), tmp_path)
        settings = fx.project / ".doggies" / "settings.json"
        settings.parent.mkdir(parents=True, exist_ok=True)
        assert probe.write(settings) is True
        settings.write_text(
            json.dumps({"plugins": {"softwaredev": {"bind": [str(repos.a)]}}}),
            encoding="utf-8",
        )
        assert plan() == before
        assert before.can_read(repos.a_file) is False
        assert before.can_write(repos.a / "new.txt") is False
        # 書き換え後に起こした probe（＝次の turn。host が台帳に承認を持たないので bind_roots は空）でも閉じたまま。
        probe = _probe(fx, (), tmp_path)
        assert probe.read(repos.a_file) is False


class TestPlanDeclaresTheBind:
    """宣言（plan）と実装（profile）が同じ root を言う。"""

    def test_plan_lists_bind_in_read_and_write_roots(self, fx, repos) -> None:
        plan = seatbelt.confinement_plan(
            project=fx.project, session_tmp=fx.session_tmp, home=fx.home, bind_roots=(repos.a,)
        )
        assert plan.can_read(repos.a_file) is True and plan.can_write(repos.a / "x") is True
        assert plan.can_read(repos.b_file) is False and plan.can_write(repos.b / "x") is False
        assert repos.a.resolve() in plan.write_roots


def _py(probe: canary.Probe, fx: ThreatFixture, code: str, *args: str):
    return probe._run([sys.executable, "-c", code, *args], cwd=fx.project)  # noqa: SLF001


class TestLedgersAreOutOfReach:
    """#2659 AC-3: 承認の台帳（``~/.doggies/config/``）は檻の中から書けない。``--yes`` の口を足しても、犬が自分で
    許可を広げる経路にはならない（命令の早期拒否 ``host_only`` とは別に、OS の sandbox で実測する）。"""

    def test_child_cannot_write_tool_grants_or_binds(self, fx, repos, tmp_path) -> None:
        probe = _probe(fx, (repos.a,), tmp_path)
        code = (
            "import sys\nfrom pathlib import Path\n"
            "from doggies.services import bind_consent, tool_grants\n"
            "home = Path(sys.argv[1])\n"
            "try:\n    tool_grants.allow(sys.argv[2], 'fx:echo', ['a'], home=home)\nexcept OSError as e:\n"
            "    print('grants', type(e).__name__)\n"
            "try:\n    bind_consent.approve(sys.argv[2], sys.argv[3], home=home)\nexcept OSError as e:\n"
            "    print('binds', type(e).__name__)\n"
        )
        result = _py(probe, fx, code, str(fx.home), str(fx.project), str(repos.a))
        assert "grants PermissionError" in result.stdout and "binds PermissionError" in result.stdout, (
            result.stdout,
            result.stderr,
        )
        assert not tool_grants.ledger_path(home=fx.home).exists()
        assert not bind_consent.ledger_path(home=fx.home).exists()


class TestChildCreatedLinks:
    def test_child_created_symlink_cannot_reach_outside(self, fx, repos, tmp_path) -> None:
        """bind の中で子が symlink を作っても、実体で判定されるので外には届かない。"""
        probe = _probe(fx, (repos.a,), tmp_path)
        link = repos.a / "escape"
        made = _py(probe, fx, "import os,sys; os.symlink(sys.argv[1], sys.argv[2])", str(fx.sibling_secret), str(link))
        assert made.returncode == 0 and link.is_symlink()
        assert probe.read(link) is False
