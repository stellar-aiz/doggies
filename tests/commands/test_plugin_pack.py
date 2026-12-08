"""依存パックの ``plugins/<name>/`` から plugin を入れる（#59）。

``doggies deps ensure --pack <フォルダ>`` がモデルに続けて plugin を ``~/.doggies/plugins/<name>/`` へ写し、
種類 ``pack`` として数える。通信も git も使わない。モデルは小さな中身・正しい SHA256 の宣言に差し替える。
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
from pathlib import Path
from unittest.mock import Mock

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands import plugin as plugin_cmd
from doggies.commands.shepherd import setup as shepherd_setup
from doggies.models.transcription import MODELS
from doggies.services import plugin_skills, plugin_store
from tests.link_fixtures import make_dir_link
from tests.plugin_fixtures import V2_MANIFEST, plugins_root, write_manifest, write_plugin_v2

CONTENT = b"fake-qwen3-asr-model"
KEY = "qwen3-asr-0.6b"


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    isolated = tmp_path / "home"
    isolated.mkdir()
    monkeypatch.setenv("HOME", str(isolated))
    monkeypatch.setenv("USERPROFILE", str(isolated))
    return isolated


@pytest.fixture(autouse=True)
def fake_model(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    model = dataclasses.replace(MODELS[KEY], size=len(CONTENT), sha256=hashlib.sha256(CONTENT).hexdigest())
    monkeypatch.setitem(MODELS, KEY, model)
    dest_dir = tmp_path / "models-dir"
    monkeypatch.setattr(shepherd_setup, "model_dir", lambda: dest_dir)
    monkeypatch.setattr(shepherd_setup, "_download_file", Mock(side_effect=AssertionError("通信した")))
    return dest_dir


def _pack(tmp_path: Path, *, version: str | None = "0.2.0", name: str = "duediligence", folder: str = "pack") -> Path:
    pack = tmp_path / folder
    (pack / "models").mkdir(parents=True)
    (pack / "models" / MODELS[KEY].file).write_bytes(CONTENT)
    if version is not None:
        plugin = write_plugin_v2(pack / "plugins", name)
        write_manifest(plugin, {**V2_MANIFEST, "name": name, "version": version})
    return pack


def _ensure(pack: Path) -> tuple[int, list[dict]]:
    result = CliRunner().invoke(cli, ["deps", "ensure", "--pack", str(pack), "--json"])
    return result.exit_code, [json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]


def _runlog_events() -> list[dict]:
    runs = sorted((Path.home() / ".doggies" / "logs" / "deps").glob("*-pack*"))
    assert runs, "RunLog が無い"
    return [json.loads(line) for line in (runs[-1] / "events.jsonl").read_text(encoding="utf-8").splitlines()]


def _plugin_list() -> list[dict]:
    result = CliRunner().invoke(cli, ["plugin", "list", "--json"])
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout.splitlines()[-1])["payload"]["plugins"]


def test_installs_models_then_plugin_as_pack(tmp_path: Path, home: Path, fake_model: Path) -> None:
    """AC-1: モデルと plugin が入り、``plugin list`` の種類が ``pack``。 # [LOGIC][MUTATING]"""
    pack = _pack(tmp_path)
    code, events = _ensure(pack)
    assert code == 0, events
    assert (fake_model / MODELS[KEY].file).read_bytes() == CONTENT
    completed = events[-1]
    assert completed["event"] == "setup_completed"
    assert completed["payload"]["succeeded"] == [f"gguf:{KEY}", "plugin:duediligence@0.2.0"]

    [item] = _plugin_list()
    assert (item["name"], item["status"], item["kind"], item["version"]) == (
        "duediligence",
        "installed",
        "pack",
        "0.2.0",
    )
    assert item["pack"]["path"] == str(pack.resolve())
    assert item["source"] == str(pack.resolve() / "plugins" / "duediligence")
    marker = json.loads((plugins_root(home) / "duediligence" / plugin_store.PACK_MARKER).read_text(encoding="utf-8"))
    assert set(marker["files"]) == {".doggies-plugin/manifest.json", "skills/prep/SKILL.md"}
    assert (
        marker["files"]["skills/prep/SKILL.md"]
        == hashlib.sha256((pack / "plugins" / "duediligence" / "skills" / "prep" / "SKILL.md").read_bytes()).hexdigest()
    )
    # summary.json の build.plugins も同じ種類を数える
    plugins, _ = plugin_store.build_plugins()
    assert plugins is not None and plugins[0]["kind"] == "pack"

    installed = next(e for e in _runlog_events() if e["event"] == "setup_pack_plugin_installed")
    assert installed["payload"]["outcome"] == "installed"
    assert installed["payload"]["version"] == "0.2.0"


def test_pack_plugin_is_delivered_like_clone(tmp_path: Path, home: Path) -> None:
    """AC-1: 写した plugin は clone と同じように husky の置き場へ配送される。 # [LOGIC]"""
    _ensure(_pack(tmp_path))
    report = plugin_skills.deliver(home=home)
    [plugin] = report["plugins"]
    assert (plugin["kind"], plugin["outcome"], plugin["names"]) == ("pack", "synced", ["duediligence:prep"])


