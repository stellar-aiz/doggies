"""Tests for swift_binaries.py — swift ネイティブバイナリの陳腐化（stale）検知（#1265）。

比較ロジック（mtime vs source commit ts）に閉じたユニットテスト。``doctor`` への配線は
``tests/commands/test_shepherd_doctor.py`` の ``TestStaleSwiftBinaryWarning`` を参照。
"""

from __future__ import annotations

import os
from unittest.mock import MagicMock, patch

from doggies.services.swift_binaries import (
    StaleBinary,
    _source_commit_ts,
    find_stale_swift_binaries,
    swift_binary_freshness,
)

_MOD = "doggies.services.swift_binaries"


class TestSourceCommitTs:
    def test_returns_none_when_dir_missing(self, tmp_path):
        assert _source_commit_ts(tmp_path / "nope") is None

    def test_returns_timestamp_from_git_log(self, tmp_path):
        source_dir = tmp_path / "Sources"
        source_dir.mkdir()
        fake_result = MagicMock(returncode=0, stdout="1752000000\n")
        with patch(f"{_MOD}.subprocess.run", return_value=fake_result) as run:
            ts = _source_commit_ts(source_dir)
        assert ts == 1752000000.0
        run.assert_called_once()

    def test_returns_none_when_git_exits_nonzero(self, tmp_path):
        source_dir = tmp_path / "Sources"
        source_dir.mkdir()
        fake_result = MagicMock(returncode=128, stdout="")
        with patch(f"{_MOD}.subprocess.run", return_value=fake_result):
            assert _source_commit_ts(source_dir) is None

    def test_returns_none_when_output_empty(self, tmp_path):
        """git 履歴が無いディレクトリ（新規追加ファイルのみ等）は空文字を返しうる。"""
        source_dir = tmp_path / "Sources"
        source_dir.mkdir()
        fake_result = MagicMock(returncode=0, stdout="")
        with patch(f"{_MOD}.subprocess.run", return_value=fake_result):
            assert _source_commit_ts(source_dir) is None

    def test_returns_none_when_subprocess_unavailable(self, tmp_path):
        """git 未インストール等、subprocess 自体が失敗しても例外を外に漏らさない。"""
        source_dir = tmp_path / "Sources"
        source_dir.mkdir()
        with patch(f"{_MOD}.subprocess.run", side_effect=OSError("git not found")):
            assert _source_commit_ts(source_dir) is None


class TestFindStaleSwiftBinaries:
    def test_empty_when_neither_binary_built(self, tmp_path):
        missing = tmp_path / "not-built"
        with (
            patch(f"{_MOD}.speech_analyzer.find_binary", return_value=None),
            patch(f"{_MOD}.swift_systap_binary_path", return_value=missing),
        ):
            assert find_stale_swift_binaries() == []

    def test_speech_stale_when_source_newer_than_binary(self, tmp_path):
        binary = tmp_path / "doggies-speech"
        binary.write_text("fake")
        os.utime(binary, (1751000000, 1751000000))
        missing_systap = tmp_path / "no-systap"
        with (
            patch(f"{_MOD}.speech_analyzer.find_binary", return_value=binary),
            patch(f"{_MOD}.swift_systap_binary_path", return_value=missing_systap),
            patch(f"{_MOD}._source_commit_ts", return_value=1752000000.0),
        ):
            result = find_stale_swift_binaries()
        assert len(result) == 1
        assert result[0] == StaleBinary(
            name="doggies-speech",
            rebuild_cmd="make speech",
            binary_mtime=1751000000.0,
            source_commit_ts=1752000000.0,
        )

    def test_not_stale_when_binary_newer_than_source(self, tmp_path):
        """AC-2 相当: make install 直後（ビルド最新化後）は false positive が無い。"""
        binary = tmp_path / "doggies-speech"
        binary.write_text("fake")
        os.utime(binary, (1753000000, 1753000000))
        missing_systap = tmp_path / "no-systap"
        with (
            patch(f"{_MOD}.speech_analyzer.find_binary", return_value=binary),
            patch(f"{_MOD}.swift_systap_binary_path", return_value=missing_systap),
            patch(f"{_MOD}._source_commit_ts", return_value=1752000000.0),
        ):
            result = find_stale_swift_binaries()
        assert result == []

    def test_not_stale_when_binary_and_source_ts_equal(self, tmp_path):
        binary = tmp_path / "doggies-speech"
        binary.write_text("fake")
        os.utime(binary, (1752000000, 1752000000))
        missing_systap = tmp_path / "no-systap"
        with (
            patch(f"{_MOD}.speech_analyzer.find_binary", return_value=binary),
            patch(f"{_MOD}.swift_systap_binary_path", return_value=missing_systap),
            patch(f"{_MOD}._source_commit_ts", return_value=1752000000.0),
        ):
            result = find_stale_swift_binaries()
        assert result == []

    def test_missing_binary_is_not_reported_as_stale(self, tmp_path):
        """未ビルドは既存の graceful degradation の領分。stale とは区別し警告しない。"""
        missing_speech = tmp_path / "no-speech"
        missing_systap = tmp_path / "no-systap"
        with (
            patch(f"{_MOD}.speech_analyzer.find_binary", return_value=missing_speech),
            patch(f"{_MOD}.swift_systap_binary_path", return_value=missing_systap),
            patch(f"{_MOD}._source_commit_ts", return_value=9999999999.0),
        ):
            result = find_stale_swift_binaries()
        assert result == []

    def test_skips_when_source_commit_ts_unavailable(self, tmp_path):
        """git 情報が取れない（判定不能）場合は stale 扱いしない（false positive 回避）。"""
        binary = tmp_path / "doggies-speech"
        binary.write_text("fake")
        missing_systap = tmp_path / "no-systap"
        with (
            patch(f"{_MOD}.speech_analyzer.find_binary", return_value=binary),
            patch(f"{_MOD}.swift_systap_binary_path", return_value=missing_systap),
            patch(f"{_MOD}._source_commit_ts", return_value=None),
        ):
            result = find_stale_swift_binaries()
        assert result == []

    def test_both_binaries_stale(self, tmp_path):
        speech_bin = tmp_path / "doggies-speech"
        speech_bin.write_text("fake")
        os.utime(speech_bin, (1751000000, 1751000000))
        systap_bin = tmp_path / "doggies-systap"
        systap_bin.write_text("fake")
        os.utime(systap_bin, (1751000000, 1751000000))
        with (
            patch(f"{_MOD}.speech_analyzer.find_binary", return_value=speech_bin),
            patch(f"{_MOD}.swift_systap_binary_path", return_value=systap_bin),
            patch(f"{_MOD}._source_commit_ts", return_value=1752000000.0),
        ):
            result = find_stale_swift_binaries()
        names = {r.name for r in result}
        assert names == {"doggies-speech", "doggies-systap"}


