"""``swift/`` 配下のネイティブバイナリ（``doggies-speech`` / ``doggies-systap``）が、
対応する Swift ソースより古い（stale）ままになっていないかを検知するユーティリティ。

Python 側の依存（``uv sync``）と違い、Swift バイナリは ``git pull`` でソースが更新されても
``make speech`` / ``make systap`` / ``make install`` を開発者が明示的に再実行しない限り
更新されない（#1265）。本モジュールはバイナリの mtime と、対応する Swift パッケージ
（``swift/<pkg>``。``Sources/`` に加えて ``Package.swift`` / ``Info.plist`` も含む）の最終コミット
日時を比較し、ソースの方が新しければ「再ビルドが必要」と判定する（#1751）。

判定は 4 状態で返す（:class:`BinaryFreshness`）。未ビルド・配布同梱物は「対象外」、git 履歴が
取れないときは「判定不能」で、どちらも「最新」とは区別する（doctor が空の結果を OK と読み替えない
ため）。``stale`` 以外では警告しない（false positive を出さない方を優先する）。
"""

from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from doggies.models.whisper import swift_systap_binary_path
from doggies.services import speech_analyzer

# __file__ = src/doggies/services/swift_binaries.py → parents[3] = repo root
_REPO_ROOT = Path(__file__).resolve().parents[3]


FreshnessState = Literal["fresh", "stale", "unknown", "not_applicable"]

SWIFT_BINARY_NAMES = ("doggies-speech", "doggies-systap")


@dataclass(frozen=True)
class BinaryFreshness:
    """Swift バイナリ 1 件の鮮度。``reason`` は ``unknown`` / ``not_applicable`` の理由。"""

    name: str
    state: FreshnessState
    rebuild_cmd: str
    binary_path: Path | None
    binary_mtime: float | None = None
    source_commit_ts: float | None = None
    reason: str | None = None


@dataclass(frozen=True)
class StaleBinary:
    """ソースより古いことが判明したバイナリ 1 件分の情報。"""

    name: str
    rebuild_cmd: str
    binary_mtime: float
    source_commit_ts: float


def _source_commit_ts(source_dir: Path) -> float | None:
    """``source_dir`` 配下の最終コミット時刻（unix time）を返す。

    git 情報が取れない場合（ディレクトリ不在・git 未初期化・非 editable install 等）は
    ``None`` を返す（呼び出し側はこれを「判定不能→スキップ」として扱う）。
    """
    if not source_dir.is_dir():
        return None
    try:
        result = subprocess.run(
            ["git", "log", "-1", "--format=%ct", "--", str(source_dir)],
            cwd=_REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    output = result.stdout.strip()
    if not output:
        return None
    try:
        return float(output)
    except ValueError:
        return None


def _candidates() -> dict[str, tuple[Path | None, Path, str]]:
    return {
        "doggies-speech": (speech_analyzer.find_binary(), _REPO_ROOT / "swift" / "doggies-speech", "make speech"),
        "doggies-systap": (swift_systap_binary_path(), _REPO_ROOT / "swift" / "doggies-systap", "make systap"),
    }


def swift_binary_freshness(names: tuple[str, ...] = SWIFT_BINARY_NAMES) -> list[BinaryFreshness]:
    """``names`` の Swift バイナリそれぞれの鮮度を返す（#1751）。

    比較対象はパッケージ全体（``.build/`` は git 管理外なので自然に外れる）。配布同梱物
    （``vendor/`` から解決された speech、frozen ビルド）は ``make`` で作り直せないので対象外にする。
    """
    candidates = _candidates()
    results: list[BinaryFreshness] = []
    for name in names:
        binary_path, package_dir, rebuild_cmd = candidates[name]
        results.append(_freshness(name, binary_path, package_dir, rebuild_cmd))
    return results


def _freshness(name: str, binary_path: Path | None, package_dir: Path, rebuild_cmd: str) -> BinaryFreshness:
    def result(state: FreshnessState, **kwargs: Any) -> BinaryFreshness:
        return BinaryFreshness(name=name, state=state, rebuild_cmd=rebuild_cmd, binary_path=binary_path, **kwargs)

    vendored = binary_path is not None and binary_path.is_relative_to(_REPO_ROOT / "vendor")
    if getattr(sys, "frozen", False) or vendored:
        return result("not_applicable", reason="配布同梱物")
    if binary_path is None or not binary_path.exists():
        return result("not_applicable", reason="未ビルド")
    binary_mtime = binary_path.stat().st_mtime
    source_ts = _source_commit_ts(package_dir)
    if source_ts is None:
        return result("unknown", reason="ソースの git 履歴を取れない", binary_mtime=binary_mtime)
    state: FreshnessState = "stale" if source_ts > binary_mtime else "fresh"
    return result(state, binary_mtime=binary_mtime, source_commit_ts=source_ts)


def find_stale_swift_binaries() -> list[StaleBinary]:
    """``doggies-speech`` / ``doggies-systap`` のうち、ソースより古いバイナリを列挙する。

    :func:`swift_binary_freshness` の ``stale`` だけを返す（``shepherd doctor`` の警告用）。
    未ビルド・判定不能は含めない。存在しないバイナリへの警告は既存の ``is_available()`` 系
    （graceful degradation）の領分。
    """
    return [
        StaleBinary(
            name=f.name,
            rebuild_cmd=f.rebuild_cmd,
            binary_mtime=f.binary_mtime or 0.0,
            source_commit_ts=f.source_commit_ts or 0.0,
        )
        for f in swift_binary_freshness()
        if f.state == "stale"
    ]
