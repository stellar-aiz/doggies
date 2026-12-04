"""doggies 自身の Python インタプリタで任意スクリプトを実行する（#1148）。

husky スキル（pptx 系 fill.py / run-routine の作業スクリプト）はエージェントの
Bash から実行される。dev では ``uv run`` が venv の python を PATH 先頭に置くため素の
``python`` でも動くが、desktop 配布版（frozen sidecar）は python を外部に露出しない
ため、素の ``python`` は端末のシステム python に落ちて分析ライブラリを解決できない。

本コマンドは「doggies 自身のインタプリタ（frozen: 同梱ランタイム / dev: venv python）」
への単一の入口であり、スキル側は ``"${DOGGIES_BIN:-doggies}" tool exec --python`` の
1 経路だけを使う（dev で通って配布で壊れる、を構造的に排除する）。
"""

from __future__ import annotations

import os
import runpy
import sys
from pathlib import Path


def run_exec_python(module: str | None, args: tuple[str, ...]) -> int:
    """スクリプト（または ``-m`` モジュール）を ``python`` 互換の意味論で実行する。

    - ``sys.argv`` はスクリプト起動時と同じ形（``[script, *args]``）に差し替える
    - script 実行では script の親ディレクトリを ``sys.path`` 先頭に置く
      （``python script.py`` と同じ。fill.py が隣接モジュールを import するため）
    - frozen に GUI backend は無いので matplotlib は headless（Agg）を既定にする
      （呼び出し側の明示指定は尊重する）
    - frozen の同梱 Python は既定の証明書の置き場を持たないので、host が ``SSL_CERT_FILE`` を設定して
      いなければ同梱の certifi の bundle を指す（#2602。判定は ``ca_bundle.exec_python_ca_bundle``）
    """
    from doggies.services.ca_bundle import exec_python_ca_bundle

    os.environ.setdefault("MPLBACKEND", "Agg")
    os.environ.update(exec_python_ca_bundle().env)

    if module is not None:
        sys.argv = [module, *args]
        runpy.run_module(module, run_name="__main__", alter_sys=True)
        return 0

    if not args:
        print("usage: doggies tool exec --python <script.py> [args...]", file=sys.stderr)
        return 2

    script_path = Path(args[0]).resolve()
    if not script_path.is_file():
        print(f"script not found: {args[0]}", file=sys.stderr)
        return 2
    sys.path.insert(0, str(script_path.parent))
    sys.argv = list(args)
    runpy.run_path(str(script_path), run_name="__main__")
    return 0
