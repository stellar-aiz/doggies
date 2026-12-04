"""Tests for `doggies tool exec --python` (Issue #1148).

husky スキルの分析・描画スクリプトの唯一の実行経路。`python script.py` 互換の
意味論（argv / 隣接 import / 終了コード）を検証する。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

from doggies.cli import cli
from doggies.commands.tool.exec_python import run_exec_python


@pytest.fixture(autouse=True)
def _isolate_interpreter_state(monkeypatch):
    """run_exec_python は sys.argv / sys.path / 環境変数を差し替えるので毎テスト復元する。"""
    monkeypatch.setattr(sys, "argv", list(sys.argv))
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.delenv("MPLBACKEND", raising=False)
    # 入口が os.environ へ直接入れるので、setenv で元の状態（未設定なら「無い」）を記録させてから外す。
    monkeypatch.setenv("SSL_CERT_FILE", "")
    monkeypatch.delenv("SSL_CERT_FILE")


class TestRunExecPython:
    def test_runs_script_with_python_argv_semantics(self, tmp_path: Path):
        out = tmp_path / "argv.json"
        script = tmp_path / "dump_argv.py"
        script.write_text(
            f"import json, sys, pathlib\npathlib.Path({str(out)!r}).write_text(json.dumps(sys.argv))\n",
            encoding="utf-8",
        )
        rc = run_exec_python(None, (str(script), "--flag", "value"))
        assert rc == 0
        assert json.loads(out.read_text()) == [str(script), "--flag", "value"]

    def test_sibling_module_import_like_bare_python(self, tmp_path: Path):
        """fill.py が隣接モジュールを import する（`python script.py` と同じ path 意味論）。"""
        (tmp_path / "helper.py").write_text("VALUE = 42\n", encoding="utf-8")
        out = tmp_path / "out.txt"
        script = tmp_path / "main.py"
        script.write_text(
            f"import pathlib\nimport helper\npathlib.Path({str(out)!r}).write_text(str(helper.VALUE))\n",
            encoding="utf-8",
        )
        assert run_exec_python(None, (str(script),)) == 0
        assert out.read_text() == "42"

    def test_module_mode_runs_like_python_dash_m(self, tmp_path: Path, monkeypatch):
        """`-m markitdown` 相当。モジュールが __main__ として argv を受け取る。"""
        out = tmp_path / "argv.json"
        (tmp_path / "mymod.py").write_text(
            f"import json, sys, pathlib\npathlib.Path({str(out)!r}).write_text(json.dumps(sys.argv[1:]))\n",
            encoding="utf-8",
        )
        monkeypatch.syspath_prepend(str(tmp_path))
        rc = run_exec_python("mymod", ("--input", "x.pptx"))
        assert rc == 0
        assert json.loads(out.read_text()) == ["--input", "x.pptx"]

    def test_defaults_matplotlib_to_headless_agg(self, tmp_path: Path):
        script = tmp_path / "noop.py"
        script.write_text("pass\n", encoding="utf-8")
        run_exec_python(None, (str(script),))
        assert os.environ["MPLBACKEND"] == "Agg"

    def test_respects_explicit_mplbackend(self, tmp_path: Path, monkeypatch):
        monkeypatch.setenv("MPLBACKEND", "svg")
        script = tmp_path / "noop.py"
        script.write_text("pass\n", encoding="utf-8")
        run_exec_python(None, (str(script),))
        assert os.environ["MPLBACKEND"] == "svg"

    def test_script_exit_code_propagates(self, tmp_path: Path):
        script = tmp_path / "fail.py"
        script.write_text("import sys; sys.exit(3)\n", encoding="utf-8")
        with pytest.raises(SystemExit) as exc:
            run_exec_python(None, (str(script),))
        assert exc.value.code == 3

    def test_missing_script_is_usage_error(self, tmp_path: Path, capsys):
        assert run_exec_python(None, (str(tmp_path / "nope.py"),)) == 2
        assert "script not found" in capsys.readouterr().err

    def test_no_args_is_usage_error(self, capsys):
        assert run_exec_python(None, ()) == 2
        assert "usage:" in capsys.readouterr().err


class TestCaBundle:
    """frozen の同梱 Python は既定の証明書の置き場を持たないので、入口で certifi を指す（#2602）。

    判定の表（host / certifi / none / runtime）は ``tests/services/test_ca_bundle.py``。ここは入口の配線だけを見る。
    """

    def test_script_sees_the_bundled_certifi(self, tmp_path: Path, monkeypatch):
        """[LOGIC] AC-1: frozen で host が未設定なら、スクリプトから certifi の cacert.pem が見える。"""
        import certifi

        monkeypatch.setattr(sys, "frozen", True, raising=False)
        out = tmp_path / "seen.json"
        script = tmp_path / "probe.py"
        script.write_text(
            "import json, os, pathlib\n"
            f"pathlib.Path({str(out)!r}).write_text(json.dumps(os.environ.get('SSL_CERT_FILE')))\n",
            encoding="utf-8",
        )
        run_exec_python(None, (str(script),))
        assert json.loads(out.read_text()) == certifi.where()

    def test_module_path_gets_it_too(self, monkeypatch):
        """``-m`` の経路（husky の pdftoppm）も同じ入口を通る。"""
        import certifi

        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr("runpy.run_module", lambda *a, **k: None)
        run_exec_python("some.module", ())
        assert os.environ["SSL_CERT_FILE"] == certifi.where()


class TestCliWiring:
    def test_tool_exec_requires_python_flag(self):
        result = CliRunner().invoke(cli, ["tool", "exec", "whatever.py"])
        assert result.exit_code != 0

    def test_tool_exec_passes_script_options_through(self, tmp_path: Path):
        """`--python` 以降のスクリプト向けオプションを click が横取りしない。"""
        out = tmp_path / "argv.json"
        script = tmp_path / "dump_argv.py"
        script.write_text(
            f"import json, sys, pathlib\npathlib.Path({str(out)!r}).write_text(json.dumps(sys.argv))\n",
            encoding="utf-8",
        )
        result = CliRunner().invoke(cli, ["tool", "exec", "--python", str(script), "--template", "t.pptx", "-m", "x"])
        assert result.exit_code == 0, result.output
        assert json.loads(out.read_text()) == [str(script), "--template", "t.pptx", "-m", "x"]