def test_rerun_with_same_pack_does_not_copy_again(tmp_path: Path, home: Path) -> None:
    """同じパックの入れ直しは写さない（冪等）。 # [LOGIC]"""
    pack = _pack(tmp_path)
    _ensure(pack)
    marker = plugins_root(home) / "duediligence" / plugin_store.PACK_MARKER
    before = marker.read_text(encoding="utf-8")
    code, events = _ensure(pack)
    assert code == 0
    assert "asset_download_started" not in [e["event"] for e in events]
    assert marker.read_text(encoding="utf-8") == before
    # 写さなかったことも RunLog に残す（doctor env が入れ直しの結果を出せるように）
    [unchanged] = [e for e in _runlog_events() if e["event"] == "setup_pack_plugin_installed"]
    assert (unchanged["payload"]["outcome"], unchanged["payload"]["version"]) == ("unchanged", "0.2.0")


def test_newer_pack_replaces_the_plugin(tmp_path: Path, home: Path) -> None:
    """AC-2: 版を上げたパックで入れ直すと、新しい版に替わる。置き場に一時 dir が残らない。 # [LOGIC][MUTATING]"""
    _ensure(_pack(tmp_path, version="0.2.0"))
    code, events = _ensure(_pack(tmp_path, version="0.3.0", folder="pack-v3"))
    assert code == 0, events
    [item] = _plugin_list()
    assert (item["kind"], item["version"]) == ("pack", "0.3.0")
    assert sorted(p.name for p in plugins_root(home).iterdir()) == ["duediligence"]
    installed = [e for e in _runlog_events() if e["event"] == "setup_pack_plugin_installed"]
    assert installed[-1]["payload"]["outcome"] == "replaced"
    assert installed[-1]["payload"]["previous_version"] == "0.2.0"


