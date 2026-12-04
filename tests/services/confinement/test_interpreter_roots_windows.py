"""Windows venv の home は Python install root を指す。"""

import sys

import pytest

from doggies.services import confinement
from doggies.services.confinement import windows_tool_gate

from tests.link_fixtures import make_dir_link


def test_windows_venv_home_does_not_grant_python_store(tmp_path, monkeypatch):
    store = tmp_path / "shared-python-store"
    base = store / "cpython-3.12"
    base.mkdir(parents=True)
    venv = tmp_path / "venv"
    scripts = venv / "Scripts"
    scripts.mkdir(parents=True)
    executable = scripts / "python.exe"
    executable.touch()
    (venv / "pyvenv.cfg").write_text(f"home = {base}\n", encoding="utf-8")
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "executable", str(executable))
    monkeypatch.setattr(sys, "prefix", str(venv))
    monkeypatch.setattr(sys, "base_prefix", str(base))

    roots = confinement.interpreter_roots(runtime_root=venv)
    assert roots == [base]
    assert windows_tool_gate._base_install_roots() == [base]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows symlink representation")
def test_windows_venv_home_preserves_alias_without_granting_store(tmp_path, monkeypatch):
    store = tmp_path / "shared-python-store"
    real = store / "cpython-3.12.16"
    real.mkdir(parents=True)
    alias = store / "cpython-3.12"
    make_dir_link(alias, real)
    venv = tmp_path / "venv"
    scripts = venv / "Scripts"
    scripts.mkdir(parents=True)
    executable = scripts / "python.exe"
    executable.touch()
    (venv / "pyvenv.cfg").write_text(f"home = {alias}\n", encoding="utf-8")
    monkeypatch.setattr(sys, "executable", str(executable))
    monkeypatch.setattr(sys, "prefix", str(venv))
    monkeypatch.setattr(sys, "base_prefix", str(real))

    roots = confinement.interpreter_roots(runtime_root=venv)
    assert alias in roots
    assert real in roots
    assert all(not root.samefile(store) for root in roots)
    assert all(root.samefile(real) or root.samefile(venv) for root in roots)
