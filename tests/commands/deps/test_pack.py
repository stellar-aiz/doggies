"""``commands/deps/pack.py`` — 依存パックからの導入（``doggies deps ensure --pack``。#55・#59）。

モデルは小さな中身・正しい SHA256 の宣言に差し替え、通信しない。plugin の判定・写し・入れ替えは
``tests/commands/test_plugin_pack.py``、ここは導入の持ち主（RunLog を開く・アセットを集める）を見る。
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from doggies.commands import plugin as plugin_cmd
from doggies.commands.deps import pack as pack_mod
from doggies.commands.deps.pack import run_pack
from doggies.commands.shepherd import setup as shepherd_setup_mod
from doggies.models.transcription import MODELS
from tests.plugin_fixtures import V2_MANIFEST, write_manifest, write_plugin_v2

KEY = next(name for name, model in MODELS.items() if model.file.endswith("/encoder.onnx"))


def _runs() -> list[Path]:
    return sorted((Path.home() / ".doggies" / "logs" / "deps").glob("*-pack*"))


def _runlog_events() -> list[dict]:
    runs = _runs()
    assert runs, "RunLog が無い"
    return [json.loads(line) for line in (runs[-1] / "events.jsonl").read_text(encoding="utf-8").splitlines()]


class TestInstallFromPack:
    """依存パック（利用者が選んだフォルダ）から、ダウンロードせずにモデルを入れる。"""

    CONTENT = b"fake-qwen3-asr-model"

    @pytest.fixture
    def fake_model(self, tmp_path, monkeypatch):
        """Haas-ja の宣言を、小さな中身・正しい SHA256 のものへ差し替える。置き場は tmp。"""
        model = dataclasses.replace(
            MODELS[KEY], file="encoder.onnx", size=len(self.CONTENT), sha256=hashlib.sha256(self.CONTENT).hexdigest()
        )
        monkeypatch.setattr(shepherd_setup_mod, "resolve_model_keys", lambda: [KEY])
        monkeypatch.setitem(MODELS, KEY, model)
        dest_dir = tmp_path / "models-dir"
        monkeypatch.setattr(shepherd_setup_mod, "model_dir", lambda: dest_dir)
        monkeypatch.setattr(shepherd_setup_mod, "_download_file", Mock(side_effect=AssertionError("通信した")))
        return model, dest_dir

    def _pack(self, tmp_path, content: bytes | None) -> Path:
        pack = tmp_path / "pack"
        (pack / "models").mkdir(parents=True)
        if content is not None:
            (pack / "models" / MODELS[KEY].file).write_bytes(content)
        return pack

    def _events(self, capsys) -> list[dict]:
        return [json.loads(line) for line in capsys.readouterr().out.splitlines()]

    def test_copies_without_network(self, tmp_path, fake_model, capsys):
        """#55 AC-1: 正しいモデルを置いたフォルダから、通信せずに置き場へ写る。 # [LOGIC][MUTATING]"""
        model, dest_dir = fake_model
        code = run_pack(json_output=True, pack=self._pack(tmp_path, self.CONTENT))
        assert code == 0
        assert (dest_dir / model.file).read_bytes() == self.CONTENT
        assert shepherd_setup_mod.model_asset("haas-ja-v1.5-int8", tmp_path / "pack").is_ready()
        names = [e["event"] for e in self._events(capsys)]
        assert names[0] == "stream_started" and names[-1] == "setup_completed"
        assert "asset_download_completed" in names

    def test_missing_file_fails_without_download(self, tmp_path, fake_model, capsys):
        """#55 AC-2: ファイルが無ければ理由つきで失敗し、ダウンロードしない。 # [LOGIC]"""
        code = run_pack(json_output=True, pack=self._pack(tmp_path, None))
        assert code == 1
        failed = [e for e in self._events(capsys) if e["event"] == "asset_download_failed"]
        assert failed and "ありません" in failed[0]["payload"]["error"]

    def test_digest_mismatch_leaves_nothing(self, tmp_path, fake_model, capsys):
        """#55 AC-3: SHA256 が合わなければ失敗し、置き場に .part も最終のファイルも残らない。 # [LOGIC]"""
        model, dest_dir = fake_model
        broken = bytes([self.CONTENT[0] ^ 1]) + self.CONTENT[1:]
        code = run_pack(json_output=True, pack=self._pack(tmp_path, broken))
        assert code == 1
        assert not (dest_dir / model.file).exists()
        assert not (dest_dir / (model.file + ".part")).exists()
        failed = [e for e in self._events(capsys) if e["event"] == "asset_download_failed"]
        assert "SHA256" in failed[0]["payload"]["error"]

    def test_already_ready_does_not_copy(self, tmp_path, fake_model, capsys):
        """#55 AC-4: 準備済みなら写さずに成功で終わる（フォルダが空でも）。 # [LOGIC]"""
        model, dest_dir = fake_model
        dest_dir.mkdir(parents=True)
        (dest_dir / model.file).write_bytes(self.CONTENT)
        code = run_pack(json_output=True, pack=self._pack(tmp_path, None))
        assert code == 0
        assert "asset_download_started" not in [e["event"] for e in self._events(capsys)]

    def test_runlog_records_pack_and_outcome(self, tmp_path, fake_model, capsys):
        """#55 AC-9: どのフォルダの、どのファイルを、照合の結果どうなったかを RunLog に残す。 # [LOGIC]"""
        pack = self._pack(tmp_path, b"x")
        run_pack(json_output=True, pack=pack)
        events = _runlog_events()
        started = next(e for e in events if e["event"] == "setup_pack_started")
        assert started["payload"]["pack"] == str(pack.resolve()) or started["payload"]["pack"] == str(pack)
        assert started["payload"]["files"][0]["exists"] is True
        failed = next(e for e in events if e["event"] == "setup_pack_asset_download_failed")
        assert "サイズ" in failed["payload"]["error"]

    def test_pack_installs_into_doggies_models(self, tmp_path, monkeypatch):
        """#68 AC-4: 旧の置き場が無いとき、依存パックからは ``~/.doggies/models`` に写る。 # [LOGIC][MUTATING]"""
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        model = dataclasses.replace(
            MODELS[KEY], file="encoder.onnx", size=len(self.CONTENT), sha256=hashlib.sha256(self.CONTENT).hexdigest()
        )
        monkeypatch.setitem(MODELS, KEY, model)
        monkeypatch.setattr(shepherd_setup_mod, "resolve_model_keys", lambda: [KEY])
        monkeypatch.setattr(shepherd_setup_mod, "_download_file", Mock(side_effect=AssertionError("通信した")))
        pack = Path.home() / "pack"
        (pack / "models").mkdir(parents=True)
        (pack / "models" / model.file).write_bytes(self.CONTENT)

        assert run_pack(json_output=True, pack=pack) == 0

        assert (tmp_path / ".doggies" / "models" / model.file).read_bytes() == self.CONTENT
        assert not (tmp_path / ".local" / "share" / "whisper-cpp" / "models").exists()

    def test_unreadable_plugins_folder_is_recorded_and_fails(self, tmp_path, fake_model, capsys, monkeypatch):
        """#59: ``plugins/`` を読めなくても RunLog と完了を残し、モデルは入れて失敗で終わる。 # [LOGIC]"""
        model, dest_dir = fake_model

        def unreadable(_pack: Path):
            raise PermissionError(13, "Permission denied", str(_pack / "plugins"))

        monkeypatch.setattr(plugin_cmd, "pack_plugin_dirs", unreadable)
        code = run_pack(json_output=True, pack=self._pack(tmp_path, self.CONTENT))
        assert code == 1
        assert (dest_dir / model.file).read_bytes() == self.CONTENT
        completed = self._events(capsys)[-1]
        assert completed["event"] == "setup_completed"
        assert completed["payload"] == {"succeeded": [f"onnx:{KEY}"], "failed": ["plugins"]}
        events = _runlog_events()
        started = next(e for e in events if e["event"] == "setup_pack_started")["payload"]
        assert started["plugins"] == [] and "PermissionError" in started["plugins_error"]
        failed = next(e for e in events if e["event"] == "setup_pack_asset_download_failed")["payload"]
        assert failed["asset"] == "plugins" and "Permission denied" in failed["error"]
        summary = json.loads((_runs()[-1] / "summary.json").read_text(encoding="utf-8"))
        assert summary["failed_assets"] == ["plugins"]


