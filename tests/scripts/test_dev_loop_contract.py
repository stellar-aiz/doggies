"""テストが既定で並列に回ることの契約（#2117）。

``pyproject.toml`` の本文を grep するのではなく、**pytest が解釈した後の宣言**
（``addopts`` ini）を見る。コメントアウトされた行や散文中の言及に一致してしまう grep と違い、
こちらは実際に効いている宣言そのもので、``-n0`` のようなコマンドライン上書き
（手順書が対話デバッグ用に案内している）では壊れない。

``--dist loadfile`` が保証するのは同一ファイル内の直列化だけで、ファイルをまたぐ資源の
共有までは面倒を見ない。その限界は ``pyproject.toml`` のコメントと macOS 手順書が
正本として持つ。ここで固定するのは「並列であること」と「分散が file 単位であること」だけ。
"""

from __future__ import annotations

import importlib.metadata


def test_xdist_is_installed() -> None:
    """並列実行の実体（pytest-xdist）が解決できる。 # [LOGIC] AC-1

    dev extra の宣言そのものではなく解決結果を見る。CI は ``uv pip install -e ".[dev]"``
    しか実行しないので、宣言から落ちれば ``-n auto`` が解釈できずここより先に落ちる。
    """
    assert importlib.metadata.version("pytest-xdist")


def test_suite_runs_in_parallel_by_default(pytestconfig) -> None:
    """``addopts`` が ``-n auto`` を宣言し、``pytest tests/`` が素で並列に回る。 # [LOGIC] AC-1

    ``scripts/pre-push.sh`` と CI は ``pytest tests/`` を呼ぶだけなので、設定側に置いて
    いる限り呼び出し側を触らずに効く。逆に言えば、ここが外れると 3 箇所が同時に直列へ戻る。
    """
    assert ["-n", "auto"] == pytestconfig.getini("addopts")[:2]


def test_distribution_is_per_file(pytestconfig) -> None:
    """``--dist loadfile``。同一ファイルのテストは必ず同一 worker に載る。 # [LOGIC] AC-3

    単一インスタンスしか持てない外部ツール（LibreOffice 等）を実起動するテストを 1 ファイルに
    収めれば同時実行されない、という前提がこれで成り立つ。既定の ``--dist load`` はテスト単位に
    散らすので、同じファイルの中ですら並行しうる。
    """
    addopts = pytestconfig.getini("addopts")

    assert "--dist" in addopts
    assert addopts[addopts.index("--dist") + 1] == "loadfile"
