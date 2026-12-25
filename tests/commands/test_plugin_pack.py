"""依存パックの ``plugins/<name>/`` から plugin を入れる（#59）。

``doggies deps ensure --pack <フォルダ>`` がモデルに続けて plugin を ``~/.doggies/plugins/<name>/`` へ写し、
種類 ``pack`` として数える。通信も git も使わない。モデルは小さな中身・正しい SHA256 の宣言に差し替える。
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import sys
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
KEY = next(name for name, model in MODELS.items() if model.file.endswith("/encoder.onnx"))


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
    assert completed["payload"]["succeeded"] == [f"onnx:{KEY}", "plugin:duediligence@0.2.0"]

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
    error = next(e for e in events if e["event"] == "asset_download_failed")["payload"]["error"]
    assert "pack_swap_failed" in error and "前の版を残しました" in error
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
    assert summary["succeeded_assets"] == [f"onnx:{KEY}"]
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
    assert events[-1]["payload"] == {"succeeded": [f"onnx:{KEY}"], "failed": []}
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


def _refused() -> dict:
    return next(e for e in _runlog_events() if e["event"] == "setup_pack_plugin_refused")["payload"]


def test_failed_first_install_does_not_mention_a_previous_version(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """前の版が無い新規の導入で rename が失敗したら、「前の版を残した」とは言わない。 # [LOGIC]"""
    real_rename = os.rename

    def flaky(src, dst, **kwargs):
        if Path(src).name.startswith(plugin_store.STAGING_PREFIX) and Path(dst).name == "duediligence":
            raise OSError("busy")
        return real_rename(src, dst, **kwargs)

    monkeypatch.setattr(plugin_cmd.os, "rename", flaky)
    code, _ = _ensure(_pack(tmp_path))
    monkeypatch.setattr(plugin_cmd.os, "rename", real_rename)
    assert code == 1
    refused = _refused()
    assert refused["detail_code"] == "pack_swap_failed"
    assert "前の版" not in refused["message"]
    assert list(plugins_root(home).iterdir()) == []


