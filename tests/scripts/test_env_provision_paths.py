"""Git Bashのfixture pathがネイティブPythonと同じ実体を指すことを検証する。"""

from __future__ import annotations

import json
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
from uuid import uuid4

import pytest
from doggies.paths import user_config_dir


ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def path_guard():
    spec = importlib.util.spec_from_file_location("fixture_paths_under_test", ROOT / "scripts/uat_fixture_paths.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_guard_rejects_parent_outside_and_real_home(path_guard, monkeypatch, tmp_path):
    root = Path("/tmp/doggies-uat")
    accepted = root / "home-isolated"
    assert path_guard.fixture_home(accepted) == accepted.resolve()
    for rejected in (root, tmp_path / "outside", Path.home()):
        with pytest.raises(ValueError, match="fixture_home_required"):
            path_guard.fixture_home(rejected)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: accepted))
    with pytest.raises(ValueError, match="fixture_home_required"):
        path_guard.fixture_home(accepted)


def test_guard_keeps_tmp_contract(path_guard):
    path = Path("/tmp/doggies-uat/home-path-check")
    assert path_guard.fixture_home(path) == path.resolve()
    with pytest.raises(ValueError, match="fixture_home_required"):
        path_guard.fixture_home(Path("/var/not-a-uat-fixture"))


PROVISIONER = (ROOT / "scripts/env-provision").as_posix()
ENV = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}


def _bash() -> str:
    bash = shutil.which("bash")
    if bash is None and sys.platform == "win32":
        git = shutil.which("git")
        candidate = Path(git).parent.parent / "bin/bash.exe" if git else None
        if candidate and candidate.is_file():
            bash = str(candidate)
    if bash is None:
        pytest.skip("env-provisionの実行にはBashが必要")
    return bash


def _call(script: str, *args: str) -> str:
    """env-provisionをsourceし、内部関数を呼ぶ。"""
    result = subprocess.run(
        [
            _bash(),
            "--noprofile",
            "--norc",
            "-c",
            f'source "$1" manifest >/dev/null; shift; {script}',
            "env-provision-test",
            PROVISIONER,
            *args,
        ],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=ENV,
    )
    return result.stdout.strip()