class TestPluginAsset:
    """依存パックの plugin 1 つのアセット（:func:`pack_mod.plugin_asset`）が RunLog に残す物。"""

    @pytest.fixture(autouse=True)
    def home(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HOME", str(tmp_path / "home"))
        monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))

    def _installed(self, tmp_path: Path) -> tuple[Path, Path]:
        pack = tmp_path / "pack"
        src = write_plugin_v2(pack / "plugins")
        write_manifest(src, {**V2_MANIFEST, "version": "0.2.0"})
        plugin_cmd.install_from_pack(src, pack)
        return src, pack

    def test_unchanged_is_recorded_once_even_if_asked_twice(self, tmp_path):
        """``is_ready()`` を 2 回呼ばれても、``unchanged`` は 1 度だけ残す。 # [LOGIC]"""
        src, pack = self._installed(tmp_path)
        runlog = Mock()
        asset = pack_mod.plugin_asset(src, pack, runlog)

        assert asset.is_ready() and asset.is_ready()

        [call] = runlog.event_sync.call_args_list
        assert call.args == ("setup_pack_plugin_installed",) and call.kwargs["outcome"] == "unchanged"

    def test_ready_after_fetch_is_not_recorded_as_unchanged(self, tmp_path):
        """入れた後の ``is_ready()`` は、``installed`` の後に ``unchanged`` を重ねない。 # [LOGIC]"""
        pack = tmp_path / "pack"
        src = write_plugin_v2(pack / "plugins")
        runlog = Mock()
        asset = pack_mod.plugin_asset(src, pack, runlog)

        assert not asset.is_ready()
        asset.fetch()
        assert asset.is_ready()

        assert [c.kwargs["outcome"] for c in runlog.event_sync.call_args_list] == ["installed"]
