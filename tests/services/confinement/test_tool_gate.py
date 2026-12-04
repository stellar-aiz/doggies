"""``tool_gate`` のパス包含プリミティブに対するテスト（#1790 S1）。

enforcement 配線（PreToolUse hook）や Claude Agent SDK の tool 語彙（どの tool の・どの入力
フィールドがパスか / read 系か write 系か）は本スライスの対象外で、backend 側（S3）が持つ。
ここでは純粋関数 ``path_within_roots`` / ``_within`` の入出力だけを見る。

実ディレクトリを作る（``mkdir``）のは意図的: ``Path.resolve()`` の実ファイルシステム
canonicalization（macOS の ``/var`` → ``/private/var`` symlink 解決や大小文字）を本番同様に
通すためで、非存在パスの lexical 解決だけに落とさない（security gate なので忠実さを優先）。
"""

from __future__ import annotations

import ntpath
import os
import subprocess
from pathlib import Path, PureWindowsPath

import pytest
from doggies.services.confinement.tool_gate import _within, path_within_roots


# ---------------------------------------------------------------------------
# in-root allow
# ---------------------------------------------------------------------------


def test_allow_relative_in_root(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    assert path_within_roots("notes.md", project, (project,)) is True


def test_allow_nested_relative_in_root(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    assert path_within_roots("sub/dir/notes.md", project, (project,)) is True


def test_allow_absolute_in_root(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    assert path_within_roots(str(project / "notes.md"), project, (project,)) is True


# ---------------------------------------------------------------------------
# cross-project deny（#869 のベクトル）
# ---------------------------------------------------------------------------


def test_deny_relative_traversal_to_sibling(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    (tmp_path / "sibling").mkdir()
    assert path_within_roots("../sibling/secret.txt", project, (project,)) is False


def test_deny_absolute_sibling(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    sibling = tmp_path / "sibling"
    sibling.mkdir()
    assert path_within_roots(str(sibling / "secret.txt"), project, (project,)) is False


# ---------------------------------------------------------------------------
# roots の選び分けは呼び出し側の責務: write_roots が subdir のときの挙動
# （backend は read 系→read_roots / write 系→write_roots を渡す。S3）
# ---------------------------------------------------------------------------


def test_write_roots_subdir_vs_read_roots_wide(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    work = project / "work"
    work.mkdir(parents=True)
    other = project / "other.txt"

    # write 系呼び出し相当（roots=write_roots=(work,)）
    assert path_within_roots(str(work / "x"), project, (work,)) is True
    assert path_within_roots(str(other), project, (work,)) is False
    # read 系呼び出し相当（roots=read_roots=(project,)）
    assert path_within_roots(str(other), project, (project,)) is True


# ---------------------------------------------------------------------------
# 大小文字非依存（Windows 挙動。macOS 上で ntpath.normcase を注入してテスト）
# ---------------------------------------------------------------------------


def test_within_case_insensitive_under_ntpath_normcase() -> None:
    root = PureWindowsPath("C:/Users/x/ProjectA")
    same_dir_diff_case = PureWindowsPath("C:/Users/x/projecta/secret")
    other_dir = PureWindowsPath("C:/Users/x/ProjectB/secret")

    assert _within(same_dir_diff_case, (root,), normcase=ntpath.normcase) is True
    assert _within(other_dir, (root,), normcase=ntpath.normcase) is False


@pytest.mark.parametrize(
    ("root", "target", "allowed"),
    [
        (r"\\?\C:\project", r"c:\PROJECT\minutes.md", True),
        (r"C:\project", r"\\?\C:\project\minutes.md", True),
        (r"\\?\UNC\server\share\project", r"\\server\share\project\image.png", True),
        (r"\\server\share\project", r"\\?\UNC\server\share\project\image.jpg", True),
        (r"\\?\C:\project", r"C:\project-other\secret", False),
        (r"\\?\UNC\server\share\project", r"\\server\other\project\secret", False),
        (r"\\?\Volume{abcd}\project", r"C:\project\secret", False),
    ],
)
def test_windows_extended_and_normal_paths(root: str, target: str, allowed: bool) -> None:
    assert _within(PureWindowsPath(target), (PureWindowsPath(root),), normcase=ntpath.normcase) is allowed


@pytest.mark.skipif(os.name != "nt", reason="Windows extended paths and junctions")
def test_windows_extended_project_and_junction_escape(tmp_path: Path) -> None:
    project = tmp_path / "project"
    outside = tmp_path / "outside"
    project.mkdir()
    outside.mkdir()
    (project / "minutes.txt").write_text("test", encoding="utf-8")
    subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(project / "escape"), str(outside)], check=True, capture_output=True
    )
    extended = Path("\\\\?\\" + str(project.resolve()))
    assert path_within_roots(str(project / "minutes.txt"), extended, (extended,))
    assert path_within_roots("minutes.txt", extended, (extended,))
    assert path_within_roots(str(extended / "minutes.txt"), project, (project,))
    assert not path_within_roots(str(outside / "secret"), extended, (extended,))
    assert not path_within_roots(str(project / "escape" / "secret"), extended, (extended,))


def test_within_default_normcase_on_macos_host(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    assert _within(root / "notes.md", (root,)) is True
    assert _within(tmp_path / "other" / "notes.md", (root,)) is False


# ---------------------------------------------------------------------------
# prefix false-positive ガード（/tmp/proj は /tmp/proj-evil に一致してはならない）
# ---------------------------------------------------------------------------


def test_prefix_false_positive_guard(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    evil = tmp_path / "proj-evil"
    evil.mkdir()
    assert path_within_roots(str(evil / "secret"), project, (project,)) is False


def test_within_prefix_false_positive_guard_directly(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    assert _within(tmp_path / "proj-evil" / "secret", (project,)) is False


# ---------------------------------------------------------------------------
# cwd 基準の resolve（os.getcwd() ではない）
# ---------------------------------------------------------------------------


def test_resolves_relative_to_given_cwd_not_process_cwd(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    # 相対パスは引数 cwd（project）基準で解決され、プロセス CWD は無関係。
    assert path_within_roots("notes.md", project, (project,)) is True
    assert os.getcwd() != str(project)
