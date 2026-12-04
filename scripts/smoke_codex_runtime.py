"""同梱 Codex CLI を frozen sidecar から解決・起動できるかを確かめる smoke（#3637）。

``doggies tool exec --python scripts/smoke_codex_runtime.py`` で、配布物の同梱インタプリタ上で動かす。
SDK（``openai_codex``）と同じ入口 ``codex_cli_bin.bundled_codex_path()`` / ``bundled_path_dir()`` を通し、

- 解決したパスがすべて配布物（``sys._MEIPASS``）の中にある（開発 venv やホストの codex に逃げない）
- ``codex-package.json`` が指す実行物・付随資源が元の配置で揃い、実行できる
- 解決した CLI の ``--version`` が終了コード 0 で、版が ``codex-package.json`` の版と一致する

を検査する。資格情報は読まず、API も呼ばない。``--version`` の子には最小の env（同梱の
``codex-path`` だけの PATH と一時 HOME）しか渡さない。失敗は欠落したファイル名を添えて非ゼロで終わる。
CI と release の両方から ``scripts/smoke-codex-runtime.sh`` 経由で呼ぶ。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

METADATA_FILENAME = "codex-package.json"
_VERSION_LINE = re.compile(r"^codex-cli (\S+)$")

RunVersion = Callable[[Path, dict[str, str]], subprocess.CompletedProcess[str]]


class SmokeFailure(Exception):
    """同梱 Codex CLI の検査に落ちた（メッセージに欠落・逸脱したパスを含める）。"""


def _inside(path: Path, root: Path, label: str) -> Path:
    resolved = path.resolve()
    if not resolved.is_relative_to(root):
        raise SmokeFailure(f"{label} が配布物の外を指している: {resolved}（配布物: {root}）")
    return resolved


def _require_file(path: Path, label: str) -> None:
    if not path.is_file():
        raise SmokeFailure(f"{label} が無い: {path}")
    if os.name != "nt" and not os.access(path, os.X_OK):
        raise SmokeFailure(f"{label} に実行権限が無い: {path}")


def _require_dir(path: Path, label: str) -> list[Path]:
    if not path.is_dir():
        raise SmokeFailure(f"{label} が無い: {path}")
    files = sorted(p for p in path.rglob("*") if p.is_file())
    if not files:
        raise SmokeFailure(f"{label} が空: {path}")
    return files


def parse_cli_version(stdout: str) -> str:
    """``codex --version`` の出力（``codex-cli <版>`` の 1 行）から版を取り出す。"""
    lines = [line.strip() for line in stdout.strip().splitlines() if line.strip()]
    match = _VERSION_LINE.match(lines[-1]) if lines else None
    if match is None:
        raise SmokeFailure(f"codex --version の出力を解釈できない: {stdout!r}")
    return match.group(1)


def _run_version(codex: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run([str(codex), "--version"], env=env, capture_output=True, text=True, timeout=60, check=False)


def _minimal_env(path_dir: Path, home: Path) -> dict[str, str]:
    """ホストの PATH・資格情報を渡さない env。Windows のプロセス起動に要る SystemRoot だけは引き継ぐ。"""
    env = {"PATH": str(path_dir), "HOME": str(home), "USERPROFILE": str(home), "CODEX_HOME": str(home)}
    for name in ("SystemRoot", "SYSTEMROOT"):
        if name in os.environ:
            env[name] = os.environ[name]
    return env


def check_bundle(
    root: Path,
    package_dir: Path,
    codex_path: Path,
    path_dir: Path | None,
    *,
    run_version: RunVersion = _run_version,
) -> str:
    """解決結果を配布物 ``root`` と ``codex-package.json`` に照らして検査し、CLI の版を返す。"""
    root = root.resolve()
    package_dir = _inside(package_dir, root, "codex_cli_bin のパッケージ")
    metadata_path = package_dir / METADATA_FILENAME
    if not metadata_path.is_file():
        raise SmokeFailure(f"{METADATA_FILENAME} が無い: {metadata_path}")
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))

    codex_path = _inside(codex_path, root, "codex CLI")
    entry = _inside(package_dir / metadata["entrypoint"], root, "entrypoint")
    if entry != codex_path:
        raise SmokeFailure(f"解決した CLI が entrypoint と異なる: {codex_path} != {entry}")
    _require_file(entry, "codex CLI")
    for key in ("resourcesDir", "pathDir"):
        directory = _inside(package_dir / metadata[key], root, key)
        for file in _require_dir(directory, key):
            _require_file(file, f"{key} の実行物")
    if path_dir is None:
        raise SmokeFailure(f"bundled_path_dir() が codex-path を返さない: {package_dir / metadata['pathDir']}")
    path_dir = _inside(path_dir, root, "codex-path")

    with tempfile.TemporaryDirectory(prefix="doggies-codex-smoke-") as home:
        result = run_version(entry, _minimal_env(path_dir, Path(home)))
    if result.returncode != 0:
        raise SmokeFailure(f"codex --version が失敗した（exit {result.returncode}）: {result.stderr.strip()}")
    version = parse_cli_version(result.stdout)
    if version != metadata["version"]:
        raise SmokeFailure(f"CLI の版が codex-package.json と一致しない: {version} != {metadata['version']}")
    return version


def main() -> int:
    if not getattr(sys, "frozen", False):
        print("smoke_codex_runtime: frozen の doggies（tool exec --python）から実行する", file=sys.stderr)
        return 2
    root = Path(sys._MEIPASS)  # type: ignore[attr-defined]  # PyInstaller が frozen 時に設定する
    try:
        import codex_cli_bin

        _inside(Path(codex_cli_bin.__file__), root.resolve(), "codex_cli_bin モジュール")
        version = check_bundle(
            root,
            codex_cli_bin.bundled_package_dir(),
            codex_cli_bin.bundled_codex_path(),
            codex_cli_bin.bundled_path_dir(),
        )
    except (ImportError, FileNotFoundError, KeyError, ValueError, SmokeFailure) as error:
        print(f"smoke_codex_runtime: FAIL: {type(error).__name__}: {error}", file=sys.stderr)
        return 1
    print(f"smoke_codex_runtime: OK: bundled codex-cli {version}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
