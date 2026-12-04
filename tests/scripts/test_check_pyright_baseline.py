"""Tests for the tests/ pyright ベースライン照合スクリプト（scripts/check_pyright_baseline.py, #1666）。

pyright 自体は呼ばない（実プロセス起動を要し、tests/ の実件数に依存して壊れやすい）。
``count_errors_by_file`` と ``diff_baseline`` — このスクリプトの判定ロジックそのもの — を
合成データで隔離検証する。
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_pyright_baseline.py"

# scripts/ は package ではないので spec 経由で load する。
_spec = importlib.util.spec_from_file_location("check_pyright_baseline", _SCRIPT)
assert _spec is not None and _spec.loader is not None
check_pyright_baseline = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_pyright_baseline)


class TestCountErrorsByFile:
    def test_counts_only_errors_grouped_by_relative_path(self) -> None:
        repo_root = check_pyright_baseline.REPO_ROOT
        report = {
            "generalDiagnostics": [
                {"file": str(repo_root / "tests" / "a.py"), "severity": "error"},
                {"file": str(repo_root / "tests" / "a.py"), "severity": "error"},
                {"file": str(repo_root / "tests" / "b.py"), "severity": "error"},
                # warning は無視する（tests/pyright_baseline.json は error のみを数える契約）。
                {"file": str(repo_root / "tests" / "b.py"), "severity": "warning"},
            ]
        }

        counts = check_pyright_baseline.count_errors_by_file(report)

        assert counts == {"tests/a.py": 2, "tests/b.py": 1}

    def test_empty_diagnostics_yields_empty_counter(self) -> None:
        assert check_pyright_baseline.count_errors_by_file({"generalDiagnostics": []}) == {}


class TestDiffBaseline:
    def test_no_drift_when_counts_match(self) -> None:
        baseline = {"tests/a.py": 3, "tests/b.py": 1}
        actual = {"tests/a.py": 3, "tests/b.py": 1}

        assert check_pyright_baseline.diff_baseline(baseline, actual) == []

    def test_new_file_with_errors_is_flagged(self) -> None:
        """#1666 AC-4: ベースライン未登録ファイルにエラーが出たら drift として検出する。"""
        problems = check_pyright_baseline.diff_baseline(baseline={}, actual={"tests/new.py": 1})

        assert len(problems) == 1
        assert "NEW" in problems[0]
        assert "tests/new.py" in problems[0]

    def test_increase_on_existing_file_is_flagged(self) -> None:
        """#1666 AC-4: 既存ベースライン対象ファイルの件数が増えたら drift として検出する。"""
        problems = check_pyright_baseline.diff_baseline(baseline={"tests/a.py": 2}, actual={"tests/a.py": 3})

        assert len(problems) == 1
        assert "UP" in problems[0]
        assert "2 -> 3" in problems[0]

    def test_decrease_on_existing_file_is_flagged_as_stale(self) -> None:
        """#1666 AC-5: 直って件数が減ったのにベースラインが古いままでも drift として検出する。"""
        problems = check_pyright_baseline.diff_baseline(baseline={"tests/a.py": 5}, actual={"tests/a.py": 2})

        assert len(problems) == 1
        assert "DOWN" in problems[0]
        assert "5 -> 2" in problems[0]

    def test_file_fixed_to_zero_is_flagged_until_removed_from_baseline(self) -> None:
        problems = check_pyright_baseline.diff_baseline(baseline={"tests/a.py": 5}, actual={})

        assert len(problems) == 1
        assert "DOWN" in problems[0]
        assert "5 -> 0" in problems[0]

    def test_clean_new_file_not_in_baseline_is_not_flagged(self) -> None:
        """新規ファイルが 0 errors のままなら drift ではない（新規分は 0 件が既定で要求される）。"""
        problems = check_pyright_baseline.diff_baseline(baseline={"tests/a.py": 2}, actual={"tests/a.py": 2})

        assert problems == []
