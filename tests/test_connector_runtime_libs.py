"""connector 向けの同梱ライブラリ（#2495 D1・#2494）が宣言されていることの回帰テスト。

connector は doggies 同梱の Python で動き、自分の依存を持ち込めない。doggies 本体は cryptography を
import しないので、宣言が消えても dev 経路（`uv run doggies`）では露見せず、**配布ビルドの connector
だけが壊れる**。ここは「direct 依存として宣言され、spec の hiddenimports に繋がっているか」を見る。
成果物に実際に入って署名できるかは desktop-sidecar-ci.yml の connector runtime の smoke が見る。

**PyInstaller を import しない**（test_bundle_package_data.py と同じ理由。spec を ``ast`` で読む）。
"""

from __future__ import annotations

import ast
import importlib
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SPEC_PATH = REPO_ROOT / "scripts" / "doggies-desktop.spec"
PYPROJECT_PATH = REPO_ROOT / "pyproject.toml"


def _spec_module() -> ast.Module:
    return ast.parse(SPEC_PATH.read_text(encoding="utf-8"), filename=str(SPEC_PATH))


def _connector_runtime_modules() -> list[str]:
    for node in _spec_module().body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "CONNECTOR_RUNTIME_MODULES" for t in node.targets
        ):
            value = ast.literal_eval(node.value)
            assert isinstance(value, list), "CONNECTOR_RUNTIME_MODULES はリテラルの list であること"
            return value
    pytest.fail(f"{SPEC_PATH.name} に CONNECTOR_RUNTIME_MODULES が無い（#2494 の宣言が消えている）")


def test_cryptography_is_a_direct_dependency():
    """AC: cryptography が transitive ではなく direct 依存として宣言されている。 # [LOGIC]"""
    deps = tomllib.loads(PYPROJECT_PATH.read_text(encoding="utf-8"))["project"]["dependencies"]
    names = {dep.split(">")[0].split("=")[0].split("[")[0].strip().lower() for dep in deps}
    assert "cryptography" in names


def test_spec_declares_the_rs256_modules():
    """AC: RS256 の署名に要るモジュールが spec に挙がっている。 # [LOGIC]"""
    modules = set(_connector_runtime_modules())
    assert {
        "cryptography.hazmat.primitives.serialization",
        "cryptography.hazmat.primitives.hashes",
        "cryptography.hazmat.primitives.asymmetric.rsa",
        "cryptography.hazmat.primitives.asymmetric.padding",
    } <= modules


def test_spec_passes_the_modules_to_hiddenimports():
    """AC: 宣言が Analysis の hiddenimports に展開されている（定数だけ残す壊し方を止める）。 # [LOGIC]"""
    for node in ast.walk(_spec_module()):
        if isinstance(node, ast.keyword) and node.arg == "hiddenimports" and isinstance(node.value, ast.List):
            spread = [
                e.value.id for e in node.value.elts if isinstance(e, ast.Starred) and isinstance(e.value, ast.Name)
            ]
            assert "CONNECTOR_RUNTIME_MODULES" in spread
            return
    pytest.fail("Analysis の hiddenimports が見つからない")


def test_declared_modules_import_in_the_dev_env():
    """宣言したモジュールが今の環境で import できる（名前の打ち間違いを止める）。 # [LOGIC]"""
    for name in _connector_runtime_modules():
        importlib.import_module(name)
