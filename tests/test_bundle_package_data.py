"""`src/doggies` の同梱データが PyInstaller spec で収集されることの回帰テスト（#2076）。

PyInstaller は **Python 以外のパッケージ同梱物を自動収集しない**。`src/` をそのまま読む
dev 経路（`uv run doggies`）では露見しないので、宣言を忘れると **配布ビルドでだけ壊れる**。
実際 `domain/shepherd/_prompts/**.md` が丸ごと欠け、議事録生成が `FileNotFoundError` で
必ず失敗していた（2026-09-11、ja-JP Windows 実機。#2076）。

**PyInstaller を import しない。** spec を ``ast`` で読んで宣言だけを取り出す。PyInstaller は
`build` extra にしか無く、CI の test job には入っていないため、`importorskip` で書くと
そこでは常に skip され**守りにならない**（#2076 意思決定 #2）。

ここが守るのは「宣言が実ファイルを網羅しているか」までで、**成果物に実際に入ったか**は
`.github/workflows/desktop-release.yml` のビルド後検査が見る（別の失敗を捕まえる。意思決定 #3）。
"""

from __future__ import annotations

import ast
from fnmatch import fnmatch
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SPEC_PATH = REPO_ROOT / "scripts" / "doggies-desktop.spec"
PACKAGE_ROOT = REPO_ROOT / "src" / "doggies"

#: 実行に要らない生成物。ソースツリーに現れても同梱対象として数えない。
_IGNORED_SUFFIXES = frozenset({".py", ".pyc", ".pyo", ".pyd", ".so"})
_IGNORED_DIRS = frozenset({"__pycache__"})


def _spec_module() -> ast.Module:
    return ast.parse(SPEC_PATH.read_text(encoding="utf-8"), filename=str(SPEC_PATH))


def _package_data_includes() -> list[str]:
    """spec の ``PACKAGE_DATA_INCLUDES`` を ast で読む（spec を実行しない）。"""
    for node in _spec_module().body:
        if not isinstance(node, ast.Assign):
            continue
        names = [t.id for t in node.targets if isinstance(t, ast.Name)]
        if "PACKAGE_DATA_INCLUDES" not in names:
            continue
        value = ast.literal_eval(node.value)
        assert isinstance(value, list), "PACKAGE_DATA_INCLUDES はリテラルの list であること"
        return value
    pytest.fail(f"{SPEC_PATH.name} に PACKAGE_DATA_INCLUDES が無い（#2076 の宣言が消えている）")


def _bundled_data_files() -> list[Path]:
    """``src/doggies`` 配下の非 Python ファイル（パッケージ相対）。"""
    return sorted(
        path.relative_to(PACKAGE_ROOT)
        for path in PACKAGE_ROOT.rglob("*")
        if path.is_file()
        and path.suffix not in _IGNORED_SUFFIXES
        and not _IGNORED_DIRS.intersection(path.relative_to(PACKAGE_ROOT).parts)
    )


class TestPackageDataDeclaration:
    def test_every_data_file_is_covered_by_the_spec(self):
        """AC-1: `src/doggies` の非 `.py` 実ファイルが全件 spec の収集対象に入る。 # [LOGIC]

        別拡張子（`.json` 等）を足すとここが落ち、`PACKAGE_DATA_INCLUDES` の更新を強制する。
        「テンプレートを足したのに spec を直し忘れる」という #2076 そのものの再発を防ぐのが目的。
        """
        includes = _package_data_includes()
        uncovered = [
            str(rel.as_posix())
            for rel in _bundled_data_files()
            if not any(fnmatch(rel.as_posix(), pattern) for pattern in includes)
        ]

        assert not uncovered, (
            f"spec の PACKAGE_DATA_INCLUDES={includes} が次を収集しない: {uncovered}\n"
            "配布ビルドからこれらが消える（dev では読めるので気づけない）。"
        )

    def test_there_is_something_to_cover(self):
        """上のテストが「対象 0 件だから通る」空振りになっていないことの二重。 # [LOGIC]"""
        assert _bundled_data_files(), "src/doggies 配下に同梱データが 1 件も無い（走査パスの誤り？）"

    def test_spec_passes_the_includes_to_collect_data_files(self):
        """AC-3: 宣言が `collect_data_files` と `datas` の両方に実際に繋がっている。 # [LOGIC]

        定数だけ残して呼び出しを消す、という壊し方をここで止める（定数の存在検査だけでは
        通ってしまう）。
        """
        source = SPEC_PATH.read_text(encoding="utf-8")

        calls = [
            node
            for node in ast.walk(_spec_module())
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "collect_data_files"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and node.args[0].value == "doggies"
        ]
        assert calls, "collect_data_files('doggies', ...) の呼び出しが無い"
        assert any(
            isinstance(kw.value, ast.Name) and kw.value.id == "PACKAGE_DATA_INCLUDES"
            for call in calls
            for kw in call.keywords
            if kw.arg == "includes"
        ), "collect_data_files('doggies') に includes=PACKAGE_DATA_INCLUDES が渡っていない"
        assert "*package_datas," in source, "収集結果が Analysis の datas に展開されていない"
