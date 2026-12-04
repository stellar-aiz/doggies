"""confinement と構造的に両立しない file 操作を ``commands/`` に書けなくする（#2145 A-2）。

#2145 は confined 下 EPERM の 5 例目だった。#2114 の ``session_lock.pinned_directory`` が project
パスを ``/`` から 1 段ずつ ``open(O_RDONLY|O_DIRECTORY)`` で辿り、祖先に ``file-read-metadata``
しか渡さない profile（#1544 の ``path-ancestors``）に EPERM で拒まれた。祖先を開く操作は
バグではなく**前提として** confinement と両立しない。そこで形そのものを AST で禁じる
（``docs/history/20260924_confined-eperm-class.md``）。

禁じるのは 2 形だけ:

- **``dir_fd`` 無しの ``os.open``。** 絶対 path を直接開く形は、どの祖先を開くかを呼び出し側が
  決められてしまう。project 配下のディレクトリは ``pinned_directory`` が project root から pin し、
  その ``dir_fd`` に対する相対 open だけを許す（``conversation_state._open_file`` が現にこの形）
- **``Path.anchor`` の参照。** ``/``（Windows では ``C:\\``）起点の走査の入口になる

射程は**今回と同じ形**だけである。#1640 の ``Path.exists()`` EPERM や #1897 の grant 漏れは
ここでは捕まらない。それは実 sandbox で verb を走らせる canary（#23 以降。
``tests/services/llm/test_confinement_scope.py`` の ``GATEWAY_SMOKES``）が担う。
"""

from __future__ import annotations

import ast
from pathlib import Path

import doggies

COMMANDS_ROOT = Path(doggies.__file__).parent / "commands"

#: ``dir_fd`` 無しの ``os.open`` を許すモジュールと理由。ここに足すのは「pin の実装そのもの」だけ。
RAW_OPEN_ALLOWED: dict[str, str] = {
    "session_lock.py": (
        "共通 pinned_directory の実装。project root を O_NOFOLLOW で開き、子は dir_fd で辿る（#2145 B）。"
    ),
}

#: ``Path.anchor`` の参照を許すモジュールと理由。走査の起点に使わないことを理由に書く。
ANCHOR_ALLOWED: dict[str, str] = {
    "shepherd/listen.py": (
        "ドライブ直下での起動を拒むための**比較**にだけ使う（``abs_dir == Path(abs_dir.anchor)``。"
        "#848 / #2088）。何も開かない"
    ),
}


def _modules() -> list[Path]:
    return sorted(COMMANDS_ROOT.rglob("*.py"))


def _key(path: Path) -> str:
    return path.relative_to(COMMANDS_ROOT).as_posix()


def _raw_opens(tree: ast.Module) -> list[int]:
    """``os.open(...)`` のうち ``dir_fd=`` を渡していない呼び出しの行番号。"""
    return [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "open"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "os"
        and not any(kw.arg == "dir_fd" for kw in node.keywords)
    ]


def _anchors(tree: ast.Module) -> list[int]:
    return [node.lineno for node in ast.walk(tree) if isinstance(node, ast.Attribute) and node.attr == "anchor"]


def _offenders(finder, allowed: dict[str, str]) -> list[str]:
    found = []
    for path in _modules():
        key = _key(path)
        if key in allowed:
            continue
        lines = finder(ast.parse(path.read_text(encoding="utf-8"), filename=str(path)))
        found.extend(f"{key}:{line}" for line in lines)
    return found


def test_no_raw_os_open_in_commands():
    offenders = _offenders(_raw_opens, RAW_OPEN_ALLOWED)
    assert not offenders, (
        f"``dir_fd`` 無しの ``os.open`` がある: {offenders}。confined 子は project の祖先を開けない"
        f"（#1544 / #2145）。project 配下は ``commands.session_lock.pinned_directory`` で pin し、"
        f"その ``dir_fd`` に対して相対で開くこと。"
    )


def test_no_path_anchor_in_commands():
    offenders = _offenders(_anchors, ANCHOR_ALLOWED)
    assert not offenders, (
        f"``Path.anchor`` を参照している: {offenders}。``/`` 起点の走査は confined 子では EPERM になる"
        f"（#2145）。比較だけに使うなら理由を添えて ``ANCHOR_ALLOWED`` へ登録すること。"
    )


def test_allowlists_are_live():
    """許可した理由が消えたら行も消す（許可が黙って広がったまま残らないように）。"""
    for allowed, finder in ((RAW_OPEN_ALLOWED, _raw_opens), (ANCHOR_ALLOWED, _anchors)):
        for key in allowed:
            path = COMMANDS_ROOT / key
            assert path.is_file(), f"許可リストに実在しないモジュールがある: {key}"
            assert finder(ast.parse(path.read_text(encoding="utf-8"))), f"{key} はもう該当しない。行を消すこと"


def test_detectors_have_teeth():
    """#2145 の旧実装の形を検出器が拾うこと（検出器の改名事故で無内容に通らないように）。"""
    old = ast.parse(
        "import os\n"
        "fd = os.open(current, os.O_RDONLY | os.O_DIRECTORY)\n"
        "current = Path(root.anchor)\n"
        "ok = os.open(part, os.O_RDONLY, dir_fd=fd)\n"
    )
    assert _raw_opens(old) == [2]
    assert _anchors(old) == [3]
