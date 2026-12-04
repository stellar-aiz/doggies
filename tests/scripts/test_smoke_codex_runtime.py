"""#3637: 同梱 Codex CLI の smoke（``scripts/smoke_codex_runtime.py``）が欠落と逸脱を見逃さないこと。

frozen の配布物での実行は CI / release の ``scripts/smoke-codex-runtime.sh`` が担う。ここでは
検査関数に ``codex_cli_bin`` と同じ配置の偽パッケージを渡し、``--version`` の起動だけを差し替えて、
判定そのものを確かめる（実 CLI も資格情報も使わない）。
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
EXE = "codex.exe" if os.name == "nt" else "codex"


def _load():
    path = REPO_ROOT / "scripts" / "smoke_codex_runtime.py"
    spec = importlib.util.spec_from_file_location("smoke_codex_runtime", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["smoke_codex_runtime"] = module
    spec.loader.exec_module(module)
    return module


smoke = _load()


def _executable(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")
    path.chmod(0o755)


@pytest.fixture
def bundle(tmp_path: Path) -> tuple[Path, Path]:
    """``_internal/codex_cli_bin`` を wheel と同じ相対配置で作る。"""
    root = tmp_path / "_internal"
    pkg = root / "codex_cli_bin"
    _executable(pkg / "bin" / EXE)
    _executable(pkg / "codex-path" / ("rg.exe" if os.name == "nt" else "rg"))
    _executable(pkg / "codex-resources" / "codex-command-runner.exe")
    metadata = {
        "version": "0.160.0",
        "entrypoint": f"bin/{EXE}",
        "resourcesDir": "codex-resources",
        "pathDir": "codex-path",
    }
    (pkg / "codex-package.json").write_text(json.dumps(metadata), encoding="utf-8")
    return root, pkg


def _version_runner(stdout: str = "codex-cli 0.160.0\n", returncode: int = 0, calls: list | None = None):
    def run(codex: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        if calls is not None:
            calls.append((codex, env))
        return subprocess.CompletedProcess([str(codex), "--version"], returncode, stdout, "boom")

    return run


def _check(root: Path, pkg: Path, **kwargs):
    run_version = kwargs.pop("run_version", _version_runner())
    return smoke.check_bundle(
        root,
        kwargs.pop("package_dir", pkg),
        kwargs.pop("codex_path", pkg / "bin" / EXE),
        kwargs.pop("path_dir", pkg / "codex-path"),
        run_version=run_version,
    )


def test_complete_bundle_passes_and_runs_cli_with_bundled_path_only(bundle):
    root, pkg = bundle
    calls: list = []
    assert _check(root, pkg, run_version=_version_runner(calls=calls)) == "0.160.0"
    [(codex, env)] = calls
    assert codex == (pkg / "bin" / EXE).resolve()
    assert env["PATH"] == str((pkg / "codex-path").resolve())
    assert not {"OPENAI_API_KEY", "CODEX_API_KEY"} & set(env)
    assert not Path(env["CODEX_HOME"]).is_relative_to(Path.home() / ".codex")


@pytest.mark.parametrize(
    ("removed", "named"),
    [
        ("codex-package.json", "codex-package.json"),
        (f"bin/{EXE}", EXE),
        ("codex-resources", "codex-resources"),
        ("codex-path", "codex-path"),
    ],
)
def test_missing_runtime_file_fails_and_names_it(bundle, removed, named):
    root, pkg = bundle
    target = pkg / removed
    if target.is_dir():
        for child in target.iterdir():
            child.unlink()
        target.rmdir()
    else:
        target.unlink()
    with pytest.raises(smoke.SmokeFailure, match=named.replace(".", r"\.")):
        _check(root, pkg)


def test_cli_resolved_outside_bundle_fails(bundle, tmp_path):
    root, pkg = bundle
    host_codex = tmp_path / "host" / "bin" / EXE
    _executable(host_codex)
    with pytest.raises(smoke.SmokeFailure, match="配布物の外"):
        _check(root, pkg, codex_path=host_codex)


def test_package_outside_bundle_fails(bundle, tmp_path):
    _root, pkg = bundle
    with pytest.raises(smoke.SmokeFailure, match="配布物の外"):
        _check(tmp_path / "other-root", pkg)


def test_metadata_pointing_outside_bundle_fails(bundle, tmp_path):
    root, pkg = bundle
    _executable(tmp_path / "outside" / "x.exe")
    metadata = json.loads((pkg / "codex-package.json").read_text(encoding="utf-8"))
    metadata["resourcesDir"] = "../../outside"
    (pkg / "codex-package.json").write_text(json.dumps(metadata), encoding="utf-8")
    with pytest.raises(smoke.SmokeFailure, match="配布物の外"):
        _check(root, pkg)


def test_cli_failure_fails(bundle):
    root, pkg = bundle
    with pytest.raises(smoke.SmokeFailure, match="exit 1"):
        _check(root, pkg, run_version=_version_runner(returncode=1))


@pytest.mark.parametrize("stdout", ["codex-cli 0.160.01\n", "codex-cli 0.16.0\n", "codex-cli 0.160.0-alpha\n"])
def test_cli_version_must_equal_metadata_exactly(bundle, stdout):
    root, pkg = bundle
    with pytest.raises(smoke.SmokeFailure, match="一致しない"):
        _check(root, pkg, run_version=_version_runner(stdout=stdout))


@pytest.mark.parametrize("stdout", ["", "0.160.0\n", "codex 0.160.0 (bundled)\n"])
def test_unparseable_version_output_fails(bundle, stdout):
    root, pkg = bundle
    with pytest.raises(smoke.SmokeFailure, match="解釈できない"):
        _check(root, pkg, run_version=_version_runner(stdout=stdout))


def test_main_refuses_to_run_outside_frozen(capsys):
    assert smoke.main() == 2
    assert "frozen" in capsys.readouterr().err


@pytest.mark.parametrize(("workflow", "job"), [("desktop-sidecar-ci.yml", "build"), ("desktop-release.yml", "release")])
def test_ci_and_release_run_the_same_frozen_smoke(workflow, job):
    data = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8"))
    steps = [s for s in data["jobs"][job]["steps"] if "scripts/smoke-codex-runtime.sh" in s.get("run", "")]
    assert [s["run"] for s in steps] == ["bash scripts/smoke-codex-runtime.sh ${{ matrix.bin }}"]
    assert "if" not in steps[0]  # 全 OS のレッグで走る
