"""開発・CI・ビルドの依存条件を記録する（#2470）。秘密や環境変数は出さない。

照合の対象は「この経路が lock から入れた集合」だけ:

- venv（``uv sync --locked``）は exact sync なので、入っている distribution はすべて lock 由来。lock と突き合わせる
- system Python / ``uv tool`` 環境は ``uv export --locked`` の requirements から入れるので、その file を
  ``--requirements`` で渡し、そこに載る名前だけを突き合わせる。runner の system Python に元から入っている
  distribution（例: Windows の ``filelock``）は lock に同名があっても対象外（この経路が入れた物ではない）
- 同名の distribution が複数の site-packages にあるときは ``sys.path`` の先頭側（実際に import される物）を見る

ビルド後は既存 SBOM の Python distribution と同じ実環境を照合できる。独立ツールは照合対象外。
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path


def normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def sbom_versions(path: Path) -> dict[str, set[str]]:
    declared: dict[str, set[str]] = {}
    for component in json.loads(path.read_text(encoding="utf-8"))["components"]:  # Windows の cp932 で読まない（#1935）
        if component.get("purl", "").startswith("pkg:pypi/"):
            declared.setdefault(normalize(component["name"]), set()).add(component["version"])
    return declared


def requirement_versions(path: Path) -> dict[str, set[str]]:
    """``uv export`` の requirements（``name==version[ ; marker]``）から名前 → 版。marker 付きの行も載せる
    （この OS で入っていなければ installed に無く、照合に出てこない）。"""
    pinned: dict[str, set[str]] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].split(";", 1)[0].strip().rstrip("\\").strip()
        if "==" not in line:
            continue
        name, version = line.split("==", 1)
        pinned.setdefault(normalize(name.strip()), set()).add(version.strip())
    return pinned


def installed_versions() -> dict[str, str]:
    """入っている distribution の版。同名が複数の site-packages にあれば ``sys.path`` の先頭側（import される物）。"""
    installed: dict[str, str] = {}
    for dist in importlib.metadata.distributions():
        name = dist.metadata["Name"]
        if name:
            installed.setdefault(normalize(name), dist.version)
    return installed


def report(extras: str, sbom: Path | None = None, requirements: Path | None = None) -> int:
    root = Path(__file__).resolve().parents[1]
    lock_bytes = (root / "uv.lock").read_bytes()
    locked: dict[str, set[str]] = {}
    for package in tomllib.loads(lock_bytes.decode())["package"]:
        locked.setdefault(normalize(package["name"]), set()).add(package["version"])
    # 照合する集合: requirements があればそこに載る名前だけ（system / uv tool）。無ければ lock 全体（venv）。
    expected = requirement_versions(requirements) if requirements is not None else locked
    installed = installed_versions()
    print(f"python={sys.version.split()[0]} executable={sys.executable}")
    print(f"environment={'venv' if sys.prefix != sys.base_prefix else 'system'} extras={extras}")
    subprocess.run(["uv", "--version"], check=True)
    print(f"uv.lock.sha256={hashlib.sha256(lock_bytes).hexdigest()}")
    for name in ("claude-agent-sdk", "pyright"):
        print(f"{name}={installed.get(name, 'not-installed')}")
    mismatches = []
    print(f"compared_against={'requirements ' + str(requirements) if requirements is not None else 'uv.lock'}")
    for name, version in sorted(installed.items()):
        print(f"distribution={name} version={version}")
        if name in expected and version not in expected[name]:
            mismatches.append(f"{name}: installed={version}, locked={sorted(expected[name])}")
    if sbom is not None:
        # SBOM は platform 非依存の和集合。同名の OS 別版は 1 集合として照合する。
        declared = sbom_versions(sbom)
        for name, versions in sorted(declared.items()):
            if name in installed and installed[name] not in versions:
                mismatches.append(f"{name}: installed={installed[name]}, SBOM={sorted(versions)}")
        print(f"sbom={sbom}")
    for mismatch in mismatches:
        print(f"dependency-version-mismatch: {mismatch}", file=sys.stderr)
    return int(bool(mismatches))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--extras", required=True)
    parser.add_argument("--sbom", type=Path)
    parser.add_argument(
        "--requirements",
        type=Path,
        help="uv export --locked の requirements。system Python / uv tool など、この file から入れた経路で渡す",
    )
    args = parser.parse_args()
    raise SystemExit(report(args.extras, args.sbom, args.requirements))
