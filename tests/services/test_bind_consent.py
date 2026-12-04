"""``services/bind_consent``（#2442）: 提案 × 承認 × 縛りの判定、台帳、子への引き渡し。"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from doggies.models.settings import PluginSection, Settings
from doggies.services import bind_consent
from doggies.services.project_registry import PROJECT_MARKERS

from tests.link_fixtures import make_dir_link
from doggies.paths import user_config_dir


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    (h / ".doggies" / "repos").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: h))
    return h


def _project(root: Path, name: str, binds: list[str]) -> Path:
    p = root / name
    (p / PROJECT_MARKERS[0]).mkdir(parents=True)
    settings = Settings(plugins={"softwaredev": PluginSection(bind=binds, extra={"repos": ["x"]})})
    (p / ".doggies").mkdir()
    (p / ".doggies" / "settings.json").write_text(settings.to_json(), encoding="utf-8")
    return p


def _repo(home: Path, rel: str) -> Path:
    d = home / ".doggies" / "repos" / rel
    d.mkdir(parents=True, exist_ok=True)
    return d


class TestResolve:
    def test_proposal_alone_is_pending(self, home: Path, tmp_path: Path) -> None:
        """[LOGIC] AC-1 / AC-3: settings に書いてあるだけでは開かない（pending）。"""
        _repo(home, "github.com/org/a")
        project = _project(tmp_path, "p1", ["~/.doggies/repos/github.com/org/a"])
        res = bind_consent.resolve(project, home=home)
        assert res.opened == [] and res.pending == ["~/.doggies/repos/github.com/org/a"] and res.refused == []

    def test_approved_proposal_opens_the_canonical_path(self, home: Path, tmp_path: Path) -> None:
        """[LOGIC] AC-2: approve すると台帳に記録され、次の判定で opened（正準パス）。"""
        repo = _repo(home, "github.com/org/a")
        project = _project(tmp_path, "p1", ["~/.doggies/repos/github.com/org/a"])
        reason, warnings = bind_consent.approve(project, "~/.doggies/repos/github.com/org/a", home=home)
        assert reason is None and warnings == []
        ledger = json.loads(bind_consent.ledger_path(home=home).read_text(encoding="utf-8"))
        assert list(ledger) == [bind_consent.project_key(project)]
        assert list(ledger[bind_consent.project_key(project)]) == [str(repo.resolve())]
        res = bind_consent.resolve(project, home=home)
        assert res.opened == [str(repo.resolve())] and res.pending == []

    def test_extra_proposal_by_the_dog_stays_pending(self, home: Path, tmp_path: Path) -> None:
        """[LOGIC] AC-3: 承認済みの状態で settings に別のフォルダが足されても、それは pending のまま。"""
        a = _repo(home, "github.com/org/a")
        _repo(home, "github.com/org/b")
        project = _project(tmp_path, "p1", ["~/.doggies/repos/github.com/org/a"])
        bind_consent.approve(project, "~/.doggies/repos/github.com/org/a", home=home)
        # 犬が settings.json を書き換える（project の中なので書ける）。
        s = Settings.from_file(project / ".doggies" / "settings.json")
        s.plugins["softwaredev"].bind.append("~/.doggies/repos/github.com/org/b")
        (project / ".doggies" / "settings.json").write_text(s.to_json(), encoding="utf-8")
        res = bind_consent.resolve(project, home=home)
        assert res.opened == [str(a.resolve())] and res.pending == ["~/.doggies/repos/github.com/org/b"]

    @pytest.mark.parametrize(
        ("raw", "reason"),
        [
            ("~/.doggies/repos", bind_consent.REASON_OUTSIDE_REPOS),
            ("~/.doggies/repos/", bind_consent.REASON_OUTSIDE_REPOS),
            ("~/elsewhere/repo", bind_consent.REASON_OUTSIDE_REPOS),
            ("/tmp/x", bind_consent.REASON_OUTSIDE_REPOS),
            ("~/.doggies/repos/../plugins", bind_consent.REASON_OUTSIDE_REPOS),
            ("~/.doggies/repos/github.com/org/missing", bind_consent.REASON_MISSING),
        ],
    )
    def test_constraints_refuse(self, home: Path, tmp_path: Path, raw: str, reason: str) -> None:
        """[LOGIC] AC-4: root そのもの・外・実在しないものは refused。approve も同じ理由で拒む。"""
        project = _project(tmp_path, "p1", [raw])
        res = bind_consent.resolve(project, home=home)
        assert res.refused == [{"path": raw, "reason": reason}] and res.opened == [] and res.pending == []
        assert bind_consent.approve(project, raw, home=home)[0] == reason

    def test_symlink_escape_is_refused(self, home: Path, tmp_path: Path) -> None:
        """[LOGIC] AC-4: 綴りは配下でも resolve 後に抜ける path は symlink_escapes。"""
        outside = tmp_path / "outside"
        outside.mkdir()
        link = home / ".doggies" / "repos" / "github.com" / "org"
        link.parent.mkdir(parents=True)
        make_dir_link(link, outside)
        raw = "~/.doggies/repos/github.com/org"
        project = _project(tmp_path, "p1", [raw])
        assert bind_consent.resolve(project, home=home).refused == [
            {"path": raw, "reason": bind_consent.REASON_ESCAPES}
        ]

    def test_home_behind_a_symlink_accepts_both_spellings(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """[LOGIC] #2487 AC-1/AC-3: HOME の途中に symlink があっても、``~`` の綴りも解決済みの綴りも pending。
        root そのもの・外へ抜ける symlink は従来どおり拒む。"""
        real = tmp_path / "real"
        (real / "home" / ".doggies" / "repos").mkdir(parents=True)
        make_dir_link(tmp_path / "alias", real)
        h = tmp_path / "alias" / "home"
        monkeypatch.setenv("HOME", str(h))
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: h))
        _repo(h, "github.com/org/a")
        outside = tmp_path / "outside"
        outside.mkdir()
        make_dir_link(h / ".doggies" / "repos" / "github.com" / "esc", outside)
        tilde = "~/.doggies/repos/github.com/org/a"
        resolved = str(real / "home" / ".doggies" / "repos" / "github.com" / "org" / "a")
        project = _project(tmp_path, "p1", [tilde, resolved, "~/.doggies/repos", "~/.doggies/repos/github.com/esc"])
        res = bind_consent.resolve(project, home=h)
        assert res.pending == [tilde, resolved]
        assert res.refused == [
            {"path": "~/.doggies/repos", "reason": bind_consent.REASON_OUTSIDE_REPOS},
            {"path": "~/.doggies/repos/github.com/esc", "reason": bind_consent.REASON_ESCAPES},
        ]
        assert bind_consent.approve(project, tilde, home=h)[0] is None

    def test_overlap_with_an_existing_bind_is_refused_both_ways(self, home: Path, tmp_path: Path) -> None:
        """[LOGIC] AC-4（意思決定 5）: 台帳の既存 bind の親も子も拒む（別 project でも）。"""
        _repo(home, "github.com/org/a")
        _repo(home, "github.com/org/a/sub")
        _repo(home, "github.com")
        p1 = _project(tmp_path, "p1", ["~/.doggies/repos/github.com/org/a"])
        assert bind_consent.approve(p1, "~/.doggies/repos/github.com/org/a", home=home)[0] is None
        p2 = _project(tmp_path, "p2", ["~/.doggies/repos/github.com/org/a/sub", "~/.doggies/repos/github.com"])
        res = bind_consent.resolve(p2, home=home)
        assert [r["reason"] for r in res.refused] == [bind_consent.REASON_OVERLAPS, bind_consent.REASON_OVERLAPS]
        assert (
            bind_consent.approve(p2, "~/.doggies/repos/github.com/org/a/sub", home=home)[0]
            == bind_consent.REASON_OVERLAPS
        )

    def test_same_path_in_two_projects_is_a_warning(self, home: Path, tmp_path: Path) -> None:
        """[LOGIC] AC-5: 同じ path を 2 つの project が承認すると、2 つ目の approve と判定に warning。開きはする。"""
        a = _repo(home, "github.com/org/a")
        p1 = _project(tmp_path, "p1", ["~/.doggies/repos/github.com/org/a"])
        p2 = _project(tmp_path, "p2", ["~/.doggies/repos/github.com/org/a"])
        assert bind_consent.approve(p1, "~/.doggies/repos/github.com/org/a", home=home) == (None, [])
        reason, warnings = bind_consent.approve(p2, "~/.doggies/repos/github.com/org/a", home=home)
        assert reason is None and warnings == [f"shared_with:{bind_consent.project_key(p1)}"]
        res = bind_consent.resolve(p2, home=home)
        assert res.opened == [str(a.resolve())]
        assert res.warnings == [f"{a.resolve()}:shared_with:{bind_consent.project_key(p1)}"]

    def test_removed_proposal_closes_and_readding_needs_no_reapproval(self, home: Path, tmp_path: Path) -> None:
        """[LOGIC] AC-13: settings から消えれば閉じる（台帳は残る）。再追加は聞かれずに開く。revoke で消える。"""
        a = _repo(home, "github.com/org/a")
        project = _project(tmp_path, "p1", ["~/.doggies/repos/github.com/org/a"])
        bind_consent.approve(project, "~/.doggies/repos/github.com/org/a", home=home)
        (project / ".doggies" / "settings.json").write_text(Settings().to_json(), encoding="utf-8")
        assert bind_consent.resolve(project, home=home).opened == []
        assert bind_consent.load_ledger(home=home)[bind_consent.project_key(project)]
        (project / ".doggies" / "settings.json").write_text(
            Settings(plugins={"softwaredev": PluginSection(bind=["~/.doggies/repos/github.com/org/a"])}).to_json(),
            encoding="utf-8",
        )
        assert bind_consent.resolve(project, home=home).opened == [str(a.resolve())]
        assert bind_consent.revoke(project, "~/.doggies/repos/github.com/org/a", home=home) is True
        assert bind_consent.revoke(project, "~/.doggies/repos/github.com/org/a", home=home) is False
        assert bind_consent.resolve(project, home=home).pending == ["~/.doggies/repos/github.com/org/a"]

    def test_relinked_project_needs_reapproval(self, home: Path, tmp_path: Path) -> None:
        """[LOGIC] AC-13: project が移動するとキーが変わるので pending に戻る。"""
        _repo(home, "github.com/org/a")
        project = _project(tmp_path, "p1", ["~/.doggies/repos/github.com/org/a"])
        bind_consent.approve(project, "~/.doggies/repos/github.com/org/a", home=home)
        moved = tmp_path / "p1-moved"
        os.rename(project, moved)
        assert bind_consent.resolve(moved, home=home).pending == ["~/.doggies/repos/github.com/org/a"]

    def test_only_the_project_layer_is_read(self, home: Path, tmp_path: Path) -> None:
        """[LOGIC] AC-6: user 層の settings.json に plugins.x.bind を書いても project の判定に現れない。"""
        _repo(home, "github.com/org/a")
        user = user_config_dir(home)
        user.mkdir(parents=True)
        (user / "settings.json").write_text(
            Settings(plugins={"x": PluginSection(bind=["~/.doggies/repos/github.com/org/a"])}).to_json(),
            encoding="utf-8",
        )
        project = _project(tmp_path, "p1", [])
        res = bind_consent.resolve(project, home=home)
        assert res.pending == [] and res.opened == [] and res.refused == []


class TestHandoff:
    def test_round_trip(self, home: Path, tmp_path: Path) -> None:
        a = _repo(home, "github.com/org/a")
        project = _project(tmp_path, "p1", ["~/.doggies/repos/github.com/org/a", "/tmp/x"])
        bind_consent.approve(project, "~/.doggies/repos/github.com/org/a", home=home)
        res = bind_consent.resolve(project, home=home)
        back = bind_consent.decode(bind_consent.encode(res))
        assert back.to_dict() == res.to_dict() and back.roots() == (a.resolve(),)

    def test_missing_handoff_opens_nothing(self, home: Path, tmp_path: Path) -> None:
        project = _project(tmp_path, "p1", ["~/.doggies/repos/github.com/org/a"])
        res = bind_consent.decode(None, project_dir=project)
        assert res.opened == [] and res.refused == [{"path": "", "reason": bind_consent.REASON_HANDOFF_MISSING}]
        # 提案が無い project では「何も無い」（警告を出さない）。
        quiet = _project(tmp_path, "p2", [])
        assert bind_consent.decode(None, project_dir=quiet).to_dict() == bind_consent.Resolution().to_dict()

    @pytest.mark.parametrize("raw", ["{", "[]", '{"version": 99}'])
    def test_invalid_handoff_opens_nothing(self, raw: str) -> None:
        res = bind_consent.decode(raw)
        assert res.opened == [] and res.refused == [{"path": "", "reason": bind_consent.REASON_HANDOFF_INVALID}]
