"""``scripts/build_deps_pack.py``（#59）: 作ったパックが ``deps ensure --pack`` でそのまま入る。

モデルは ``--models-from`` で手元から写す（通信しない）。plugin は tmp の本物の git repo から、追跡している
ファイルだけを写す。
"""

from __future__ import annotations

import dataclasses
import hashlib
import importlib.util
import json
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.shepherd import setup as shepherd_setup
from doggies.models.transcription import MODELS
from tests.plugin_fixtures import plugins_root, write_plugin_v2

SPEC = importlib.util.spec_from_file_location(
    "build_deps_pack", Path(__file__).parents[2] / "scripts/build_deps_pack.py"
)
assert SPEC is not None and SPEC.loader is not None
build_deps_pack = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(build_deps_pack)

CONTENT = b"fake-qwen3-asr-model"
KEY = next(name for name, model in MODELS.items() if model.file.endswith("/encoder.onnx"))
_GIT = ["git", "-c", "user.email=pack-test@example.com", "-c", "user.name=pack-test"]


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    isolated = tmp_path / "home"
    isolated.mkdir()
    monkeypatch.setenv("HOME", str(isolated))
    monkeypatch.setenv("USERPROFILE", str(isolated))
    return isolated


@pytest.fixture(autouse=True)
def fake_model(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    model = dataclasses.replace(
        MODELS[KEY], file="encoder.onnx", size=len(CONTENT), sha256=hashlib.sha256(CONTENT).hexdigest()
    )
    monkeypatch.setattr(shepherd_setup, "resolve_model_keys", lambda: [KEY])
    monkeypatch.setitem(MODELS, KEY, model)
    monkeypatch.setattr(shepherd_setup, "model_dir", lambda: tmp_path / "models-dir")
    monkeypatch.setattr(shepherd_setup, "_download_file", Mock(side_effect=AssertionError("通信した")))
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / model.file).write_bytes(CONTENT)
    return cache


@pytest.fixture()
def checkout(tmp_path: Path) -> Path:
    repo = write_plugin_v2(tmp_path / "src")
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True, capture_output=True)
    subprocess.run([*_GIT, "-C", str(repo), "add", "-A"], check=True, capture_output=True)
    subprocess.run([*_GIT, "-C", str(repo), "commit", "-q", "-m", "init"], check=True, capture_output=True)
    (repo / "untracked.txt").write_text("local note", encoding="utf-8")
    return repo


def test_built_pack_installs(tmp_path: Path, home: Path, fake_model: Path, checkout: Path) -> None:
    """AC-6: 作ったパックが ``deps ensure --pack`` で入る。追跡していないファイルと ``.git`` は入らない。 # [BUILD]"""
    out = tmp_path / "dist" / "pack"
    assert build_deps_pack.main(["--out", str(out), "--plugin", str(checkout), "--models-from", str(fake_model)]) == 0
    assert (out / "models" / MODELS[KEY].file).read_bytes() == CONTENT
    copied = sorted(
        p.relative_to(out / "plugins" / "duediligence").as_posix()
        for p in out.rglob("*")
        if p.is_file() and "plugins" in p.parts
    )
    assert copied == [".doggies-plugin/manifest.json", "skills/prep/SKILL.md"]
    assert [p.name for p in out.parent.iterdir()] == ["pack"]  # 一時フォルダが残らない

    result = CliRunner().invoke(cli, ["deps", "ensure", "--pack", str(out), "--json"])
    assert result.exit_code == 0, result.output
    listed = CliRunner().invoke(cli, ["plugin", "list", "--json"])
    [item] = json.loads(listed.stdout.splitlines()[-1])["payload"]["plugins"]
    assert (item["name"], item["kind"], item["status"]) == ("duediligence", "pack", "installed")
    assert (plugins_root(home) / "duediligence" / "skills" / "prep" / "SKILL.md").is_file()