def test_failed_restore_keeps_previous_version_and_tells_where(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC-2: 据え付けも戻しも失敗したら、退避した前の版を消さず、場所を RunLog に残す。 # [LOGIC][MUTATING]"""
    _ensure(_pack(tmp_path, version="0.2.0"))
    real_rename = os.rename

    def flaky(src, dst, **kwargs):
        # 前の版の退避（置き場 → 一時 dir）だけを通し、新しい版の据え付けと前の版の戻しを失敗させる。
        if Path(dst).name == "duediligence" and Path(dst).parent == plugins_root(home):
            raise OSError("busy")
        return real_rename(src, dst, **kwargs)

    monkeypatch.setattr(plugin_cmd.os, "rename", flaky)
    code, events = _ensure(_pack(tmp_path, version="0.3.0", folder="pack-v3"))
    monkeypatch.setattr(plugin_cmd.os, "rename", real_rename)
    assert code == 1
    refused = _refused()
    assert refused["detail_code"] == "pack_restore_failed"
    [kept] = [Path(e["message"]) for e in refused["errors"] if e["key"] == "previous"]
    manifest = json.loads((kept / ".doggies-plugin" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["version"] == "0.2.0"
    assert (kept / "skills" / "prep" / "SKILL.md").is_file()
    assert str(kept) in refused["message"]
    assert str(kept) in next(e for e in events if e["event"] == "asset_download_failed")["payload"]["error"]
    # 新しい版の一時 dir は残さない（残るのは前の版を退避した 1 つだけ）
    assert [p.name for p in plugins_root(home).iterdir()] == [kept.parent.name]


@pytest.mark.parametrize("damage", ["removed", "rewritten"])
def test_rerun_repairs_a_damaged_install(tmp_path: Path, home: Path, damage: str) -> None:
    """置き場のファイルが消えた・書き換わったら「同じ」と見なさず、入れ直しで元に戻す。 # [LOGIC][MUTATING]"""
    pack = _pack(tmp_path)
    _ensure(pack)
    dest = plugins_root(home) / "duediligence"
    skill = dest / "skills" / "prep" / "SKILL.md"
    original = skill.read_bytes()
    if damage == "removed":
        skill.unlink()
    else:
        skill.write_bytes(original + b"\ntampered\n")

    code, events = _ensure(pack)
    assert code == 0, events
    assert skill.read_bytes() == original
    [installed] = [e for e in _runlog_events() if e["event"] == "setup_pack_plugin_installed"]
    assert installed["payload"]["outcome"] == "replaced"
    assert sorted(p.name for p in plugins_root(home).iterdir()) == ["duediligence"]


def test_rerun_keeps_files_added_after_install(tmp_path: Path, home: Path) -> None:
    """入れた後に置き場へ増えたファイルだけなら「同じ」と見なし、写し直さない。 # [LOGIC][MUTATING]

    道具が書く ``__pycache__`` など。増えただけで入れ替えると、同じパックの入れ直しのたびに rename が走り、
    ファイルを開いたままの Windows では失敗しうる。
    """
    pack = _pack(tmp_path)
    _ensure(pack)
    extra = plugins_root(home) / "duediligence" / "skills" / "prep" / "__pycache__" / "tool.pyc"
    extra.parent.mkdir()
    extra.write_bytes(b"x")

    code, events = _ensure(pack)
    assert code == 0, events
    assert extra.is_file()
    installed = [e for e in _runlog_events() if e["event"] == "setup_pack_plugin_installed"]
    assert installed[-1]["payload"]["outcome"] == "unchanged"


def test_broken_marker_is_replaced(tmp_path: Path, home: Path) -> None:
    """目印の JSON が壊れた ``pack`` も、入れ直すと入れ替わって目印が読める形に戻る。 # [LOGIC][MUTATING]"""
    pack = _pack(tmp_path)
    _ensure(pack)
    marker = plugins_root(home) / "duediligence" / plugin_store.PACK_MARKER
    marker.write_text("{broken", encoding="utf-8")

    code, events = _ensure(pack)
    assert code == 0, events
    assert set(json.loads(marker.read_text(encoding="utf-8"))["files"]) == {
        ".doggies-plugin/manifest.json",
        "skills/prep/SKILL.md",
    }
    [item] = _plugin_list()
    assert (item["kind"], item["status"], item["pack"]["path"]) == ("pack", "installed", str(pack.resolve()))
    [installed] = [e for e in _runlog_events() if e["event"] == "setup_pack_plugin_installed"]
    assert installed["payload"]["outcome"] == "replaced"


def test_files_directly_under_plugins_are_skipped_and_recorded(tmp_path: Path, home: Path) -> None:
    """``plugins/`` 直下のファイル（OS やツールが置く物）は候補にせず、飛ばした名前を RunLog に残す。 # [LOGIC]"""
    pack = _pack(tmp_path)
    for name in ("desktop.ini", "Thumbs.db", "README.md", ".DS_Store"):
        (pack / "plugins" / name).write_text("x", encoding="utf-8")
    (pack / "plugins" / ".hidden").mkdir()

    code, events = _ensure(pack)
    assert code == 0, events
    assert events[-1]["payload"]["succeeded"] == [f"onnx:{KEY}", "plugin:duediligence@0.2.0"]
    started = next(e for e in _runlog_events() if e["event"] == "setup_pack_started")["payload"]
    assert [p["name"] for p in started["plugins"]] == ["duediligence"]
    assert started["plugins_skipped"] == [".DS_Store", ".hidden", "README.md", "Thumbs.db", "desktop.ini"]


def test_linked_plugin_folder_is_refused(tmp_path: Path, home: Path) -> None:
    """``plugins/<name>`` そのものがリンクなら入れない（``not_a_directory``）。 # [LOGIC]"""
    pack = _pack(tmp_path, version=None)
    target = write_plugin_v2(tmp_path / "elsewhere")
    (pack / "plugins").mkdir()
    make_dir_link(pack / "plugins" / "duediligence", target)

    code, _ = _ensure(pack)
    assert code == 1
    assert _refused()["detail_code"] == "not_a_directory"
    assert not plugins_root(home).exists() or list(plugins_root(home).iterdir()) == []


def test_one_failing_plugin_does_not_stop_the_others(tmp_path: Path, home: Path) -> None:
    """複数の plugin のうち 1 つが断られても残りは入り、全体は失敗（exit 1）で終わる。 # [LOGIC][MUTATING]"""
    pack = _pack(tmp_path)
    broken = write_plugin_v2(pack / "plugins", "aaa")
    write_manifest(broken, {**V2_MANIFEST, "name": "aaa", "version": "1.0.0", "unknown_key": 1})
    other = write_plugin_v2(pack / "plugins", "zzz")
    write_manifest(other, {**V2_MANIFEST, "name": "zzz", "version": "2.0.0"})

    code, events = _ensure(pack)
    assert code == 1
    assert events[-1]["payload"] == {
        "succeeded": [f"onnx:{KEY}", "plugin:duediligence@0.2.0", "plugin:zzz@2.0.0"],
        "failed": ["plugin:aaa@1.0.0"],
    }
    assert sorted((item["name"], item["kind"]) for item in _plugin_list()) == [
        ("duediligence", "pack"),
        ("zzz", "pack"),
    ]
    names = [
        (e["event"], e["payload"]["name"]) for e in _runlog_events() if e["event"].startswith("setup_pack_plugin_")
    ]
    assert names == [
        ("setup_pack_plugin_refused", "aaa"),
        ("setup_pack_plugin_installed", "duediligence"),
        ("setup_pack_plugin_installed", "zzz"),
    ]


def test_os_error_while_preparing_the_store_is_recorded_as_refused(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """置き場の一時 dir を作れない OS エラーも ``setup_pack_plugin_refused`` に残る。 # [LOGIC]"""
    pack = _pack(tmp_path)

    def broken(*_args, **_kwargs):
        raise PermissionError("read-only store")

    with monkeypatch.context() as patched:
        patched.setattr(plugin_cmd.tempfile, "mkdtemp", broken)
        code, _ = _ensure(pack)
    assert code == 1
    refused = _refused()
    assert (refused["name"], refused["detail_code"]) == ("duediligence", "pack_copy_failed")
    assert "read-only store" in refused["message"]


def test_os_error_while_writing_the_marker_is_recorded_as_refused(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """目印を書けない OS エラーも ``setup_pack_plugin_refused`` に残り、置き場に何も残さない。 # [LOGIC]"""
    pack = _pack(tmp_path)
    real_write_text = Path.write_text

    def broken(self: Path, *args, **kwargs):
        if self.name == plugin_store.PACK_MARKER:
            raise OSError("disk full")
        return real_write_text(self, *args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(Path, "write_text", broken)
        code, _ = _ensure(pack)
    assert code == 1
    assert _refused()["detail_code"] == "pack_copy_failed"
    assert list(plugins_root(home).iterdir()) == []


@pytest.mark.skipif(sys.platform == "win32", reason="chmod で読めないフォルダを作れない")
def test_unreadable_subfolder_is_not_silently_dropped(tmp_path: Path, home: Path) -> None:
    """読めないサブフォルダを黙って飛ばさない（一部が欠けた写しを成功にしない）。 # [LOGIC]"""
    if os.geteuid() == 0:
        pytest.skip("root は読めてしまう")
    pack = _pack(tmp_path)
    locked = pack / "plugins" / "duediligence" / "assets"
    locked.mkdir()
    (locked / "data.txt").write_text("x", encoding="utf-8")
    locked.chmod(0)
    try:
        code, _ = _ensure(pack)
    finally:
        locked.chmod(0o755)
    assert code == 1
    refused = _refused()
    assert refused["detail_code"] == "pack_copy_failed"
    assert refused["errors"] == [{"key": "assets", "message": refused["errors"][0]["message"]}]
    assert not plugins_root(home).exists() or list(plugins_root(home).iterdir()) == []


@pytest.mark.skipif(sys.platform == "win32", reason="chmod で読めないファイルを作れない")
def test_unreadable_manifest_is_recorded_as_refused_once(tmp_path: Path, home: Path) -> None:
    """パックの宣言を読めない OS エラーも ``setup_pack_plugin_refused`` に 1 件残る。 # [LOGIC]"""
    if os.geteuid() == 0:
        pytest.skip("root は読めてしまう")
    pack = _pack(tmp_path)
    manifest = pack / "plugins" / "duediligence" / ".doggies-plugin" / "manifest.json"
    manifest.chmod(0)
    try:
        code, _ = _ensure(pack)
    finally:
        manifest.chmod(0o644)
    assert code == 1
    [refused] = [e["payload"] for e in _runlog_events() if e["event"] == "setup_pack_plugin_refused"]
    assert (refused["name"], refused["detail_code"]) == ("duediligence", "pack_copy_failed")
    assert "PermissionError" in refused["message"]
    assert not plugins_root(home).exists() or list(plugins_root(home).iterdir()) == []


@pytest.mark.parametrize("where", ["leaf", "parent"])
def test_rerun_replaces_an_install_with_a_link_inside(tmp_path: Path, home: Path, where: str) -> None:
    """置き場のファイルやその途中のフォルダがリンクなら、中身が同じでも入れ替える。 # [LOGIC][MUTATING]"""
    pack = _pack(tmp_path)
    _ensure(pack)
    dest = plugins_root(home) / "duediligence"
    outside = tmp_path / "outside"
    if where == "leaf":
        outside.mkdir()
        skill = dest / "skills" / "prep" / "SKILL.md"
        (outside / "SKILL.md").write_bytes(skill.read_bytes())
        skill.unlink()
        try:
            skill.symlink_to(outside / "SKILL.md")
        except OSError:
            pytest.skip("symlink を作れない環境")
    else:
        (dest / "skills").rename(outside)
        make_dir_link(dest / "skills", outside)

    code, events = _ensure(pack)
    assert code == 0, events
    installed = [e for e in _runlog_events() if e["event"] == "setup_pack_plugin_installed"]
    assert installed[-1]["payload"]["outcome"] == "replaced"
    skill = dest / "skills" / "prep" / "SKILL.md"
    assert skill.is_file()
    assert not any(plugin_cmd.paths.is_link(p) for p in (dest / "skills", dest / "skills" / "prep", skill))
    assert outside.exists()  # リンクの先は消さない


def test_clone_with_a_committed_marker_stays_a_clone(tmp_path: Path, home: Path) -> None:
    """目印をコミットしてある repo の clone（``.git`` がある）は ``clone`` のまま。パックが入れ替えない。 # [LOGIC]"""
    existing = write_plugin_v2(plugins_root(home))
    (existing / ".git").mkdir()
    (existing / plugin_store.PACK_MARKER).write_text(json.dumps({"v": 1, "files": {}}), encoding="utf-8")
    assert plugin_store.entry_kind(existing) == "clone"
    [item] = _plugin_list()
    assert item["kind"] == "clone"
    plugins, _ = plugin_store.build_plugins()
    assert plugins is not None and plugins[0]["kind"] == "clone"

    code, _ = _ensure(_pack(tmp_path, version="0.3.0"))
    assert code == 1
    assert _refused()["detail_code"] == "not_pack_plugin"
    assert (existing / ".git").is_dir()
    [item] = _plugin_list()
    assert (item["kind"], item["version"]) == ("clone", "0.2.0")


def test_git_folder_in_the_pack_plugin_is_not_copied(tmp_path: Path, home: Path) -> None:
    """パックの plugin の直下の ``.git`` は写さない（写すと ``clone`` と取り違える）。入れ直しは写さない。 # [LOGIC]"""
    pack = _pack(tmp_path)
    (pack / "plugins" / "duediligence" / ".git").mkdir()
    (pack / "plugins" / "duediligence" / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    code, events = _ensure(pack)
    assert code == 0, events
    dest = plugins_root(home) / "duediligence"
    assert not (dest / ".git").exists()
    assert plugin_store.entry_kind(dest) == "pack"
    code, _ = _ensure(pack)
    assert code == 0
    installed = [e for e in _runlog_events() if e["event"] == "setup_pack_plugin_installed"]
    assert installed[-1]["payload"]["outcome"] == "unchanged"


def test_same_content_behind_a_link_is_refused_not_unchanged(tmp_path: Path, home: Path) -> None:
    """入れた後、新しいパックの ``plugins/<name>`` が同じ中身へのリンクなら、揃っているとせず断る。 # [LOGIC]"""
    first = _pack(tmp_path)
    assert _ensure(first)[0] == 0
    second = _pack(tmp_path, version=None, folder="pack-linked")
    (second / "plugins").mkdir()
    make_dir_link(second / "plugins" / "duediligence", first / "plugins" / "duediligence")

    code, _ = _ensure(second)
    assert code == 1
    assert _refused()["detail_code"] == "not_a_directory"
    outcomes = [e["payload"].get("outcome") for e in _runlog_events() if e["event"] == "setup_pack_plugin_installed"]
    assert "unchanged" not in outcomes


def test_same_content_that_no_longer_passes_validation_is_refused(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """入れた後に本体を上げて ``requires.doggies`` を満たさなくなった plugin は、同じ中身でも断る。 # [LOGIC]"""
    import functools

    from doggies.services import plugin_loader

    pack = _pack(tmp_path)
    write_manifest(pack / "plugins" / "duediligence", {**V2_MANIFEST, "requires": {"doggies": "<99", "plugin_api": 3}})
    assert _ensure(pack)[0] == 0
    # 本体を 99.0 に上げたことにする（validated は呼ばれるたびに plugin_loader.assess を読む）
    monkeypatch.setattr(plugin_loader, "assess", functools.partial(plugin_loader.assess, doggies_version="99.0"))

    code, _ = _ensure(pack)
    assert code == 1
    assert _refused()["detail_code"] == "doggies_version_mismatch"
    outcomes = [e["payload"].get("outcome") for e in _runlog_events() if e["event"] == "setup_pack_plugin_installed"]
    assert "unchanged" not in outcomes
