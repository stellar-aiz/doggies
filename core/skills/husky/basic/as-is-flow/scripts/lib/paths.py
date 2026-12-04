# -*- coding: utf-8 -*-
"""正本ディレクトリの唯一の解決点。

`lib/` の各層は自分でパスを組まず、この層に問う。`build.py` が起動時に
`configure()` を 1 度だけ呼び、以降は不変。

  src     業務内容の正本（案件ごと）。data.toml / flows/ / sections/
  design  意匠（スキル同梱の既定）。tokens.toml / styles.css / app.js

`data.py` と `tokens.py` は import 時にファイルを開くので、`configure()` は
それらの import より前に完了していなければならない。
"""

from pathlib import Path

_src = None
_design = None


def configure(src, design):
    """正本と意匠のディレクトリを設定する。"""
    global _src, _design
    _src = Path(src).resolve()
    _design = Path(design).resolve()
    if not _src.is_dir():
        raise SystemExit(f"正本ディレクトリが無い: {_src}")
    if not _design.is_dir():
        raise SystemExit(f"意匠ディレクトリが無い: {_design}")


def _require():
    if _src is None:
        raise SystemExit("paths.configure() が呼ばれていない（build.py 経由で実行する）")


def src(name):
    """業務内容を src/ から解決する。無ければ停止する。"""
    _require()
    p = _src / name
    if not p.exists():
        raise SystemExit(f"正本が無い: {p}")
    return p


def src_root():
    _require()
    return _src


def find(name):
    """意匠を src/ → design/ の順で解決する。

    案件で意匠を差し替えたいときは src/ に同名ファイルを置く（全置換）。
    """
    _require()
    p = _src / name
    return p if p.exists() else _design / name