def test_failed_copy_keeps_previous_version(tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AC-2: 写す途中で失敗しても、前の版が残り、一時 dir も残らない。 # [LOGIC][MUTATING]"""
    _ensure(_pack(tmp_path, version="0.2.0"))

    def broken(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(plugin_cmd, "_copy_tree", broken)
    code, events = _ensure(_pack(tmp_path, version="0.3.0", folder="pack-v3"))
    assert code == 1
    failed = next(e for e in events if e["event"] == "asset_download_failed")
    assert failed["payload"]["asset"] == "plugin:duediligence@0.3.0"
    assert "pack_copy_failed" in failed["payload"]["error"]
    [item] = _plugin_list()
    assert item["version"] == "0.2.0"
    assert sorted(p.name for p in plugins_root(home).iterdir()) == ["duediligence"]


def test_failed_swap_restores_previous_version(tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AC-2: 入れ替えの rename が失敗したら、退避した前の版を戻す。 # [LOGIC][MUTATING]"""
    _ensure(_pack(tmp_path, version="0.2.0"))
    real_rename = os.rename

    def flaky(src, dst, **kwargs):
        # 新しい版（置き場の一時 dir）を据え付ける rename だけを失敗させる。前の版の退避と戻しは通す。
        if Path(src).name.startswith(plugin_store.STAGING_PREFIX) and Path(dst).name == "duediligence":
            raise OSError("busy")
        return real_rename(src, dst, **kwargs)

    monkeypatch.setattr(plugin_cmd.os, "rename", flaky)
    code, events = _ensure(_pack(tmp_path, version="0.3.0", folder="pack-v3"))
    monkeypatch.setattr(plugin_cmd.os, "rename", real_rename)
    assert code == 1
    assert "pack_swap_failed" in next(e for e in events if e["event"] == "asset_download_failed")["payload"]["error"]
    [item] = _plugin_list()
    assert (item["status"], item["version"]) == ("installed", "0.2.0")
    assert sorted(p.name for p in plugins_root(home).iterdir()) == ["duediligence"]


@pytest.mark.parametrize("kind", ["clone", "link"])
def test_refuses_to_overwrite_clone_or_link(tmp_path: Path, home: Path, kind: str) -> None:
    """AC-3: 同名の clone か link があれば、上書きせず理由つきで失敗する。 # [LOGIC]"""
    if kind == "clone":
        existing = write_plugin_v2(plugins_root(home))
    else:
        target = write_plugin_v2(tmp_path / "checkout")
        plugins_root(home).mkdir(parents=True)
        make_dir_link(plugins_root(home) / "duediligence", target)
        existing = target
    before = sorted(p.relative_to(existing).as_posix() for p in existing.rglob("*"))
    code, events = _ensure(_pack(tmp_path, version="0.3.0"))
    assert code == 1
    failed = next(e for e in events if e["event"] == "asset_download_failed")
    assert "not_pack_plugin" in failed["payload"]["error"]
    assert sorted(p.relative_to(existing).as_posix() for p in existing.rglob("*")) == before
    [item] = _plugin_list()
    assert (item["kind"], item["version"]) == (kind, "0.2.0")
    refused = next(e for e in _runlog_events() if e["event"] == "setup_pack_plugin_refused")
    assert refused["payload"]["detail_code"] == "not_pack_plugin"


def test_invalid_manifest_writes_nothing(tmp_path: Path, home: Path) -> None:
    """AC-4: 宣言に不備があれば置き場に何も書かず、理由が RunLog に残る。モデルは入る。 # [LOGIC]"""
    pack = _pack(tmp_path)
    write_manifest(pack / "plugins" / "duediligence", {**V2_MANIFEST, "version": "0.2.0", "unknown_key": 1})
    code, _ = _ensure(pack)
    assert code == 1
    assert not plugins_root(home).exists() or list(plugins_root(home).iterdir()) == []
    refused = next(e for e in _runlog_events() if e["event"] == "setup_pack_plugin_refused")
    assert refused["payload"]["detail_code"] == "manifest_invalid"
    assert refused["payload"]["errors"]
    summary = json.loads(
        (sorted((home / ".doggies" / "logs" / "deps").glob("*-pack*"))[-1] / "summary.json").read_text(encoding="utf-8")
    )
    assert summary["succeeded_assets"] == [f"gguf:{KEY}"]
    assert summary["failed_assets"] == ["plugin:duediligence@0.2.0"]


def test_folder_name_must_match_declared_name(tmp_path: Path, home: Path) -> None:
    """``plugins/<name>/`` の名前と宣言の ``name`` が違えば入れない。 # [LOGIC]"""
    pack = _pack(tmp_path, version=None)
    plugin = write_plugin_v2(pack / "plugins", "other")
    write_manifest(plugin, {**V2_MANIFEST, "name": "duediligence"})
    code, _ = _ensure(pack)
    assert code == 1
    assert not plugins_root(home).exists() or list(plugins_root(home).iterdir()) == []
    refused = next(e for e in _runlog_events() if e["event"] == "setup_pack_plugin_refused")
    assert refused["payload"]["detail_code"] == "pack_name_mismatch"


def test_refuses_links_inside_the_pack_plugin(tmp_path: Path, home: Path) -> None:
    """パックの plugin の中のリンクは写さない（檻の外を指しうる）。 # [LOGIC]"""
    pack = _pack(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    make_dir_link(pack / "plugins" / "duediligence" / "linked", outside)
    code, _ = _ensure(pack)
    assert code == 1
    assert not plugins_root(home).exists() or list(plugins_root(home).iterdir()) == []
    refused = next(e for e in _runlog_events() if e["event"] == "setup_pack_plugin_refused")
    assert refused["payload"]["detail_code"] == "pack_contains_link"


def test_pack_without_plugins_installs_models_only(tmp_path: Path, home: Path, fake_model: Path) -> None:
    """AC-5: ``plugins/`` が無ければ、今と同じくモデルだけを入れて成功する。 # [LOGIC]"""
    code, events = _ensure(_pack(tmp_path, version=None))
    assert code == 0
    assert events[-1]["payload"] == {"succeeded": [f"gguf:{KEY}"], "failed": []}
    assert not plugins_root(home).exists()
    started = next(e for e in _runlog_events() if e["event"] == "setup_pack_started")
    assert started["payload"]["plugins"] == []


def test_update_refuses_pack_entry(tmp_path: Path, home: Path) -> None:
    """``plugin update`` は ``pack`` の entry を断り、パックの入れ直しを案内する。 # [LOGIC]"""
    _ensure(_pack(tmp_path))
    result = CliRunner().invoke(cli, ["plugin", "update", "duediligence", "--json"])
    assert result.exit_code == 1
    error = json.loads(result.stdout.splitlines()[-1])
    assert error["payload"]["detail_code"] == "pack_plugin"
    assert "--pack" in error["payload"]["message"]


def test_remove_deletes_pack_entry(tmp_path: Path, home: Path) -> None:
    """``plugin remove`` は ``pack`` の entry を clone と同じく消す。 # [LOGIC]"""
    _ensure(_pack(tmp_path))
    result = CliRunner().invoke(cli, ["plugin", "remove", "duediligence", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout.splitlines()[-1])["payload"]["kind"] == "pack"
    assert not (plugins_root(home) / "duediligence").exists()


def test_add_over_pack_entry_points_to_reimporting_the_pack(tmp_path: Path, home: Path) -> None:
    """``plugin add`` で同名の ``pack`` があれば何も変えず、update ではなくパックの入れ直しを案内する。 # [LOGIC]"""
    _ensure(_pack(tmp_path))
    marker = plugins_root(home) / "duediligence" / plugin_store.PACK_MARKER
    before = marker.read_text(encoding="utf-8")
    checkout = write_plugin_v2(tmp_path / "checkout")

    result = CliRunner().invoke(cli, ["plugin", "add", "--link", str(checkout), "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout.splitlines()[-1])["payload"]
    assert payload["outcome"] == "already_installed"
    assert payload["plugin"]["kind"] == "pack"
    assert "deps ensure --pack" in payload["hint"] and "plugin update" not in payload["hint"]
    assert marker.read_text(encoding="utf-8") == before

    human = CliRunner().invoke(cli, ["plugin", "add", "--link", str(checkout)])
    assert "依存パック" in human.stdout and "plugin update" not in human.stdout
