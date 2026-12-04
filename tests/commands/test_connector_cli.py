"""``doggies connector add / list`` の CLI test（#2495 PR1。AC-1〜3）。

取得元は tmp に作る本物の git repo（ネットワークに出ない）。置き場は ``$HOME`` 基準なので ``HOME`` を tmp に
向けて実 HOME を汚さない。entrypoint は実行・import されたら印を残す（add / list が実行しないことの検証用）。
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands import doctor_env
from doggies.services import plugin_git
from doggies.paths import user_config_dir

_GIT_ID = ["-c", "user.email=connector-test@example.com", "-c", "user.name=connector-test"]

MANIFEST: dict[str, Any] = {
    "name": "fake",
    "version": "0.1.0",
    "requires": {"doggies": ">=0.1", "connector_api": 1},
    "entrypoint": "connector.py",
    "provides": ["notification"],
    "settings": {
        "token": {"type": "string", "layer": "org", "required": True, "secret": True},
        "channel": {"type": "string", "layer": "project", "required": True, "secret": False},
    },
}


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    isolated = tmp_path / "home"
    isolated.mkdir()
    monkeypatch.setenv("HOME", str(isolated))
    monkeypatch.setenv("USERPROFILE", str(isolated))
    return isolated


def _root(home: Path) -> Path:
    return home / ".doggies" / "connectors"


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(["git", *_GIT_ID, *args], cwd=repo, check=True, capture_output=True, text=True)
    return proc.stdout.strip()


def _commit(repo: Path, manifest: dict[str, Any] | str, message: str) -> str:
    text = manifest if isinstance(manifest, str) else json.dumps(manifest, ensure_ascii=False)
    (repo / "connector.json").write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture()
def marker(tmp_path: Path) -> Path:
    return tmp_path / "executed.marker"


def _make_source(path: Path, marker: Path, manifest: dict[str, Any] | str = MANIFEST) -> Path:
    path.mkdir(parents=True)
    (path / "connector.py").write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).write_text('executed')\n", encoding="utf-8"
    )
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True, capture_output=True)
    _commit(path, manifest, "init")
    return path


@pytest.fixture()
def source(tmp_path: Path, marker: Path) -> Path:
    return _make_source(tmp_path / "source", marker)


def _invoke(*args: str) -> tuple[int, list[dict], list[dict]]:
    """``--json`` で実行し、``(exit, stdout の envelope, stderr の connector_lifecycle)`` を返す。"""
    result = CliRunner().invoke(cli, ["connector", *args, "--json"])
    stdout = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    stderr = [json.loads(line) for line in result.stderr.splitlines() if line.startswith("{")]
    return result.exit_code, stdout, stderr


def _head(path: Path) -> str:
    return _git(path, "rev-parse", "HEAD")


def _no_clone(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("clone してはいけない")

    monkeypatch.setattr(plugin_git, "clone", refuse)


class TestAdd:
    def test_add_places_the_detached_sha_and_records_source(self, source: Path, home: Path, marker: Path) -> None:
        """[LOGIC] AC-1: 置き場に固定 SHA・取得元・manifest が残り、list に出る。entrypoint は実行しない。"""
        code, out, err = _invoke("add", str(source))
        assert code == 0
        added = out[-1]
        assert added["event"] == "connector_added"
        assert added["payload"]["outcome"] == "installed"
        placed = _root(home) / "fake"
        connector = added["payload"]["connector"]
        assert connector["path"] == str(placed)
        assert connector["revision"] == _head(source) == _head(placed)
        assert connector["source"] == str(source)
        assert connector["provides"] == ["notification"]
        assert connector["settings"] == ["channel", "token"]
        assert _git(placed, "rev-parse", "--abbrev-ref", "HEAD") == "HEAD"  # detached
        assert [r["payload"]["phase"] for r in err] == ["discover", "manifest", "dependency"]
        assert all(r["event"] == "connector_lifecycle" for r in err)
        assert not marker.exists()

        code, out, _ = _invoke("list")
        assert code == 0
        [listed] = out[-1]["payload"]["connectors"]
        assert (listed["name"], listed["status"], listed["revision"]) == ("fake", "installed", _head(source))
        assert not marker.exists()

    def test_readd_is_idempotent_without_network(
        self, source: Path, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """[LOGIC] AC-1: 同じ取得元の 2 回目は clone せず、置き場を変えずに already_installed。"""
        assert _invoke("add", str(source))[0] == 0
        placed = _root(home) / "fake"
        before = _head(placed)
        _commit(source, {**MANIFEST, "version": "0.2.0"}, "upstream moved")
        _no_clone(monkeypatch)
        code, out, err = _invoke("add", str(source))
        assert code == 0
        assert out[-1]["payload"]["outcome"] == "already_installed"
        assert err[-1]["payload"]["detail_code"] == "already_installed"
        assert _head(placed) == before

    def test_readd_same_revision_by_ref_is_idempotent(self, source: Path, home: Path) -> None:
        """[LOGIC] AC-1: ``--ref`` で同じ commit を指す再 add も何も変えない。"""
        sha = _head(source)
        assert _invoke("add", str(source))[0] == 0
        code, out, _ = _invoke("add", str(source), "--ref", sha)
        assert code == 0
        assert out[-1]["payload"]["outcome"] == "already_installed"

    def test_other_revision_is_not_swapped_in(self, source: Path, home: Path) -> None:
        """[LOGIC] AC-1: 別の版の add は revision_conflict で、既存の版を置き換えない。"""
        first = _head(source)
        _commit(source, {**MANIFEST, "version": "0.2.0"}, "v2")
        assert _invoke("add", str(source), "--ref", first)[0] == 0
        code, out, err = _invoke("add", f"{source}@main")
        assert code == 1
        assert out[-1]["payload"]["detail_code"] == "revision_conflict"
        assert err[-1]["payload"]["outcome"] == "failed"
        assert _head(_root(home) / "fake") == first
        assert not [p for p in _root(home).iterdir() if p.name.startswith(".")]

    def test_other_source_with_the_same_name_is_not_swapped_in(
        self, source: Path, home: Path, tmp_path: Path, marker: Path
    ) -> None:
        """[LOGIC] AC-1: 同じ名前を別の取得元から add しても name_conflict で既存を残す。"""
        other = _make_source(tmp_path / "other", marker)
        assert _invoke("add", str(source))[0] == 0
        code, out, _ = _invoke("add", str(other))
        assert code == 1
        assert out[-1]["payload"]["detail_code"] == "name_conflict"
        assert _head(_root(home) / "fake") == _head(source)

    def test_same_source_under_another_name_is_refused(self, source: Path, home: Path) -> None:
        """[LOGIC] AC-1: 取得元が同じで名前を変えた版は、2 つ目の entry を作らず source_conflict。"""
        assert _invoke("add", str(source))[0] == 0
        _commit(source, {**MANIFEST, "name": "renamed"}, "rename")
        code, out, _ = _invoke("add", str(source), "--ref", "main")
        assert code == 1
        assert out[-1]["payload"]["detail_code"] == "source_conflict"
        assert sorted(p.name for p in _root(home).iterdir()) == ["fake"]

    def test_two_ref_spellings_must_agree(self, source: Path) -> None:
        code, out, _ = _invoke("add", f"{source}@main", "--ref", "other")
        assert code == 1
        assert out[-1]["payload"]["detail_code"] == "invalid_arguments"

    def test_add_shows_trust_model(self, source: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        from doggies.commands import connector

        monkeypatch.setattr(connector.console, "width", 1000)  # 折り返しで文言が割れないように
        result = CliRunner().invoke(cli, ["connector", "add", str(source)])
        assert result.exit_code == 0
        assert "LLM の隔離と同じ sandbox ではありません" in result.stdout


def _bad(**changes: Any) -> dict[str, Any]:
    manifest = copy.deepcopy(MANIFEST)
    for dotted, value in changes.items():
        *parents, leaf = dotted.split("__")
        target = manifest
        for key in parents:
            target = target[key]
        if value is None:
            target.pop(leaf)
        else:
            target[leaf] = value
    return manifest


class TestRejects:
    @pytest.mark.parametrize(
        ("manifest", "detail_code", "key"),
        [
            ("{not json", "manifest_invalid", "$"),
            (_bad(extra=True), "manifest_invalid", "extra"),
            (_bad(entrypoint=None), "manifest_invalid", "entrypoint"),
            (_bad(entrypoint="../outside.py"), "manifest_invalid", "entrypoint"),
            (_bad(entrypoint="/abs/connector.py"), "manifest_invalid", "entrypoint"),
            (_bad(entrypoint="missing.py"), "manifest_invalid", "entrypoint"),
            (
                _bad(provides=["Chat Room"]),
                "manifest_invalid",
                "provides.0",
            ),  # 名前でない（知らない名前は受け付ける。#3506）
            (_bad(requires__connector_api=2), "api_mismatch", "requires.connector_api"),
            (_bad(requires__doggies=">=999"), "doggies_version_mismatch", "requires.doggies"),
            (_bad(requires__doggies=">=1.0rc1"), "doggies_requirement_unparseable", "requires.doggies"),
            (_bad(settings__token__layer="project"), "manifest_invalid", "settings.token.layer"),
            (_bad(settings={"auth.token": MANIFEST["settings"]["token"]}), "manifest_invalid", "settings.auth.token"),
            (_bad(settings__channel__type="number"), "manifest_invalid", "settings.channel.type"),
        ],
    )
    def test_invalid_manifest_places_nothing(
        self, tmp_path: Path, home: Path, marker: Path, manifest: Any, detail_code: str, key: str
    ) -> None:
        """[LOGIC] AC-2: 不備は名前とキーで診断し、置き場に何も残さず、entrypoint を実行しない。"""
        repo = _make_source(tmp_path / "bad", marker, manifest)
        code, out, err = _invoke("add", str(repo))
        assert code == 1
        payload = out[-1]["payload"]
        assert payload["detail_code"] == detail_code
        assert key in [e["key"] for e in payload["errors"]]
        assert err[-1]["payload"]["outcome"] == "failed"
        assert err[-1]["payload"]["detail_code"] == detail_code
        assert list(_root(home).iterdir()) == []
        assert not marker.exists()

    def test_missing_manifest(self, tmp_path: Path, home: Path) -> None:
        repo = tmp_path / "empty"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
        (repo / "README").write_text("x", encoding="utf-8")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "init")
        code, out, _ = _invoke("add", str(repo))
        assert code == 1
        assert out[-1]["payload"]["detail_code"] == "manifest_missing"
        assert list(_root(home).iterdir()) == []

    @pytest.mark.skipif(os.name == "nt", reason="symlink の作成に権限が要る")
    def test_entrypoint_symlink_out_of_the_checkout_is_refused(self, tmp_path: Path, home: Path, marker: Path) -> None:
        """[LOGIC] AC-2: 相対パスでも、実体が checkout の外を指す entrypoint は拒否する。"""
        outside = tmp_path / "outside.py"
        outside.write_text("", encoding="utf-8")
        repo = _make_source(tmp_path / "linky", marker, _bad(entrypoint="link.py"))
        os.symlink(outside, repo / "link.py")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "link")
        code, out, _ = _invoke("add", str(repo))
        assert code == 1
        assert out[-1]["payload"]["errors"] == [
            {"key": "entrypoint", "message": "link.py の実体が connector の外を指しています"}
        ]

    def test_clone_failure_is_named_and_keeps_existing(self, source: Path, home: Path, tmp_path: Path) -> None:
        """[LOGIC] AC-2: 取得の失敗は git_clone_failed で、導入済みの connector を壊さない。"""
        assert _invoke("add", str(source))[0] == 0
        code, out, _ = _invoke("add", str(tmp_path / "nowhere.git"))
        assert code == 1
        assert out[-1]["payload"]["detail_code"] == "git_clone_failed"
        assert sorted(p.name for p in _root(home).iterdir()) == ["fake"]
        assert _invoke("list")[1][-1]["payload"]["connectors"][0]["status"] == "installed"

    def test_broken_placement_is_reported_not_called_installed(
        self, source: Path, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """[LOGIC] AC-2: 導入後に壊れた置き場への再 add は installed_invalid で失敗し、置き場を触らない。"""
        assert _invoke("add", str(source))[0] == 0
        placed = _root(home) / "fake"
        (placed / "connector.py").unlink()
        _no_clone(monkeypatch)
        code, out, _ = _invoke("add", str(source))
        assert code == 1
        payload = out[-1]["payload"]
        assert payload["detail_code"] == "installed_invalid"
        assert payload["errors"][0]["key"] == "entrypoint"
        assert str(placed) in payload["message"]
        assert placed.is_dir()


class TestNoSideEffects:
    def test_add_and_list_touch_no_settings(self, source: Path, home: Path, marker: Path) -> None:
        """[LOGIC] AC-3: add / list は設定・台帳を作らず変えず、connector のコードを実行しない。"""
        config = user_config_dir(home)
        config.mkdir(parents=True)
        (config / "settings.json").write_text("{}", encoding="utf-8")
        before = sorted((p.relative_to(config), p.read_bytes()) for p in config.rglob("*") if p.is_file())
        assert _invoke("add", str(source))[0] == 0
        assert _invoke("list")[0] == 0
        assert CliRunner().invoke(cli, ["connector", "list"]).exit_code == 0
        after = sorted((p.relative_to(config), p.read_bytes()) for p in config.rglob("*") if p.is_file())
        assert after == before
        assert not marker.exists()
        assert sorted(p.name for p in (home / ".doggies").iterdir()) == ["config", "connectors"]


class TestList:
    def test_list_distinguishes_installed_and_invalid(self, source: Path, home: Path) -> None:
        assert _invoke("list")[1][-1]["payload"]["connectors"] == []
        assert _invoke("add", str(source))[0] == 0
        broken = _root(home) / "broken"
        broken.mkdir()
        (broken / "connector.json").write_text(json.dumps({**MANIFEST, "name": "broken", "x": 1}), encoding="utf-8")
        (_root(home) / ".staging-leftover").mkdir()
        code, out, err = _invoke("list")
        assert code == 0
        items = {c["name"]: c for c in out[-1]["payload"]["connectors"]}
        assert sorted(items) == ["broken", "fake"]
        assert items["fake"]["status"] == "installed"
        assert (items["broken"]["status"], items["broken"]["detail_code"]) == ("invalid", "manifest_invalid")
        assert items["broken"]["errors"][0]["key"] == "x"
        assert items["broken"]["provides"] is None
        assert any(r["payload"]["outcome"] == "failed" for r in err)

    def test_human_list_shows_reason(self, home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        from doggies.commands import connector

        broken = _root(home) / "broken"
        broken.mkdir(parents=True)
        (broken / "connector.json").write_text("{", encoding="utf-8")
        monkeypatch.setattr(connector.console, "width", 300)  # 表の折り返しで文言が割れないように
        result = CliRunner().invoke(cli, ["connector", "list"])
        assert result.exit_code == 0
        assert "manifest_invalid" in result.stdout
        assert "JSON として読めません" in result.stdout

    def test_doctor_env_reports_the_same_verdict(self, source: Path, home: Path) -> None:
        """doctor env の connectors 節は list と同じ判定をその場で再現する。"""
        assert _invoke("add", str(source))[0] == 0
        (_root(home) / "fake" / "connector.py").unlink()
        section = doctor_env.collect()["connectors"]
        [item] = section["connectors"]
        assert (item["status"], item["detail_code"]) == ("invalid", "manifest_invalid")
        assert item["errors"][0]["key"] == "entrypoint"


class TestCredentialsInSource:
    def test_list_and_doctor_do_not_show_a_token_in_the_source(self, source: Path, home: Path) -> None:
        """取得元の URL に埋めた資格情報（userinfo）は list・lifecycle・doctor env に出さない。"""
        assert _invoke("add", str(source))[0] == 0
        _git(_root(home) / "fake", "remote", "set-url", "origin", "https://ghp_secret123@example.com/o/fake.git")
        result = CliRunner().invoke(cli, ["connector", "list", "--json"])
        assert "ghp_secret123" not in result.stdout + result.stderr
        [item] = json.loads(result.stdout.splitlines()[-1])["payload"]["connectors"]
        assert item["source"] == "https://***@example.com/o/fake.git"
        assert "ghp_secret123" not in json.dumps(doctor_env.collect()["connectors"])

    def test_failed_clone_does_not_echo_the_token(self) -> None:
        result = CliRunner().invoke(
            cli,
            ["connector", "add", "https://ghp_secret123@127.0.0.1:9/o/fake.git", "--json"],
            env={"GIT_TERMINAL_PROMPT": "0"},
        )
        assert result.exit_code == 1
        assert "ghp_secret123" not in result.stdout + result.stderr
        record = json.loads(result.stderr.splitlines()[-1])
        assert record["payload"]["requested"]["repo"] == "https://***@127.0.0.1:9/o/fake.git"

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("https://user:pass@host/x.git", "https://***@host/x.git"),
            (
                "fatal: unable to access 'https://tok@host/x/': refused",
                "fatal: unable to access 'https://***@host/x/': refused",
            ),
            ("git@github.com:o/r.git", "git@github.com:o/r.git"),
            ("https://github.com/o/r", "https://github.com/o/r"),
        ],
    )
    def test_redact_credentials(self, text: str, expected: str) -> None:
        from doggies.services.connector_store import redact_credentials

        assert redact_credentials(text) == expected


class TestHostedSource:
    """connector add も plugin add と同じく ``<host>/<owner>/<repo>`` を ssh → https で取る（#2561 AC-7）。"""

    def test_ssh_then_https_recorded_and_readd_is_already(self, source: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        tried: list[str] = []

        def fake(url: str, dest: Path, env_extra: dict[str, str] | None) -> None:
            tried.append(url)
            if url.startswith("git@"):
                raise plugin_git.GitError("git_clone_failed", "git clone が失敗しました（exit 128）", stderr="no key")
            subprocess.run(["git", "clone", "-q", str(source), str(dest)], check=True, capture_output=True)
            _git(dest, "remote", "set-url", "origin", url)

        monkeypatch.setattr(plugin_git, "_clone_one", fake)
        code, out, err = _invoke("add", "github.com/acme/chat-connector@main")
        assert code == 0 and out[-1]["payload"]["outcome"] == "installed"
        discover = next(r for r in err if r["payload"]["phase"] == "discover")
        assert discover["payload"]["requested"]["fetch"] == {
            "url": "https://github.com/acme/chat-connector.git",
            "failed": [
                {
                    "url": "git@github.com:acme/chat-connector.git",
                    "message": "git clone が失敗しました（exit 128）",
                    "stderr": "no key",
                }
            ],
        }
        # ssh の形で入れ直しても、同じ取得元として扱う（取得しない）。
        code, out, _ = _invoke("add", "git@github.com:acme/chat-connector.git")
        assert (code, out[-1]["payload"]["outcome"]) == (0, "already_installed")
        assert tried == ["git@github.com:acme/chat-connector.git", "https://github.com/acme/chat-connector.git"]