def _teardown(id_: str | None, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    """利用者（/tidy）と同じくBashからCLIでteardownを呼ぶ。id_がNoneならidを渡さない。

    idは環境変数で渡す。Windowsのネイティブプロセスから渡した引数は、Git Bashが起動時に
    globを展開し改行で分けるため（`*`がcwdのファイル名になる）、id自体を検査できない。
    /tidyはBashから呼ぶので、その展開は起きない。
    """
    script = '"$BASH" "$PROVISIONER" teardown' + ("" if id_ is None else ' "$TEARDOWN_ID"')
    extra = {"PROVISIONER": PROVISIONER} | ({} if id_ is None else {"TEARDOWN_ID": id_})
    return subprocess.run(
        [_bash(), "--noprofile", "--norc", "-c", script],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=(env or ENV) | extra,
    )


def _make_home(id_: str) -> Path:
    return Path(_call('_fixture_home "$1"', id_))


def _tree(path: Path) -> set[str]:
    return {p.relative_to(path).as_posix() for p in path.rglob("*")}


def _test_id(label: str) -> str:
    return f"test-3394-{label}-{uuid4().hex}"


@pytest.fixture(scope="module")
def provisioned_home():
    id_ = f"test-path-{uuid4().hex}"
    home = _make_home(id_)
    yield home
    # 自分が作ったhome-test-path-<uuid>だけをteardownで消す（#3394。OSは掃除しない）。
    result = _teardown(id_)
    assert result.returncode == 0, result.stderr
    assert not home.exists()


def test_native_python_resolves_registered_project_inside_fixture_home(provisioned_home: Path):
    registry = user_config_dir(provisioned_home) / "projects.json"
    assert registry.is_file(), f"ネイティブPythonからfixture registryが見えない: {registry}"
    project = Path(json.loads(registry.read_text(encoding="utf-8"))["projects"][0]["path"])
    assert project.resolve().is_relative_to(provisioned_home.resolve())
    assert (project / "0_KeyContext/charter.md").is_file()


def _link_dir(link: Path, target: Path) -> None:
    """ディレクトリへのリンクを作る。Windowsは管理者権限の要らないジャンクションにする。"""
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def _unlink_dir(link: Path) -> None:
    """リンクだけを外す（リンク先はたどらない）。"""
    if sys.platform == "win32":
        os.rmdir(link)
    else:
        link.unlink()


def test_fixture_root_depends_only_on_repo_drive():
    # /tidyはmainのprovisionerでteardownする。worktreeとmainで同じ置き場になることを固定する。
    worktree = _call("_fixture_root")
    main = _call('REPO_ROOT="$(dirname "$(dirname "$REPO_ROOT")")"; _fixture_root')
    assert worktree == main
    assert Path(worktree).name == "doggies-uat"


def test_teardown_removes_fixture_home_and_is_idempotent():
    id_ = _test_id("remove")
    home = _make_home(id_)
    assert home.is_dir()
    result = _teardown(id_)
    assert result.returncode == 0, result.stderr
    assert not home.exists()
    again = _teardown(id_)
    assert again.returncode == 0, again.stderr


def test_teardown_of_absent_id_touches_no_sibling():
    id_ = _test_id("absent")
    siblings = [_make_home(f"{id_}x"), _make_home(f"{id_}-other")]
    before = {home: _tree(home) for home in siblings}
    try:
        result = _teardown(id_)
        assert result.returncode == 0, result.stderr
        for home, tree in before.items():
            assert _tree(home) == tree
    finally:
        for home in siblings:
            assert _teardown(home.name.removeprefix("home-")).returncode == 0


def test_teardown_removes_only_its_own_env():
    keep_id, drop_id = _test_id("keep"), _test_id("drop")
    keep, drop = _make_home(keep_id), _make_home(drop_id)
    before = _tree(keep)
    try:
        result = _teardown(drop_id)
        assert result.returncode == 0, result.stderr
        assert not drop.exists()
        assert _tree(keep) == before
    finally:
        assert _teardown(keep_id).returncode == 0


@pytest.mark.parametrize(
    "id_",
    [None, "", ".", "..", "../x", "a/b", "a\\b", "/", "-rf", "a b", "a\nb", "*", "a?", "[a]", "a..b"],
    ids=repr,
)
def test_teardown_rejects_invalid_id_without_removing(id_, tmp_path):
    # rmを呼んだら印を残す偽物を先に置き、削除を一度も試みないことを固定する（Noneはidなし）。
    stub = tmp_path / "bin"
    stub.mkdir()
    mark = tmp_path / "rm-called"
    (stub / "rm").write_text(f'#!/bin/sh\necho "$@" > "{mark.as_posix()}"\nexit 1\n', encoding="utf-8", newline="\n")
    (stub / "rm").chmod(0o755)
    result = _teardown(id_, env=ENV | {"PATH": f"{stub}{os.pathsep}{ENV['PATH']}"})
    assert result.returncode != 0
    assert "id が不正" in result.stderr
    assert not mark.exists()


def test_teardown_refuses_link_and_keeps_target(tmp_path):
    id_ = _test_id("link")
    root = Path(_call("_fixture_root"))
    root.mkdir(parents=True, exist_ok=True)
    target = tmp_path / "outside"
    target.mkdir()
    (target / "keep.txt").write_text("keep", encoding="utf-8")
    link = root / f"home-{id_}"
    _link_dir(link, target)
    try:
        result = _teardown(id_)
        assert result.returncode != 0
        assert "リンク" in result.stderr
        assert (target / "keep.txt").read_text(encoding="utf-8") == "keep"
        assert os.path.lexists(link)
    finally:
        _unlink_dir(link)


def test_teardown_does_not_follow_link_inside_home(tmp_path):
    id_ = _test_id("inner-link")
    home = _make_home(id_)
    target = tmp_path / "outside"
    target.mkdir()
    (target / "keep.txt").write_text("keep", encoding="utf-8")
    _link_dir(home / "inner", target)
    result = _teardown(id_)
    assert result.returncode == 0, result.stderr
    assert not home.exists()
    assert (target / "keep.txt").read_text(encoding="utf-8") == "keep"


@pytest.mark.skipif(sys.platform != "win32", reason="開いているファイルを消せないのはWindowsの挙動")
def test_teardown_reports_path_when_file_is_open():
    id_ = _test_id("open")
    home = _make_home(id_)
    with (home / "projects/20260101_uat-dummy/0_KeyContext/charter.md").open(encoding="utf-8"):
        result = _teardown(id_)
        assert result.returncode != 0
        assert "消せなかった" in result.stderr
        assert f"home-{id_}" in result.stderr
    retry = _teardown(id_)
    assert retry.returncode == 0, retry.stderr
    assert not home.exists()


def test_manifest_declares_desktop_home_teardown():
    manifest = subprocess.run(
        [_bash(), "--noprofile", "--norc", PROVISIONER, "manifest"],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=ENV,
    ).stdout
    provisions = {item["id"]: item for item in json.loads(manifest)["per_env"]["provisions"]}
    assert provisions["desktop_home"]["lifecycle"] == "provision/teardown"
    assert "teardown 不要" not in manifest
    assert "OS が掃除" not in manifest


VERBS = ("provision", "manifest", "doctor", "teardown", "status", "list")


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    """動詞を直接渡してenv-provisionを走らせる。provision / teardown には使わない。"""
    return subprocess.run(
        [_bash(), "--noprofile", "--norc", PROVISIONER, *args],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=ENV,
    )


def test_help_prints_usage_to_stdout_and_exits_zero():
    outputs = []
    for flag in ("--help", "-h", "help"):
        result = _run(flag)
        assert result.returncode == 0, result.stderr
        assert result.stderr == ""
        assert all(verb in result.stdout for verb in VERBS)
        outputs.append(result.stdout)
    assert outputs[0] == outputs[1] == outputs[2]


def test_unknown_verb_reports_name_then_usage_on_stderr():
    result = _run("foo")
    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr.splitlines()[0] == "Unknown verb: foo"
    assert all(verb in result.stderr for verb in VERBS)


def test_no_verb_prints_usage_to_stderr_and_exits_one():
    result = _run()
    assert result.returncode == 1
    assert result.stdout == ""
    assert all(verb in result.stderr for verb in VERBS)


def test_manifest_and_doctor_still_print_one_json_line():
    for verb in ("manifest", "doctor"):
        result = _run(verb)
        assert result.stdout.endswith("\n") and result.stdout.count("\n") == 1
        assert isinstance(json.loads(result.stdout), dict)


def _list_cli() -> subprocess.CompletedProcess[str]:
    """利用者（/tidy・/missu）と同じくCLIでlistを呼ぶ（caseへの登録漏れも検出する）。"""
    return _run("list")


def _list_at(root: Path) -> subprocess.CompletedProcess[str]:
    """置き場をrootに差し替えてlistを呼ぶ。共有の/tmp/doggies-uatを消さずに確かめるため（#131）。"""
    return subprocess.run(
        [
            _bash(),
            "--noprofile",
            "--norc",
            "-c",
            'source "$1" manifest >/dev/null; _fixture_root() { printf "%s\\n" "$LIST_ROOT"; }; _list',
            "env-provision-test",
            PROVISIONER,
        ],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=ENV | {"LIST_ROOT": root.as_posix()},
    )


def _ids(result: subprocess.CompletedProcess[str]) -> list[str]:
    assert result.returncode == 0, result.stderr
    assert result.stdout.endswith("\n") and result.stdout.count("\n") == 1
    return json.loads(result.stdout)["ids"]


def test_list_without_fixture_root_prints_empty_ids(tmp_path):
    root = tmp_path / "doggies-uat"
    result = _list_at(root)
    assert _ids(result) == []
    assert not root.exists()


def test_list_reports_provisioned_ids_until_teardown():
    a, b = _test_id("list-a"), _test_id("list-b")
    _make_home(a)
    _make_home(b)
    try:
        assert {a, b} <= set(_ids(_list_cli()))
        assert _teardown(a).returncode == 0
        ids = _ids(_list_cli())
        assert a not in ids
        assert b in ids
    finally:
        assert _teardown(a).returncode == 0
        assert _teardown(b).returncode == 0


def test_list_changes_nothing_in_fixture_root(tmp_path):
    root = tmp_path / "doggies-uat"
    (root / "home-kept" / "projects").mkdir(parents=True)
    (root / "home-kept" / "projects" / "note.md").write_text("keep", encoding="utf-8")
    (root / "other").mkdir()
    before = _tree(root)
    assert _ids(_list_at(root)) == ["kept"]
    assert _tree(root) == before
    assert (root / "home-kept" / "projects" / "note.md").read_text(encoding="utf-8") == "keep"


def test_list_skips_what_teardown_cannot_remove_and_names_it(tmp_path):
    root = tmp_path / "doggies-uat"
    root.mkdir()
    (root / "home-ok").mkdir()
    (root / "home-a..b").mkdir()
    (root / "home-file").write_text("", encoding="utf-8")
    target = tmp_path / "outside"
    target.mkdir()
    _link_dir(root / "home-link", target)
    expected = {
        "list: id が不正なため除く: home-a..b",
        "list: ディレクトリではないため除く: home-file",
        "list: リンクのため除く: home-link",
    }
    if sys.platform != "win32":
        (root / "home-a\nb").mkdir()
        expected.add("list: id が不正なため除く: $'home-a\\nb'")
    try:
        result = _list_at(root)
        assert _ids(result) == ["ok"]
        assert set(result.stderr.splitlines()) == expected
        assert len(result.stderr.splitlines()) == len(expected)
    finally:
        _unlink_dir(root / "home-link")