def test_refuses_non_empty_out(tmp_path: Path, fake_model: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    (out / "keep.txt").write_text("x", encoding="utf-8")
    with pytest.raises(SystemExit, match="空ではありません"):
        build_deps_pack.main(["--out", str(out), "--models-from", str(fake_model)])
    assert sorted(p.name for p in out.iterdir()) == ["keep.txt"]


def test_broken_model_leaves_nothing(tmp_path: Path, fake_model: Path) -> None:
    """SHA256 が合わないモデルは入れず、半端なパックを残さない。"""
    (fake_model / MODELS[KEY].file).write_bytes(bytes([CONTENT[0] ^ 1]) + CONTENT[1:])
    out = tmp_path / "dist" / "pack"
    with pytest.raises(ValueError, match="SHA256"):
        build_deps_pack.main(["--out", str(out), "--models-from", str(fake_model)])
    assert list((tmp_path / "dist").iterdir()) == []


def test_invalid_plugin_is_refused(tmp_path: Path, fake_model: Path, checkout: Path) -> None:
    """``plugin validate`` と同じ判定に落ちる plugin はパックに入れない。"""
    (checkout / ".doggies-plugin" / "manifest.json").write_text("{}", encoding="utf-8")
    out = tmp_path / "dist" / "pack"
    with pytest.raises(SystemExit, match="manifest"):
        build_deps_pack.main(["--out", str(out), "--plugin", str(checkout), "--models-from", str(fake_model)])
    assert list((tmp_path / "dist").iterdir()) == []


def test_untracked_skill_is_caught_after_copy(tmp_path: Path, fake_model: Path, checkout: Path) -> None:
    """宣言が追跡していないファイルに頼っていれば、写した後の判定で落とす。"""
    manifest = json.loads((checkout / ".doggies-plugin" / "manifest.json").read_text(encoding="utf-8"))
    manifest["tools"] = {"probe": {"run": "tools/probe.py"}}
    (checkout / ".doggies-plugin" / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    subprocess.run([*_GIT, "-C", str(checkout), "commit", "-qam", "tools"], check=True, capture_output=True)
    (checkout / "tools").mkdir()
    (checkout / "tools" / "probe.py").write_text("print('x')\n", encoding="utf-8")  # 追跡していない
    out = tmp_path / "dist" / "pack"
    with pytest.raises(SystemExit, match="tools.probe.run"):
        build_deps_pack.main(["--out", str(out), "--plugin", str(checkout), "--models-from", str(fake_model)])


def test_plugin_that_is_not_a_git_checkout_is_refused(tmp_path: Path, fake_model: Path) -> None:
    """git の checkout でない ``--plugin`` は、traceback ではなく分かる文言で止める。"""
    plain = write_plugin_v2(tmp_path / "plain")
    out = tmp_path / "dist" / "pack"
    with pytest.raises(SystemExit, match="git の checkout ではありません"):
        build_deps_pack.main(["--out", str(out), "--plugin", str(plain), "--models-from", str(fake_model)])
    assert list((tmp_path / "dist").iterdir()) == []


def test_submodule_is_refused(tmp_path: Path, fake_model: Path, checkout: Path) -> None:
    """submodule（gitlink）は中身を写せないので、黙って飛ばさずに止める。"""
    head = subprocess.run(
        ["git", "-C", str(checkout), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()
    (checkout / "vendor" / "lib").mkdir(parents=True)
    subprocess.run(
        ["git", "-C", str(checkout), "update-index", "--add", "--cacheinfo", f"160000,{head},vendor/lib"],
        check=True,
        capture_output=True,
    )
    out = tmp_path / "dist" / "pack"
    with pytest.raises(SystemExit, match="vendor/lib.*submodule"):
        build_deps_pack.main(["--out", str(out), "--plugin", str(checkout), "--models-from", str(fake_model)])
    assert list((tmp_path / "dist").iterdir()) == []


def test_untracked_folder_inside_another_repo_is_refused(tmp_path: Path, fake_model: Path) -> None:
    """別の repo の中の未追跡のフォルダは、追跡しているファイルが無いと分かる文言で止める。"""
    outer = tmp_path / "outer"
    outer.mkdir()
    (outer / "README.md").write_text("outer", encoding="utf-8")
    subprocess.run(["git", "init", "-q", "-b", "main", str(outer)], check=True, capture_output=True)
    subprocess.run([*_GIT, "-C", str(outer), "add", "README.md"], check=True, capture_output=True)
    subprocess.run([*_GIT, "-C", str(outer), "commit", "-q", "-m", "init"], check=True, capture_output=True)
    plugin = write_plugin_v2(outer / "work")  # outer では未追跡
    out = tmp_path / "dist" / "pack"
    with pytest.raises(SystemExit, match="追跡しているファイルがありません"):
        build_deps_pack.main(["--out", str(out), "--plugin", str(plugin), "--models-from", str(fake_model)])
    assert list((tmp_path / "dist").iterdir()) == []


def test_reused_fat_pack_requires_exact_current_files(fake_model, tmp_path):
    pack = tmp_path / "pack"
    build_deps_pack.build(pack, [], fake_model)
    build_deps_pack.verify_models(pack)
    old = pack / "models" / "old.gguf"
    old.write_bytes(b"old")
    with pytest.raises(SystemExit, match="退避"):
        build_deps_pack.verify_models(pack)
    assert old.read_bytes() == b"old"
    old.unlink()
    (pack / "models" / MODELS[KEY].file).write_bytes(b"!" * len(CONTENT))
    with pytest.raises(SystemExit, match="退避"):
        build_deps_pack.verify_models(pack)