class TestSwiftBinaryFreshness:
    """4 状態の鮮度判定（#1751）。"""

    @staticmethod
    def _git(repo, *args, when):
        import subprocess

        env = {
            **os.environ,
            "GIT_AUTHOR_DATE": f"@{when} +0000",
            "GIT_COMMITTER_DATE": f"@{when} +0000",
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.com",
        }
        subprocess.run(["git", *args], cwd=repo, env=env, check=True, capture_output=True)

    def test_package_swift_only_commit_makes_binary_stale(self, tmp_path):
        """AC-3: ``Sources/`` を触らず ``Package.swift`` だけ変えた commit でも要再ビルドになる。 # [LOGIC]"""
        package = tmp_path / "swift" / "doggies-systap"
        (package / "Sources").mkdir(parents=True)
        (package / "Sources" / "main.swift").write_text("print(1)\n")
        (package / "Package.swift").write_text("// v1\n")
        self._git(tmp_path, "init", "-q", when=1751000000)
        self._git(tmp_path, "add", ".", when=1751000000)
        self._git(tmp_path, "commit", "-qm", "init", when=1751000000)
        binary = tmp_path / "doggies-systap"
        binary.write_text("fake")
        os.utime(binary, (1752000000, 1752000000))
        (package / "Package.swift").write_text("// v2\n")
        self._git(tmp_path, "commit", "-qam", "package only", when=1753000000)
        with (
            patch(f"{_MOD}._REPO_ROOT", tmp_path),
            patch(f"{_MOD}.speech_analyzer.find_binary", return_value=None),
            patch(f"{_MOD}.swift_systap_binary_path", return_value=binary),
        ):
            (result,) = swift_binary_freshness(("doggies-systap",))
        assert result.state == "stale"
        assert result.source_commit_ts == 1753000000.0
        assert result.rebuild_cmd == "make systap"

    def test_unknown_when_git_history_unavailable(self, tmp_path):
        """AC-4: git 履歴が取れないときは「最新」ではなく判定不能。 # [LOGIC]"""
        binary = tmp_path / "doggies-systap"
        binary.write_text("fake")
        with (
            patch(f"{_MOD}.swift_systap_binary_path", return_value=binary),
            patch(f"{_MOD}._source_commit_ts", return_value=None),
        ):
            (result,) = swift_binary_freshness(("doggies-systap",))
        assert result.state == "unknown"
        assert result.reason

    def test_not_applicable_when_not_built(self, tmp_path):
        """AC-4: 未ビルドは対象外（理由つき）。 # [LOGIC]"""
        with patch(f"{_MOD}.swift_systap_binary_path", return_value=tmp_path / "missing"):
            (result,) = swift_binary_freshness(("doggies-systap",))
        assert (result.state, result.reason) == ("not_applicable", "未ビルド")

    def test_vendored_speech_is_not_applicable(self, tmp_path):
        """AC-4: 配布同梱物（vendor/）から解決された speech は ``make speech`` の対象外。 # [LOGIC]"""
        vendored = tmp_path / "vendor" / "doggies-speech"
        vendored.parent.mkdir()
        vendored.write_text("fake")
        os.utime(vendored, (1751000000, 1751000000))
        with (
            patch(f"{_MOD}._REPO_ROOT", tmp_path),
            patch(f"{_MOD}.speech_analyzer.find_binary", return_value=vendored),
            patch(f"{_MOD}._source_commit_ts", return_value=1752000000.0),
        ):
            (result,) = swift_binary_freshness(("doggies-speech",))
        assert (result.state, result.reason) == ("not_applicable", "配布同梱物")
