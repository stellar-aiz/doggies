"""Tests for `doggies deps ensure` (Issue #2434).

実ダウンロードはしない。``shepherd setup`` のアセット宣言を fake に差し替え、呼び方
（絞り込み・終了コード・JSONL）だけを検証する。husky の取得物は #2946 で無くなった。
"""

from __future__ import annotations

import io
import json
import sys
from unittest.mock import Mock

from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.deps import ensure as ensure_mod
from doggies.commands.shepherd import setup as shepherd_setup


def _shepherd_asset(name: str, *, ready: bool = True) -> shepherd_setup.Asset:
    return shepherd_setup.Asset(name=name, is_ready=lambda: ready, fetch=Mock())


SHEPHERD_ASSETS = ("ggml:kotoba-v2", "onnx:haas-ja-v1.5-int8", "whisper.cpp:bin", "chromium")


class TestIsSttModel:
    def test_selects_only_stt_models(self):
        assert [name for name in SHEPHERD_ASSETS if shepherd_setup.is_stt_model_asset(name)] == [
            "ggml:kotoba-v2",
            "onnx:haas-ja-v1.5-int8",
        ]


class TestRunEnsureDispatch:
    def test_stt_models_runs_shepherd_with_filter(self, monkeypatch):
        shepherd_run = Mock(return_value=0)
        monkeypatch.setattr(shepherd_setup, "run_setup", shepherd_run)

        assert ensure_mod.run_ensure(stt_models=True) == 0

        shepherd_run.assert_called_once_with(json_output=False, only=shepherd_setup.is_stt_model_asset)

    def test_all_runs_only_shepherd_and_passes_its_exit_code(self, monkeypatch):
        """#2946 AC-6: husky の取得物は無いので、shepherd だけを扱って終わる。"""
        shepherd_run = Mock(return_value=1)
        monkeypatch.setattr(shepherd_setup, "run_setup", shepherd_run)

        assert ensure_mod.run_ensure(json_output=True) == 1
        shepherd_run.assert_called_once_with(json_output=True)

    def test_pack_runs_deps_pack_from_the_folder(self, monkeypatch, tmp_path):
        """#55 / #59: ``--pack`` は ``commands/deps/pack.run_pack`` にフォルダを渡す。 # [LOGIC]"""
        from doggies.commands.deps import pack as pack_mod

        run = Mock(return_value=0)
        monkeypatch.setattr(pack_mod, "run_pack", run)

        assert ensure_mod.run_ensure(pack=tmp_path, json_output=True) == 0
        run.assert_called_once_with(tmp_path, json_output=True)

    def test_cli_passes_pack(self, monkeypatch, tmp_path):
        """#55: ``doggies deps ensure --pack <フォルダ> --json`` が run_ensure に届く。 # [LOGIC]"""
        from click.testing import CliRunner

        run = Mock(return_value=0)
        monkeypatch.setattr(ensure_mod, "run_ensure", run)
        result = CliRunner().invoke(cli, ["deps", "ensure", "--pack", str(tmp_path), "--json"])
        assert result.exit_code == 0, result.output
        run.assert_called_once_with(pack=tmp_path, json_output=True)


class TestShepherdOnlyFilter:
    def test_only_limits_assets_and_none_keeps_all(self, monkeypatch):
        out = io.StringIO()
        monkeypatch.setattr(sys, "stdout", out)
        monkeypatch.setattr(shepherd_setup, "_build_assets", lambda: [_shepherd_asset(n) for n in SHEPHERD_ASSETS])

        assert shepherd_setup.run_setup(json_output=True, only=shepherd_setup.is_stt_model_asset) == 0
        queued = [
            rec["payload"]["asset"]
            for rec in map(json.loads, out.getvalue().splitlines())
            if rec["event"] == "asset_queued"
        ]
        assert queued == ["ggml:kotoba-v2", "onnx:haas-ja-v1.5-int8"]

        out.seek(0)
        out.truncate()
        assert shepherd_setup.run_setup(json_output=True) == 0
        queued = [
            rec["payload"]["asset"]
            for rec in map(json.loads, out.getvalue().splitlines())
            if rec["event"] == "asset_queued"
        ]
        assert queued == list(SHEPHERD_ASSETS)


class TestJsonStream:
    def test_only_the_shepherd_stream_is_emitted(self, monkeypatch):
        out = io.StringIO()
        monkeypatch.setattr(sys, "stdout", out)
        monkeypatch.setattr(shepherd_setup, "_build_assets", lambda: [_shepherd_asset("ggml:kotoba-v2")])

        assert ensure_mod.run_ensure(json_output=True) == 0

        records = [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]
        assert [(r["event"], r["payload"].get("asset")) for r in records] == [
            ("stream_started", None),
            ("asset_queued", "ggml:kotoba-v2"),
            ("setup_completed", None),
        ]


class TestCli:
    def test_deps_help_lists_ensure(self):
        result = CliRunner().invoke(cli, ["deps", "--help"])
        assert result.exit_code == 0
        for name in ("ensure", "sbom", "notices"):
            assert name in result.output

    def test_cli_passes_flags(self, monkeypatch):
        run = Mock(return_value=0)
        monkeypatch.setattr(ensure_mod, "run_ensure", run)

        result = CliRunner().invoke(cli, ["deps", "ensure", "--stt-models", "--json"])

        assert result.exit_code == 0
        run.assert_called_once_with(stt_models=True, json_output=True)

    def test_husky_setup_is_gone(self):
        """#2946 AC-6: ``doggies husky setup`` と ``render-icons`` は存在しない。"""
        result = CliRunner().invoke(cli, ["husky", "--help"])
        assert result.exit_code == 0
        assert " setup " not in result.output and "render-icons" not in result.output
        assert CliRunner().invoke(cli, ["husky", "setup"]).exit_code == 2

    def test_old_top_level_command_is_gone(self):
        result = CliRunner().invoke(cli, ["ensure" + "-models"])
        assert result.exit_code == 2
        assert "No such command" in result.output


class TestEnsureOneModel:
    """#2993: desktop が設定を書く前に、選んだモデル 1 本だけを取得する。"""

    def test_model_fetches_only_that_ggml_regardless_of_settings(self, monkeypatch):
        out = io.StringIO()
        monkeypatch.setattr(sys, "stdout", out)
        fetched: list[str] = []
        monkeypatch.setattr(shepherd_setup, "_download_file", lambda url, path, sha256=None: fetched.append(path.name))
        monkeypatch.setattr(shepherd_setup, "_build_assets", Mock(side_effect=AssertionError("設定から組み立てない")))

        assert ensure_mod.run_ensure(model="medium-q5_0", json_output=True) == 0

        assert fetched == ["ggml-medium-q5_0.bin"]
        completed = [json.loads(line) for line in out.getvalue().splitlines()][-1]
        assert completed["event"] == "setup_completed"
        assert completed["payload"]["succeeded"] == ["ggml:medium-q5_0"]

    def test_cli_rejects_unknown_model_and_passes_known(self, monkeypatch):
        run = Mock(return_value=0)
        monkeypatch.setattr(ensure_mod, "run_ensure", run)
        assert CliRunner().invoke(cli, ["deps", "ensure", "--model", "tiny"]).exit_code != 0
        result = CliRunner().invoke(cli, ["deps", "ensure", "--model", "medium-q5_0", "--json"])
        assert result.exit_code == 0
        run.assert_called_once_with(model="medium-q5_0", json_output=True)
