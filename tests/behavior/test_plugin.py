"""behavior/plugin/hooks.py: 実際の pytest を別プロセスで流し、hook の振る舞いを確かめる（#3449）。

一時フォルダに、hook を載せた conftest と偽の試験を置いて流す。実行環境の記録は差し替え、実機の設定や
文字起こしの手段を読まない。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]

_CONFTEST = """
import behavior.plugin.report as report

report.environment = lambda: {"platform": "test", "machine": "test", "settings": {"values": {}}}

from behavior.plugin.hooks import *  # noqa: F403
"""

_CASES = """
import json

import pytest

from behavior.plugin.status import Unmeasurable


def test_ok(detail):
    detail["metrics"] = {"cer": 0.1}


def test_sees_earlier(work_dir):  # 前の scenario の後に result.json が書き直されていること
    result_dir = next(p for p in work_dir.parents if (p / "result.json").is_file())
    data = json.loads((result_dir / "result.json").read_text(encoding="utf-8"))
    assert "test_cases.py::test_ok" in data["scenarios"], "前の scenario が result.json に書かれていない"


def test_assert():
    assert False, "不合格"


def test_raise():
    raise RuntimeError("壊れた")


def test_timeout():
    raise TimeoutError("制限時間を超えた")


def test_skip():
    pytest.skip("前提が足りない")


def test_unmeasurable():
    raise Unmeasurable("判定できない")
"""


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "pytest.ini").write_text("[pytest]\naddopts = -p no:cacheprovider\n", encoding="utf-8")
    (root / "conftest.py").write_text(_CONFTEST, encoding="utf-8")
    (root / "test_cases.py").write_text(_CASES, encoding="utf-8")
    return root


def _run(project: Path, *args: str) -> tuple[int, list[dict], str]:
    out = project.parent / "out"
    env = {**os.environ, "PYTHONPATH": str(REPO), "PYTHONUTF8": "1"}  # 子の出力を端末の文字コードにしない
    proc = subprocess.run(  # noqa: S603
        [sys.executable, "-m", "pytest", "-c", str(project / "pytest.ini"), str(project), "--behavior-out", str(out)]
        + list(args),
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=project,
        timeout=120,
        check=False,
    )
    results = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(out.glob("*/result.json"))]
    return proc.returncode, results, proc.stdout + proc.stderr


def _statuses(result: dict) -> dict[str, str]:
    return {nodeid.split("::")[-1]: entry["status"] for nodeid, entry in result["scenarios"].items()}


def test_all_states_and_keeps_going_after_errors(project):
    code, results, output = _run(project, "-n0")
    assert code == 1, output
    (result,) = results
    assert _statuses(result) == {
        "test_ok": "pass",
        "test_sees_earlier": "pass",
        "test_assert": "fail",
        "test_raise": "error",
        "test_timeout": "error",
        "test_skip": "not_run",
        "test_unmeasurable": "unmeasurable",
    }
    scenarios = {nodeid.split("::")[-1]: entry for nodeid, entry in result["scenarios"].items()}
    assert scenarios["test_skip"]["reason"] == "前提が足りない"
    assert scenarios["test_timeout"]["reason"] == "TimeoutError: 制限時間を超えた"
    assert "RuntimeError" in scenarios["test_raise"]["traceback"]
    assert scenarios["test_ok"]["detail"] == {"metrics": {"cer": 0.1}}
    assert result["exit_code"] == 1
    assert result["finished_at"]
    assert result["environment"]["platform"] == "test"
    assert "behavior" in output


@pytest.mark.parametrize(
    ("keyword", "code"),
    [
        ("ok", 0),
        ("ok or skip", 2),
        ("unmeasurable", 2),
        ("no_such_case", 2),
    ],
)
def test_exit_code_follows_scenario_states(project, keyword, code):
    got, results, output = _run(project, "-n0", "-k", keyword)
    assert got == code, output
    assert results[0]["exit_code"] == code


def test_compares_with_previous_run_of_same_suite(project):
    _run(project, "-n0", "-k", "ok")
    _, results, _ = _run(project, "-n0", "-k", "ok")
    first, second = results
    assert first["compared_with_previous"] is None
    compared = second["compared_with_previous"]
    assert compared["previous_result_dir"] == first["result_dir"]
    assert compared["metrics"] == {"test_cases.py::test_ok": {"cer": {"previous": 0.1, "now": 0.1, "change": 0.0}}}


def test_collect_only_leaves_no_result_and_keeps_exit_code(project):
    code, results, output = _run(project, "-n0", "--collect-only", "-q")
    assert code == 0, output
    assert results == []


def test_refuses_parallel_run(project):
    code, results, output = _run(project, "-n", "2")
    assert code == pytest.ExitCode.USAGE_ERROR, output
    assert "-n0" in output
    assert results == []


def test_collection_error_leaves_partial_result(project):
    (project / "test_broken.py").write_text('raise ImportError("壊れた")\n', encoding="utf-8")
    code, results, output = _run(project, "-n0")
    assert code == pytest.ExitCode.INTERRUPTED, output
    (result,) = results
    assert result["finished_at"] is None
    assert result["exit_code"] is None
    assert result["pytest_exitstatus"] == pytest.ExitCode.INTERRUPTED
    assert "途中で止まった" in output
